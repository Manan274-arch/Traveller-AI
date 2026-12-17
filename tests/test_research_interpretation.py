from datetime import UTC, datetime
from decimal import Decimal

import pytest

from src.planning.budget import calculate_budget
from src.planning.schedule import _journeys
from src.research.evidence import EvidencePool, PublicDocument, ResearchKind, Source
from src.research.executor import IntercityEvidence, ResearchCategories, ResearchResult
from src.research.interpretation import Observation, SelectedFact, ground
from src.schemas.itinerary import GenerationRequest
from src.tools.providers import Operation
from test_product_recovery import CASES, requirements


def source(title, text):
    return PublicDocument(source=Source(
        id="public-source", url="https://example.org/route", provider=Operation.TAVILY,
        source_type="operator", retrieved_at=datetime.now(UTC), attribution="Fixture source",
    ), text=text, title=title)


FAMILY_RAIL = "Delhi to Jaipur train tickets cost INR 250-600 for a family."
REVERSE_RAIL = "Jaipur to Delhi train tickets cost INR 250-600 per ticket."
TABLE = ("| Class | Journey time | Fare per passenger |\n"
         "| --- | --- | --- |\n"
         "| AC Chair Car | 4 hours 15 minutes | INR 700 |\n"
         "| Executive Chair Car | 4 hours 15 minutes | INR 1500 |")


def observation(anchor, **kwargs):
    return Observation(**{"ref": "1", "claim": "intercity_price", "subject": "AC Chair Car",
                          "anchor": anchor, "value": "INR 700", "basis": "per passenger",
                          "unit": "per_traveller_direction", **kwargs})


def test_semantic_three_column_fare_reaches_directional_budget():
    trip = requirements(CASES[0])
    title = f"{trip.origin} to {trip.destination} train fares"
    doc = source(title, TABLE)
    fare_anchor = "\n".join(TABLE.splitlines()[:3])
    pair = ground(observation(fare_anchor), doc, TABLE, ResearchKind.OUTBOUND,
                  (trip.origin, trip.destination, "train"))
    assert pair
    entity, fare = pair
    assert fare.calculation_ready and fare.low == Decimal(700)
    assert fare.applicability.service_class == "ac chair car"
    research = ResearchResult(
        evidence=EvidencePool(sources=[doc.source], entities=[entity], evidence=[fare]),
        categories=ResearchCategories(intercity={ResearchKind.OUTBOUND: IntercityEvidence(fares=[fare])}),
    )
    budget = calculate_budget(trip, research, GenerationRequest())
    outbound = next(item for item in budget.expenses if item.component == "outbound_intercity")
    returning = next(item for item in budget.expenses if item.component == "return_intercity")
    assert (outbound.low, outbound.high, outbound.evidence_ids) == (Decimal(1400), Decimal(1400), [fare.id])
    assert returning.status == "unknown"


@pytest.mark.parametrize(("text", "override"), [
    (FAMILY_RAIL, {"subject": "tickets", "value": "INR 250-600", "basis": "for a family"}),
    (REVERSE_RAIL, {"subject": "tickets", "value": "INR 250-600", "basis": "per ticket", "unit": "per_ticket_direction"}),
    ("Delhi to Jaipur train tickets cost INR 7000 per passenger.", {"subject": "tickets"}),
    ("Delhi to Jaipur train tickets cost INR 700 per passenger for a group minimum of six.", {"subject": "tickets"}),
    (TABLE, {"value": "INR 1500"}),
])
def test_reject_incorrect_subject_amount_direction_unit_or_conditions(text, override):
    doc = source("Delhi to Jaipur train fares", text)
    assert ground(observation(text, **override), doc, text, ResearchKind.OUTBOUND,
                  ("Delhi", "Jaipur", "train")) is None


def test_journey_duration_reaches_journey_card_without_price():
    trip = requirements(CASES[0])
    text = f"The {trip.origin} to {trip.destination} train journey takes 4 hours 15 minutes."
    doc = source("Rail service", text)
    entity, service = ground(observation(text, claim="service", subject="train",
                                        value="4 hours 15 minutes", basis=None, unit=None),
                             doc, text, ResearchKind.OUTBOUND, (trip.origin, trip.destination, "train"))
    research = ResearchResult(
        evidence=EvidencePool(sources=[doc.source], entities=[entity], evidence=[service]),
        categories=ResearchCategories(intercity={ResearchKind.OUTBOUND: IntercityEvidence(services=[service])}),
    )
    assert [(item.estimated_minutes, item.evidence_ids) for item in _journeys(trip, research)] == [
        (255, [service.id]), (None, []),
    ]


