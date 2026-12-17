from decimal import Decimal

import pytest
from pydantic import ValidationError

from src.planning.budget import calculate_budget, compatible_planning_rates, planning_rate_keys
from src.research.evidence import EvidencePool, ResearchKind
from src.research.executor import ResearchCategories, ResearchResult
from src.research.geography import RouteResult
from src.research.interpretation import ground
from src.schemas.itinerary import GenerationRequest, PlanningRate
from test_product_recovery import CASES, requirements
from test_research_interpretation import observation, source


def rate(component, unit, low, high, **options):
    return PlanningRate(component=component, unit=unit, low=low, high=high,
                        currency="INR", assumption="Indicative unit rate", **options)


def expense(budget, component):
    return next(item for item in budget.expenses if item.component == component)


def test_complete_ai_budget_and_researched_precedence():
    trip = requirements(CASES[0])
    request = GenerationRequest(local_rides_per_traveller_per_day=2, local_public_transport_service="metro")
    rates = [
        rate("accommodation", "per_room_night", 900, 1100),
        rate("outbound_intercity", "per_traveller_direction", 700, 900),
        rate("return_intercity", "per_traveller_direction", 900, 1100),
        rate("food", "per_traveller_day", 250, 400),
        rate("local_transport", "per_ride", 15, 30, local_service="metro"),
    ]
    empty = ResearchResult()
    result = calculate_budget(trip, empty, request, planning_rates=rates)
    assert result.complete and result.assessment_basis == "indicative_ai"
    assert result.contains_ai_estimates and all(not item.evidence_ids for item in result.expenses)
    assert expense(result, "accommodation").low == 2700
    text = f"Budget hotels in {trip.destination} cost INR 1200–1500 per room per night."
    doc = source("Budget lodging", text)
    entity, record = ground(observation(text, claim="accommodation_price", subject="Budget hotels",
                                        value="1200-1500", unit="per_room_night", basis="per room per night"),
                            doc, text, ResearchKind.ACCOMMODATION, (None, trip.destination, None))
    research = ResearchResult(evidence=EvidencePool(sources=[doc.source], entities=[entity], evidence=[record]),
                              categories=ResearchCategories(category_rates=[record]))
    lodging = expense(calculate_budget(trip, research, request, planning_rates=rates), "accommodation")
    assert lodging.provenance == "source_backed" and lodging.low == 3600
    assert not lodging.planning_rates


def test_mixed_toll_and_fuel_and_missing_distance():
    trip = requirements(CASES[3])
    text = f"{trip.origin} to {trip.destination} total tolls cost INR 400–500 one way per car."
    doc = source("Car route tolls", text)
    entity, toll = ground(observation(text, claim="toll_price", subject="total tolls", value="400-500",
                                      unit="per_vehicle_direction", basis="one way per car"),
                          doc, text, ResearchKind.TOLLS, (trip.origin, trip.destination, "own_car"))
    research = ResearchResult(evidence=EvidencePool(sources=[doc.source], entities=[entity], evidence=[toll]))
    rates = [rate("outbound_intercity", "per_litre", 100, 120, fuel_type="petrol")]
    budget = calculate_budget(trip, research, GenerationRequest(), planning_rates=rates)
    assert expense(budget, "outbound_intercity").status == "partial"
    assert not budget.contains_ai_estimates and budget.assessment_basis == "incomplete"
    research.road_routes[ResearchKind.OUTBOUND] = RouteResult(
        status="verified_network", profile="driving-car", distance_m=150000)
    outbound = expense(calculate_budget(trip, research, GenerationRequest(), planning_rates=rates), "outbound_intercity")
    assert outbound.provenance == "mixed"
    assert (outbound.low, outbound.high, outbound.evidence_ids) == (Decimal(1400), Decimal(1700), [toll.id])
    assert outbound.planning_rates == rates


def test_invalid_and_incompatible_planning_rates():
    trip = requirements(CASES[0])
    with pytest.raises(ValidationError):
        rate("food", "per_meal", "Infinity", 100)
    with pytest.raises(ValidationError):
        rate("food", "per_meal", 200, 100)
    keys = planning_rate_keys(trip, GenerationRequest())
    food = rate("food", "per_traveller_day", 200, 400)
    incompatible = rate("outbound_intercity", "per_litre", 50, 100, fuel_type="diesel")
    assert compatible_planning_rates([food, food, incompatible], keys) == []
    assert compatible_planning_rates([food, incompatible], keys) == [food]


@pytest.mark.parametrize("label", ["per_litre", "Litre", "L"])
def test_fuel_canonical_subject_and_short_basis(label):
    text = "Today's petrol price in Jaipur is ₹113.19/L."
    doc = source("Fuel bulletin", text)
    entry = observation(text, claim="fuel_price", subject="Jaipur petrol", value="113.19",
                        unit=label, basis="/L", fuel_type="petrol")
    assert ground(entry, doc, text, ResearchKind.FUEL, (None, "Jaipur", None))[1].low == Decimal("113.19")
    diesel = text.replace("petrol", "diesel")
    assert ground(entry.model_copy(update={"anchor": diesel}), source("Fuel bulletin", diesel),
                  diesel, ResearchKind.FUEL, (None, "Jaipur", None)) is None

def test_confirmed_amount_replaces_fallback_and_snapshot_defaults_are_additive():
    from uuid import UUID
    from src.schemas.itinerary import Budget, GenerationResult
    from src.schemas.trip import ConfirmedTripRequirements

    trip = requirements(CASES[0])
    raw = trip.model_dump(by_alias=True)
    raw["confirmed_expenses"] = [{
        "id": UUID(int=9), "component": "food", "category": "food", "amount": "950", "coverage": "full",
    }]
    rates = [rate("food", "per_traveller_day", 250, 400)]
    budget = calculate_budget(ConfirmedTripRequirements.model_validate(raw), ResearchResult(),
                              GenerationRequest(), planning_rates=rates)
    food = expense(budget, "food")
    assert food.low == 950 and food.provenance == "user_confirmed" and not food.planning_rates

    legacy = budget.model_dump(exclude={"contains_ai_estimates", "assessment_basis"})
    for item in legacy["expenses"]:
        item.pop("provenance")
        item.pop("planning_rates")
    assert Budget.model_validate(legacy).assessment_basis == "legacy_unclassified"
    assert GenerationResult.model_validate({"status": "generation_failed"}).price_basis is None
