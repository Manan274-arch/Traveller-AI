"""Fixed, provider-mocked product evaluation. Run with pytest -s for outcome rows."""
import json
from collections import Counter
from pathlib import Path
from uuid import UUID

import pytest

from feasibility.research_interpretation import LegacyInterpretationExecutor
from src.agent.itinerary_workflow import generate
from src.research.executor import ResearchExecutor
from src.schemas.itinerary import GenerationRequest
from src.schemas.trip import ConfirmedTripRequirements
from src.tools.providers import ExtractResponse, Operation, PlacesResponse, ProviderError, SearchResponse, WikiPage
from test_research_executor import MemoryCache
from test_phase_five import owned_client, postgres_sessions
from test_trip_postgres import postgres_database

BASELINE = {row["case"]: row for row in json.loads(Path(__file__).with_name("product_recovery_baseline.json").read_text())}

CASES = [
    ("train", "train", 4, 2, True, "budget"),
    ("bus", "bus", 3, 2, True, "budget"),
    ("flight", "flight", 5, 1, True, "premium"),
    ("car", "own_car", 3, 3, True, "premium"),
    ("one_way", "train", 2, 1, False, "budget"),
    ("long", "bus", 9, 4, True, "budget"),
    ("booked", "flight", 3, 2, True, "premium"),
    ("mixed", "train", 3, 2, True, "budget"),
    ("constraint", "train", 3, 2, True, "budget"),
    ("ambiguous", "bus", 3, 2, True, "budget"),
    ("contradictory", "train", 3, 2, True, "budget"),
    ("outage", "train", 3, 2, True, "budget"),
]
# Synthetic locality names are kept out of production.
CITY, ORIGIN, REGION = "Talavan", "Madhupur", "Karnataka"
NAMES = [f"{name} Garden" for name in ("Lotus", "Hill", "River", "Spice", "Market", "Stone",
                                      "Bell", "Palm", "Silk", "Lake", "Fern", "Rose")]


def requirements(case):
    label, mode, days, party, returning, category = case
    transport = {"return_required": returning, "intercity": {"outbound": {"mode": mode},
                 "return": {"mode": mode} if returning else None}, "local_modes": ["public_transport"]}
    if mode == "own_car":
        transport.update(vehicle={"use_locally": False, "fuel_type": "petrol", "mileage_km_per_litre": "15"})
    if label == "mixed":
        transport["local_modes"] += ["hired_taxi"]
    return ConfirmedTripRequirements.model_validate({
        "destination": CITY, "origin": ORIGIN, "duration_days": days, "travellers": party,
        "travel_dates": {"precision": "exact", "start_date": "2027-02-10"},
        "budget": {"amount": "30000"}, "transport": transport,
        "accommodation": {"category": category, "room_type": "private", "room_count": (party + 1) // 2,
                          "stay_nights": days - 1},
        "preferences": {"interests": ["gardens"], "notes": ["AC Chair Car"] if mode == "train" else []},
        "hard_constraints": ["Step-free visits"] if label == "constraint" else [],
        "existing_bookings": [{"kind": "accommodation", "label": "Already booked",
                               "id": UUID(int=1), "check_in": "2027-02-10", "check_out": "2027-02-13"}]
                              if label == "booked" else [],
    })


def place(name, point=(75.8, 26.9), region=REGION, **properties):
    return {"geometry": {"type": "Point", "coordinates": point}, "properties": {
        "name": name, "country_code": "in", "city": CITY, "region": region, "layer": "locality", **properties}}


