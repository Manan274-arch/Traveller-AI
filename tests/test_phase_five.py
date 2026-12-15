from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import MagicMock, Mock
from uuid import UUID, uuid4

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import inspect

from api.main import app
from db.repositories import itinerary_repository
from db.session import get_db
from src.core.exceptions import TripStateConflictError
from src.planning.budget import calculate_budget
from src.planning.candidates import select_candidates
from src.planning.schedule import Composition, schedule
from src.research.evidence import ClaimType
from src.research.geography import DestinationContext, DestinationResolution, RouteResult
from src.schemas.itinerary import GenerationRequest, GenerationResult
from src.schemas.refinement import AttractionReplacement, DaySchedule, DurationChange, Vehicle
from src.schemas.trip import ConfirmedTripRequirements, ExpenseComponent, TripRequirementsDraft
from src.services import conversation, refinement
from src.tools.providers import Operation, ProviderError

from test_itinerary import price, research, trip
from test_trip_postgres import migration_config, postgres_database, postgres_sessions


@pytest.fixture
def providers():
    provider = Mock(attempts=[])
    provider.directions.side_effect = ProviderError(Operation.DIRECTIONS, "network_error")
    return provider


@pytest.fixture
def itinerary(trip, research, providers):
    candidates = select_candidates(trip, research)
    candidates.attractions = [a.model_copy(update={"visit_minutes": 60}) for a in candidates.attractions]
    candidates.attractions.extend(
        candidates.attractions[-1].model_copy(update={"id": f"extra-{n}", "name": f"Example Gallery {n}"})
        for n in range(3)
    )
    return schedule(
        trip, research, candidates,
        Composition(days=[[], ["1"], []], accommodation_id=None),
        providers, calculate_budget(trip, research, GenerationRequest()),
    )


def test_retained_estimate_survives_unrelated_budget_changes(trip, research):
    research.categories.food = [price(ClaimType.FOOD_PRICE, "per_group_day", 300, 400)]
    estimate = next(e for e in calculate_budget(trip, research, GenerationRequest()).expenses
                    if e.component == ExpenseComponent.FOOD)
    inputs = trip.model_dump()
    inputs["budget"]["reserve_rate"] = Decimal("0.05")
    updated = ConfirmedTripRequirements.model_validate(inputs)
    research.categories.food.clear()
    result = calculate_budget(updated, research, GenerationRequest(), carried={estimate.component: estimate})
    assert estimate in result.expenses
    assert result.contingency_rate == Decimal("0.05")
    assert result.assessment == "incomplete"


def test_attraction_change_preserves_other_days(itinerary, research, providers):
    alternative = itinerary.attraction_alternatives[0]
    day = itinerary.days[1]
    visited = next(a.attraction for a in day.activities if a.attraction)
    action = AttractionReplacement(kind="replace_attraction", expected_version=1,
                                   attraction_id=visited.id, alternative_id=alternative.id)
    result = refinement._reschedule(itinerary, research, action, [], providers)
    assert result.days[0] == itinerary.days[0]
    assert result.days[2] == itinerary.days[2]
    assert alternative.id in {a.attraction.id for a in result.days[1].activities if a.attraction}
    assert visited.id in {a.id for a in result.attraction_alternatives}
    assert result.intercity == itinerary.intercity
    assert result.days[1].routes


@pytest.fixture
def owned_client(monkeypatch, postgres_sessions):
    def database():
        with postgres_sessions() as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_db, database)
    with TestClient(app, base_url="https://testserver", headers={"X-Traveller-CSRF": "1"}) as client:
        yield client


def test_conversation_persists_and_requires_confirmation(monkeypatch, owned_client, trip):
    client = owned_client
    created = client.post("/api/v1/trips", json={"requirements": {"destination": "Jaipur"}})
    assert created.status_code == 201
    url = f"/api/v1/trips/{created.json()['id']}"
    model = Mock(side_effect=[
        discovery("requirements", {"origin": "Delhi"}),
        discovery("requirements", {
            "duration_days": 3, "travel_dates.precision": "exact", "travel_dates.start_date": "2027-02-10",
            "travellers": 2, "budget.amount": "10000", "transport.return_required": False,
            "transport.intercity.outbound.mode": "train", "transport.local_modes": ["walking"],
            "existing_bookings": [],
        }),
    ])
    monkeypatch.setattr(conversation, "interpret", model)
    first = client.post(url + "/messages", json={"text": "Leaving from Delhi."})
    assert first.json()["status"] == "clarification_required"
    assert "origin" not in first.json()["missing"]
    assert first.json()["trip"]["requirements"]["origin"] == "Delhi"
    assert client.post(url + "/itineraries").status_code == 409
    second = client.post(url + "/messages", json={"text": "Here are the remaining trip details."})
    assert second.json()["status"] == "confirmation_required", second.text
    assert second.json()["trip"]["status"] == "draft"
    assert second.json()["trip"]["requirements"]["origin"] == "Delhi"
    assert [m["role"] for m in client.get(url + "/messages").json()] == ["user", "assistant"] * 2
    assert client.post(url + "/confirm").json()["status"] == "confirmed"