def test_wrong_city_food_and_property_category_are_not_interchangeable():
    text = "Food in Delhi costs INR 200-400 per person per day."
    doc = source("Jaipur and Delhi food", text)
    assert ground(observation(text, claim="food_price", subject="Food", value="INR 200-400",
                              basis="per person per day", unit="per_traveller_day"),
                  doc, text, ResearchKind.FOOD, (None, "Jaipur", None)) is None
    text = "Example Hotel in Jaipur charges INR 4200 per room per night."
    doc = source("Example Hotel, Jaipur", text)
    _, rate = ground(observation(text, claim="accommodation_price", subject="Example Hotel",
                                 value="INR 4200", basis="per room per night", unit="per_room_night"),
                     doc, text, ResearchKind.ACCOMMODATION, (None, "Jaipur", None))
    assert rate.applicability.price_scope == "property"


def test_tax_exclusion_is_preserved_in_partial_budget():
    trip = requirements(CASES[0])
    text = f"{trip.origin} to {trip.destination} train tickets cost INR 700 per passenger plus tax."
    doc = source("Rail fare", text)
    entity, fare = ground(observation(text, subject="tickets"), doc, text, ResearchKind.OUTBOUND,
                          (trip.origin, trip.destination, "train"))
    assert fare.applicability.taxes_included is False
    result = ResearchResult(
        evidence=EvidencePool(sources=[doc.source], entities=[entity], evidence=[fare]),
        categories=ResearchCategories(intercity={ResearchKind.OUTBOUND: IntercityEvidence(fares=[fare])}),
    )
    expense = next(row for row in calculate_budget(trip, result, GenerationRequest()).expenses
                   if row.component == "outbound_intercity")
    assert expense.status == "partial"
    assert (expense.low, expense.high) == (Decimal(1400), Decimal(1400))
    assert any("Taxes excluded" in note for note in expense.missing_inputs)

def test_recent_fuel_and_one_way_toll_reach_group_budget_separately():
    from src.research.geography import RouteResult

    trip = requirements(CASES[3])
    fuel_text = f"{trip.destination} petrol today costs INR 113.19 per litre."
    fuel_doc = source("City fuel report", fuel_text)
    fuel_entity, fuel = ground(observation(fuel_text, claim="fuel_price", subject="petrol",
                                          value="113.19", basis="per litre", unit="per_litre"),
                               fuel_doc, fuel_text, ResearchKind.FUEL, (None, trip.destination, None))
    toll_text = (
        f"{trip.origin} to {trip.destination} total tolls for a car are INR 400–500 one way."
    )
    toll_doc = source("Route estimate", toll_text).model_copy(
        update={"source": source("Route estimate", toll_text).source.model_copy(update={"id": "toll-source"})}
    )
    toll_entity, toll = ground(observation(toll_text, claim="toll_price", subject="total tolls",
                                          value="400-500", basis="for a car", unit="per_vehicle_direction"),
                               toll_doc, toll_text, ResearchKind.TOLLS, (trip.origin, trip.destination, "own_car"))
    research = ResearchResult(evidence=EvidencePool(
        sources=[fuel_doc.source, toll_doc.source], entities=[fuel_entity, toll_entity], evidence=[fuel, toll],
    ))
    partial = calculate_budget(trip, research, GenerationRequest()).expenses[1]
    assert (partial.status, partial.low, partial.high) == ("partial", Decimal(400), Decimal(500))
    research.road_routes = {
        ResearchKind.OUTBOUND: RouteResult(status="verified_network", profile="driving-car", distance_m=150000),
    }
    budget = calculate_budget(trip, research, GenerationRequest())
    outbound, returning = budget.expenses[1:3]
    assert (outbound.low, outbound.high) == (Decimal("1531.90"), Decimal("1631.90"))
    assert set(outbound.evidence_ids) == {fuel.id, toll.id}
    assert any("travel date may differ" in note for note in outbound.assumptions)
    assert returning.low is None