class ProductProviders:
    def __init__(self, case):
        self.case = case
        self.attempts = []
        self.counts = Counter()
        self.composer = {}
        self.malformed = False

    def attempt(self, operation, cap=None):
        if cap is not None and self.counts[operation] >= cap:
            raise ProviderError(operation, "quota_exhausted")
        self.counts[operation] += 1
        self.attempts.append((operation, 0, 1, 200))

    def geocode(self, query, bounds=None):
        self.attempt(Operation.GEOCODE, 12)
        name = query.split(",")[0]
        features = [place(name, (75.7, 26.8) if name == ORIGIN else (75.8, 26.9))]
        if self.case[0] == "ambiguous" and name == CITY:
            features.append(place(CITY, (74, 15), region="Goa"))
        return PlacesResponse.model_validate({"features": features})

    geoapify_geocode = geocode

    def places(self, bounds, *, accommodation=False):
        self.attempt(Operation.GEOAPIFY, 4)
        if accommodation:
            features = [place("Sample Hotel", place_id="hotel", categories=["accommodation.hotel"])]
        else:
            features = [place(name, (75.81 + i * .001, 26.90), layer="venue",
                              place_id=f"attraction-{i}", categories=["tourism.sights"]) for i, name in enumerate(NAMES)]
        return PlacesResponse.model_validate({"features": features})

    def guide(self, city):
        self.attempt(Operation.WIKI, 2)
        return WikiPage(title=city, revid=1, text="<h2>See</h2>")

    def search(self, query):
        self.attempt(Operation.TAVILY, 10)
        if self.case[0] == "outage":
            raise ProviderError(Operation.TAVILY, "network_error")
        label, mode, _, _, _, category = self.case
        q = query.lower()
        if "hotel" in q:
            title = f"{CITY} accommodation tariffs"
            text = f"{category.title()} hotels cost INR {'8000-8500' if category == 'premium' else '1200-1800'} per room per night."
        elif "food" in q:
            title = f"{CITY} daily food"
            text = "Food costs INR 200-350 per person per day."
            if label == "contradictory":
                text += "\nFood costs INR 1800-2000 per person per day."
        elif "local" in q or "transport" in q:
            title = f"{CITY} Metro fares"
            text = f"{CITY} Metro fare INR 10-30 per ride."
        elif " to " in q and mode != "own_car":
            backwards = q.startswith(CITY.lower())
            start, end = (CITY, ORIGIN) if backwards else (ORIGIN, CITY)
            title = f"{start} to {end} {mode} fare"
            cls = "AC Chair Car" if mode == "train" else "Economy" if mode == "flight" else "Sleeper"
            # Each amount must stay with its own row and direction.
            amount = "950" if backwards else "700"
            text = (f"| Service class | fare per passenger |\n| --- | --- |\n| {cls} | INR {amount} |\n"
                    "| Executive Chair Car | INR 1500 |\n"
                    "A transfer to an unrelated city costs INR 9999 per passenger.")
        elif "attractions" in q:
            title = f"{NAMES[0]} - {CITY}"
            text = (f"{NAMES[0]} in {CITY} features a garden with historic terraces and walking paths. "
                    f"{NAMES[0]} in {CITY} features garden pathways " + "and seasonal flowers " * 20 + ".")
        else:
            return SearchResponse(results=[])
        return SearchResponse(results=[{"url": f"https://example.org/{title.replace(' ', '-')}", "title": title, "content": text}])

    def extract(self, urls):
        self.attempt(Operation.TAVILY, 10)
        return ExtractResponse(results=[])

    def directions(self, *_):
        self.attempt(Operation.DIRECTIONS, 12)
        raise ProviderError(Operation.DIRECTIONS, "network_error")

    def matrix(self, *_):
        self.attempt(Operation.MATRIX, 2)
        raise ProviderError(Operation.MATRIX, "network_error")

    def structured(self, schema, system, payload, **kwargs):
        self.attempt(Operation.GROQ, 6)
        if schema.__name__ == "Composition":
            self.composer = payload
            if self.case[0] == "outage" and not self.malformed:
                self.malformed = True
                raise ProviderError(Operation.GROQ, "invalid_structured_output")
            return schema(days=[[str(index + 1)] for index in range(payload["days"])], accommodation_id=None)
        if schema.__name__ == "Interpretation":
            observations = []
            for ref, source in payload["sources"].items():
                text = source["text"]
                if source["task"] in {"outbound", "return"} and "| Service class" in text:
                    header, rule, row, *_ = text.splitlines()
                    service, price = [cell.strip() for cell in row.strip("|").split("|")]
                    observation = dict(ref=ref, claim="intercity_price", subject=service,
                                       value=price, unit="per_traveller_direction")
                    observations.append(observation)
                    observations.append({**observation, "value": "INR 9999"})
                elif source["task"] == "attractions" and "historic terraces" in text:
                    observations.append(dict(ref=ref, claim="attraction", subject=NAMES[0],
                                             value="historic terraces and walking paths", unit=None))
            return schema(observations=observations)
        if schema.__name__ == "PlanningEstimates":
            return schema(rates=[])
        return schema(claims=[])


