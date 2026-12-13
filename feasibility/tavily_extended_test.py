"""Benchmark Tavily travel evidence without checking live prices or availability."""

from dataclasses import dataclass
from pathlib import Path
import re
from statistics import median
from textwrap import shorten
from time import perf_counter
from urllib.parse import urlsplit

import httpx
from dotenv import dotenv_values

CAP = 20
RESULT_LIMIT = 3
DESTINATIONS = {"Jaipur": "Delhi to Jaipur", "Gokarna": "Bengaluru to Gokarna"}
TASKS = {
    "lodging": "{city} named hotels guesthouses published INR room rate per night cost",
    "amenities": "{city} named hotel amenities wheelchair accessibility accessible rooms",
    "reservation": "{city} named hotels accommodation property-specific reservation page book room",
    "attractions": "{city} named attractions entry fees opening hours online admission tickets",
    "intercity": "{route} bus train published fare duration operator reservation link",
    "local": "{city} local transportation auto rickshaw bus taxi published fares INR",
    "food": "{city} daily food budget per person meals INR budget travel estimates",
}
TARGETED = (
    ("Jaipur", "attractions", "Jaipur Amber Fort City Palace Jantar Mantar admission fees opening hours ticket booking",
     ("tourism.rajasthan.gov.in", "asi.nic.in", "thecitypalacejaipur.com")),
    ("Gokarna", "intercity", "Bengaluru to Gokarna bus fare departure duration route booking redBus KSRTC",
     ("redbus.in", "ksrtc.in", "ksrtc.karnataka.gov.in")),
    ("Gokarna", "reservation", "Gokarna named hotel or beach resort book rooms property listing",
     ("booking.com", "makemytrip.com", "agoda.com")),
)
MONEY = re.compile(r"(?:₹|\b(?:INR|Rs\.?|rupees)\s*)\s*\d|\d[\d,.]*\s*(?:INR|Rs\b|rupees)\b", re.I)
PROPERTY_RATE = re.compile(r"per night|/night|a night|room rate", re.I)
SIGNALS = {
    "lodging": {"INR price": MONEY, "nightly basis": PROPERTY_RATE},
    "amenities": {
        "amenities": re.compile(r"wi.fi|breakfast|pool|parking|air.condition|restaurant", re.I),
        "accessibility": re.compile(r"wheelchair|accessible|step.free|adapted", re.I),
    },
    "reservation": {"reservation text": re.compile(r"book|reserv|check.in", re.I)},
    "attractions": {
        "INR amount": MONEY,
        "opening hours": re.compile(r"opening hours|timings|\b[ap]\.?m\.?\b|\d{1,2}:\d{2}", re.I),
        "ticket text": re.compile(r"ticket|admission|entry fee", re.I),
    },
    "intercity": {
        "INR fare": MONEY,
        "service details": re.compile(r"\b(?:hour|hr|minute)s?\b|depart|arrival|\b\d{5}\b", re.I),
    },
    "local": {"INR amount": MONEY, "local mode": re.compile(r"rickshaw|auto|taxi|bus|scooter", re.I)},
    "food": {
        "INR amount": MONEY,
        "daily or meal basis": re.compile(r"per (?:day|meal|person)|daily|breakfast|lunch|dinner", re.I),
    },
}
OTA = {"trivago.in", "hotels-jaipur-india.com", "fareeagle.com", "ticketroutes.com", "booking.com", "agoda.com", "makemytrip.com", "goibibo.com", "redbus.in",
       "abhibus.com", "ixigo.com", "rome2rio.com", "traveloka.com", "expedia.com",
       "12go.asia", "bookaway.com", "hotels.com", "trip.com"}
PROVIDERS = {"itchotels.com", "fairmont.com", "jaipurinn.com", "localtaxi.in", "19cabs.com", "ksrtc.in", "indianrail.gov.in", "irctc.co.in", "thecitypalacejaipur.com",
             "tajhotels.com", "railyatri.in", "safaribuk.com"}