def test_supported_undated_fuel_and_unspecified_meal_stay_in_evidence():
    fuel_text = "Jaipur petrol costs INR 113.19 per litre."
    doc = source("Fuel bulletin", fuel_text)
    _, fuel = ground(observation(fuel_text, claim="fuel_price", subject="petrol",
                                 value="113.19", basis="per litre", unit="per_litre"),
                     doc, fuel_text, ResearchKind.FUEL, (None, "Jaipur", None))
    assert fuel.low == Decimal("113.19") and not fuel.calculation_ready
    meal_text = "Jaipur vegetarian meals cost INR 180 per meal."
    doc = source("Dining guide", meal_text)
    _, meal = ground(observation(meal_text, claim="food_price", subject="vegetarian meals",
                                 value="180", basis="per meal", unit="per_meal"),
                     doc, meal_text, ResearchKind.FOOD, (None, "Jaipur", None))
    assert meal.low == Decimal(180) and not meal.calculation_ready


@pytest.mark.parametrize(("text", "updates", "reason"), [
    ("Delhi to Jaipur train tickets cost INR 700 per passenger.", {"anchor": "fabricated quote"}, "quote_not_found"),
    ("Delhi to Jaipur train tickets cost INR 700 per passenger.", {"subject": "hotel"}, "price_subject_not_supported"),
    ("Delhi to Jaipur train tickets cost INR 700 per passenger.", {"unit": "per_room_night"}, "unit_not_supported"),
    ("Delhi to Jaipur train tickets cost INR 7000 per passenger.", {}, "value_not_supported"),
    ("Jaipur to Delhi train tickets cost INR 700 per passenger.", {}, "route_not_supported"),
    ("Delhi to Jaipur train tickets cost INR 700 per passenger, valid until December.", {}, "date_applicability_uncertain"),
    ("Delhi to Jaipur train tickets cost INR 700 per passenger, taxes included but GST extra.", {}, "contradictory_evidence"),
])
def test_precise_semantic_rejection(text, updates, reason):
    from src.research.interpretation import assess_observation

    item = observation(text, subject="tickets").model_copy(update=updates)
    assert assess_observation(item, source("Rail report", text), text, ResearchKind.OUTBOUND,
                              ("Delhi", "Jaipur", "train")) == reason

def test_room_information_and_attraction_description_reach_product_without_prices_or_hours():
    from src.agent.itinerary_workflow import generate
    from src.tools.providers import SearchResponse
    from test_product_recovery import CITY, NAMES, ProductProviders
    from test_research_executor import MemoryCache

    class RoomProvider(ProductProviders):
        def search(self, query):
            if "hotel" in query.casefold():
                self.attempt(Operation.TAVILY, 10)
                return SearchResponse(results=[{
                    "url": "https://example.org/sample-hotel", "title": f"Sample Hotel, {CITY}",
                    "content": "Sample Hotel offers private rooms.",
                }])
            return super().search(query)

        def structured(self, schema, system, payload, **kwargs):
            result = super().structured(schema, system, payload, **kwargs)
            if schema.__name__ == "Interpretation":
                for ref, data in payload["sources"].items():
                    if "Sample Hotel offers private rooms." in data["text"]:
                        result.observations.append(SelectedFact(
                            ref=ref, claim="private_room", subject="Sample Hotel",
                            value=None, unit=None,
                        ))
            return result

    trip = requirements(CASES[0])
    result = generate(trip, GenerationRequest(), RoomProvider(CASES[0]), MemoryCache(), lambda item: item)
    plan = result.itinerary
    assert plan
    stay = next(item for item in plan.accommodation_alternatives if item.name == "Sample Hotel")
    assert "Private room reported" in stay.preference_evidence
    assert str(stay.suitability_url) == "https://example.org/sample-hotel"
    assert stay.indicative_room_low is None
    visit = next(activity.attraction for day in plan.days for activity in day.activities
                 if activity.attraction and activity.title == NAMES[0])
    assert "historic terraces" in visit.description
    assert visit.opens_minute is None