def evaluate(case):
    trip = requirements(case)
    provider = ProductProviders(case)
    captured = []

    class ObservedExecutor(ResearchExecutor):
        def execute(self, *args, **kwargs):
            result = super().execute(*args, **kwargs)
            captured.append(result)
            return result

    from unittest.mock import patch
    with patch("src.agent.itinerary_workflow.ResearchExecutor", ObservedExecutor):
        result = generate(trip, GenerationRequest(local_public_transport_service="metro",
                          local_rides_per_traveller_per_day=2), provider, MemoryCache(), lambda item: item)
    research = captured[0] if captured else None
    plan = result.itinerary
    expenses = {item.component: {"status": item.status, "low": item.low, "high": item.high}
                for item in plan.budget.expenses} if plan else {}
    fares = [item for kind, group in (research.categories.intercity.items() if research else ())
             for item in group.fares if (kind == "outbound" and item.low == 700) or (kind == "return" and item.low == 950)]
    unsupported = 0
    if research:
        unsupported = sum(item.low not in ({700} if kind == "outbound" else {950})
                          for kind, group in research.categories.intercity.items() for item in group.fares)
    return {
        "case": case[0], "outcome": result.status,
        "applicable_fares": len(fares), "unsupported_fares": unsupported,
        "ready_prices": sum(item.low is not None and item.calculation_ready for item in research.evidence.evidence) if research else 0,
        "expenses": expenses, "stay": plan.accommodation.name if plan and plan.accommodation else None,
        "visit_days": [[act.title for act in day.activities if act.attraction] for day in plan.days] if plan else [],
        "candidate_details": sum(bool(item.get("description") or item.get("constraints")) for item in
                                 provider.composer.get("attractions", []) + provider.composer.get("hotels", [])),
        "rejected_model_prices": sum(item.rejection is not None and item.claim == "intercity_price"
                                     for item in research.proposal_decisions) if research else 0,
        "calls": dict(provider.counts),
    }


@pytest.mark.parametrize("case", CASES, ids=[case[0] for case in CASES])
def test_product_evaluation(case):
    observation = evaluate(case)
    print(json.dumps(observation, default=str))
    baseline = BASELINE[case[0]]
    assert observation["unsupported_fares"] == baseline["unsupported_fares"] == 0
    assert observation["calls"].get("groq", 0) <= 6
    assert observation["calls"].get("tavily", 0) <= 10
    assert observation["stay"] is None
    if case[0] == "constraint":
        assert not observation["calls"]
    elif case[0] == "ambiguous":
        assert observation["outcome"] == "clarification_required"
    else:
        assert observation["visit_days"]
        if case[0] not in {"outage", "car"}:
            assert observation["applicable_fares"] == (2 if case[4] else 1)
            assert observation["applicable_fares"] > baseline["applicable_fares"]
            assert observation["rejected_model_prices"] >= observation["applicable_fares"]
        if case[0] == "contradictory":
            assert observation["expenses"]["food"]["status"] == "unknown"


def test_real_generation_and_local_refinement_preserve_snapshot(monkeypatch, owned_client, postgres_sessions):
    from functools import partial

    from src.services import itinerary_service

    case = CASES[0]
    provider = ProductProviders(case)
    monkeypatch.setattr(itinerary_service, "Providers", lambda *args: provider)
    monkeypatch.setattr(itinerary_service, "generate_trip",
                        partial(itinerary_service.generate_trip, quota_sessions=postgres_sessions))
    client = owned_client
    created = client.post("/api/v1/trips", json={"requirements": requirements(case).model_dump(mode="json", by_alias=True)})
    assert created.status_code == 201, created.text
    path = "/api/v1/trips/" + created.json()["id"]
    assert client.post(path + "/confirm").status_code == 200
    run = client.post(path + "/runs/generation", json={
        "local_public_transport_service": "metro", "local_rides_per_traveller_per_day": 2,
    })
    assert run.status_code == 202
    run_path = path + "/runs/" + run.json()["id"]
    assert client.get(run_path).json()["outcome"]["version"] == 1
    assert "event: completed" in client.get(run_path + "/events").text
    initial = client.get(path + "/itineraries/1").json()
    assert initial["local_usage"]["local_rides_per_traveller_per_day"] == 2
    assert "local_price_basis" not in initial and "calculation_inputs" not in initial
    before_count = provider.counts.copy()
    refinement = client.post(path + "/refinement", json={
        "kind": "local_usage", "expected_version": 1,
        "usage": {"local_public_transport_service": "metro", "local_rides_per_traveller_per_day": 3},
    })
    assert refinement.status_code == 200, refinement.text
    revised = refinement.json()["result"]
    assert revised["version"] == 2 and provider.counts == before_count
    before, after = initial["itinerary"], revised["itinerary"]
    assert before["days"] == after["days"] and before["intercity"] == after["intercity"]
    def local(plan):
        return next(item for item in plan["budget"]["expenses"] if item["component"] == "local_transport")
    assert (local(before)["low"], local(after)["low"]) == ("160.00", "240.00")
    assert client.get(path + "/itineraries/1").json() == initial
    expense = client.patch(path + "/expenses", json={
        "kind": "expenses", "expected_version": 2,
        "expenses": [{"id": str(UUID(int=2)), "category": "food", "component": "food", "amount": "1000", "coverage": "full"}],
    })
    assert expense.json()["result"]["version"] == 3 and provider.counts == before_count
    assert client.get(path + "/itineraries/2").json() == revised