GUIDES = {"rajasthantoursindia.in", "shivanshtraventure.com", "gokarnatourism.co.in", "travelfika.com", "gogotripsus.com", "indianholiday.com", "jaipurunveiled.com", "ilovejaipur.city", "indiasomeday.com", "lostwithpurpose.com", "ghumojaipur.com", "holidify.com", "tripadvisor.in", "tripadvisor.com", "tripoto.com",
          "budgetyourtrip.com", "thrillophilia.com", "traveltriangle.com"}


@dataclass(frozen=True)
class Search:
    city: str
    task: str
    query: str
    depth: str = "basic"
    domains: tuple[str, ...] = ()
    variant: str = "general"


class Benchmark:
    def __init__(self, client: httpx.Client, secret: str) -> None:
        self.client = client
        self.secret = secret
        self.reserved = 0
        self.accounted = 0
        self.reported = 0
        self.estimated = 0
        self.attempts = 0
        self.stopped = False
        self.latencies: list[float] = []

    def show(self, message: str) -> None:
        print(message.replace(self.secret, "[redacted]"))

    def request(self, endpoint: str, cost: int, payload: dict) -> dict | None:
        if self.stopped or self.accounted + cost > CAP:
            print("  Skipped: credit cap or provider stop condition.")
            return None

        self.accounted += cost
        self.reserved = max(self.reserved, self.accounted)
        self.attempts += 1
        print(f"  Reserved {cost} credit(s) before request ({self.accounted}/{CAP} including this request).")
        started = perf_counter()
        reported = None
        try:
            response = self.client.post(endpoint, json={**payload, "include_usage": True})
            if response.status_code in {401, 402, 403, 429, 432, 433}:
                self.stopped = True
            response.raise_for_status()
            data = response.json()
            if not isinstance(data, dict):
                print("  Unexpected response shape.")
                return None
            usage = data.get("usage")
            if isinstance(usage, dict) and type(usage.get("credits")) in (int, float):
                credits = usage["credits"]
                if 0 <= credits <= cost:
                    reported = credits
                else:
                    self.stopped = True
                    print("  Unexpected usage metadata; stopping further requests.")
            return data
        except httpx.HTTPStatusError as exc:
            print(f"  HTTP {exc.response.status_code}; response body omitted.")
        except (httpx.RequestError, ValueError) as exc:
            print(f"  {type(exc).__name__}; no retry.")
        finally:
            elapsed = (perf_counter() - started) * 1000
            self.latencies.append(elapsed)
            if reported is None:
                self.estimated += cost
                print(f"  Latency {elapsed:.0f} ms; {cost} conservatively estimated credit(s).")
            else:
                self.accounted -= cost - reported
                self.reported += reported
                print(f"  Latency {elapsed:.0f} ms; provider reported {reported} credit(s).")
        return None


def domain(url: str) -> str:
    return (urlsplit(url).hostname or "").casefold()


def matches(host: str, domains: set[str]) -> bool:
    return any(host == value or host.endswith("." + value) for value in domains)


def classify_source(url: str) -> str:
    host = domain(url)
    if host.endswith((".gov.in", ".nic.in")) or matches(host, {"karnatakatourism.org"}):
        return "official"
    if matches(host, OTA):
        return "third-party listing"
    if matches(host, PROVIDERS):
        return "provider"
    if matches(host, GUIDES):
        return "guide"
    return "other / ownership unclear"


