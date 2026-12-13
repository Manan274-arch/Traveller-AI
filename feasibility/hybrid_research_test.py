"""Compare independent Jaipur research pools under fixed provider caps."""

from collections import Counter
from dataclasses import dataclass, field
from html import unescape
from itertools import islice
from pathlib import Path
import re
from textwrap import shorten
from time import perf_counter
from urllib.parse import urlsplit

import httpx
from dotenv import dotenv_values

import geoapify_test as geo
from tavily_extended_test import Benchmark, MONEY, classify_link, classify_source, domain, matches
from tavily_test import normalized_url
from wikivoyage_test import API_URL, DEFAULT_CONTACT, INDEX_URL, GuideParser

TAVILY_CAP = 12
GEO_CAP = 8
WIKI_CAP = 3
BRIEF = (
    "Delhi to Jaipur | 4 days / 3 nights | 2 adults | INR 25,000 group budget "
    "including return trains and 10% contingency | budget/mid-range private room | "
    "heritage, architecture and culture | balanced pace | train and affordable local transit"
)
LODGING = re.compile(r"hotel|guest\s?house|haveli|\binn\b|homestay|hostel|residency|\bniwas\b", re.I)
SIGHT = re.compile(r"fort|palace|mahal|museum|mandir|temple|cenotaph|jantar mantar|\bgate\b", re.I)
GENERIC = re.compile(r"^(?:best|top|where|list of|historical places|budget hotels|mid.range hotels|how|why|hotel rooms|places to|entry fees|tickets|\d+ hotels)|\b(?:guide|rates|prices|tips|booking in|rooftop restaurant|staircase|under rs|options|near the railway)\b", re.I)
PRIVATE = re.compile(r"\b(?:private rooms?|double rooms?|twin rooms?|standard double|deluxe double|rooms? for two)\b", re.I)
NIGHT = re.compile(r"per (?:room per )?night|/night|a night|nightly", re.I)
FEE = re.compile(r"entry|admission|ticket|fee|free entry", re.I)
CLOCK = r"\d{1,2}(?::\d{2})?\s*(?:[ap]\.?\s*m\.?|hrs)"
HOURS = re.compile(rf"(?:{CLOCK}|\b\d{{1,2}}:\d{{2}})\s*(?:-|–|—|to)\s*(?:{CLOCK}|\b\d{{1,2}}:\d{{2}})", re.I)
DURATION = re.compile(r"\d+(?:\.\d+)?\s*(?:hours?|hrs?|h\b|minutes?|mins?)|\b\d{5}\b", re.I)
LOCAL = re.compile(r"rickshaw|metro|city bus|local bus", re.I)
FOOD_DAY = re.compile(r"(?:food|meals?|thalis?).{0,110}(?:per day|daily)|(?:per day|daily).{0,110}(?:food|meals?)", re.I)
BOOK_ACTION = re.compile(r"book(?: now| your stay| a room)|check availability|reservations?", re.I)
ALIASES = {
    "amer fort": "amber fort", "amer palace": "amber fort", "amber palace": "amber fort",
    "central museum": "albert hall museum", "albert hall": "albert hall museum",
    "palace of winds": "hawa mahal",
}
RAIL_FIELDS = ("fare", "service", "booking")
FIELDS = {"lodging": ("private room", "nightly INR estimate", "direct lodging link"),
          "attraction": ("entry fee", "opening hours")}


class TavilyRun(Benchmark):
    def request(self, endpoint: str, cost: int, payload: dict) -> dict | None:
        if self.accounted + cost > TAVILY_CAP:
            print("  Strategy credit limit reached.")
            return None
        return super().request(endpoint, cost, payload)


@dataclass(frozen=True)
class Evidence:
    source: str
    excerpt: str
    kind: str


@dataclass
class Candidate:
    name: str
    sources: set[str]
    hint: str


