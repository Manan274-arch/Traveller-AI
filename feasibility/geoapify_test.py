"""Compare Geoapify place discovery in Jaipur and Gokarna using free-tier requests."""

import sys
from collections import Counter
from pathlib import Path
from statistics import median
from time import perf_counter, sleep
from typing import Any

import httpx
from dotenv import dotenv_values

BASE_URL = "https://api.geoapify.com"
MAX_REQUESTS = 15
LIMIT = 20
DESTINATIONS = (
    ("Jaipur", "Rajasthan", 10000),
    ("Gokarna", "Karnataka", 5000),
)
CATEGORIES = {"Accommodation": "accommodation", "Attractions": "tourism.attraction"}
AMENITIES = (
    "internet_access", "wifi", "air_conditioning", "swimming_pool", "pool",
    "parking", "breakfast", "restaurant", "spa", "fitness", "rooms", "beds",
)


class Experiment:
    def __init__(self, client: httpx.Client, api_key: str, request_budget: int) -> None:
        self.client = client
        self.api_key = api_key
        self.request_budget = request_budget
        self.attempts: list[tuple[str, float]] = []
        self.stopped = False

    def report(self, message: str) -> None:
        print(message.replace(self.api_key, "[redacted]"))

    def fetch(self, path: str, label: str, **params: Any) -> list[dict] | None:
        if self.stopped or len(self.attempts) >= self.request_budget:
            print(f"  {label}: skipped (request cap, authorization, or quota).")
            return None

        sleep(0.25)
        started = perf_counter()
        try:
            response = self.client.get(path, params={**params, "apiKey": self.api_key})
            status = str(response.status_code)
            if response.status_code in {401, 402, 403, 429}:
                self.stopped = True
            if response.is_success:
                payload = response.json()
                features = payload.get("features") if isinstance(payload, dict) else None
                if isinstance(features, list) and all(
                    isinstance(feature, dict) and isinstance(feature.get("properties"), dict)
                    for feature in features
                ):
                    return [feature["properties"] for feature in features]
                status += " (unexpected response shape)"
        except (httpx.HTTPError, ValueError) as exc:
            status = type(exc).__name__
        finally:
            elapsed = (perf_counter() - started) * 1000
            self.attempts.append((status, elapsed))
            print(f"  {label}: {status}, {elapsed:.0f} ms")
        return None


def metadata(place: dict, accommodation: bool) -> dict:
    raw = (place.get("datasource") or {}).get("raw") or {}
    contact = place.get("contact") or {}
    facilities = place.get("facilities") or {}
    accommodation_data = place.get("accommodation") or {}
    categories = place.get("categories") or []

    fields = {
        "name": place.get("name"),
        "place ID": place.get("place_id"),
        "coordinates": (place["lat"], place["lon"])
        if isinstance(place.get("lat"), (float, int))
        and isinstance(place.get("lon"), (float, int)) else None,
        "formatted address": place.get("formatted"),
        "street or house number": place.get("street") or place.get("housenumber"),
        "categories": categories,
        "website (unverified)": place.get("website") or raw.get("website")
        or raw.get("contact:website") or contact.get("website"),
        "opening hours": place.get("opening_hours") or raw.get("opening_hours"),
        "contact (phone or email)": {
            key: value for key in ("phone", "email")
            if (value := place.get(key) or contact.get(key) or raw.get(key) or raw.get(f"contact:{key}"))
        },
        "accessibility": {
            key: value for key in ("wheelchair", "wheelchair:description")
            if (value := place.get(key) or facilities.get(key) or raw.get(key)) is not None
        } or [category for category in categories if category.startswith("wheelchair.")],
    }
    if accommodation:
        fields["accommodation amenities"] = {
            key: value for key in AMENITIES
            if (value := next(
                (source[key] for source in (place, accommodation_data, facilities, raw)
                 if key in source and source[key] is not None), None
            )) is not None
        } or [category for category in categories if category.startswith(("internet_access.", "facilities."))]
    return fields


def in_category(place: dict, category: str) -> bool:
    return any(
        value == category or value.startswith(f"{category}.")
        for value in place.get("categories") or []
    )


def describe_candidates(experiment: Experiment, rows: list[dict], category: str) -> None:
    fields = [metadata(place, category == "accommodation") for place in rows]
    if not fields:
        print("    No results; completeness is unavailable.")
        return

    ids: set[str] = set()
    named_locations: set[tuple[str, float, float]] = set()
    for number, (place, values) in enumerate(zip(rows, fields), start=1):
        name = values["name"]
        place_id = values["place ID"]
        coordinates = values["coordinates"]
        location = (name.strip().casefold(), *map(lambda n: round(n, 4), coordinates)) if name and coordinates else None
        flags = []
        if not name or not name.strip():
            flags.append("unnamed")
        if place_id and place_id in ids:
            flags.append("duplicate ID")
        elif location and location in named_locations:
            flags.append("possible duplicate name and location")
        if category == "accommodation" and name and "rooftop restaurant" in name.casefold():
            flags.append("restaurant name; likely irrelevant for lodging")
        if category == "tourism.attraction" and name and "staircase" in name.casefold():
            flags.append("access feature; review before treating as a standalone attraction")
        if name and len(name.strip()) < 3:
            flags.append("ambiguous short name")
        if not in_category(place, category):
            flags.append("category mismatch")
        if place_id:
            ids.add(place_id)
        if location:
            named_locations.add(location)
        if number <= 3 or flags:
            experiment.report(
                f"    #{number} {name or '(unnamed)'} | {values['coordinates']} | "
                f"{values['formatted address'] or '(no address)'}"
                + (f" [{', '.join(flags)}]" if flags else "")
            )
    print("    Completeness across raw candidates:")
    for field in fields[0]:
        count = sum(bool(values[field]) for values in fields)
        print(f"      {field}: {count}/{len(rows)} ({count / len(rows):.0%})")