def test_browser_guided_generation_and_local_usage(monkeypatch, postgres_sessions):
    import os
    import socket
    import subprocess
    from functools import partial
    from threading import Thread

    import uvicorn
    from fastapi.responses import FileResponse

    from api.main import app
    from db.session import get_db
    from src.core.config import settings
    from src.services import conversation, itinerary_service

    chrome = os.getenv("TRAVELLER_TEST_CHROME")
    if not chrome:
        pytest.skip("Set TRAVELLER_TEST_CHROME and build the frontend to run real-browser acceptance.")
    dist = Path("frontend/dist").resolve()
    assert (dist / "index.html").is_file()
    class AmbiguousDestinationProvider(ProductProviders):
        def geocode(self, query, bounds=None):
            result = super().geocode(query, bounds)
            if query == f"{CITY}, India":
                candidate = PlacesResponse.model_validate({
                    "features": [place(CITY, (74, 15), region="Goa")],
                }).features[0]
                result.features.append(candidate)
            return result

        geoapify_geocode = geocode

    provider = AmbiguousDestinationProvider(CASES[0])
    monkeypatch.setattr(itinerary_service, "Providers", lambda *args: provider)
    monkeypatch.setattr(itinerary_service, "generate_trip",
                        partial(itinerary_service.generate_trip, quota_sessions=postgres_sessions))
    monkeypatch.setattr(settings, "session_cookie_secure", False)
    monkeypatch.setattr(conversation, "interpret", lambda *args: conversation.Interpretation(
        intent="requirements", changes=[], clarification="", action=None,
    ))

    def database():
        with postgres_sessions() as session:
            yield session

    monkeypatch.setitem(app.dependency_overrides, get_db, database)

    async def host(scope, receive, send):
        path = scope["path"]
        if path.startswith("/api/"):
            await app(scope, receive, send)
        else:
            file = (dist / path.lstrip("/")).resolve()
            asset = file if file.is_relative_to(dist) and file.is_file() else dist / "index.html"
            await FileResponse(asset)(scope, receive, send)

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
        monkeypatch.setattr(settings, "cors_origins", [origin])
        server = uvicorn.Server(uvicorn.Config(host, lifespan="off", log_level="warning", access_log=False))
        worker = Thread(target=lambda: server.run(sockets=[listener]), daemon=True)
        worker.start()
        try:
            report = subprocess.run(
                ["node", "tests/product_recovery_browser.mjs"],
                input=json.dumps({"chrome": chrome, "origin": origin,
                                  "requirements": requirements(CASES[0]).model_dump(mode="json", by_alias=True)}),
                capture_output=True, text=True, timeout=135,
            )
            assert report.returncode == 0, report.stdout + report.stderr
            print(report.stdout.strip())
        finally:
            server.should_exit = True
            worker.join(timeout=10)


