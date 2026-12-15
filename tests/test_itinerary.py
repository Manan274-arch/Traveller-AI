from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import MagicMock, Mock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from api.main import app
from db.repositories import itinerary_repository, trip_repository
from db.session import get_db
from src.agent import itinerary_workflow
from src.planning.budget import calculate_budget
from src.planning.candidates import select_candidates
from src.planning.schedule import Composition, schedule
from src.research.evidence import Applicability, ClaimType, Entity, Evidence, ResearchKind
from src.research.executor import IntercityEvidence, ResearchCategories, ResearchResult
from src.research.geography import DestinationContext, DestinationResolution, LocationResult, RouteResult
from src.schemas.itinerary import GenerationRequest, GenerationResult
from src.schemas.trip import ConfirmedTripRequirements, TripDraftCreate
from src.services import trip_service
from src.tools.providers import Operation, ProviderError
from test_trip_postgres import postgres_database, postgres_sessions


@pytest.fixture
def trip():
    return ConfirmedTripRequirements.model_validate({
        "origin": "Delhi", "destination": "Jaipur", "duration_days": 3, "travellers": 2,
        "travel_dates": {"precision": "exact", "start_date": "2027-02-10"},
        "budget": {"amount": "10000"}, "transport": {
            "return_required": False, "local_modes": ["walking"],
            "intercity": {"outbound": {"mode": "train"}},
        }, "existing_bookings": [],
        "accommodation": {"stay_nights": 2, "room_count": 2},
    })


@pytest.fixture
def research():
    items = [Entity(id=str(i), name=name, destination="Jaipur", kind=ResearchKind.ATTRACTIONS)
             for i, name in enumerate(("Example Fort", "Example Palace", "Sunset View", "Example Garden"), 1)]
    return ResearchResult(
        destination_context=DestinationContext(city="Jaipur", region="Rajasthan", centroid=(75, 26),
                                               bounds=(74.75, 25.75, 75.25, 26.25)),
        itinerary_ready=True, categories=ResearchCategories(attractions=items),
        locations={item.id: LocationResult(status="verified", point=(75 + i * 0.01, 26))
                   for i, item in enumerate(items)},
    )


def price(claim, unit, low, high, mode=None):
    return Evidence(id=f"{claim}-{unit}", source_id="fixture", entity_id="f", claim=claim, status="estimated",
                    span="Fixture", applicability=Applicability(destination="Jaipur", condition="Fixture", mode=mode),
                    low=low, high=high, currency="INR", unit=unit, expires_at=datetime.now(UTC), calculation_ready=True)


def test_budget_ceiling_room_multiplier_and_unpriced_ticket(trip, research):
    research.categories.category_rates = [price(ClaimType.ACCOMMODATION_PRICE, "per_room_night", 500, 1000)]
    research.categories.intercity = {ResearchKind.OUTBOUND: IntercityEvidence(
        fares=[price(ClaimType.INTERCITY_PRICE, "per_ticket_direction", 100, 200, "train")]
    )}
    research.categories.food = [price(ClaimType.FOOD_PRICE, "per_group_day", 300, 400)]
    budget = calculate_budget(trip, research, GenerationRequest())
    assert budget.planned_spending == Decimal("9090.90")
    assert budget.reserved_budget == Decimal("909.10")
    assert sum(budget.allocations.values()) == budget.planned_spending
    assert budget.expenses[0].low == 2000
    assert budget.expenses[1].status == "unknown"
    assert budget.assessment == "incomplete"
    budget = calculate_budget(trip, research, GenerationRequest(one_ticket_per_traveller=True))
    assert budget.expenses[1].low == 200
    assert budget.expenses[1].assumptions
    assert budget.complete and budget.known_low == 3100


