import os
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from textwrap import shorten
from time import perf_counter, sleep
from urllib.parse import urlencode, urlsplit

import httpx


API_URL = "https://en.wikivoyage.org/w/api.php"
INDEX_URL = "https://en.wikivoyage.org/w/index.php"
DEFAULT_CONTACT = "https://github.com/Manan274-arch/Traveller-AI"
LICENSE_POLICY = "https://en.wikivoyage.org/wiki/Wikivoyage:Copyleft"
DESTINATIONS = ("Jaipur", "Kyoto", "Paris")
REDIRECT_TITLE = "Constantinople"
MISSING_TITLE = "Traveller AI Phase Zero Nonexistent Destination 9F72A"
AMBIGUOUS_TITLE = "Paris (disambiguation)"
TRAVEL_SECTIONS = ("See", "Do", "Sleep", "Eat", "Get in", "Get around")
MAX_RETRY_DELAY = 10


class CheckFailed(Exception):
    """A failed API request or feasibility check."""


class CheckSkipped(Exception):
    """A check whose prerequisite failed or whose requests were paused."""


class GuideParser(HTMLParser):
    """Read headings and collect travel text under the current top-level section."""

    def __init__(self) -> None:
        super().__init__()
        self.headings: list[str] = []
        self.sections: dict[str, list[str]] = {}
        self.current_section = ""
        self.heading_tag = ""
        self.heading_text: list[str] = []
        self.hidden_tag = ""
        self.hidden_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.hidden_tag:
            if tag == self.hidden_tag:
                self.hidden_depth += 1
            return
        attributes = dict(attrs)
        classes = (attributes.get("class") or "").split()
        if tag in {"script", "style", "nav", "sup", "figure"} or any(
            name in classes for name in ("mw-editsection", "navbox", "toc", "noprint")
        ):
            self.hidden_tag = tag
            self.hidden_depth = 1
        elif tag in {"h2", "h3", "h4", "h5", "h6"}:
            self.heading_tag = tag
            self.heading_text = []
        elif self.current_section and tag in {"p", "li", "br", "div", "dt", "dd", "td", "th"}:
            self.sections[self.current_section].append(" ")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        if self.hidden_tag:
            if tag == self.hidden_tag:
                self.hidden_depth -= 1
                if not self.hidden_depth:
                    self.hidden_tag = ""
            return
        if tag == self.heading_tag:
            title = " ".join("".join(self.heading_text).split())
            self.heading_tag = ""
            if title:
                self.headings.append(title)
            if tag == "h2":
                self.current_section = title if title in TRAVEL_SECTIONS else ""
                if self.current_section:
                    self.sections.setdefault(self.current_section, [])
            elif self.current_section and title:
                self.sections[self.current_section].append(f" {title}. ")
        elif self.current_section and tag in {"p", "li", "div", "dt", "dd", "td", "th"}:
            self.sections[self.current_section].append(" ")

    def handle_data(self, data: str) -> None:
        if self.hidden_tag:
            return
        if self.heading_tag:
            self.heading_text.append(data)
        elif self.current_section:
            self.sections[self.current_section].append(data)


def retry_delay(header: str | None) -> float:
    if header is None:
        return 2.0
    try:
        return max(2.0, float(int(header)))
    except (ValueError, OverflowError):
        try:
            return max(2.0, (parsedate_to_datetime(header) - datetime.now(timezone.utc)).total_seconds())
        except (ValueError, TypeError, OverflowError):
            # A retry hint we cannot interpret should not trigger an early retry.
            return float("inf")


class WikiApi:
    def __init__(self, client: httpx.Client) -> None:
        self.client = client
        self.calls = 0
        self.latency = 0.0
        self.paused = False

    def request(self, **params: str | int) -> dict:
        if self.paused:
            raise CheckSkipped("Further requests paused after Wikimedia throttled this run.")

        for attempt in range(2):
            delay = 2.0
            throttled = False
            retryable = False
            retry_hint = None
            started = perf_counter()
            self.calls += 1
            try:
                response = self.client.get(
                    API_URL, params={**params, "format": "json", "formatversion": 2, "maxlag": 5}
                )
            except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as error:
                detail = f"Network failure ({type(error).__name__})."
                retryable = True
            except httpx.RequestError as error:
                detail = f"HTTP request failed ({type(error).__name__})."
            else:
                status = response.status_code
                retry_hint = response.headers.get("Retry-After")
                if status != 200:
                    retryable = status in {429, 500, 502, 503, 504}
                    throttled = status in {429, 503}
                    detail = f"HTTP {status} from Wikivoyage."
                    if response.is_redirect:
                        detail += " Unexpected HTTP redirect from the API endpoint."
                else:
                    try:
                        data = response.json()
                    except ValueError:
                        raise CheckFailed("Wikivoyage returned malformed JSON.") from None
                    if not isinstance(data, dict):
                        raise CheckFailed("Wikivoyage returned an unexpected JSON structure.")
                    error = data.get("error")
                    if error is None:
                        return data
                    if not isinstance(error, dict):
                        raise CheckFailed("Wikivoyage returned a malformed API error.")
                    code = error.get("code")
                    throttled = code in ("maxlag", "ratelimited")
                    retryable = throttled
                    detail = f"MediaWiki API error ({code or 'unknown code'})."
            finally:
                self.latency += perf_counter() - started

            if retryable and attempt == 0:
                delay = retry_delay(retry_hint)
                if delay <= MAX_RETRY_DELAY:
                    print(f"  {detail} Retrying once after {delay:.1f}s.")
                    sleep(delay)
                    continue
            if throttled:
                self.paused = True
            raise CheckFailed(detail)

        raise AssertionError("The API request must return or fail within two attempts.")