def test_explicit_supported_must_have_maps_to_required_fields():
    from src.schemas.trip import structure_hard_constraints, unresolved_hard_constraints

    trip = requirements(CASES[0])
    raw = trip.model_dump(by_alias=True)
    raw["hard_constraints"] = ["Private room only", "Train only", "Step-free visits"]
    mapped = structure_hard_constraints(ConfirmedTripRequirements.model_validate(raw))
    assert mapped.accommodation.room_type_strength == "required"
    assert mapped.transport.intercity.outbound.strength == "required"
    assert mapped.transport.intercity.return_leg.strength == "required"
    assert unresolved_hard_constraints(mapped) == ["Step-free visits"]
    assert mapped.hard_constraints == raw["hard_constraints"]


def test_table_under_reversed_heading_never_becomes_outbound():
    case = CASES[0]
    trip = requirements(case)
    provider = ProductProviders(case)
    worker = LegacyInterpretationExecutor(provider, MemoryCache())
    context = worker._destination(CITY)
    from pydantic import HttpUrl
    from src.research.evidence import ResearchKind

    doc = worker._document(HttpUrl("https://example.org/fares"), Operation.TAVILY,
                           f"{ORIGIN} to {CITY} train fares",
                           f"## {CITY} to {ORIGIN}\n| Class | Fare per passenger |\n| --- | --- |\n| AC Chair Car | INR 700 |")
    pool = worker._extract_batch({ResearchKind.OUTBOUND: [doc]}, trip, context, [])
    assert not pool[ResearchKind.OUTBOUND].evidence


def test_ai_rate_refinement_and_restore_preserve_immutable_snapshots(monkeypatch, owned_client, postgres_sessions):
    from functools import partial

    from src.services import itinerary_service

    class LocalFallbackProvider(ProductProviders):
        def search(self, query):
            if "transport" in query.casefold() or "local bus" in query.casefold():
                self.attempt(Operation.TAVILY, 10)
                return SearchResponse(results=[])
            return super().search(query)

        def structured(self, schema, system, payload, **kwargs):
            proposal = super().structured(schema, system, payload, **kwargs)
            if schema.__name__ == "PlanningEstimates":
                assert "budget" not in payload
                proposal = schema(rates=[{"id": row["id"], "low": 10, "high": 20}
                                         for row in payload["requested_rates"] if
                                         row["component"] == "local_transport" and row["unit"] == "per_ride"])
            return proposal

    case = CASES[0]
    provider = LocalFallbackProvider(case)
    monkeypatch.setattr(itinerary_service, "Providers", lambda *args: provider)
    monkeypatch.setattr(itinerary_service, "generate_trip",
                        partial(itinerary_service.generate_trip, quota_sessions=postgres_sessions))
    client = owned_client
    created = client.post("/api/v1/trips", json={"requirements": requirements(case).model_dump(mode="json", by_alias=True)})
    path = "/api/v1/trips/" + created.json()["id"]
    assert client.post(path + "/confirm").status_code == 200
    assert client.post(path + "/runs/generation", json={
        "local_public_transport_service": "metro", "local_rides_per_traveller_per_day": 2,
    }).status_code == 202
    initial = client.get(path + "/itineraries/1").json()
    counts = provider.counts.copy()

    def local(snapshot):
        return next(line for line in snapshot["itinerary"]["budget"]["expenses"] if line["component"] == "local_transport")

    assert local(initial)["provenance"] == "ai_estimate"
    assert local(initial)["low"] == "160.00"
    assert not local(initial)["evidence_ids"]
    revised = client.post(path + "/refinement", json={
        "kind": "local_usage", "expected_version": 1,
        "usage": {"local_public_transport_service": "metro", "local_rides_per_traveller_per_day": 3},
    }).json()["result"]
    assert local(revised)["low"] == "240.00"
    assert local(revised)["planning_rates"] == local(initial)["planning_rates"]
    assert revised["itinerary"]["days"] == initial["itinerary"]["days"]
    confirmed = client.patch(path + "/expenses", json={
        "kind": "expenses", "expected_version": 2, "expenses": [{
            "id": str(UUID(int=51)), "category": "local_transport", "component": "local_transport",
            "amount": "260", "coverage": "full",
        }],
    }).json()["result"]
    assert local(confirmed)["provenance"] == "user_confirmed"
    assert not local(confirmed)["planning_rates"]
    restored = client.post(path + "/itineraries/restore", json={"expected_version": 3, "version": 1}).json()
    assert restored["version"] == 4
    assert restored["itinerary"] == initial["itinerary"]
    assert client.get(path + "/itineraries/2").json() == revised
    assert provider.counts == counts