def test_version_restore_and_progress_without_external_calls(
    monkeypatch, owned_client, postgres_sessions, itinerary, trip,
):
    client = owned_client
    created = client.post("/api/v1/trips", json={"requirements": trip.model_dump(mode="json")})
    assert created.status_code == 201
    trip_id = UUID(created.json()["id"])
    url = f"/api/v1/trips/{trip_id}"
    assert client.post(url + "/confirm").status_code == 200

    def fake_generate(db, trip_id, request, *, progress, owner):
        progress("requirements_validation")
        progress("persistence")
        with db.begin():
            return itinerary_repository.save(db, trip_id, GenerationResult(
                itinerary=itinerary, status="budget_incomplete", calculation_inputs=GenerationRequest(),
            ))

    mock_generation = Mock(side_effect=fake_generate)
    monkeypatch.setattr("src.services.itinerary_service.generate_trip", mock_generation)
    queued = client.post(url + "/runs/generation")
    assert queued.status_code == 202, queued.text
    run = f"{url}/runs/{queued.json()['id']}"
    assert client.get(run).json()["outcome"]["version"] == 1
    events = client.get(run + "/events")
    assert events.status_code == 200
    assert "event: stage" in events.text and "event: completed" in events.text
    replay = client.get(run + "/events", headers={"Last-Event-ID": "2"})
    assert "event: stage" not in replay.text and "event: completed" in replay.text
    assert client.get(run + "/events", headers={"Last-Event-ID": "3"}).text == ""
    mock_generation.assert_called_once()
    assert client.get(url + "/itineraries").json()["version"] == 1
    assert "calculation_inputs" not in client.get(url + "/itineraries").json()

    provider = Mock(side_effect=AssertionError("A budget edit or restoration contacted a provider"))
    monkeypatch.setattr(refinement, "Providers", provider)
    expenses = {"kind": "expenses", "expected_version": 1, "expenses": [{
        "id": str(uuid4()), "category": "food", "component": "food", "amount": "900.50", "coverage": "full",
    }]}
    edited = client.patch(url + "/expenses", json=expenses)
    assert edited.status_code == 200, edited.text
    assert edited.json()["result"]["version"] == 2
    budget = edited.json()["result"]["itinerary"]["budget"]
    assert budget["confirmed_total"] == "900.50"
    assert client.patch(url + "/expenses", json=expenses).status_code == 409
    restored = client.post(url + "/itineraries/restore", json={"version": 1, "expected_version": 2})
    assert restored.status_code == 200, restored.text
    assert restored.json()["version"] == 3
    assert restored.json()["itinerary"] == client.get(url + "/itineraries/1").json()["itinerary"]
    assert [row["version"] for row in client.get(url + "/itineraries/history").json()] == [3, 2, 1]
    assert client.get(url).json()["requirements"]["confirmed_expenses"] == []
    provider.assert_not_called()

    with TestClient(app, base_url="https://testserver", headers={"X-Traveller-CSRF": "1"}) as stranger:
        for path in ("", "/messages", "/itineraries", "/itineraries/history", "/itineraries/1"):
            assert stranger.get(url + path).status_code == 404
        for path, payload in (
            ("/messages", {"text": "Change the city"}), ("/runs/generation", {}),
            ("/itineraries/restore", {"version": 1, "expected_version": 3}),
            ("/accommodation-options", {}),
        ):
            assert stranger.post(url + path, json=payload).status_code == 404
        assert stranger.patch(url + "/expenses", json=expenses).status_code == 404
        assert stranger.get(run).status_code == 404
        assert stranger.get(run + "/events").status_code == 404

    def write_same_version(_):
        with TestClient(app, base_url="https://testserver", headers={"X-Traveller-CSRF": "1"},
                        cookies=client.cookies) as writer:
            return writer.patch(url + "/expenses", json={**expenses, "expected_version": 3}).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(write_same_version, range(2))) == [200, 409]
    assert client.get(url + "/itineraries").json()["version"] == 4


