"""Controlled source-to-rate and independent estimation regressions; no live APIs."""

from datetime import UTC, datetime
from decimal import Decimal
from unittest import TestCase

from src.planning.budget import calculate_budget, compatible_planning_rates, estimate_missing_rates, planning_rate_keys, PlanningEstimates
from src.planning.schedule import Composition, propose
from src.research.evidence import PublicDocument, Rejection, ResearchKind, Source
from src.research.executor import ResearchResult
from src.research.interpretation import Observation, SelectedFact, assess_observation, assess_selection
from src.schemas.itinerary import Attraction, Candidates, GenerationRequest, PlanningRate
from src.schemas.trip import ConfirmedTripRequirements
from src.tools.providers import Operation, Providers, structured_reservation


def document(text, title="Jaipur petrol today"):
    return PublicDocument(title=title, text=text, source=Source(
        id="fixture", url="https://example.org/price-guide", provider=Operation.TAVILY,
        source_type="guide", retrieved_at=datetime.now(UTC), attribution="Synthetic source",
    ))


def trip(mode="train"):
    transport = {"return_required": True, "intercity": {"outbound": {"mode": mode}, "return": {"mode": mode}},
                 "local_modes": ["public_transport"]}
    if mode == "own_car":
        transport["vehicle"] = {"fuel_type": "petrol", "mileage_km_per_litre": "15", "use_locally": False}
    return ConfirmedTripRequirements.model_validate({
        "origin": "Delhi, India", "destination": "Jaipur, Rajasthan", "duration_days": 4, "travellers": 2,
        "travel_dates": {"precision": "exact", "start_date": "2027-02-10"},
        "budget": {"amount": "30000"}, "transport": transport, "existing_bookings": [],
        "accommodation": {"category": "budget", "room_type": "private", "room_count": 1, "stay_nights": 3},
    })


class SimplifiedGrounding(TestCase):
    def test_source_unit_not_model_copied_basis(self):
        for label, basis, text in (
            ("L", "/L", "Today's petrol price in Jaipur is ₹113.19/L."),
            ("Litre", "Litre", "Today's petrol price in Jaipur is ₹113.19/L."),
            ("per_litre", "a litre", "Today Jaipur petrol costs ₹113.19 a litre."),
        ):
            with self.subTest(label=label, basis=basis):
                item = Observation(ref="1", claim="fuel_price", subject="petrol",
                                   anchor=text, value="113.19", basis=basis, unit=label,
                                   context_anchor="not copied correctly")
                result = assess_observation(item, document(text), text, ResearchKind.FUEL,
                                            (None, "Jaipur", None))
                self.assertNotIsInstance(result, Rejection)
                self.assertEqual(result[1].low, Decimal("113.19"))
                self.assertTrue(result[1].calculation_ready)

    def test_reject_container_total_negation_and_wrong_fuel(self):
        for text in (
            "Jaipur petrol today: 5 L bottle costs ₹113.19.",
            "Jaipur petrol today does not cost ₹113.19/L.",
            "Jaipur diesel today costs ₹113.19/L.",
        ):
            with self.subTest(text=text):
                item = SelectedFact(ref="1", claim="fuel_price", subject="petrol", value="113.19", unit="per_litre")
                self.assertIsInstance(assess_selection(item, document(text), text, ResearchKind.FUEL,
                                                        (None, "Jaipur", None)), Rejection)

    def test_table_price_selected_without_model_quote(self):
        text = ("| Class | Fare per passenger |\n| --- | --- |\n"
                "| AC Chair Car | INR 700 |\n| Executive Chair Car | INR 1500 |")
        doc = document(text, "Delhi to Jaipur train fare")
        item = SelectedFact(ref="1", claim="intercity_price", subject="AC Chair Car",
                            value="700", unit="per_traveller_direction")
        result = assess_selection(item, doc, text, ResearchKind.OUTBOUND, ("Delhi", "Jaipur", "train"))
        self.assertNotIsInstance(result, Rejection)
        self.assertEqual(result[1].low, Decimal(700))
        self.assertEqual(result[1].applicability.service_class, "ac chair car")
        self.assertIn("INR 700", result[1].span)
        for value in ("1500", "9999"):
            self.assertIsInstance(assess_selection(item.model_copy(update={"value": value}), doc, text,
                                                  ResearchKind.OUTBOUND, ("Delhi", "Jaipur", "train")), Rejection)
        self.assertIsInstance(assess_selection(item, doc, text, ResearchKind.RETURN,
                                              ("Jaipur", "Delhi", "train")), Rejection)

    def test_food_price_not_transport_price(self):
        text = "Jaipur local transport costs INR 200-400 per person per day."
        item = SelectedFact(ref="1", claim="food_price", subject="food",
                            value="200-400", unit="per_traveller_day")
        self.assertIsInstance(assess_selection(item, document(text, "Jaipur travel budget"), text,
                                              ResearchKind.FOOD, (None, "Jaipur", None)), Rejection)

    def test_model_cannot_turn_property_rate_into_category(self):
        text = "Hotel Example costs INR 4200 per room per night."
        item = SelectedFact(ref="1", claim="accommodation_price", subject="Budget hotels",
                            value="4200", unit="per_room_night")
        self.assertIsInstance(assess_selection(item, document(text, "Jaipur budget hotels"), text,
                                              ResearchKind.ACCOMMODATION, (None, "Jaipur", None)), Rejection)