def classify_link(url: str) -> str:
    parts = urlsplit(url)
    path = parts.path.casefold().rstrip("/")
    host = domain(url)
    if matches(host, OTA) and re.search(r"/hotel/[^/]+/[^/]+|/hotel/[^/]+\.html|/[^/]+/hotel/[^/]+|/hotel-details|/property/[^/]+", path):
        return "direct property listing (retrieved)"
    if matches(host, OTA) and ("/city/" in path or re.search(r"/hotels-in-.*-ct$", path)):
        return "preconfigured destination search (retrieved)"
    if matches(host, OTA) and re.search(r"/bus-tickets/[^/]+-(?:to-)?[^/]+-bus-ticket-booking\.html|/bus-tickets/[^/]+-to-[^/]+|/train-tickets/[^/]+-to-[^/]+", path):
        return "preconfigured route search (retrieved)"
    if matches(host, {"itchotels.com", "fairmont.com"}) and (
        "/hotels/" in path or "itcrajputana-jaipur" in path
    ):
        return "provider property page; reservation URL unconfirmed"
    if path in {"", "/en", "/in", "/nget/train-search", "/train-search"} and matches(host, OTA | PROVIDERS):
        return "generic portal"
    return "information-only or booking unconfirmed"


def excerpt(text: str, task: str) -> str:
    normalized = " ".join(text.split())
    candidates = [0]
    for pattern in SIGNALS[task].values():
        candidates.extend(max(0, match.start() - 140) for match in pattern.finditer(normalized))
    best = max(candidates, key=lambda start: sum(
        bool(pattern.search(normalized[start:start + 490])) for pattern in SIGNALS[task].values()
    ))
    return ("..." if best else "") + shorten(normalized[best:best + 510], width=490, placeholder="...")


def show_result(run: Benchmark, result: dict, search: Search, content_field: str) -> set[str]:
    url = result.get("url") or ""
    text = str(result.get(content_field) or "")
    found = {label for label, pattern in SIGNALS[search.task].items() if pattern.search(text)}
    try:
        source = classify_source(url)
        link = classify_link(url)
    except ValueError:
        source, link = "other", "unavailable"
    if not url:
        link = "unavailable"
    price = "unavailable in excerpt"
    if search.task == "attractions" and re.search(r"entry fee:\s*free|free entry", text, re.I):
        price = "free entry stated; confirm attraction and scope"
    elif MONEY.search(text) or re.search(r"\$\d", text):
        if search.task in {"lodging", "reservation"} and link.startswith("direct property"):
            price = "potential property-specific; confirm rate context"
        elif search.task == "lodging" and re.search(r"indicative|category|budget hotel or guesthouse", text, re.I):
            price = "category-level estimate candidate"
        elif search.task == "lodging":
            price = "amount retrieved; property/category association unconfirmed"
        else:
            price = "amount retrieved; task and price basis require review"
    run.show(f"  {result.get('title') or '(no title)'} | {source} | {link}")
    run.show(f"    {url or '(no URL)'}")
    run.show(f"    Pricing: {price}. Excerpt: {excerpt(text, search.task) or '(empty)'}")
    missing = set(SIGNALS[search.task]) - found
    run.show(f"    Missing from retrieved text signals: {', '.join(sorted(missing)) or 'none; verify context'}")
    return found


def execute_search(run: Benchmark, search: Search) -> list[dict]:
    run.show(f"\n{search.city} / {search.task} / {search.variant}: {search.query}")
    print(f"  Config: {search.depth}, general topic, India bias, max {RESULT_LIMIT}, "
          f"auto parameters off, domains {search.domains or '(unrestricted)'}, no answer or raw content.")
    payload = {
        "query": search.query, "search_depth": search.depth, "topic": "general",
        "country": "india", "max_results": RESULT_LIMIT, "auto_parameters": False,
        "include_answer": False, "include_raw_content": False,
    }
    if search.domains:
        payload["include_domains"] = list(search.domains)
    data = run.request("/search", 2 if search.depth == "advanced" else 1, payload)
    results = [result for result in (data or {}).get("results", []) if isinstance(result, dict)]
    print(f"  Results: {len(results)}")
    signals: set[str] = set()
    for result in results:
        signals.update(show_result(run, result, search, "content"))
    missing = set(SIGNALS[search.task]) - signals
    print(f"  Task-wide missing signals: {', '.join(sorted(missing)) or 'none; manual review needed'}.")
    return results