@pytest.mark.parametrize("mode", ["train", "bus", "flight"])
def test_return_and_source_native_fares(trip, research, mode):
    raw = trip.model_dump(by_alias=True)
    raw["transport"] = {"return_required": True, "intercity": {"outbound": {"mode": mode}, "return": {"mode": mode}}}
    trip = ConfirmedTripRequirements.model_validate(raw)
    research.categories.intercity = {kind: IntercityEvidence(
        fares=[price(ClaimType.INTERCITY_PRICE, "per_traveller_direction", 100, 200, mode)]
    ) for kind in (ResearchKind.OUTBOUND, ResearchKind.RETURN)}
    result = calculate_budget(trip, research, GenerationRequest())
    assert [row.low for row in result.expenses if row.component.startswith(("outbound", "return"))] == [200, 200]


def test_own_car_uses_distance_without_multiplying_by_travellers(trip, research):
    raw = trip.model_dump(by_alias=True)
    raw["transport"] = {"return_required": False, "intercity": {"outbound": {"mode": "own_car"}},
                        "vehicle": {"use_locally": True, "fuel_type": "petrol", "mileage_km_per_litre": "10",
                                    "fuel_price_inr_per_litre": "100"}}
    trip = ConfirmedTripRequirements.model_validate(raw)
    research.road_routes = {ResearchKind.OUTBOUND: RouteResult(status="verified_network", profile="driving-car",
                                                             distance_m=100000, duration_s=5000)}
    result = calculate_budget(trip, research, GenerationRequest(local_vehicle_km_per_day=10))
    assert result.expenses[1].low == 1000
    assert result.expenses[-2].low == 300


def test_confirmed_amount_replaces_estimate_even_when_budget_incomplete(trip, research):
    raw = trip.model_dump(by_alias=True)
    raw["confirmed_expenses"] = [dict(id=uuid4(), category="food", component="food", amount="15000", coverage="full")]
    trip = ConfirmedTripRequirements.model_validate(raw)
    research.categories.food = [price(ClaimType.FOOD_PRICE, "per_traveller_day", 100, 200)]
    result = calculate_budget(trip, research, GenerationRequest())
    assert result.expenses[-1].low == 15000
    assert result.known_low == 15000 and result.assessment == "over_budget" and not result.complete


def test_ride_basis_requires_explicit_count(trip, research):
    raw = trip.model_dump(by_alias=True)
    raw["transport"]["local_modes"] = ["public_transport"]
    trip = ConfirmedTripRequirements.model_validate(raw)
    research.categories.local_transport = [price(ClaimType.LOCAL_PRICE, "per_ride", 10, 20)]
    assert calculate_budget(trip, research, GenerationRequest()).expenses[-2].low is None
    assert calculate_budget(trip, research, GenerationRequest(
        local_rides_per_traveller_per_day=2)).expenses[-2].low == 120


def test_partial_booking_prices_only_uncovered_nights(trip, research):
    raw = trip.model_dump(by_alias=True)
    booking = uuid4()
    raw["existing_bookings"] = [dict(id=booking, label="First night", kind="accommodation",
                                    check_in="2027-02-10", check_out="2027-02-11")]
    raw["confirmed_expenses"] = [dict(id=uuid4(), category="accommodation", component="accommodation",
                                      amount="900", coverage="partial", booking_id=booking)]
    trip = ConfirmedTripRequirements.model_validate(raw)
    research.categories.category_rates = [price(ClaimType.ACCOMMODATION_PRICE, "per_room_night", 500, 1000)]
    expense = calculate_budget(trip, research, GenerationRequest()).expenses[0]
    assert (expense.confirmed, expense.low, expense.high) == (900, 1900, 2900)


def test_taxi_package_remains_one_vehicle_price(trip, research):
    from src.research.evidence import PackageConditions

    raw = trip.model_dump(by_alias=True)
    raw["transport"]["local_modes"] = ["hired_taxi"]
    trip = ConfirmedTripRequirements.model_validate(raw)
    research.categories.local_transport = [price(ClaimType.LOCAL_PRICE, "per_vehicle_package", 1000, 1500)
        .model_copy(update={"package": PackageConditions(hours=8, kilometres=80, capacity=4)})]
    result = calculate_budget(trip, research, GenerationRequest(
        local_vehicle_packages_per_day=1, local_vehicle_km_per_day=40))
    assert result.expenses[-2].low == 3000