def describe_details(experiment: Experiment, name: str, accommodation: bool, **lookup: Any) -> None:
    experiment.report(f"    Place Details target: {name}")
    details = experiment.fetch(
        "/v2/place-details", "Place Details", features="details", lang="en", **lookup
    )
    detail = next((
        place for place in details or []
        if (lookup.get("id") and place.get("place_id") == lookup["id"])
        or (place.get("name") or "").strip().casefold() == name.strip().casefold()
    ), None)
    if detail is None:
        print("    No confidently matched detail record.")
        for place in details or []:
            experiment.report(f"      Returned name: {place.get('name') or '(missing)'}")
        return
    for field, value in metadata(detail, accommodation).items():
        experiment.report(f"      {field}: {value if value else '(missing)'}")


def evaluate_destination(experiment: Experiment, city: str, state: str, radius: int) -> None:
    print(f"\n{city}, {state} | radius {radius / 1000:g} km")
    geocodes = experiment.fetch(
        "/v1/geocode/search", "Geocode", text=f"{city}, {state}, India",
        filter="countrycode:in", limit=1, lang="en",
    )
    if not geocodes:
        print("  No geocode; dependent requests skipped.")
        return
    geocode = geocodes[0]
    longitude, latitude = geocode.get("lon"), geocode.get("lat")
    if (
        geocode.get("country_code") != "in"
        or str(geocode.get("state")).casefold() != state.casefold()
        or not isinstance(longitude, (float, int))
        or not isinstance(latitude, (float, int))
    ):
        print("  Geocode did not match the expected state and country or lacked coordinates.")
        return
    experiment.report(f"    {geocode.get('formatted')} ({latitude}, {longitude})")

    for label, category in CATEGORIES.items():
        accommodation = category == "accommodation"
        search = dict(filter=f"circle:{longitude},{latitude},{radius}",
                      bias=f"proximity:{longitude},{latitude}", lang="en")
        rows = experiment.fetch("/v2/places", label, categories=category, limit=LIMIT, **search)
        if rows is None:
            continue
        print(f"    {len(rows)} candidates")
        describe_candidates(experiment, rows, category)

        detail_category = "accommodation.hotel" if accommodation else category

        def eligible(place: dict) -> bool:
            name = (place.get("name") or "").strip()
            return (len(name) >= 3 and "rooftop restaurant" not in name.casefold()
                    and bool(place.get("place_id")) and in_category(place, detail_category))

        selected = next((place for place in rows if eligible(place)), None)
        if selected is None and accommodation:
            hotels = experiment.fetch(
                "/v2/places", "Hotel fallback", categories=detail_category, limit=LIMIT, **search
            ) or []
            selected = next((place for place in hotels if eligible(place)), None)
        if selected is None and accommodation:
            selected = next((
                place for place in rows if place.get("name") and place.get("place_id")
                and in_category(place, "accommodation.guest_house")
            ), None)
            if selected is not None:
                print("    No named hotel found; checking a named guesthouse as a fallback.")
        if selected is None:
            print("    No suitable named candidate in the required category for Place Details.")
            continue
        describe_details(experiment, selected["name"], accommodation, id=selected["place_id"])


def main() -> int:
    sys.stdout.reconfigure(errors="backslashreplace")
    env_file = Path(__file__).resolve().parents[1] / ".env"
    api_key = (dotenv_values(env_file).get("GEOAPIFY_API_KEY") or "").strip()
    if not api_key:
        print("GEOAPIFY_API_KEY is missing from the repository .env.")
        return 1

    print("Data: Geoapify and OpenStreetMap contributors.")
    print("Candidate completeness measures field presence, not independent verification.")
    print("Duplicate checks use place ID or the same name and coordinates rounded to 4 decimals.")
    print("Relevance flags check category mismatches; listings still need manual review.")
    with httpx.Client(base_url=BASE_URL, timeout=20.0, follow_redirects=False) as client:
        experiment = Experiment(client, api_key, MAX_REQUESTS)
        for city, state, radius in DESTINATIONS:
            evaluate_destination(experiment, city, state, radius)

    counts = Counter(status for status, _ in experiment.attempts)
    latencies = [elapsed for _, elapsed in experiment.attempts]
    print(f"\nRequests: {len(latencies)}/{MAX_REQUESTS}; statuses: {dict(counts)}")
    print(f"Estimated credits for HTTP 200 responses: {counts['200']} (1 per request).")
    if len(latencies) != counts["200"]:
        print("Credit consumption for failed requests was not verified.")
    if latencies:
        print(f"Latency min / median / max: {min(latencies):.0f} / {median(latencies):.0f} / {max(latencies):.0f} ms")
    return 0 if counts["200"] >= 10 and counts["200"] == len(latencies) else 1


if __name__ == "__main__":
    raise SystemExit(main())
