"""Run from the repository root: python -m feasibility.budget_estimation --live."""
import argparse
import json
from pathlib import Path
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from threading import Lock
from time import perf_counter
from typing import Literal
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from db.models.research import ResearchRun, UsageCounter
from db.repositories.research_quota import GLOBAL_LIMITS, QuotaStore, RunQuotaError, period
from db.repositories.research_store import ResearchStore
from db.session import SessionLocal
from src.core.config import ProviderSettings, settings
from src.planning.budget import calculate_budget
from src.planning.candidates import select_candidates
from src.research.evidence import PRICE, ResearchKind
from src.research.executor import ResearchExecutor
from src.schemas.itinerary import GenerationRequest
from src.schemas.trip import ConfirmedTripRequirements
from src.tools.providers import Operation, ProviderError, Providers

D = Decimal
Unit = Literal["room_night", "person_day", "person_journey", "person_ride", "vehicle_day", "litre", "vehicle_roundtrip"]
Component = Literal["lodging", "food", "outbound", "return", "local", "fuel", "tolls"]


@dataclass(frozen=True)
class Scenario:
    code: str
    origin: str
    destination: str
    start: date
    days: int
    people: int
    style: str
    mode: str
    local: str
    food: str
    service: str
    season: str
    rooms: int = 1
    mileage: int | None = None

    @property
    def end(self):
        return self.start + timedelta(days=self.days - 1)

    def inputs(self):
        return {**asdict(self), "start": str(self.start), "return_date": str(self.end), "nights": self.days - 1,
                "return_mode": self.mode, "local_rides_per_person_day": 2 if self.local == "public_transport" else None,
                "local_km_per_day": 20 if self.mileage else None,
                "rooms_description": "private rooms", "fuel_type": "petrol" if self.mileage else None}

    def confirmed(self):
        mode = {"mode": self.mode, "strength": "required"}
        transport = {"return_required": True, "intercity": {"outbound": mode, "return": mode},
                     "local_modes": ["walking" if self.mileage else self.local]}
        if self.mileage:
            transport["vehicle"] = {"use_locally": True, "fuel_type": "petrol", "mileage_km_per_litre": self.mileage}
        return ConfirmedTripRequirements.model_validate({
            "destination": self.destination, "origin": self.origin, "duration_days": self.days,
            "travellers": self.people, "travel_dates": {"precision": "exact", "start_date": self.start},
            "budget": {"amount": "50000"}, "existing_bookings": [],
            "transport": transport, "accommodation": {"category": self.style, "room_type": "private",
                "room_count": self.rooms, "stay_nights": self.days - 1},
            "preferences": {"notes": [self.food]},
        })