@dataclass
class Pool:
    label: str
    candidates: dict[str, dict[str, Candidate]] = field(default_factory=lambda: {
        "lodging": {}, "attraction": {},
    })
    rejects: Counter = field(default_factory=Counter)
    seen_rejections: set[tuple[str, str, str]] = field(default_factory=set)
    searches: dict[str, list[dict]] = field(default_factory=dict)
    evidence: dict[str, list[Evidence]] = field(default_factory=dict)
    slots: set[str] = field(default_factory=set)
    wiki_calls: int = 0
    geo_attempts: list[tuple[str, float]] = field(default_factory=list)
    seconds: float = 0.0

    def add(self, kind: str, raw_name: str, source: str, hint: str = "") -> None:
        name = re.sub(r"^\s*(?:#+\s*|\d+[.)]\s*)", "", raw_name)
        name = re.split(r"\s+[-–—|:]\s+|\s*\(", name, maxsplit=1)[0].strip(" #*.,;\t")
        name = re.sub(r"\s+Jaipur$", "", name, flags=re.I).strip()
        key = normalized_name(name)
        if not key:
            self.rejects["unnamed"] += 1
            return
        if len(name.split()) < 2 or len(name) > 65 or GENERIC.search(name):
            rejection = (kind, source, key)
            if rejection not in self.seen_rejections:
                self.seen_rejections.add(rejection)
                self.rejects["generic or out of scope"] += 1
            return
        if key in self.candidates[kind]:
            self.candidates[kind][key].sources.add(source)
            self.rejects["duplicate candidate mentions"] += 1
        else:
            self.candidates[kind][key] = Candidate(name, {source}, hint)


def normalized_name(name: str) -> str:
    text = " ".join(re.findall(r"[^\W_]+", name.casefold()))
    text = re.sub(r"\bjaipur\b", "", text).strip()
    return ALIASES.get(text, text)


def name_pattern(name: str) -> re.Pattern:
    key = normalized_name(name)
    variants = {key, *(alias for alias, canonical in ALIASES.items() if canonical == key)}
    return re.compile(r"(?<!\w)(?:" + "|".join(
        r"\W+".join(map(re.escape, variant.split())) for variant in sorted(variants)
    ) + r")(?!\w)", re.I)


def evidence_windows(result: dict, name: str) -> list[str]:
    """Match a title or a bounded named block, never a different table row."""
    title = str(result.get("title") or "")
    content = str(result.get("content") or "")
    pattern = name_pattern(name)
    blocks = re.split(r"\n\s*\n|\[\.\.\.\]|(?m:^#{1,6}\s+)", content)
    windows = []
    for block in blocks:
        if "|" in block:
            table = re.split(r"\|\s*\|", block)
            windows.extend(" ".join(row.split())[:400] for row in table if pattern.search(row))
            continue
        for match in islice(pattern.finditer(block), 3):
            windows.append(" ".join(block[max(0, match.start() - 15):match.end() + 240].split()))
    if not windows and pattern.search(title) and len(content) <= 650 and "|" not in content:
        windows.append(" ".join(content.split()))
    return windows


def capture(run: TavilyRun, pool: Pool, query: str) -> list[dict]:
    if query in pool.searches:
        return pool.searches[query]
    run.show(f"  Tavily basic, up to 4 results: {query}")
    data = run.request("/search", 1, {
        "query": query, "search_depth": "basic", "topic": "general", "country": "india",
        "max_results": 4, "auto_parameters": False, "include_answer": False,
        "include_raw_content": False, "exclude_domains": ["wikivoyage.org", "geoapify.com"],
    }) or {}
    results = [entry for entry in data.get("results", []) if isinstance(entry, dict)
               and isinstance(entry.get("url"), str) and normalized_url(entry["url"])]
    pool.searches[query] = results
    print(f"  Retrieved {len(results)} usable result URLs.")
    return results


def tavily_discovery(run: TavilyRun, pool: Pool) -> None:
    queries = {
        "lodging": "Jaipur budget mid range hotels private double rooms for two named hotels price per night INR list",
        "attraction": "Jaipur heritage architecture sightseeing named forts palaces monuments museums entry fees opening hours list",
    }
    for kind, query in queries.items():
        signal = LODGING if kind == "lodging" else SIGHT
        for result in capture(run, pool, query):
            content = str(result.get("content") or "")
            names = [str(result.get("title") or "")]
            names += re.findall(r"#{2,5}\s+([^\n#|]{3,80})", content)
            names += re.findall(r"(?:^|\|\s*\|)\s*([^|\n]{3,65})\s*\|", content)
            names += re.findall(r"\*\*([^*\n]{3,65})\*\*", content)
            for name in names:
                if signal.search(name):
                    pool.add(kind, name, result["url"])


def html_text(value: str) -> str:
    return " ".join(unescape(re.sub(r"<[^>]+>", "", value)).split())