def test_schedule_route_failure_and_generic_candidate_filter(trip, research):
    trip = trip.model_copy(update={"transport": trip.transport.model_copy(update={"return_required": True})})
    candidates = select_candidates(trip, research)
    assert len(candidates.attractions) == 3 and "Sunset View" not in {a.name for a in candidates.attractions}
    providers = Mock()
    providers.directions.side_effect = ProviderError(Operation.DIRECTIONS, "network_error")
    draft = Composition(days=[[], ["1", "2"], []], accommodation_id=None)
    itinerary = schedule(trip, research, candidates, draft, providers,
                         calculate_budget(trip, research, GenerationRequest()))
    assert not any(issue.blocking for issue in itinerary.issues)
    assert itinerary.days[1].routes[0].travel.status == "straight_line_only"
    assert len(itinerary.attraction_alternatives) == 1


def test_graph_repairs_invalid_ids_once_and_persists(trip, research, monkeypatch):
    monkeypatch.setattr(itinerary_workflow.ResearchExecutor, "execute", lambda *args: research)
    providers = Mock(attempts=[])
    providers.directions.side_effect = ProviderError(Operation.DIRECTIONS, "network_error")
    providers.structured.side_effect = [Composition(days=[["fabricated"], [], []], accommodation_id=None),
                                        Composition(days=[[], ["1"], []], accommodation_id=None)]
    persist = Mock(side_effect=lambda result: result)
    result = itinerary_workflow.generate(trip, GenerationRequest(), providers, Mock(), persist)
    assert result.status == "budget_incomplete" and result.itinerary
    assert providers.structured.call_count == 2 and persist.call_count == 1


def test_graph_ambiguity_does_not_compose_or_persist(trip, research, monkeypatch):
    research.destination_resolution = DestinationResolution(status="ambiguous",
        candidates=[research.destination_context, research.destination_context.model_copy(update={"region": "Goa"})])
    monkeypatch.setattr(itinerary_workflow.ResearchExecutor, "execute", lambda *args: research)
    providers, persist = Mock(attempts=[]), Mock()
    result = itinerary_workflow.generate(trip, GenerationRequest(), providers, Mock(), persist)
    assert result.status == "clarification_required"
    providers.structured.assert_not_called()
    persist.assert_not_called()


def test_generation_api_returns_structured_outcome(monkeypatch):
    import api.routes.itineraries as endpoint
    monkeypatch.setattr(endpoint, "generate_trip", lambda *args: GenerationResult(status="clarification_required"))
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: MagicMock())
    monkeypatch.setattr(endpoint, "_require_trip", lambda *args, **kwargs: None)
    with TestClient(app, headers={"X-Traveller-CSRF": "1"}) as client:
        response = client.post(f"/api/v1/trips/{uuid4()}/itineraries", json={})
    assert response.status_code == 200 and response.json()["status"] == "clarification_required"


def test_versioned_persistence_and_rollback(postgres_sessions, trip, research):
    providers = Mock()
    providers.directions.side_effect = ProviderError(Operation.DIRECTIONS, "network_error")
    itinerary = schedule(trip, research, select_candidates(trip, research),
                         Composition(days=[[], ["1"], []], accommodation_id=None), providers,
                         calculate_budget(trip, research, GenerationRequest()))
    plan = GenerationResult(status="budget_incomplete", itinerary=itinerary)
    with postgres_sessions() as session:
        draft = trip_service.create_trip(session, TripDraftCreate(requirements=trip))
        trip_service.confirm_trip(session, draft.id)
    with postgres_sessions.begin() as session:
        trip_repository.get_trip(session, draft.id, for_update=True)
        assert itinerary_repository.save(session, draft.id, plan).version == 1
    with pytest.raises(RuntimeError), postgres_sessions.begin() as session:
        trip_repository.get_trip(session, draft.id, for_update=True)
        itinerary_repository.save(session, draft.id, plan)
        raise RuntimeError("rollback fixture")
    with postgres_sessions.begin() as session:
        trip_repository.get_trip(session, draft.id, for_update=True)
        assert itinerary_repository.save(session, draft.id, plan).version == 2
    with postgres_sessions() as session:
        assert itinerary_repository.retrieve(session, draft.id, 1).itinerary == itinerary
        assert itinerary_repository.retrieve(session, draft.id).version == 2