def extract_sample(run: Benchmark, results: dict[Search, list[dict]]) -> None:
    targets: dict[str, Search] = {}
    priorities = [
        ("Jaipur", "attractions", "targeted"), ("Gokarna", "intercity", "targeted"),
        ("Gokarna", "reservation", "targeted"), ("Jaipur", "amenities", "general"),
        ("Gokarna", "attractions", "depth comparison"),
    ]
    for city, task, variant in priorities:
        for search, entries in results.items():
            if (search.city, search.task, search.variant) != (city, task, variant):
                continue
            for entry in entries:
                url = entry.get("url") or ""
                if url.startswith("https://") and url not in targets and urlsplit(url).path.strip("/"):
                    targets[url] = search
                    break

    if not targets:
        print("\nExtraction skipped: no eligible retrieved URLs.")
        return
    print("\nBasic Extract | text format | up to five retrieved pages")
    for url, search in targets.items():
        run.show(f"  {search.city} / {search.task}: {url}")
    data = run.request("/extract", 1, {"urls": list(targets), "extract_depth": "basic", "format": "text"})
    if data is None:
        return
    print(f"  Extraction results: {len(data.get('results', []))}; failures: {len(data.get('failed_results', []))}.")
    for result in data.get("results", []):
        url = result.get("url")
        if url in targets:
            show_result(run, result, targets[url], "raw_content")
        else:
            run.show(f"  Result returned under a different URL: {url}")
    for failure in data.get("failed_results", []):
        run.show(f"  Failed: {failure.get('url')} ({failure.get('error') or 'no reason returned'})")


def follow_up_searches() -> tuple[Search, ...]:
    return (
        Search("Gokarna", "lodging", "Gokarna Zostel Trippr dorm price per night INR or Gokarna budget hotel double room published rate", variant="follow-up"),
        Search("Gokarna", "amenities", "Gokarna hotel resort wheelchair accessible rooms step free Kudle Beach Sanskruti Kahani Paradise hotel facilities", variant="follow-up"),
        Search("Jaipur", "attractions", "City Palace Jaipur museum admission book tickets official Royal Jaipur ticket prices opening times", variant="follow-up"),
    )


def main() -> int:
    key = (dotenv_values(Path(__file__).resolve().parents[1] / ".env").get("TAVILY_API_KEY") or "").strip()
    if not key:
        print("TAVILY_API_KEY is missing from the repository .env.")
        return 1
    searches = [
        Search(city, task, pattern.format(city=city, route=route))
        for city, route in DESTINATIONS.items() for task, pattern in TASKS.items()
    ]
    searches.extend(Search(city, task, query, domains=domains, variant="targeted")
                    for city, task, query, domains in TARGETED)
    searches.append(Search("Gokarna", "attractions", TASKS["attractions"].format(city="Gokarna"),
                           depth="advanced", variant="depth comparison"))
    print("Links and excerpts are Tavily retrievals. Prices, page classifications and availability")
    print("require manual review. Keyword signals describe retrieved text, not verified facts.")
    with httpx.Client(base_url="https://api.tavily.com", headers={"Authorization": f"Bearer {key}"},
                      timeout=35.0, follow_redirects=False) as client:
        run = Benchmark(client, key)
        results = {search: execute_search(run, search) for search in searches}
        extract_sample(run, results)
        if run.accounted <= CAP - 3 and not run.stopped:
            for search in follow_up_searches():
                results[search] = execute_search(run, search)
    print(f"\nRequests: {run.attempts}; {run.reported} reported + {run.estimated} estimated credits;"
          f" {run.reserved}/{CAP} peak reservation.")
    if run.latencies:
        print(f"Median request latency: {median(run.latencies):.0f} ms.")
    print(f"General task coverage (at least one result): "
          f"{sum(bool(entries) for search, entries in results.items() if search.variant == 'general')}/14.")
    return 0 if any(results.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