def wiki_discovery(client: httpx.Client, pool: Pool) -> None:
    if pool.wiki_calls >= WIKI_CAP:
        return
    pool.wiki_calls += 1
    try:
        response = client.get(API_URL, params={
            "action": "parse", "page": "Jaipur", "prop": "text|revid", "format": "json",
            "formatversion": 2, "disableeditsection": 1,
        }, headers={"User-Agent": f"TravellerAI-ResearchFeasibility/1.0 (+{DEFAULT_CONTACT})"})
        response.raise_for_status()
        article = response.json().get("parse") or {}
        html = article.get("text")
        if article.get("title") != "Jaipur" or not isinstance(html, str):
            print("  Wikivoyage guide unavailable.")
            return
    except httpx.HTTPStatusError as exc:
        print(f"  Wikivoyage HTTP {exc.response.status_code}.")
        return
    except (httpx.RequestError, ValueError) as exc:
        print(f"  Wikivoyage: {type(exc).__name__}.")
        return
    parser = GuideParser()
    parser.feed(html)
    parser.close()
    source = f"{INDEX_URL}?oldid={article['revid']}" if article.get("revid") else "https://en.wikivoyage.org/wiki/Jaipur"
    print(f"  Wikivoyage contributors (CC BY-SA): {source}")
    section = ""
    tier = ""
    for match in re.finditer(
        r"<h([23])\b[^>]*>(.*?)</h[23]>|<span\b[^>]*class=\"[^\"]*\blisting-name\b[^\"]*\"[^>]*>(.*?)</span>",
        html, re.I | re.S,
    ):
        level, heading, listing = match.groups()
        if level == "2":
            section, tier = html_text(heading), ""
        elif level == "3":
            tier = html_text(heading)
            if section == "See" and SIGHT.search(tier) and tier.casefold() not in {"forts", "palaces", "temples", "museums"}:
                pool.add("attraction", tier, source, "guide")
        elif listing and section == "See":
            name = html_text(listing)
            if SIGHT.search(name):
                pool.add("attraction", name, source, "guide")
        elif listing and section == "Sleep" and tier.casefold() in {"budget", "mid-range", "midrange"}:
            pool.add("lodging", html_text(listing), source, f"guide {tier}")


def geo_discovery(client: httpx.Client, pool: Pool, key: str) -> None:
    experiment = geo.Experiment(client, key, request_budget=GEO_CAP)
    pool.geo_attempts = experiment.attempts
    records = experiment.fetch("/v1/geocode/search", "Geoapify Jaipur geocode",
                               text="Jaipur, Rajasthan, India", filter="countrycode:in", limit=1) or []
    if not records or records[0].get("country_code") != "in" or records[0].get("state") != "Rajasthan":
        return
    center = records[0]
    lon, lat = center.get("lon"), center.get("lat")
    if not isinstance(lon, (int, float)) or not isinstance(lat, (int, float)):
        return
    for kind, category in (("lodging", "accommodation.hotel,accommodation.guest_house"),
                           ("attraction", "tourism.sights,tourism.attraction")):
        places = experiment.fetch("/v2/places", f"Geoapify {kind}", categories=category,
                                  filter=f"circle:{lon},{lat},16000",
                                  bias=f"proximity:{lon},{lat}", limit=20) or []
        for place in places:
            name = str(place.get("name") or "")
            if name and (not any(geo.in_category(place, item) for item in category.split(","))
                         or (kind == "attraction" and not SIGHT.search(name))):
                pool.rejects["generic or out of scope"] += 1
                continue
            pool.add(kind, name, "Geoapify / OpenStreetMap", "map category; price tier unconfirmed")


def shortlist(pool: Pool, kind: str, size: int) -> list[Candidate]:
    candidates = list(pool.candidates[kind].values())
    if pool.label == "B":
        wiki = [item for item in candidates if item.hint.startswith("guide")]
        maps = [item for item in candidates if item not in wiki]
        quota = 2 if kind == "lodging" else 4
        preferred = wiki[:quota] + maps[:size - quota]
        candidates = preferred + [item for item in candidates if item not in preferred]
    return candidates[:size]


def add_evidence(pool: Pool, slot: str, result: dict, text: str) -> None:
    url = result["url"]
    evidence = Evidence(url, shorten(text, width=290, placeholder="..."), classify_source(url))
    entries = pool.evidence.setdefault(slot, [])
    if len(entries) < 2 and all(entry.source != url for entry in entries):
        entries.append(evidence)


