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
    from src.schemas.itinerary import ItineraryDay, RouteLeg
    leg = RouteLeg(origin_id="a", destination_id="b", travel=RouteResult(
        status="verified_network", profile="driving-car", distance_m=30000), attribution=None)
    day = ItineraryDay(number=1, date=None, theme="Fixture", activities=[], routes=[leg])
    result = calculate_budget(trip, research, GenerationRequest(), itinerary_days=[day])
    assert result.expenses[1].low == 1000
    assert result.expenses[-2].low == 300
    assert calculate_budget(trip, research, GenerationRequest(local_vehicle_km_per_day=10)).expenses[-2].low is None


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
    assert any(item.kind == "visit" for day in (itinerary.days[0], itinerary.days[-1]) for item in day.activities)
    assert not itinerary.attraction_alternatives


def test_graph_repairs_invalid_ids_once_and_persists(trip, research, monkeypatch):
    monkeypatch.setattr(itinerary_workflow.ResearchExecutor, "execute", lambda *args: research)
    providers = Mock(attempts=[])
    providers.directions.side_effect = ProviderError(Operation.DIRECTIONS, "network_error")
    from src.planning.budget import PlanningEstimates
    providers.structured.side_effect = [Composition(days=[["fabricated"], [], []], accommodation_id=None),
                                        Composition(days=[[], ["1"], []], accommodation_id=None),
                                        PlanningEstimates(rates=[])]
    persist = Mock(side_effect=lambda result: result)
    result = itinerary_workflow.generate(trip, GenerationRequest(), providers, Mock(), persist)
    assert result.status == "budget_incomplete" and result.itinerary
    assert providers.structured.call_count == 3 and persist.call_count == 1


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
        segments = [{"distance": distance_m(left, right) + 10, "duration": 300}
                    for left, right in zip(points, points[1:])]
        summary = {key: sum(item[key] for item in segments) for key in ("distance", "duration")}
        return DirectionsResponse.model_validate({"features": [{
            "properties": {"summary": summary, "segments": segments, "way_points": list(range(len(points)))},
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
    assert sum(len(call.args[0]) == 4 for call in providers.directions.call_args_list) == 1
    assert providers.directions.call_count == 2  # One sightseeing batch and one additional light-day request.
    assert [len(route.travel.geometry) for route in middle.routes] == [2, 2, 2]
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


def _scoped_price(claim, unit, low, high, **scope):
    original = price(claim, unit, low, high, scope.get("mode"))
    tag = "-".join(str(value) for value in scope.values())
    return original.model_copy(update={"id": original.id + tag, "applicability": original.applicability.model_copy(update=scope)})


def test_category_unit_season_and_tax_boundaries(trip, research):
    from datetime import date

    raw = trip.model_dump(by_alias=True)
    raw["accommodation"].update(category="budget", room_type="private")
    trip = ConfirmedTripRequirements.model_validate(raw)
    claim = ClaimType.ACCOMMODATION_PRICE
    eligible = _scoped_price(claim, "per_room_night", 500, 600, valid_from=date(2027, 2, 1),
                             valid_to=date(2027, 2, 28), occupancy=1, taxes_included=False, breakfast_included=True,
                             price_scope="category")
    incompatible = _scoped_price(claim, "per_room_night", 8000, 9000, price_scope="category")
    research.evidence.entities = [Entity(id="f", name="budget accommodation", destination="Jaipur", kind=ResearchKind.ACCOMMODATION),
                                  Entity(id="premium", name="premium accommodation", destination="Jaipur", kind=ResearchKind.ACCOMMODATION)]
    research.categories.category_rates = [eligible, incompatible.model_copy(update={"entity_id": "premium"}),
                                          eligible.model_copy(update={"applicability": eligible.applicability.model_copy(
                                              update={"valid_to": date(2027, 2, 1)})})]
    expense = calculate_budget(trip, research, GenerationRequest()).expenses[0]
    assert (expense.low, expense.high, expense.status) == (2000, 2400, "partial")
    assert any("Taxes excluded" in note for note in expense.missing_inputs)
    assert any("breakfast" in note for note in expense.assumptions)
    for unit, lodging_type in (("per_property_night", "private"), ("per_bed_night", "shared")):
        updated = trip.model_copy(update={"accommodation": trip.accommodation.model_copy(update={"room_type": lodging_type})})
        research.categories.category_rates = [price(claim, unit, 500, 600)]
        result = calculate_budget(updated, research, GenerationRequest())
        assert result.expenses[0].low == (1000 if unit == "per_property_night" else 2000)


def test_meal_basket_partial_complete_and_booked_breakfast(trip, research):
    raw = trip.model_dump(by_alias=True)
    raw["preferences"]["notes"] = ["Budget food"]
    raw["existing_bookings"] = [{"kind": "accommodation", "id": uuid4(), "label": "Hotel",
                                  "check_in": "2027-02-10", "check_out": "2027-02-12", "breakfast_included": True}]
    trip = ConfirmedTripRequirements.model_validate(raw)
    research.categories.food = [_scoped_price(ClaimType.FOOD_PRICE, "per_meal", 100, 150, meal="lunch", spending_style="budget"),
                                _scoped_price(ClaimType.FOOD_PRICE, "per_traveller_day", 2000, 3000, spending_style="premium")]
    result = calculate_budget(trip, research, GenerationRequest())
    assert (result.expenses[-1].low, result.expenses[-1].high, result.expenses[-1].status) == (600, 900, "partial")
    assert set(result.expenses[-1].missing_inputs) == {"Breakfast price unavailable.", "Dinner price unavailable."}
    for meal, low, high in (("breakfast", 50, 60), ("dinner", 150, 200)):
        research.categories.food.append(_scoped_price(ClaimType.FOOD_PRICE, "per_meal", low, high,
                                                      meal=meal, spending_style="budget"))
    expense = calculate_budget(trip, research, GenerationRequest()).expenses[-1]
    assert (expense.low, expense.high, expense.status) == (1600, 2220, "estimated")
    assert any("Excluded 2 breakfasts" in note for note in expense.assumptions)


def test_group_fare_stays_one_group_and_unknown_return_remains_unknown(trip, research):
    trip = trip.model_copy(update={"transport": trip.transport.model_copy(update={"return_required": True})})
    fare = _scoped_price(ClaimType.INTERCITY_PRICE, "per_group_direction", 400, 500,
                         mode="train", occupancy=2, origin="Delhi")
    research.categories.intercity = {ResearchKind.OUTBOUND: IntercityEvidence(fares=[fare]),
                                     ResearchKind.RETURN: IntercityEvidence(fares=[fare])}
    result = calculate_budget(trip, research, GenerationRequest())
    assert (result.expenses[1].low, result.expenses[2].low) == (400, None)
    assert not result.complete
    result = calculate_budget(trip.model_copy(update={"travellers": 3}), research, GenerationRequest())
    assert result.expenses[1].low is None


def test_local_service_and_capacity(trip, research):
    from src.research.evidence import PackageConditions

    trip = trip.model_copy(update={"transport": trip.transport.model_copy(update={"local_modes": ["public_transport"]})})
    metro = _scoped_price(ClaimType.LOCAL_PRICE, "per_ride", 10, 30, local_mode="metro")
    research.categories.local_transport = [metro.model_copy(update={"calculation_ready": False})]
    assert calculate_budget(trip, research, GenerationRequest(local_rides_per_traveller_per_day=2)).expenses[-2].low is None
    request = GenerationRequest(local_public_transport_service="metro", local_rides_per_traveller_per_day=2)
    assert calculate_budget(trip, research, request).expenses[-2].low == 120
    trip = trip.model_copy(update={"transport": trip.transport.model_copy(update={"local_modes": ["hired_taxi"]})})
    taxi = _scoped_price(ClaimType.LOCAL_PRICE, "per_vehicle_ride", 100, 120, local_mode="taxi")
    research.categories.local_transport = [taxi.model_copy(update={"package": PackageConditions(capacity=1)})]
    request = GenerationRequest(local_vehicle_rides_per_day=2)
    assert calculate_budget(trip, research, request).expenses[-2].low is None
    result = calculate_budget(trip, research, request.model_copy(update={"local_vehicle_count": 2}))
    assert (result.expenses[-2].low, result.expenses[-2].high) == (1200, 1440)


def test_researched_fuel_partial_routes_and_toll_scope(trip, research):
    from datetime import timedelta

    raw = trip.model_dump(by_alias=True)
    raw["transport"] = {"return_required": True,
                        "intercity": {"outbound": {"mode": "own_car"}, "return": {"mode": "own_car"}},
                        "vehicle": {"use_locally": False, "fuel_type": "petrol", "mileage_km_per_litre": "12.5", "parking_inr": 0}}
    trip = ConfirmedTripRequirements.model_validate(raw)
    today = datetime.now(UTC).date()
    fuel = _scoped_price(ClaimType.FUEL_PRICE, "per_litre", 100, 110, fuel_type="petrol",
                         valid_from=today, valid_to=today + timedelta(days=10))
    toll = _scoped_price(ClaimType.TOLL_PRICE, "per_vehicle_direction", 80, 100,
                         origin="Delhi", mode="own_car", toll_scope="one_way_route")
    research.evidence.evidence = [fuel, toll]
    research.road_routes = {
        ResearchKind.OUTBOUND: RouteResult(status="verified_network", profile="driving-car", distance_m=100000),
        ResearchKind.RETURN: RouteResult(status="straight_line_only", profile="driving-car", distance_m=80000),
    }
    result = calculate_budget(trip, research, GenerationRequest())
    assert (result.expenses[1].low, result.expenses[1].high) == (880, 980)
    assert result.expenses[2].low is None
    research.evidence.evidence = [fuel.model_copy(update={"unit": "per_tank"}), toll]
    result = calculate_budget(trip, research, GenerationRequest())
    assert result.expenses[1].low == 80 and result.expenses[1].status == "partial"
    roundtrip = toll.model_copy(update={"unit": "per_vehicle_round_trip",
                                        "applicability": toll.applicability.model_copy(update={"toll_scope": "round_trip_route"})})
    research.evidence.evidence = [fuel, toll, roundtrip]
    result = calculate_budget(trip, research, GenerationRequest())
    assert (result.expenses[1].low, result.expenses[2].low) == (880, None)


def test_disjoint_peer_estimates_remain_unknown(trip, research):
    research.categories.food = [price(ClaimType.FOOD_PRICE, "per_traveller_day", 100, 200),
                                price(ClaimType.FOOD_PRICE, "per_traveller_day", 800, 1000)]
    expense = calculate_budget(trip, research, GenerationRequest()).expenses[-1]
    assert expense.status == "unknown"
    assert any("disagree" in note for note in expense.assumptions)


def test_allocation_conflict_is_separate_from_contingency(trip, research):
    raw = trip.model_dump(by_alias=True)
    raw["accommodation"] = {"stay_nights": 0}
    raw["confirmed_expenses"] = [
        {"id": uuid4(), "category": "food", "component": "food", "amount": "9200", "coverage": "full"},
        {"id": uuid4(), "category": "intercity_transport", "component": "outbound_intercity",
         "amount": "100", "coverage": "full", "direction": "outbound"},
    ]
    result = calculate_budget(ConfirmedTripRequirements.model_validate(raw), research, GenerationRequest())
    assert result.complete and result.uses_contingency and result.assessment == "within_budget"
    assert result.allocation_conflicts == ["food"]
    assert result.planned_spending + result.reserved_budget == result.total