def test_phase_five_migration_round_trip(postgres_database):
    engine, schema = postgres_database
    with engine.begin() as db:
        config = migration_config(db, schema)
        command.upgrade(config, "0004")
        command.upgrade(config, "0005")
        assert {"conversation_messages", "itinerary_runs"} <= set(inspect(db).get_table_names(schema=schema))
        command.downgrade(config, "0004")
        assert {"conversation_messages", "itinerary_runs"}.isdisjoint(inspect(db).get_table_names(schema=schema))
        command.upgrade(config, "0005")
        assert {"conversation_messages", "itinerary_runs"} <= set(inspect(db).get_table_names(schema=schema))


def test_vehicle_recalculates_only_applicable_fuel_without_provider(itinerary, monkeypatch):
    values = itinerary.requirements.model_dump()
    values["transport"].update({
        "intercity": {"outbound": {"mode": "own_car"}},
        "vehicle": {"fuel_type": "petrol", "use_locally": False,
                    "mileage_km_per_litre": "20", "fuel_price_inr_per_litre": "100"},
    })
    requirements = ConfirmedTripRequirements.model_validate(values)
    journey = itinerary.intercity[0].model_copy(update={
        "mode": "own_car",
        "road_route": RouteResult(status="verified_network", profile="driving-car", distance_m=100000),
    })
    itinerary = itinerary.model_copy(update={"requirements": requirements, "intercity": [journey]})
    current = GenerationResult(itinerary=itinerary, status="budget_incomplete", version=1)
    row = Mock(status="confirmed", updated_at=datetime.now(UTC))
    monkeypatch.setattr(refinement, "current_version", lambda *args, **kwargs: (row, current))
    monkeypatch.setattr(refinement.trip_service, "_stored_draft",
                        lambda _: TripRequirementsDraft.model_validate(requirements.model_dump()))
    monkeypatch.setattr(refinement.trip_service, "_update", Mock())
    monkeypatch.setattr(itinerary_repository, "save", lambda db, trip_id, result: result)
    quota = Mock(side_effect=AssertionError("Fuel edit attempted to reserve a provider run."))
    monkeypatch.setattr(refinement, "QuotaStore", quota)
    result = refinement.refine(MagicMock(), uuid4(), "owner", Vehicle(
        kind="vehicle", expected_version=1, vehicle={"fuel_price_inr_per_litre": "120"},
    )).result
    fuel = next(e for e in result.itinerary.budget.expenses if e.component == ExpenseComponent.OUTBOUND_INTERCITY)
    assert fuel.low == fuel.high == Decimal("600")
    assert result.itinerary.days == itinerary.days
    assert result.itinerary.intercity == itinerary.intercity
    assert result.usage == {}
    quota.assert_not_called()


def test_schedule_change_cannot_take_a_visit_from_another_day(itinerary, research, providers):
    visit = next(a.attraction for a in itinerary.days[1].activities if a.attraction)
    with pytest.raises(TripStateConflictError, match="another day"):
        refinement._reschedule(itinerary, research, DaySchedule(
            kind="schedule", expected_version=1, day=3, attraction_ids=[visit.id],
        ), [], providers)


def test_duration_extension_preserves_early_days(itinerary, research, providers):
    action = DurationChange(kind="duration", expected_version=1, duration_days=4)
    from src.schemas.trip import TripDraftUpdate, apply_trip_requirements_patch, confirm_trip_requirements
    requirements = confirm_trip_requirements(apply_trip_requirements_patch(
        itinerary.requirements, TripDraftUpdate(requirements=refinement._patch(action, itinerary.requirements)),
    ))
    assert requirements.accommodation.stay_nights == 3
    updated = itinerary.model_copy(update={"requirements": requirements})
    result = refinement._reschedule(updated, research, action, [], providers)
    assert result.days[:2] == itinerary.days[:2]
    assert len(result.days) == 4
    assert not any(issue.blocking for issue in result.issues)