class CompactProvider(Providers):
    """Scripted replies; assert payloads fit real local reservation rules."""

    def __init__(self):
        self.calls = []

    def structured_headroom(self):
        return 6500

    def structured(self, schema, system, payload, *, max_tokens):
        reserved = structured_reservation(schema, system, payload, max_tokens)
        assert reserved <= self.structured_headroom()
        self.calls.append(schema.__name__)
        if schema is Composition:
            assert "requested_rates" not in payload
            assert "pricing_context" not in payload
            return Composition(days=[[], ["1"], ["2"], []], accommodation_id=None)
        assert schema is PlanningEstimates
        assert "budget" not in payload and "attractions" not in payload
        values = {"per_room_night": (1000, 1500), "per_traveller_day": (200, 400),
                  "per_traveller_direction": (500, 750), "per_ride": (10, 30)}
        return PlanningEstimates(rates=[{"id": item["id"], "low": values[item["unit"]][0],
                                         "high": values[item["unit"]][1]}
                                        for item in payload["requested_rates"]])


class IndependentBudget(TestCase):
    def test_five_missing_rates_do_not_compete_with_attraction_payload(self):
        requirements = trip()
        request = GenerationRequest(local_public_transport_service="metro", local_rides_per_traveller_per_day=2)
        research = ResearchResult()
        initial = calculate_budget(requirements, research, request)
        candidates = Candidates(attractions=[
            Attraction(id=str(i), name=f"Example attraction {i}", point=(75.8, 26.9),
                       description="A large historic garden with several walking paths and open views." * 2)
            for i in range(15)
        ], accommodation=[])
        provider = CompactProvider()
        propose(provider, requirements, candidates, research=research, budget=initial, request=request)
        rates = estimate_missing_rates(provider, requirements, request, initial, research)
        self.assertEqual(provider.calls, ["Composition", "PlanningEstimates"])
        self.assertEqual(len(rates), 5)
        result = calculate_budget(requirements, research, request, planning_rates=rates)
        self.assertTrue(result.complete)
        self.assertEqual(result.assessment_basis, "indicative_ai")
        self.assertEqual((result.known_low, result.known_high), (Decimal(6760), Decimal(11180)))
        self.assertTrue(all(not expense.evidence_ids for expense in result.expenses))

    def test_public_transport_without_ride_count_has_daily_fallback(self):
        requirements = trip()
        request = GenerationRequest()
        research = ResearchResult()
        provider = CompactProvider()
        rates = estimate_missing_rates(provider, requirements, request,
                                       calculate_budget(requirements, research, request), research)
        result = calculate_budget(requirements, research, request, planning_rates=rates)
        local = next(expense for expense in result.expenses if expense.component == "local_transport")
        self.assertEqual(local.provenance, "ai_estimate")
        self.assertEqual(local.low, Decimal(1600))

    def test_reject_implausible_model_fuel_range(self):
        requirements = trip("own_car")
        rate = PlanningRate(component="outbound_intercity", unit="per_litre", low=3800,
                            high=4400, currency="INR", fuel_type="petrol", assumption="Indicative rate")
        self.assertEqual(compatible_planning_rates([rate], planning_rate_keys(requirements, GenerationRequest())), [])