def candidate_evidence(pool: Pool, kind: str, candidates: list[Candidate], results: list[dict]) -> None:
    for result in results:
        target_matched = False
        for candidate in candidates:
            windows = evidence_windows(result, candidate.name)
            if not windows:
                continue
            target_matched = True
            prefix = f"{kind}/{candidate.name}"
            for text in windows:
                if kind == "lodging":
                    if PRIVATE.search(text):
                        add_evidence(pool, f"{prefix}/private room", result, text)
                        if MONEY.search(text) and NIGHT.search(text):
                            add_evidence(pool, f"{prefix}/nightly INR estimate", result, text)
                    path = urlsplit(result["url"]).path
                    if name_pattern(candidate.name).search(path) and (
                        classify_link(result["url"]).startswith("direct property")
                        or (BOOK_ACTION.search(text) and re.search(r"/(?:book|reserve|reservation)[/-]", path, re.I))
                    ):
                        add_evidence(pool, f"{prefix}/direct lodging link", result, text)
                else:
                    if re.search(r"buses? from|take (?:a|the) bus|most monuments open", text, re.I):
                        continue
                    if (FEE.search(text) and MONEY.search(text)) or re.search(r"free entry|entry(?: fee)?:\s*free", text, re.I):
                        add_evidence(pool, f"{prefix}/entry fee", result, text)
                    if HOURS.search(text):
                        add_evidence(pool, f"{prefix}/opening hours", result, text)
        if not target_matched:
            pool.rejects["targeted results without name match"] += 1


def transport_and_food(run: TavilyRun, pool: Pool) -> None:
    for origin, destination in (("Delhi", "Jaipur"), ("Jaipur", "Delhi")):
        direction = f"{origin} to {destination}"
        slots = {f"{direction}/{field}" for field in RAIL_FIELDS}
        pool.slots.update(slots)
        query = f"{direction} train sleeper chair car fare INR departure duration route ticket booking IRCTC"
        for result in capture(run, pool, query):
            path = urlsplit(result["url"]).path.casefold()
            direction_path = f"{origin.lower()}-to-{destination.lower()}"
            route_in_url = direction_path in path or path.endswith(f"/{origin.casefold()}/{destination.casefold()}")
            for text in evidence_windows(result, direction) or (
                [" ".join(str(result.get("content") or "").split())[:450]] if route_in_url else []
            ):
                if not re.search(r"train|rail", text, re.I) and "train" not in path:
                    continue
                if MONEY.search(text) and re.search(r"fare|sleeper|chair car|ticket|rupees", text, re.I):
                    add_evidence(pool, f"{direction}/fare", result, text)
                if DURATION.search(text):
                    add_evidence(pool, f"{direction}/service", result, text)
                if (
                    route_in_url
                    and matches(domain(result["url"]), {"railyatri.in", "irctc.co.in", "ixigo.com", "makemytrip.com"})
                    and re.search(r"\bbook|ticket booking", text, re.I)
                    and "train" in path
                ):
                    add_evidence(pool, f"{direction}/booking", result, text)
    cases = (
        ("local transport", "Jaipur local metro city bus auto rickshaw city fares in INR affordable transport", LOCAL),
        ("daily food", "Jaipur food budget INR per person per day three meals street food budget guide", FOOD_DAY),
    )
    for slot, query, pattern in cases:
        pool.slots.add(slot)
        for result in capture(run, pool, query):
            text = " ".join(str(result.get("content") or "").split())
            if not re.search("jaipur", str(result.get("title") or "") + " " + text, re.I):
                continue
            for match in pattern.finditer(text):
                window = text[max(0, match.start() - 35):match.end() + 125]
                if MONEY.search(window):
                    add_evidence(pool, slot, result, window)
                    break