SCENARIOS = (
    Scenario("jaipur-train", "Delhi", "Jaipur, Rajasthan", date(2027, 2, 10), 4, 2, "budget", "train", "public_transport",
             "Vegetarian street food and simple canteens, breakfast lunch dinner", "Reserved AC Chair Car; no optional extras", "winter visitor season"),
    Scenario("jaipur-car", "Delhi", "Jaipur, Rajasthan", date(2027, 3, 20), 4, 2, "premium", "own_car", "own_car",
             "Vegetarian full-service restaurants, breakfast lunch dinner, without alcohol", "Private petrol car via NH48; single tolls each direction", "spring shoulder comparison", mileage=15),
    Scenario("goa-flight", "Mumbai", "Goa", date(2027, 12, 23), 5, 2, "mid_range", "flight", "hired_taxi",
             "Casual restaurants, three meals", "Economy, standard cabin baggage", "holiday peak"),
    Scenario("manali-bus", "Delhi", "Manali, Himachal Pradesh", date(2027, 7, 12), 4, 3, "mid_range", "bus", "hired_taxi",
             "Vegetarian casual restaurants, three meals", "Reserved AC semi-sleeper", "monsoon comparison", rooms=2),
    Scenario("gokarna-bus", "Bengaluru", "Gokarna, Karnataka", date(2027, 1, 22), 3, 2, "budget", "bus", "public_transport",
             "Simple vegetarian cafes, three meals", "Reserved non-AC seater", "winter visitor season"),
    Scenario("mumbai-flight", "Delhi", "Mumbai, Maharashtra", date(2027, 8, 19), 3, 1, "premium", "flight", "hired_taxi",
             "Full-service restaurants, three meals without alcohol", "Economy, standard cabin baggage", "ordinary weekday comparison"),
)
PILOT_LIMITS = (7, 5)
ORS = {Operation.GEOCODE, Operation.MATRIX, Operation.DIRECTIONS}
SYSTEM = (
    "Estimate indicative INR prices only for these items. Do not guess named hotel rates or cite URLs. "
    "Budget means simple private room; mid_range means standard private hotel room; premium means upscale full-service room. "
    "Match travel dates, service class, route direction and category. Lodging excludes GST. "
    "Return null bounds and evidence_id for unavailable prices. Choose only the specified units. "
    "Only reuse a supplied evidence ID when its numeric bounds, unit and scope match exactly; otherwise use null. "
    "Context-only observations have unresolved scope and cannot be cited as evidence. They may inform an indicative approximation. "
    "Never count a category rate as a named property's price. No evidence means an indicative model approximation."
)