class FinalUsability(TestCase):
    def test_unspecified_room_count_and_mixed_modes_have_budget_fallback(self):
        requirements = trip()
        requirements = requirements.model_copy(update={
            "accommodation": None,
            "transport": requirements.transport.model_copy(update={"local_modes": ["public_transport", "auto_rickshaw"]}),
        })
        request = GenerationRequest()
        research = ResearchResult()
        initial = calculate_budget(requirements, research, request)
        rates = estimate_missing_rates(CompactProvider(), requirements, request, initial, research)
        result = calculate_budget(requirements, research, request, planning_rates=rates)
        self.assertTrue(result.complete)
        stay = next(expense for expense in result.expenses if expense.component == "accommodation")
        local = next(expense for expense in result.expenses if expense.component == "local_transport")
        self.assertEqual((stay.low, stay.high), (Decimal(3000), Decimal(4500)))
        self.assertEqual((local.low, local.high), (Decimal(1600), Decimal(3200)))
        self.assertEqual(stay.provenance, "ai_estimate")
        self.assertTrue(any("Assumed 1 private room" in note for note in stay.assumptions))
        self.assertTrue(any("Combined daily" in note for note in local.assumptions))

    def test_missing_outbound_and_past_date_are_actionable(self):
        from datetime import date
        from src.schemas.trip import planning_review_fields, clarification_questions
        raw = trip().model_dump(by_alias=True)
        raw["transport"]["intercity"]["outbound"] = None
        req = ConfirmedTripRequirements.model_validate(raw)
        self.assertIn("transport.intercity.outbound.mode", planning_review_fields(req, today=date(2027, 1, 1)))
        self.assertIn("travel_dates", planning_review_fields(req, today=date(2027, 2, 11)))
        self.assertEqual(clarification_questions(["transport.return_required"]),
                         "Will you need a return journey, or is this a one-way trip?")

    def test_flight_time_estimate_requires_geography_and_has_distinct_basis(self):
        from src.planning.schedule import _journeys
        from src.research.geography import DestinationContext, DestinationResolution
        origin = DestinationContext(city="Delhi", region="Delhi", centroid=(77.2, 28.6),
                                    bounds=(77, 28, 78, 29))
        destination = DestinationContext(city="Goa", region="Goa", centroid=(74.1, 15.4),
                                         bounds=(74, 15, 75, 16))
        req = trip("flight")
        context = ResearchResult(destination_context=destination,
                                 origin_resolution=DestinationResolution(status="verified", candidates=[origin]))
        self.assertEqual(_journeys(req, ResearchResult())[0].estimated_minutes, None)
        journey = _journeys(req, context)[0]
        self.assertEqual(journey.duration_basis, "approximate_flight")
        self.assertGreater(journey.estimated_minutes, 60)
        self.assertIsNone(journey.departs_at)
        self.assertEqual(journey.evidence_ids, [])