def evaluate(run: TavilyRun, client: httpx.Client, label: str, geo_key: str) -> Pool:
    started = perf_counter()
    pool = Pool(label)
    print(f"\n=== {label} ===")
    if label == "A":
        tavily_discovery(run, pool)
    else:
        wiki_discovery(client, pool)
        geo_discovery(client, pool, geo_key)

    for kind, size in (("lodging", 3), ("attraction", 6)):
        candidates = shortlist(pool, kind, size)
        print(f" {kind}: {len(pool.candidates[kind])} screened unique candidates, {len(candidates)} shortlisted")
        for item in candidates:
            run.show(f"  {item.name} | {item.hint or 'search snippet'} | {', '.join(sorted(item.sources))}")
            pool.slots.update(f"{kind}/{item.name}/{field}" for field in FIELDS[kind])
        for index in range(size - len(candidates)):
            pool.slots.update(f"{kind}/missing candidate {index + 1}/{field}" for field in FIELDS[kind])
        step = 1 if kind == "lodging" else 2
        for index in range(0, len(candidates), step):
            batch = candidates[index:index + step]
            names = " and ".join(item.name for item in batch)
            suffix = ("private double room INR per night official reservation property booking"
                      if kind == "lodging" else "entry fee Indian foreign visitors opening hours ticket official")
            found = capture(run, pool, f"Jaipur {names} {suffix}")
            # Search responses already retrieved by this strategy may supply additional evidence.
            previous = [entry for key, entries in pool.searches.items()
                        if key.startswith(("Jaipur budget mid", "Jaipur heritage arch")) for entry in entries]
            candidate_evidence(pool, kind, batch, found)
            if previous:
                # Discovery results are scored with the same matching criteria, without counting off-target rows.
                off_target = pool.rejects["targeted results without name match"]
                candidate_evidence(pool, kind, batch, previous)
                pool.rejects["targeted results without name match"] = off_target

    transport_and_food(run, pool)
    pool.seconds = perf_counter() - started
    for slot in sorted(pool.slots):
        for item in pool.evidence.get(slot, []):
            run.show(f"  Evidence {slot} | {item.kind}: {item.excerpt} [{item.source}]")
        if slot not in pool.evidence:
            run.show(f"  Gap {slot}")
    print(f"  Screening events: {dict(pool.rejects)}")
    return pool


def summary(pool: Pool, run: TavilyRun) -> None:
    slots = pool.slots & pool.evidence.keys()
    kinds = Counter(item.kind for slot in slots for item in pool.evidence[slot][:1])
    geo_ok = sum(code == "200" for code, _ in pool.geo_attempts)
    print(f"{pool.label}: Tavily {run.attempts} calls, {run.reported} reported + {run.estimated} estimated credits;"
          f" Geoapify {len(pool.geo_attempts)} calls, {geo_ok} estimated credits from HTTP 200;"
          f" Wikivoyage {pool.wiki_calls} calls, no credit meter; wall clock {pool.seconds:.2f}s.")
    for kind, target in (("lodging", 3), ("attraction", 6)):
        print(f"  {kind}: {len(pool.candidates[kind])} screened unique; "
              f"{len(shortlist(pool, kind, target))}/{target} shortlisted.")
    print(f"  Evidence signals: {len(slots)}/{len(pool.slots)};"
          f" direct lodging URLs {sum(slot.endswith('/direct lodging link') for slot in slots)}/3;"
          f" route-specific rail links {sum(slot.endswith('/booking') for slot in slots)}/2.")
    print(f"  First source type per covered field: {dict(kinds)}")


def main() -> int:
    keys = dotenv_values(Path(__file__).resolve().parents[1] / ".env")
    tavily_key = (keys.get("TAVILY_API_KEY") or "").strip()
    geo_key = (keys.get("GEOAPIFY_API_KEY") or "").strip()
    if not tavily_key or not geo_key:
        print("The root .env needs both Tavily and Geoapify keys.")
        return 1
    print(BRIEF)
    print("Evidence scores require source-backed text signals. Review excerpts for entity, scope, and price basis.")
    print("Geoapify and OpenStreetMap data and Wikivoyage listings are used for candidate discovery.")
    with (
        httpx.Client(base_url="https://api.tavily.com", headers={"Authorization": f"Bearer {tavily_key}"},
                     timeout=30, follow_redirects=False) as tavily_a,
        httpx.Client(base_url="https://api.tavily.com", headers={"Authorization": f"Bearer {tavily_key}"},
                     timeout=30, follow_redirects=False) as tavily_b,
        httpx.Client(base_url=geo.BASE_URL, timeout=20, follow_redirects=False) as other,
    ):
        run_a, run_b = TavilyRun(tavily_a, tavily_key), TavilyRun(tavily_b, tavily_key)
        a = evaluate(run_a, other, "A", geo_key)
        b = evaluate(run_b, other, "B", geo_key)
    print("\n=== Side-by-side inputs ===")
    summary(a, run_a)
    summary(b, run_b)
    if run_a.reported and not (run_a.estimated or run_b.estimated):
        print(f"Tavily credit savings: {(run_a.reported - run_b.reported) / run_a.reported:.1%}.")
    else:
        print("Tavily credit savings unavailable from reported usage alone.")
    return 0 if a.searches and b.searches else 1


if __name__ == "__main__":
    raise SystemExit(main())