class Proposal(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item: Component
    unit: Unit
    low: float | None
    high: float | None
    evidence_id: str | None


class Proposals(BaseModel):
    model_config = ConfigDict(extra="forbid")
    estimates: list[Proposal]


@dataclass(frozen=True)
class Price:
    low: Decimal
    high: Decimal
    unit: str
    provenance: str

    def __post_init__(self):
        if not self.low.is_finite() or not self.high.is_finite() or not 0 <= self.low <= self.high:
            raise ValueError("invalid bounds")


def applicable(scenario):
    return {"lodging": "room_night", "food": "person_day", "local": "person_ride",
            "outbound": "person_journey", "return": "person_journey"} if not scenario.mileage else {
                "lodging": "room_night", "food": "person_day", "fuel": "litre", "tolls": "vehicle_roundtrip"}


def validate_output(reply, units, evidence):
    accepted, errors = {}, {}
    seen = Counter(row.item for row in reply.estimates)
    for row in reply.estimates:
        if seen[row.item] > 1 or units.get(row.item) != row.unit:
            errors[row.item] = "duplicate_or_incompatible_unit"
            continue
        if row.low is None or row.high is None:
            errors[row.item] = "unavailable" if row.low is None and row.high is None else "one_bound_missing"
            continue
        try:
            price = Price(D(str(row.low)), D(str(row.high)), row.unit, "model_approximation")
        except ValueError:
            errors[row.item] = "invalid_bounds"
            continue
        if row.evidence_id is not None:
            match = evidence.get(row.evidence_id)
            if not match or match[:4] != (row.item, price.unit, price.low, price.high):
                errors[row.item] = "unsupported_evidence_reference"
                continue
            price = Price(price.low, price.high, price.unit, "direct_research")
        accepted[row.item] = price
    for item in units.keys() - accepted.keys() - errors.keys():
        errors[item] = "omitted"
    return accepted, errors


def metrics(predicted, reference):
    if not predicted or not reference or predicted.unit != reference.unit:
        return None
    midpoint = (reference.low + reference.high) / 2
    width = predicted.high - predicted.low
    ref_width = reference.high - reference.low
    overlap = max(D(0), min(predicted.high, reference.high) - max(predicted.low, reference.low))
    return {
        "midpoint_error_pct": abs((predicted.low + predicted.high) / 2 - midpoint) / midpoint * 100 if midpoint else None,
        "reference_coverage_pct": overlap / ref_width * 100 if ref_width else int(predicted.low <= midpoint <= predicted.high) * 100,
        "range_width": width,
        "relative_width": width / ref_width if ref_width else None,
        "upper_shortfall": max(D(0), reference.high - predicted.high),
        "severe_underestimate": predicted.high < reference.low * D(".8"),
    }


def aggregate(prices, factors):
    amounts = {}
    for item, (unit, multiplier) in factors.items():
        price = prices.get(item)
        amounts[item] = None if not price or price.unit != unit or multiplier is None else [
            (bound * multiplier).quantize(D(".01"), ROUND_HALF_UP) for bound in (price.low, price.high)]
    return amounts


class PilotMeter:
    """Constrain the existing persistent quota meter before every request, including retries."""

    def __init__(self, delegate, tavily, ors):
        self.delegate = delegate
        self.limits = {Operation.TAVILY: tavily, Operation.GROQ: 6, Operation.GEOAPIFY: 2,
                       Operation.WIKI: 1, Operation.WEATHER: 0, "ors": ors}
        self.attempted = Counter()
        self.blocked = Counter()
        self.lock = Lock()

    def reserve(self, operation, units=1, *, tokens=0):
        key = "ors" if operation in ORS else operation
        with self.lock:
            if self.attempted[key] + units > self.limits[key]:
                self.blocked[operation] += 1
                raise ProviderError(operation, "pilot_cap")
            reservation = self.delegate.reserve(operation, units, tokens=tokens)
            self.attempted[key] += units
            return reservation

    def settle(self, reservation, **kwargs):
        self.delegate.settle(reservation, **kwargs)


class DiagnosticProviders(Providers):
    def __init__(self, *args):
        super().__init__(*args)
        self.retrieval = []

    def search(self, query):
        started = perf_counter()
        row = {"query": query}
        try:
            result = super().search(query)
            row.update(count=len(result.results), price_signal=sum(bool(PRICE.search(item.content)) for item in result.results))
            return result
        except ProviderError as error:
            row.update(error=error.code, status=error.status)
            raise
        finally:
            row["seconds"] = round(perf_counter() - started, 3)
            self.retrieval.append(row)

    def extract(self, sources):
        row = {"extract_count": len(sources)}
        try:
            result = super().extract(sources)
            row.update(count=len(result.results), price_signal=sum(bool(PRICE.search(item.raw_content)) for item in result.results))
            return result
        except ProviderError as error:
            row.update(error=error.code, status=error.status)
            raise
        finally:
            self.retrieval.append(row)


REFS = {
    "jaipur-train": {
        "lodging": (Price(D(1600), D(2100), "room_night", "published_tariff"),
                    ("rtdc.tourism.rajasthan.gov.in", "indiairl.com")),
        "local": (Price(D(10), D(30), "person_ride", "published_tariff"),
                  ("transport.rajasthan.gov.in", "mymetro.in", "timesofindia.indiatimes.com")),
    },
    "jaipur-car": {},
}


def researched_prices(result, scenario):
    sources = {source.id: urlsplit(str(source.url)).hostname or "" for source in result.evidence.sources}
    categories = {"lodging": result.categories.category_rates, "food": result.categories.food,
                  "local": result.categories.local_transport}
    for item, kind in (("outbound", ResearchKind.OUTBOUND), ("return", ResearchKind.RETURN)):
        record = result.categories.intercity.get(kind)
        categories[item] = record.fares if record else []
    expected = applicable(scenario)
    unit_map = {"per_room_night": "room_night", "per_traveller_day": "person_day",
                "per_traveller_direction": "person_journey", "per_ride": "person_ride"}
    eligible = {}
    for item, records in categories.items():
        for record in records:
            if (record.currency != "INR" or record.low is None or record.high is None
                    or not record.calculation_ready or unit_map.get(record.unit) != expected.get(item)):
                continue
            # Evidence lacks a typed class, local service or tax basis. Keep those rows out
            # of strict comparisons rather than interpreting free-text scope in the model.
            if item != "food":
                continue
            eligible[str(len(eligible) + 1)] = (item, expected[item], record.low, record.high, sources.get(record.source_id))
    return eligible


def model_estimate(providers, scenario, evidence, context=()):
    units = applicable(scenario)
    payload = {"trip": scenario.inputs(), "items": units,
               "context_only": list(context)[:15],
               "evidence": [{"id": key, "item": item, "unit": unit, "low": str(low), "high": str(high)}
                            for key, (item, unit, low, high, _) in evidence.items()]}
    try:
        return validate_output(providers.structured(Proposals, SYSTEM, payload, max_tokens=1000), units, evidence)
    except ProviderError as error:
        return {}, {"provider": error.code, "status": error.status, "diagnostics": error.diagnostics}


def preflight():
    now = datetime.now(UTC)
    operations = (Operation.GROQ, Operation.TAVILY, Operation.WIKI, Operation.GEOCODE, Operation.DIRECTIONS,
                  Operation.GEOAPIFY, Operation.MATRIX)
    limits = {f"global:{op}:{scope}:{period(now, scope)}": limit
              for op in operations for scope, limit in GLOBAL_LIMITS[op].items()}
    limits.update({f"runs:{period(now, 'day')}": settings.daily_generation_limit,
                   f"groq-tokens:day:{period(now, 'day')}": 200000,
                   f"groq-tokens:minute:{period(now, 'minute')}": 8000})
    with SessionLocal() as session:
        used = dict(session.execute(select(UsageCounter.key, UsageCounter.used)
                                    .where(UsageCounter.key.in_(limits))).all())
        active = session.scalar(select(ResearchRun.id).where(~ResearchRun.finished, ResearchRun.expires_at > now).limit(1))
    return {"remaining": {key: cap - used.get(key, 0) for key, cap in limits.items()}, "active": active is not None}


def pilot(scenario, tavily, ors, config):
    start = perf_counter()
    with QuotaStore(SessionLocal).run() as delegate, httpx.Client(follow_redirects=False) as client:
        meter = PilotMeter(delegate, tavily, ors)
        providers = DiagnosticProviders(client, config, meter)
        a, a_errors = model_estimate(providers, scenario, {})
        req = scenario.confirmed()
        research = ResearchExecutor(providers, ResearchStore(SessionLocal)).execute(req)
        budget = calculate_budget(req, research, GenerationRequest())
        b = extract_budget_rows(budget)
        evidence = researched_prices(research, scenario)
        context = [{"claim": record.claim, "unit": record.unit, "low": str(record.low), "high": str(record.high)}
                   for record in research.evidence.evidence if record.low is not None and record.high is not None]
        c, c_errors = model_estimate(providers, scenario, evidence, context)
        repeated, repeat_errors = model_estimate(providers, scenario, {}) if scenario == SCENARIOS[1] else ({}, {})
        refs = REFS[scenario.code]
        seen_hosts = {urlsplit(str(source.url)).hostname for source in research.evidence.sources}
        comparisons = {approach: {key: metrics(rows.get(key), ref)
                                  for key, (ref, hosts) in refs.items() if not seen_hosts.intersection(hosts)}
                       for approach, rows in (("A", a), ("C", c))}
        local_km = 20 * scenario.days if scenario.mileage else None
        road_metres = [route.distance_m for route in research.road_routes.values()
                       if route.status == "verified_network" and route.distance_m is not None]
        litres = (sum(map(D, road_metres)) / 1000 + local_km) / scenario.mileage if len(road_metres) == 2 and scenario.mileage else None
        factors = {"lodging": ("room_night", (scenario.days - 1) * scenario.rooms),
                   "food": ("person_day", scenario.people * scenario.days)}
        if scenario.mileage:
            factors.update(fuel=("litre", litres), tolls=("vehicle_roundtrip", 1))
        else:
            factors.update(outbound=("person_journey", scenario.people), **{"return": ("person_journey", scenario.people)},
                           local=("person_ride", scenario.people * scenario.days * 2))
        candidates = select_candidates(req, research).accommodation
        return {"scenario": scenario.code, "A": a, "B_group_totals": b, "C": c,
                "A_group": aggregate(a, factors), "C_group": aggregate(c, factors), "errors": [a_errors, c_errors],
                "context_count": len(context), "strict_evidence_count": len(evidence), "repeat": repeated, "repeat_errors": repeat_errors, "comparisons": comparisons,
                "duplicate_reference_hosts": sorted(set(h for _, hosts in refs.values() for h in hosts) & seen_hosts),
                "search": providers.retrieval, "gaps": [gap.model_dump() for gap in research.gaps],
                "documents": research.retrieved_documents, "passages": research.passage_counts,
                "price_rejections": research.price_rejections,
                "evidence": [{"claim": record.claim, "low": record.low, "high": record.high, "unit": record.unit,
                              "ready": record.calculation_ready, "used": any(record.id in e.evidence_ids for e in budget.expenses)}
                             for record in research.evidence.evidence if record.low is not None],
                "hotel_count": len(candidates), "hotel_verified_constraints": sum(
                    value == "supported" for hotel in candidates for value in hotel.hard_requirements.values()),
                "routes_km": [round(value / 1000, 2) for value in road_metres],
                "attempted": meter.attempted, "blocked": meter.blocked, "provider_attempts": providers.attempts,
                "seconds": round(perf_counter() - start, 3)}


def extract_budget_rows(budget):
    return {item.component: {"low": item.low, "high": item.high, "status": item.status, "assumptions": item.assumptions,
                             "missing_inputs": item.missing_inputs}
            for item in budget.expenses}


def emit(result):
    print(json.dumps(result, default=lambda value: asdict(value) if isinstance(value, Price) else str(value)), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--preflight", action="store_true")
    parser.add_argument("--baseline", type=Path, help="Read the original sanitised JSONL to compare known budget components.")
    args = parser.parse_args()
    baseline = {}
    if args.baseline:
        data = args.baseline.read_bytes()
        encoding = "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
        baseline = {row["scenario"]: row["B_group_totals"] for row in
                    map(json.loads, filter(str.strip, data.decode(encoding).splitlines())) if "scenario" in row}

    config = ProviderSettings(provider_retries=0)
    for scenario in SCENARIOS:
        scenario.confirmed()
    emit({"scenarios": [scenario.inputs() for scenario in SCENARIOS], "model": config.groq_model,
          "maximum": {"tavily": 12, "groq": 12, "ors": 4, "geoapify": 4, "wiki": 2, "weather": 0}})
    if args.live or args.preflight:
        if not all((settings.database_url, config.groq_api_key, config.tavily_api_key,
                    config.ors_api_key, config.geoapify_api_key)):
            raise SystemExit("Pilot requires the configured database and provider credentials.")
        try:
            state = preflight()
            emit(state)
            if state["active"] or any(left < (12 if "tavily" in key else 2 if key.startswith("runs:") else 1)
                                      for key, left in state["remaining"].items()):
                raise SystemExit("Pilot blocked by available application quotas.")
            if args.live:
                for scenario, tavily, ors in zip(SCENARIOS[:2], PILOT_LIMITS, (1, 3), strict=True):
                    result = pilot(scenario, tavily, ors, config)
                    if scenario.code in baseline:
                        result["baseline_budget_comparison"] = {
                            component: {"before": old.get("status"),
                                        "after": result["B_group_totals"].get(component, {}).get("status")}
                            for component, old in baseline[scenario.code].items()
                        }
                    emit(result)
        except (SQLAlchemyError, RunQuotaError) as error:
            raise SystemExit("Pilot blocked: " + type(error).__name__) from None


if __name__ == "__main__":
    main()