def test_empty_full_day_rebalanced_and_routes_link_hotel_and_visits(trip, research):
    from src.research.evidence import Source
    from src.research.executor import AccommodationCandidate
    from src.research.geography import distance_m
    from src.tools.providers import DirectionsResponse

    trip = trip.model_copy(update={"transport": trip.transport.model_copy(update={"return_required": True})})
    candidates = select_candidates(trip, research)
    candidates.accommodation = [AccommodationCandidate(
        provider_id="fixture-hotel", name="Fixture Hotel", point=(74.999, 26),
        source=Source(id="hotel-source", url="https://example.com/hotel", provider=Operation.GEOAPIFY,
                      source_type="other", retrieved_at=datetime.now(UTC), attribution="Synthetic fixture"),
    )]
    providers = Mock()

    def directions(points, profile):
        assert profile == "foot-walking"
        summary = {"distance": distance_m(*points) + 10, "duration": 300}
        return DirectionsResponse.model_validate({"features": [{
            "properties": {"summary": summary, "segments": [summary], "way_points": [0, 1]},
            "geometry": {"type": "LineString", "coordinates": points},
        }]})

    providers.directions.side_effect = directions
    itinerary = schedule(trip, research, candidates, Composition(days=[["1"], [], ["2"]],
                         accommodation_id="1"), providers, calculate_budget(trip, research, GenerationRequest()))
    middle = itinerary.days[1]
    visits = [item.attraction.id for item in middle.activities if item.attraction]
    assert len(visits) == 2
    assert [(item.origin_id, item.destination_id) for item in middle.routes] == [
        ("hotel:fixture-hotel", visits[0]), (visits[0], visits[1]), (visits[1], "hotel:fixture-hotel"),
    ]
    assert all(item.travel.status == "verified_network" for item in middle.routes)
    assert not any(item.blocking for item in itinerary.issues)


def test_all_full_days_cannot_pass_with_one_candidate(trip, research, monkeypatch):
    trip = trip.model_copy(update={"duration_days": 4})
    research.categories.attractions = research.categories.attractions[:1]
    monkeypatch.setattr(itinerary_workflow.ResearchExecutor, "execute", lambda *args: research)
    providers = Mock(attempts=[])
    providers.structured.return_value = Composition(days=[["1"], [], [], []], accommodation_id=None)
    persist = Mock()
    result = itinerary_workflow.generate(trip, GenerationRequest(), providers, Mock(), persist)
    assert result.status == "generation_failed"
    assert result.candidate_counts.eligible == 1
    assert any(issue.code == "empty_sightseeing_day" and issue.blocking for issue in result.issues)
    persist.assert_not_called()


def test_single_private_room_consumes_applicable_nightly_category_rate(trip, research):
    raw = trip.model_dump(by_alias=True)
    raw["accommodation"].update(room_type="private", room_count=1, category="budget")
    trip = ConfirmedTripRequirements.model_validate(raw)
    research.evidence.entities = [Entity(id="f", name="budget accommodation", destination="Jaipur",
                                         kind=ResearchKind.ACCOMMODATION)]
    rate = price(ClaimType.ACCOMMODATION_PRICE, "per_night", 500, 1500)
    rate.applicability.condition = "Budget hotels cost INR 500-1500 per night."
    research.categories.category_rates = [rate]
    expense = calculate_budget(trip, research, GenerationRequest()).expenses[0]
    assert (expense.low, expense.high) == (1000, 3000)
    assert expense.assumptions
    rate.applicability.condition = "Budget hotels: shared dorm beds INR 500-1500 per night."
    assert calculate_budget(trip, research, GenerationRequest()).expenses[0].low is None