def test_geographic_clarification_preserves_other_requirements(monkeypatch, owned_client, trip):
    client = owned_client
    draft = require_json(client.post("/api/v1/trips", json={"requirements": trip.model_dump(mode="json")}), 201)
    url = f"/api/v1/trips/{draft['id']}"
    require_json(client.post(url + "/confirm"), 200)
    resolution = DestinationResolution(status="ambiguous", candidates=[
        DestinationContext(city="Jaipur", region="Rajasthan", centroid=(75, 26), bounds=(74.8, 25.8, 75.2, 26.2)),
        DestinationContext(city="Jaipur", region="Other Region", centroid=(77, 15), bounds=(76.8, 14.8, 77.2, 15.2)),
    ])
    monkeypatch.setattr("src.services.itinerary_service.generate_trip", lambda *args, **kwargs: GenerationResult(
        status="clarification_required", destination_query="Jaipur", destination_resolution=resolution,
    ))
    run = require_json(client.post(url + "/runs/generation"), 202)
    run_url = f"{url}/runs/{run['id']}"
    reported = require_json(client.get(run_url), 200)["outcome"]
    assert reported["destination_resolution"]["candidates"][0] == {
        "city": "Jaipur", "region": "Rajasthan", "county": None,
    }
    changed = require_json(client.post(run_url + "/destination", json={"candidate_index": 0}), 200)
    assert changed["status"] == "draft"
    assert changed["requirements"] == {**draft["requirements"], "destination": "Jaipur, Rajasthan"}
    assert client.post(run_url + "/destination", json={"candidate_index": 1}).status_code == 409
    assert require_json(client.post(url + "/confirm"), 200)["status"] == "confirmed"


def require_json(response, status):
    assert response.status_code == status, response.text
    return response.json()


def discovery(intent, fields):
    return conversation.Interpretation.model_validate({
        "intent": intent, "clarification": "", "action": None,
        "changes": [{"field": field, "value": value} for field, value in fields.items()],
    })


def test_typed_discovery_patch_uses_existing_aliases_and_nested_merge():
    from src.schemas.trip import apply_trip_requirements_patch

    draft = TripRequirementsDraft(destination="Jaipur, Rajasthan")
    first = discovery("requirements", {
        "origin": "Delhi, India", "travellers": 2, "transport.return_required": True,
        "transport.intercity.outbound.mode": "train", "transport.intercity.return.mode": "train",
        "existing_bookings": [],
    })
    second = discovery("requirements", {
        "duration_days": 4, "travel_dates.precision": "exact", "travel_dates.start_date": "2027-02-10",
        "budget.amount": "25000", "budget.reserve_rate": "0.10", "accommodation.stay_nights": 3,
        "accommodation.room_count": 1, "accommodation.category": "budget", "accommodation.room_type": "private",
        "preferences.interests": ["heritage", "architecture", "culture"], "preferences.pace": "balanced",
        "transport.local_modes": ["walking", "public_transport"],
    })
    for proposal in (first, second):
        draft = apply_trip_requirements_patch(draft, conversation.parse_patch(proposal))
    confirmed = ConfirmedTripRequirements.model_validate(draft.model_dump())
    assert confirmed.transport.intercity.return_leg.mode == "train"
    assert confirmed.budget.amount == Decimal("25000")
    assert confirmed.budget.reserve_rate == Decimal("0.10")
    assert confirmed.origin == "Delhi, India"
    assert confirmed.accommodation.room_count == 1
    assert confirmed.existing_bookings == []


def test_same_region_ambiguity_uses_district_qualifier():
    from src.research.geography import resolve_destination
    from src.tools.providers import PlacesResponse

    features = PlacesResponse.model_validate({"features": [
        {"properties": {"name": "Example Town", "state": "Karnataka", "county": county,
                        "country_code": "in", "result_type": "town"},
         "geometry": {"type": "Point", "coordinates": [longitude, 14]}}
        for county, longitude in [("Uttara Kannada", 74), ("Udupi district", 75)]
    ]}).features
    assert resolve_destination("Example Town, Karnataka", features).status == "ambiguous"
    selected = resolve_destination("Example Town, Karnataka, Uttara Kannada district", features)
    assert selected.context.centroid == (74, 14)
    assert resolve_destination("Example Town, Karnataka, Other district", features).status == "unresolved"


def test_graph_reports_real_execution_stages(trip, research, providers, monkeypatch):
    from src.agent import itinerary_workflow

    def execute(self, requirements, *, on_verified):
        assert requirements == trip
        on_verified()
        return research

    monkeypatch.setattr(itinerary_workflow.ResearchExecutor, "execute", execute)
    providers.structured.return_value = Composition(days=[[], ["1"], []], accommodation_id=None)
    stages = []
    result = itinerary_workflow.generate(
        trip, GenerationRequest(), providers, Mock(), lambda result: result, progress=stages.append,
    )
    assert result.itinerary
    assert stages == [
        "location_verification", "research", "candidate_selection", "itinerary_composition",
        "budget_calculation", "routing_and_scheduling", "validation", "persistence",
    ]