def load_title_metadata(api: WikiApi, pages: dict, redirects: dict) -> str:
    data = api.request(
        action="query",
        titles="|".join((*DESTINATIONS, REDIRECT_TITLE, MISSING_TITLE, AMBIGUOUS_TITLE)),
        redirects=1,
        prop="info|revisions|pageprops|categories",
        inprop="url",
        rvprop="ids|timestamp",
        ppprop="disambiguation",
        clcategories="Category:Disambiguation",
    )
    query = data.get("query", {})
    entries = query.get("pages") if isinstance(query, dict) else None
    redirect_entries = query.get("redirects", []) if isinstance(query, dict) else None
    if not isinstance(entries, list) or not entries or not isinstance(redirect_entries, list):
        raise CheckFailed("The title lookup returned malformed page metadata.")
    if any(not isinstance(page, dict) or not isinstance(page.get("title"), str) for page in entries):
        raise CheckFailed("The title lookup returned a page without a title.")
    if any(
        not isinstance(item, dict)
        or not isinstance(item.get("from"), str)
        or not isinstance(item.get("to"), str)
        for item in redirect_entries
    ):
        raise CheckFailed("The title lookup returned a malformed redirect.")
    pages.update((page["title"], page) for page in entries)
    redirects.update((item["from"], item["to"]) for item in redirect_entries)
    return f"Received {len(pages)} title records in one request."


def is_disambiguation(page: dict) -> bool:
    properties = page.get("pageprops") or {}
    categories = page.get("categories") or []
    return (isinstance(properties, dict) and "disambiguation" in properties) or (
        isinstance(categories, list) and any(
            isinstance(category, dict) and category.get("title") == "Category:Disambiguation"
            for category in categories
        )
    )


def check_resolution(pages: dict, redirects: dict, title: str, expected: str) -> str:
    if not pages:
        raise CheckSkipped("Title metadata was unavailable.")
    target = redirects.get(title, title)
    page = pages.get(target, {})
    exists = type(page.get("pageid")) is int and page["pageid"] > 0 and "missing" not in page
    if expected == "exact" and exists and target == title and not is_disambiguation(page):
        return f"Exact guide: {title} (page ID {page['pageid']})."
    if expected == "redirect" and exists and target == "Istanbul":
        return f"{title} resolves to {target} (page ID {page['pageid']})."
    if expected == "missing" and page.get("missing") is True:
        return "MediaWiki explicitly marked the test title as missing."
    if expected == "ambiguous" and exists and is_disambiguation(page):
        return f"Disambiguation identified: {page.get('canonicalurl') or target}."
    raise CheckFailed(f"{title} did not resolve as expected ({expected}).")


def search_destination(api: WikiApi, title: str) -> str:
    result = api.request(action="query", list="search", srsearch=title, srnamespace=0, srlimit=5)
    query = result.get("query", {})
    matches = query.get("search") if isinstance(query, dict) else None
    if not isinstance(matches, list) or any(
        not isinstance(match, dict) or not isinstance(match.get("title"), str) for match in matches
    ):
        raise CheckFailed("Destination search returned malformed results.")
    titles = [match["title"] for match in matches]
    if title not in titles:
        raise CheckFailed(f"Exact title absent from search results ({', '.join(titles) or 'no matches'}).")
    return f"Search hits: {', '.join(titles)}."