class FinalProductPolish(TestCase):
    def test_sightseeing_windows_are_optional_editable_and_respect_bookings(self):
        from src.planning.schedule import _window
        from src.schemas.itinerary import Journey
        from src.schemas.trip import TripDraftUpdate, apply_trip_requirements_patch
        from datetime import datetime, timedelta, timezone
        req = trip("flight")
        journeys = [Journey(direction="outbound", mode="flight"), Journey(direction="return", mode="flight")]
        self.assertEqual(_window(req, 1, journeys), (840, 1080))
        self.assertEqual(_window(req, 4, journeys), (540, 780))
        patch = TripDraftUpdate.model_validate({"requirements": {"preferences": {
            "arrival_day_start_minute": 630, "departure_day_end_minute": 960,
        }}})
        updated = apply_trip_requirements_patch(req, patch)
        # ConfirmedTripRequirements is a strict subclass; reconstruct from the draft merge.
        req = ConfirmedTripRequirements.model_validate(updated.model_dump(by_alias=True))
        self.assertEqual(_window(req, 1, journeys), (630, 1080))
        self.assertEqual(_window(req, 4, journeys), (540, 960))
        ist = timezone(timedelta(hours=5, minutes=30))
        fixed = [Journey(direction="outbound", mode="flight", arrives_at=datetime(2027, 2, 10, 12, 0, tzinfo=ist)),
                 Journey(direction="return", mode="flight", departs_at=datetime(2027, 2, 13, 15, 0, tzinfo=ist))]
        self.assertEqual(_window(req, 1, fixed), (780, 1080))
        self.assertEqual(_window(req, 4, fixed), (540, 720))

    def test_sparse_hotel_results_expand_once_and_allow_parent_municipality(self):
        from src.research.executor import ResearchExecutor
        from src.research.geography import DestinationContext, inside
        from src.tools.providers import PlacesResponse
        context = DestinationContext(city="Sample Town", region="Karnataka", county="Sample District",
                                     centroid=(74.8, 13.35), bounds=(74.55, 13.10, 75.05, 13.60))
        def feature(name, id_, point, state="Karnataka", county="Sample District"):
            return {"geometry": {"type": "Point", "coordinates": list(point)}, "properties": {
                "name": name, "place_id": id_, "city": "Parent Municipality", "county": county,
                "country_code": "in", "state": state, "categories": ["accommodation.hotel"],
            }}
        rows = [feature("Central Sample Hotel", "near", (74.82, 13.35)),
                feature("Wider Sample Hotel", "wide", (74.95, 13.35)),
                feature("Wrong State Hotel", "wrong", (74.81, 13.35), state="Goa"),
                feature("Far Outside Hotel", "far", (75.3, 13.35))]
        class Provider:
            def __init__(self): self.calls = []
            def places(self, bounds, *, accommodation=False):
                self.calls.append(bounds)
                return PlacesResponse.model_validate({"features": [row for row in rows
                    if inside(tuple(row["geometry"]["coordinates"]), bounds)]})
        provider = Provider()
        worker = ResearchExecutor(provider, None)
        page = worker.accommodation_page(context, trip())
        self.assertEqual([item.provider_id for item in page.candidates], ["near", "wide"])
        self.assertEqual(len(provider.calls), 2)
        provider.calls.clear()
        follow_up = worker.accommodation_page(context, trip(), previous=page.candidates, wider=True)
        self.assertEqual(len(provider.calls), 1)
        self.assertEqual(follow_up.candidates, [])
        self.assertIn("no_new_accommodation_candidates", follow_up.gaps)
        rows.clear()
        provider.calls.clear()
        empty = worker.accommodation_page(context, trip())
        self.assertEqual(empty.candidates, [])
        self.assertEqual(len(provider.calls), 2)
        rows.extend(feature(f"Sample Nearby Hotel {i}", str(i), (74.81 + i * .01, 13.35))
                    for i in range(3))
        provider.calls.clear()
        sufficient = worker.accommodation_page(context, trip())
        self.assertEqual(len(sufficient.candidates), 3)
        self.assertEqual(len(provider.calls), 1)


    def test_late_arrival_does_not_force_lunch_and_last_day_can_continue_after_noon(self):
        from src.planning.schedule import schedule
        from src.research.geography import DestinationContext
        req = trip().model_copy(update={"duration_days": 2})
        req = req.model_copy(update={
            "preferences": req.preferences.model_copy(update={"departure_day_end_minute": 1020}),
            "transport": req.transport.model_copy(update={"local_modes": []}),
            "accommodation": req.accommodation.model_copy(update={"stay_nights": 1}),
        })
        research = ResearchResult(destination_context=DestinationContext(city="Jaipur", region="Rajasthan",
            centroid=(75.8, 26.9), bounds=(75.55, 26.65, 76.05, 27.15)))
        candidates = Candidates(attractions=[
            Attraction(id="first", name="Example Garden", point=(75.8, 26.9), visit_minutes=60),
            Attraction(id="second", name="Example Museum", point=(75.81, 26.91), visit_minutes=90,
                       opens_minute=840, closes_minute=1020),
        ], accommodation=[])
        result = schedule(req, research, candidates, Composition(days=[["1"], ["2"]], accommodation_id=None),
                          None, calculate_budget(req, research, GenerationRequest()), fixed_assignments=True)
        self.assertFalse(any(item.kind == "meal" for item in result.days[0].activities))
        self.assertEqual(next(item for item in result.days[0].activities if item.kind == "visit").start_minute, 840)
        visit = next(item for item in result.days[1].activities if item.kind == "visit")
        self.assertGreaterEqual(visit.start_minute, 840)
        self.assertLessEqual(visit.end_minute, 1020)
        self.assertEqual(result.days[1].activities[-1].end_minute, 1020)