def test_credentialed_cors_rejects_wildcards():
    from pydantic import ValidationError
    from src.core.config import Settings

    with pytest.raises(ValidationError, match="explicit origins"):
        Settings(_env_file=None, cors_origins=["*"])

@pytest.mark.parametrize(("message", "changes"), [
    ("We will take the train in both directions and need one private room.", {
        "transport.return_required": True, "transport.intercity.outbound.mode": "train",
        "transport.intercity.return.mode": "train",
        "accommodation.room_type": "private", "accommodation.room_count": 1,
    }),
    ("It's a round trip by bus. Bookings aside, we need a single private room for both of us.", {
        "transport.return_required": True, "transport.intercity.outbound.mode": "bus",
        "transport.intercity.return.mode": "bus",
        "accommodation.room_type": "private", "accommodation.room_count": 1,
    }),
    ("We'll take the outbound train and prefer private rooms.", {
        "transport.intercity.outbound.mode": "train", "accommodation.room_type": "private",
    }),
])
def test_conversation_prompt_and_typed_patch_keep_quantity_and_return_separate(monkeypatch, message, changes):
    from contextlib import nullcontext
    from src.schemas.trip import apply_trip_requirements_patch

    def structured(schema, prompt, payload, *, max_tokens):
        assert schema is conversation.Interpretation
        assert payload["message"] == message
        assert "round trip or travel in both directions sets transport.return_required to true" in prompt
        assert "outbound mode alone does not establish" in prompt
        assert "explicit room quantity in accommodation.room_count as an integer" in prompt
        assert "Do not infer the room count" in prompt
        return discovery("requirements", changes)

    monkeypatch.setattr(conversation, "QuotaStore", lambda _: Mock(run=lambda **kwargs: nullcontext(Mock())))
    monkeypatch.setattr(conversation, "Providers", lambda *args: Mock(structured=structured))
    draft = TripRequirementsDraft(destination="Jaipur")
    proposal = conversation.interpret(message, draft.model_dump(mode="json"))
    updated = apply_trip_requirements_patch(draft, conversation.parse_patch(proposal))
    assert updated.transport.return_required == changes.get("transport.return_required")
    assert updated.accommodation.room_count == changes.get("accommodation.room_count")
    assert updated.accommodation.room_type == "private"

@pytest.mark.parametrize(("precision", "fields"), [
    ("exact", {"travel_dates.start_date": "2027-02-10"}),
    ("month", {"travel_dates.year": 2027, "travel_dates.month": 2}),
    ("window", {"travel_dates.earliest_start": "2027-02-10", "travel_dates.latest_start": "2027-02-13"}),
])
def test_discovery_uses_domain_date_variants(precision, fields):
    updated, rejected = conversation.apply_discovery(
        TripRequirementsDraft(destination="Jaipur"),
        discovery("requirements", {"travel_dates.precision": precision, **fields}),
    )
    assert not rejected
    assert updated.travel_dates.precision == precision
    assert updated.travel_dates.model_dump(mode="json") == {
        "precision": precision, **{key.rsplit(".", 1)[1]: value for key, value in fields.items()},
    }


def test_discovery_rejects_unknown_precision_but_saves_other_groups():
    draft = TripRequirementsDraft(destination="Jaipur", travellers=2)
    updated, rejected = conversation.apply_discovery(draft, discovery("requirements", {
        "travel_dates.precision": "approximate", "travel_dates.start_date": "2027-02-10",
        "budget.amount": "25000", "duration_days": 4,
    }))
    assert updated.travel_dates is None
    assert updated.budget.amount == Decimal("25000")
    assert updated.duration_days == 4 and updated.travellers == 2
    assert rejected == [{"field": "requirements.travel_dates.precision", "reason": "enum"}]


def test_discovery_keeps_old_dates_on_inconsistent_calendar_edit():
    draft = TripRequirementsDraft.model_validate({"destination": "Jaipur", "duration_days": 4,
        "travel_dates": {"precision": "exact", "start_date": "2027-02-10"}})
    updated, rejected = conversation.apply_discovery(draft, discovery("requirements", {
        "travel_dates.precision": "window",
        "travel_dates.earliest_start": "2027-02-13", "travel_dates.latest_start": "2027-02-10",
        "duration_days": 0, "travellers": 2,
    }))
    assert updated.travel_dates == draft.travel_dates and updated.duration_days == 4
    assert updated.travellers == 2
    assert {error["field"].split(".")[1] for error in rejected} == {"travel_dates", "duration_days"}