def retrieve_guide(api: WikiApi, title: str, pages: dict) -> str:
    page = pages.get(title, {})
    page_id = page.get("pageid")
    source = page.get("canonicalurl")
    if not page:
        raise CheckSkipped("Title metadata was unavailable.")
    if type(page_id) is not int or page_id <= 0 or not isinstance(source, str) or not source:
        raise CheckFailed("The guide is missing a page ID or canonical source URL.")
    if is_disambiguation(page):
        raise CheckFailed("The title is a disambiguation page.")

    revisions = page.get("revisions") or []
    revision = (
        revisions[0] if isinstance(revisions, list) and revisions and isinstance(revisions[0], dict)
        else {}
    )
    revision_id = revision.get("revid")
    selector = {"oldid": revision_id} if type(revision_id) is int else {"pageid": page_id}
    data = api.request(action="parse", prop="text|revid", disableeditsection=1, **selector)
    parsed = data.get("parse")
    if (
        not isinstance(parsed, dict) or parsed.get("pageid") != page_id
        or not isinstance(parsed.get("text"), str) or not parsed["text"].strip()
    ):
        raise CheckFailed("The parsed response did not contain HTML for the expected page.")
    parser = GuideParser()
    parser.feed(parsed["text"])
    parser.close()
    sections = {name: " ".join("".join(parts).split()) for name, parts in parser.sections.items()}
    sections = {name: content for name, content in sections.items() if content}
    parsed_revision = parsed.get("revid") or revision_id
    print(f"  {parsed.get('title', title)} (page ID {page_id})")
    print(f"  Canonical source: {source}")
    print(f"  Attribution: Wikivoyage contributors | {INDEX_URL}?{urlencode({'title': title, 'action': 'history'})}")
    print(f"  Revision: {parsed_revision or 'unavailable'} | {revision.get('timestamp', 'timestamp unavailable')}")
    if parsed_revision:
        print(f"  Revision permalink: {INDEX_URL}?{urlencode({'oldid': parsed_revision})}")
    print(f"  Article sections: {' | '.join(parser.headings) or 'none detected'}")
    for name, content in sections.items():
        print(f"  {name} ({len(content):,} chars): {shorten(content, width=220, placeholder=' ...')}")
    if not sections:
        raise CheckFailed("No readable text was found under the requested travel headings.")
    size = sum(map(len, sections.values()))
    return f"{', '.join(sections)} | {size:,} extracted characters | roughly {(size + 3) // 4:,} tokens."


@dataclass
class TestResult:
    name: str
    status: str
    calls: int
    latency: float
    detail: str


def run_check(api: WikiApi, name: str, check: Callable[[], str]) -> TestResult:
    print(f"\n{name}")
    calls, latency = api.calls, api.latency
    try:
        detail, status = check(), "PASS"
    except CheckFailed as error:
        detail, status = str(error), "FAIL"
    except CheckSkipped as error:
        detail, status = str(error), "SKIPPED"
    return TestResult(name, status, api.calls - calls, api.latency - latency, detail)


def main() -> int:
    contact = os.getenv("WIKIVOYAGE_CONTACT_URL", DEFAULT_CONTACT).strip()
    try:
        url = urlsplit(contact)
        valid_contact = url.scheme in {"https", "http"} and url.hostname and url.username is None
    except ValueError:
        valid_contact = False
    if not valid_contact or re.search(r"[^!-~]", contact):
        print("WIKIVOYAGE_CONTACT_URL must be a public HTTP(S) URL without spaces or credentials.")
        return 1

    pages: dict = {}
    redirects: dict = {}
    with httpx.Client(
        headers={"User-Agent": f"TravellerAI-WikivoyageFeasibility/1.0 (+{contact})"},
        timeout=httpx.Timeout(20, connect=5),
    ) as client:
        api = WikiApi(client)
        results = [run_check(api, "Batched title metadata", lambda: load_title_metadata(api, pages, redirects))]
        for title, expectation in (
            *((destination, "exact") for destination in DESTINATIONS),
            (REDIRECT_TITLE, "redirect"),
            (MISSING_TITLE, "missing"),
            (AMBIGUOUS_TITLE, "ambiguous"),
        ):
            results.append(run_check(
                api, f"Resolution ({expectation}): {title}",
                lambda: check_resolution(pages, redirects, title, expectation),
            ))
        guides = []
        for title in DESTINATIONS:
            results.append(run_check(api, f"Search: {title}", lambda: search_destination(api, title)))
            guide = run_check(api, f"Guide: {title}", lambda: retrieve_guide(api, title, pages))
            results.append(guide)
            if guide.status == "PASS":
                guides.append(title)

    print("\nWikivoyage feasibility report")
    for result in results:
        latency = f"{result.latency:.2f}s" if result.calls else "n/a"
        print(f"{result.status} | {result.name} | {result.calls} API calls | {latency} | {result.detail}")
    print(f"Guides retrieved: {', '.join(guides) or 'none'}")
    print(f"Total: {api.calls} attempted API calls | {api.latency:.2f}s request time, excluding backoff")
    passed = all(result.status == "PASS" for result in results)
    conclusion = "destination search, resolution and guide extraction passed." if passed else "checks were incomplete. See the report."
    print(f"Technical conclusion: {conclusion}")
    print("Token figures use a rough four-characters-per-token estimate. District guides were not requested.")
    print("Community-edited guide text may be outdated. Prices and availability are unverified.")
    print(f"Before redistribution, review author attribution, change notices and CC BY-SA terms: {LICENSE_POLICY}")
    return 0 if passed else 1


if __name__ == "__main__":
    # Keep accents and local scripts readable even with redirected Windows output.
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    raise SystemExit(main())