def attraction_proposal(**values):
    fields = dict(attraction_id=None, alternative_id=None, day=None, pace=None,
                  modes=None, attraction_ids=None, duration_days=None)
    return conversation.Interpretation(intent="refinement", changes=[], clarification="",
        action=conversation.PlanEdit(kind="replace_attraction", **{**fields, **values}))


def test_replacement_resolves_names_on_requested_day_and_preserves_other_days(itinerary, research, providers):
    day = itinerary.days[1]
    target = next(item.attraction for item in day.activities if item.attraction)
    alternative = itinerary.attraction_alternatives[0]
    proposal = attraction_proposal(day=day.number, attraction_id=target.name.upper(), alternative_id=alternative.name)
    action = conversation.parse_refinement(proposal, 1, itinerary)
    assert action == AttractionReplacement(kind="replace_attraction", expected_version=1,
                                           attraction_id=target.id, alternative_id=alternative.id)
    changed = refinement._reschedule(itinerary, research, action, [], providers)
    assert changed.days[0] == itinerary.days[0]
    assert changed.days[2:] == itinerary.days[2:]
    assert alternative.id in [item.attraction.id for item in changed.days[1].activities if item.attraction]


def test_replacement_rejects_wrong_day_unavailable_and_ambiguous_names(itinerary):
    day = itinerary.days[1]
    target = next(item.attraction for item in day.activities if item.attraction)
    alternative = itinerary.attraction_alternatives[0]
    with pytest.raises(conversation.RefinementResolutionError, match="scheduled attraction"):
        conversation.parse_refinement(attraction_proposal(day=1, attraction_id=target.name,
                                                          alternative_id=alternative.id), 1, itinerary)
    with pytest.raises(conversation.RefinementResolutionError, match="existing alternative"):
        conversation.parse_refinement(attraction_proposal(day=day.number, attraction_id=target.id,
                                                          alternative_id="Unknown museum"), 1, itinerary)
    dup = alternative.model_copy(update={"id": "same-name"})
    ambiguous = itinerary.model_copy(update={"attraction_alternatives": [alternative, dup]})
    with pytest.raises(conversation.RefinementResolutionError) as exc:
        conversation.parse_refinement(attraction_proposal(day=day.number, attraction_id=target.id,
                                                          alternative_id=alternative.name), 1, ambiguous)
    assert exc.value.diagnostic["reason"] == "ambiguous_reference"


def test_replacement_requires_both_references(itinerary):
    from pydantic import ValidationError
    with pytest.raises(ValidationError) as exc:
        conversation.parse_refinement(attraction_proposal(day=2, attraction_id="1"), 1, itinerary)
    assert exc.value.errors()[0]["loc"] == ("alternative_id",)
    assert exc.value.errors()[0]["type"] == "missing"


def test_structured_replacement_endpoint_without_llm(owned_client, postgres_sessions, itinerary, monkeypatch, providers):
    from contextlib import nullcontext

    client = owned_client
    draft = require_json(client.post("/api/v1/trips", json={"requirements": itinerary.requirements.model_dump(mode="json")}), 201)
    trip_id = UUID(draft["id"])
    url = f"/api/v1/trips/{trip_id}"
    require_json(client.post(url + "/confirm"), 200)
    with postgres_sessions.begin() as db:
        first = itinerary_repository.save(
            db, trip_id, GenerationResult(status="budget_incomplete", itinerary=itinerary),
        )
    model = Mock(side_effect=AssertionError("Structured refinement contacted the LLM"))
    monkeypatch.setattr(conversation, "interpret", model)
    monkeypatch.setattr(refinement, "QuotaStore", lambda _: Mock(run=lambda **kw: nullcontext(Mock())))
    monkeypatch.setattr(refinement, "Providers", lambda *args: providers)
    scheduled = next(item.attraction for item in itinerary.days[1].activities if item.attraction)
    alternative = itinerary.attraction_alternatives[0]
    response = require_json(client.post(url + "/refinement", json={
        "kind": "replace_attraction", "expected_version": 1,
        "attraction_id": scheduled.id, "alternative_id": alternative.id,
    }), 200)
    result = response["result"]
    assert result["version"] == 2
    assert result["itinerary"]["days"][0] == first.model_dump(mode="json")["itinerary"]["days"][0]
    assert require_json(client.get(url + "/itineraries/1"), 200) == first.model_dump(mode="json")
    model.assert_not_called()
