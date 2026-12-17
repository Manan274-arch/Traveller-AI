from feasibility.research_interpretation import LegacyInterpretationExecutor
from datetime import date

import pytest

from src.research.evidence import ClaimType, PassageChoices, Rejection, ResearchKind
from src.research.executor import ResearchExecutor, ResearchTask, needs, validate_plan
from src.schemas.trip import ConfirmedTripRequirements
from src.tools.providers import (
    Operation, PlacesResponse, ProviderError, SearchResponse, WikiPage,
)


class MemoryCache:
    def __init__(self):
        self.data = {}
        self.destinations = {}

    def get(self, key):
        return self.data.get(key)

    def put(self, key, pool):
        self.data[key] = pool

    def get_destination(self, key):
        return self.destinations.get(key)

    def put_destination(self, key, context):
        self.destinations[key] = context


class FakeProviders:
    def __init__(self):
        self.queries = []
        self.model_calls = []
        self.geo_calls = 0

    def geocode(self, query, bounds=None):
        self.geo_calls += 1
        assert query == "Jaipur, India"
        return PlacesResponse.model_validate({"features": [{
            "geometry": {"type": "Point", "coordinates": [75.82, 26.92]},
            "properties": {"name": "Jaipur", "country_a": "IND", "region": "Rajasthan", "layer": "locality"},
        }]})

    def geoapify_geocode(self, query):
        pytest.fail("Geoapify must not be called for the already verified destination")

    def guide(self, title):
        return WikiPage(title=title, revid=1, text=(
            '<h2>See</h2><span class="listing-name">Amber Fort</span>'
            '<span class="listing-name">Hawa Mahal</span>'
            '<h2>Eat</h2><span class="listing-name">Unrelated Restaurant</span>'
        ))

    def places(self, bounds, *, accommodation=False):
        return PlacesResponse(features=[])

    def search(self, query):
        self.queries.append(query)
        if "food" in query:
            return SearchResponse(results=[{
                "url": "https://example.com/jaipur-food", "title": "Jaipur food",
                "content": "Jaipur food INR 200-400 per person per day.",
            }])
        raise ProviderError(Operation.TAVILY, "quota_exhausted")

    def structured(self, schema, system, payload, *, max_tokens):
        self.model_calls.append(schema)
        if schema.__name__ == "Interpretation":
            return schema(observations=[])
        pytest.fail("Unexpected semantic extraction")


@pytest.fixture
def requirements():
    return ConfirmedTripRequirements.model_validate({
        "origin": "Delhi", "destination": "Jaipur", "duration_days": 4, "travellers": 2,
        "budget": {"amount": "30000"}, "travel_dates": {"precision": "exact", "start_date": "2027-02-10"},
        "transport": {"return_required": False, "local_modes": ["walking"]},
        "existing_bookings": [], "accommodation": {"stay_nights": 0},
    })


def test_conditional_needs_and_weather_horizon(requirements):
    kinds = {task.kind for task in needs(requirements, weather_relevant=True, today=date(2027, 2, 1))}
    assert kinds == {ResearchKind.GEO, ResearchKind.DESTINATION, ResearchKind.ATTRACTIONS,
                     ResearchKind.OUTBOUND, ResearchKind.FOOD, ResearchKind.WEATHER}
    assert ResearchKind.WEATHER not in {
        task.kind for task in needs(requirements, weather_relevant=True, today=date(2027, 1, 1))
    }


def test_plan_validation_orders_dependencies_and_rejects_cycles():
    geo = ResearchTask(kind=ResearchKind.GEO, dependencies=())
    food = ResearchTask(kind=ResearchKind.FOOD)
    result = validate_plan([food, geo])
    assert result == [geo, food]
    with pytest.raises(ValueError, match="cyclic"):
        validate_plan([food, ResearchTask(kind=ResearchKind.GEO, dependencies=(food.kind,))])


def test_full_plan_includes_all_nine_tasks(requirements):
    raw = requirements.model_dump(by_alias=True)
    raw["transport"].update(return_required=True, local_modes=["public_transport"])
    raw["accommodation"].update(stay_nights=3, room_count=1)
    trip = ConfirmedTripRequirements.model_validate(raw)
    tasks = needs(trip, weather_relevant=True, today=date(2027, 2, 1))
    assert {task.kind for task in validate_plan(tasks)} == set(ResearchKind) - {ResearchKind.FUEL, ResearchKind.TOLLS}


def test_executor_uses_cache_and_bounds_gap_research(requirements, monkeypatch):
    # This test isolates task execution; separate geography fixtures cover actual location matching.
    from src.research import executor
    from src.research.geography import LocationResult

    monkeypatch.setattr(executor, "locate", lambda *_: LocationResult(status="unresolved"))
    providers = FakeProviders()
    cache = MemoryCache()
    researcher = ResearchExecutor(providers, cache)
    result = researcher.execute(requirements, today=date(2027, 1, 1))
    assert result.coverage[ResearchKind.FOOD]
    assert not result.coverage[ResearchKind.OUTBOUND]
    assert any(gap.reason == "quota_exhausted" for gap in result.gaps)
    assert {item.name for item in result.evidence.entities} == {"Jaipur", "Amber Fort", "Hawa Mahal"}
    assert len(providers.queries) == len(set(providers.queries)) == 3
    assert [schema.__name__ for schema in providers.model_calls] == ["Interpretation"]
    assert sum(item.claim == "food_price" for item in result.evidence.evidence) == 1
    providers.queries.clear()
    again = researcher.execute(requirements, today=date(2027, 1, 1))
    assert again.coverage[ResearchKind.FOOD]
    assert all("food" not in query for query in providers.queries)
    assert providers.geo_calls == 1


def test_executor_rejects_private_address_before_provider_io(requirements):
    providers = FakeProviders()
    result = ResearchExecutor(providers, MemoryCache()).execute(
        requirements.model_copy(update={"origin": "12 Private Street, Delhi"})
    )
    assert result.gaps[0].reason == "public_city_name_required"
    assert providers.geo_calls == 0


def test_qualified_destination_is_valid_for_geography_but_keeps_route_city_name(requirements):
    from src.research.executor import public_city_name, public_query
    from src.research.geography import DestinationContext

    raw = requirements.model_dump(by_alias=True)
    raw["destination"] = "Example Village, Karnataka"
    raw["transport"]["intercity"] = {"outbound": {"mode": "bus"}}
    trip = ConfirmedTripRequirements.model_validate(raw)
    context = DestinationContext(city="Example Village", region="Karnataka", centroid=(75, 15),
                                 bounds=(74.75, 14.75, 75.25, 15.25))
    assert public_city_name(trip.destination)
    assert not public_city_name("14 Private Lane, Example Village")
    assert not public_city_name("Example Village, Karnataka, India")
    assert public_query(trip, context, ResearchKind.OUTBOUND) == "Delhi to Example Village bus fare per passenger"


def test_ambiguous_destination_serializes_candidates_and_stops_research(requirements):
    class AmbiguousGeocoder(FakeProviders):
        def geocode(self, query, bounds=None):
            assert query == "Example Town, India"
            return PlacesResponse.model_validate({"features": [{
                "geometry": {"type": "Point", "coordinates": point},
                "properties": {"name": "Example Town", "country_code": "in", "state": state,
                               "county": county, "layer": "locality"},
            } for state, county, point in [
                ("Karnataka", "Example District", (75, 15)),
                ("Karnataka", "Example District", (75.001, 15)),
                ("West Bengal", "Other District", (88, 24)),
            ]]})

        def search(self, query):
            pytest.fail("Ambiguous destinations must stop research")

        def guide(self, title):
            pytest.fail("Ambiguous destinations must stop discovery")

    cache = MemoryCache()
    trip = requirements.model_copy(update={"destination": "Example Town"})
    result = ResearchExecutor(AmbiguousGeocoder(), cache).execute(trip)
    payload = result.model_dump(mode="json")
    resolution = payload["destination_resolution"]
    assert resolution["status"] == "ambiguous"
    assert [(c["city"], c["region"], c["county"], c["centroid"]) for c in resolution["candidates"]] == [
        ("Example Town", "Karnataka", "Example District", [75, 15]),
        ("Example Town", "West Bengal", "Other District", [88, 24]),
    ]
    assert payload["destination_context"] is None
    assert payload["gaps"][0]["reason"] == "ambiguous_destination"
    assert not result.itinerary_ready
    assert not cache.destinations


def test_empty_food_search_preserves_unknown_and_prioritises_sights(requirements, monkeypatch):
    from src.research import executor as module
    from src.research.geography import LocationResult

    class EmptyFirst(FakeProviders):
        def search(self, query):
            if query == "Jaipur food cost per person per day":
                self.queries.append(query)
                return SearchResponse(results=[])
            return super().search(query)

    monkeypatch.setattr(module, "locate", lambda *_: LocationResult(status="unresolved"))
    providers = EmptyFirst()
    result = ResearchExecutor(providers, MemoryCache()).execute(requirements)
    assert [query for query in providers.queries if "food" in query] == [
        "Jaipur food cost per person per day",
    ]
    assert any("nearby" in query for query in providers.queries)
    assert not result.categories.food
    assert not result.categories.intercity[ResearchKind.OUTBOUND].fares


# Synthetic, explicitly annotated evidence used for paired baseline/revised replay.
PASSAGE_CASES = [
    ("room", "accommodation", "private_room", "Sample Inn", "Sample Inn", "Sample Inn in Jaipur offers private rooms.", "", True),
    ("alias", "attractions", "attraction", "Amber Fort", "Amber Fort",
     "Visit Amer Palace, also known as Amber Fort, in Jaipur.", "", True),
    ("wrong city", "attractions", "attraction", "Amber Fort", "Amber Fort", "Visit Amer Palace in Delhi.", "", False),
    ("scope", "food", "food_price", "Jaipur", None, "Food costs INR 200-400 per person per day.", "", True),
    ("late food", "food", "food_price", "Jaipur", None, "Jaipur food costs INR 200-400 per person per day.", "", True),
    ("category", "accommodation", "accommodation_price", "budget hotels", None,
     "Jaipur budget hotels cost INR 1200-1800 per room per night.", "", True),
    ("property rate", "accommodation", "accommodation_price", "Sample Inn", None,
     "Jaipur budget hotel Sample Inn charges INR 1200-1800 per room per night.", "", False),
    ("direction heading", "outbound", "intercity_price", "Jaipur", None,
     "Train fares INR 250-600 per person.", "Delhi to Jaipur train", True),
    ("reverse", "outbound", "intercity_price", "Jaipur", None,
     "Jaipur to Delhi train fares INR 250-600 per person.", "Delhi to Jaipur train", False),
    ("ambiguous unit", "food", "food_price", "Jaipur", None, "Jaipur food costs INR 200-400 per day.", "", False),
    ("generic portal", "outbound", "booking", "Jaipur", None, "Delhi to Jaipur train ticket booking.", "", False),
    ("route booking", "outbound", "booking", "Jaipur", None, "Delhi to Jaipur train ticket booking.", "", True),
    ("private room negated", "accommodation", "private_room", "Sample Inn", "Sample Inn",
     "Sample Inn in Jaipur offers no private rooms.", "", False),
]


def case_source(label, heading, body):
    title, url = "Jaipur travel guide", "https://example.com/guide"
    if label == "wrong city":
        title = "Delhi travel guide"
    if label == "alias":
        title = "Amber Fort"
    if label == "generic portal":
        url = "https://www.irctc.co.in/nget/train-search"
    if label == "route booking":
        url = "https://www.ixigo.com/trains/delhi-to-jaipur"
    prefix = "Unrelated information for visitors.\n" * 18 if label == "late food" else ""
    if heading:
        prefix += f"## {heading}\n"
    return title, url, prefix + body


@pytest.mark.parametrize("label,kind,claim,old_entity,entity,body,heading,supported", PASSAGE_CASES,
                         ids=[case[0] for case in PASSAGE_CASES])
def test_annotated_passage_cases(label, kind, claim, old_entity, entity, body, heading, supported):
    from pydantic import HttpUrl
    from src.research.evidence import ClaimType, source_passages

    executor = ResearchExecutor(FakeProviders(), MemoryCache())
    title, url, content = case_source(label, heading, body)
    doc = executor._document(HttpUrl(url), Operation.TAVILY, title, content)
    task = ResearchKind(kind)
    scope = ("Delhi", "Jaipur", "train") if kind == "outbound" else (None, "Jaipur", None)
    passages = source_passages(doc)
    passage = next(item for item in passages if item.text == body)
    assert passage.heading == heading
    assert passage.id == next(item.id for item in source_passages(doc) if item.text == body)
    if supported and claim != "private_room":
        assert passage in [item[0] for item in executor._passages([doc], task, scope)]
    decision = executor._interpret(passage, ClaimType(claim), entity, task, scope)
    assert (not isinstance(decision, Rejection)) == supported
    if supported:
        assert decision[1].span == body


def test_extract_replaces_gap_search_only_for_relevant_insufficient_snippets():
    from pydantic import HttpUrl
    from src.research.evidence import ClaimType
    from src.tools.providers import ExtractResponse

    class ExtractProvider(FakeProviders):
        def extract(self, urls):
            self.queries.append(tuple(str(url) for url in urls))
            return ExtractResponse(results=[
                {"url": urls[0], "raw_content": "## Jaipur food budget\nFood costs INR 200-400 per person per day."},
                {"url": "https://unexpected.example/guide", "raw_content": "Unrelated reply."},
            ])

    providers = ExtractProvider()
    executor = ResearchExecutor(providers, MemoryCache())
    doc = executor._document(HttpUrl("https://example.com/jaipur-food"), Operation.TAVILY,
                             "Jaipur food budget", "Find meal planning tips." * 10)
    scope = (None, "Jaipur", None)
    attempted = set()
    missing = {ClaimType.FOOD_PRICE}
    enriched = executor._enrich_or_search("Jaipur food", ResearchKind.FOOD, scope, missing, [doc], attempted)
    assert len(enriched) == 1
    assert any(evidence.claim == ClaimType.FOOD_PRICE
               for _, matches, _ in executor._passages(enriched, ResearchKind.FOOD, scope)
               for _, evidence in matches)
    executor._enrich_or_search("Jaipur food", ResearchKind.FOOD, scope, missing, enriched, attempted)
    assert providers.queries == [("https://example.com/jaipur-food",), "Jaipur food"]


@pytest.mark.parametrize("kind,claim,title,url,text,expected", [
    ("food", "food_price", "Jaipur trip cost", "https://www.raahexperiences.in/journal/jaipur-trip-cost",
     "\u20b91,500\u2013\u20b92,500 | [...] ## Daily Food & Local Expenses - Street food and small dhabas: "
     "\u20b9100\u2013\u20b9150 per meal, \u20b9200\u2013\u20b9400 per person per day across all three meals - "
     "Sit-down caf\u00e9s and family restaurants: \u20b9300\u2013\u20b9500 per meal", (200, 400, "per_traveller_day")),
    ("accommodation", "accommodation_price", "Hotel room booking in Jaipur",
     "https://shivanshtraventure.com/blog/hotel-room-booking-jaipur",
     "Indicative rates for a double room, before taxes and seasonal surcharges, are roughly "
     "\u20b91,000 to \u20b92,500 a night for a budget hotel or guesthouse", (1000, 2500, "per_room_night")),
    ("outbound", "intercity_price", "Delhi to Jaipur by train", "https://www.rome2rio.com/s/Delhi/Jaipur",
     "Indian Railways operates a train from Delhi to Jaipur every 4 hours. "
     "Tickets cost \u20b9230\u20131,700 and the journey takes 5h.", (230, 1700, "per_ticket_direction")),
    ("local", "local_price", "Jaipur one-day budget", "https://example.com/jaipur",
     "## Jaipur one-day budget\n| Category | Cost per person | Notes |\n"
     "| --- | --- | --- |\n| Transport | INR 100-200 | Metro and bus |", (100, 200, "per_traveller_day")),
])
def test_deterministic_recovery_preserves_units_and_context(requirements, kind, claim, title, url, text, expected):
    from pydantic import HttpUrl

    class NoModel(FakeProviders):
        def structured(self, *args, **kwargs):
            pytest.fail("Supported price evidence must not depend on Groq")

    raw = requirements.model_dump(by_alias=True)
    raw["transport"]["intercity"] = {"outbound": {"mode": "train"}}
    trip = ConfirmedTripRequirements.model_validate(raw)
    worker = LegacyInterpretationExecutor(NoModel(), MemoryCache())
    task = ResearchKind(kind)
    doc = worker._document(HttpUrl(url), Operation.TAVILY, title, text)
    decisions = []
    pools = worker._extract_batch({task: [doc]}, trip, worker._destination("Jaipur"), decisions)
    evidence = next(item for item in pools[task].evidence if item.claim == claim)
    assert (evidence.low, evidence.high, evidence.unit) == expected
    assert all(item.method == "deterministic" for item in decisions)
    if kind == "outbound":
        assert "Delhi to Jaipur" in evidence.applicability.condition
        assert "per traveller" not in evidence.applicability.condition


def test_geoapify_accommodation_pages_deduplicate_and_preserve_unknown_requirements(requirements):
    class PropertyProvider(FakeProviders):
        def places(self, bounds, *, accommodation=False):
            assert accommodation
            self.queries.append("Places")
            names = ["Jaipur", "Sample Inn", "Sample Inn", "Second Inn", "Third Inn", "Fourth Inn",
                     "Fifth Inn", "Sixth Inn", "Wrong City Inn"]
            return PlacesResponse.model_validate({"features": [{
                "geometry": {"type": "Point", "coordinates": [75.82, 26.92]},
                "properties": {"name": name, "place_id": str(i), "city": "Delhi" if i == 8 else "Jaipur",
                               "country_code": "in", "state": "Delhi" if i == 8 else "Rajasthan", "categories": ["accommodation.hotel"]},
            } for i, name in enumerate(names)]})

    provider = PropertyProvider()
    executor = ResearchExecutor(provider, MemoryCache())
    context = executor._destination("Jaipur")
    trip = requirements.model_copy(update={"hard_constraints": ["Step-free entrance"]})
    first = executor.accommodation_page(context, trip)
    assert len(first.candidates) == 5
    assert first.candidates[0].name == "Sample Inn"
    assert first.candidates[0].hard_requirements == {"Step-free entrance": "unverified"}
    second = executor.accommodation_page(context, trip, previous=first.candidates, remaining=first.remaining)
    assert [item.name for item in second.candidates] == ["Sixth Inn"]
    assert provider.queries == ["Places"]


def test_vehicle_package_keeps_price_hours_and_distance():
    from pydantic import HttpUrl
    from src.research.evidence import ClaimType, source_passages

    worker = ResearchExecutor(FakeProviders(), MemoryCache())
    doc = worker._document(HttpUrl("https://example.com/cabs"), Operation.TAVILY,
                           "Jaipur taxi", "Jaipur sedan package 8 hours / 80 km costs INR 2500.")
    _, item = worker._interpret(source_passages(doc)[0], ClaimType.LOCAL_PRICE, None, ResearchKind.LOCAL,
                                 (None, "Jaipur", None))
    assert (item.low, item.high, item.unit) == (2500, 2500, "per_vehicle_package")
    assert (item.package.hours, item.package.kilometres) == (8, 80)
    assert item.package.taxes_included is None


@pytest.mark.parametrize("text", [
    "Delhi to Jaipur train tickets cost INR 250-600 for a family.",
    "Jaipur to Delhi train tickets cost INR 250-600 per ticket.",
    "Delhi to Jaipur train fares start from INR 250 per person.",
    "Delhi to Jaipur bus tickets cost INR 250-600.",
])
def test_ticket_recovery_rejects_unsupported_scope(text):
    from pydantic import HttpUrl
    from src.research.evidence import ClaimType, source_passages

    worker = ResearchExecutor(FakeProviders(), MemoryCache())
    doc = worker._document(HttpUrl("https://example.com/rail"), Operation.TAVILY, "Delhi to Jaipur train", text)
    assert all(isinstance(worker._interpret(p, ClaimType.INTERCITY_PRICE, None, ResearchKind.OUTBOUND,
                                            ("Delhi", "Jaipur", "train")), Rejection)
               for p in source_passages(doc))


@pytest.mark.parametrize("text", [
    "Food in Delhi costs INR 200-400 per person per day.",
    "Jaipur food costs INR 200-400 per person per day including hotel and transport.",
])
def test_food_recovery_rejects_wrong_city_and_bundled_price(text):
    from pydantic import HttpUrl

    worker = ResearchExecutor(FakeProviders(), MemoryCache())
    doc = worker._document(HttpUrl("https://example.com/guide"), Operation.TAVILY, "Jaipur guide", text)
    assert all(not accepted for _, accepted, _ in worker._passages([doc], ResearchKind.FOOD, (None, "Jaipur", None)))


def test_destination_name_is_not_a_lodging_candidate():
    from pydantic import HttpUrl
    from src.research.evidence import ClaimType, source_passages

    worker = ResearchExecutor(FakeProviders(), MemoryCache())
    doc = worker._document(HttpUrl("https://example.com/jaipur"), Operation.TAVILY,
                           "Jaipur hotels", "Jaipur offers many hotels.")
    assert worker._interpret(source_passages(doc)[0], ClaimType.LODGING, "Jaipur",
                             ResearchKind.ACCOMMODATION, (None, "Jaipur", None)) == Rejection.ENTITY_NOT_SUPPORTED


def test_generic_sight_labels_are_not_place_names():
    from src.research.executor import named_attraction

    assert not named_attraction("wax museum on Indian culture")
    assert not named_attraction("heritage museum")
    assert named_attraction("Goa Chitra Museum")


def test_structured_sights_allow_itinerary_with_unknown_food_budget(requirements):
    class MapProvider(FakeProviders):
        def places(self, bounds, *, accommodation=False):
            return PlacesResponse.model_validate({"features": [{
                "geometry": {"type": "Point", "coordinates": [75.82 + i * 0.01, 26.92]},
                "properties": {"name": name, "city": "Jaipur", "country_code": "in",
                               "state": "Rajasthan", "place_id": f"sight-{i}", "categories": ["tourism.sights"]},
            } for i, name in enumerate(["Sample Palace", "Sample Park", "Sample Temple", "Sample Fort"])]})

        def search(self, query):
            return SearchResponse(results=[])

    result = ResearchExecutor(MapProvider(), MemoryCache()).execute(requirements)
    assert result.itinerary_ready
    assert not result.budget_complete
    assert ResearchKind.FOOD in result.budget_missing
    assert len(result.locations) == 4


def test_nightly_category_heading_retains_stated_unit():
    from pydantic import HttpUrl
    from src.research.evidence import ClaimType, source_passages

    worker = ResearchExecutor(FakeProviders(), MemoryCache())
    doc = worker._document(HttpUrl("https://example.com/jaipur"), Operation.TAVILY,
                           "Jaipur travel costs", "## Budget hotels\nINR 1200-2500 per night.")
    passage = source_passages(doc)[0]
    _, item = worker._interpret(passage, ClaimType.ACCOMMODATION_PRICE, None,
                                ResearchKind.ACCOMMODATION, (None, "Jaipur", None))
    assert (item.low, item.high, item.unit) == (1200, 2500, "per_night")


def test_semantic_follow_up_requires_a_verbatim_grounded_span(requirements):
    from pydantic import HttpUrl
    from src.research.evidence import ClaimType

    class ModelProvider(FakeProviders):
        def structured(self, schema, system, payload, *, max_tokens):
            passage = payload["passages"][0]
            return schema(claims=[
                dict(passage_id=passage["id"], claim=ClaimType.ACCOMMODATION_PRICE, entity=None,
                     span="Budget hotels cost INR 1200-1800 per room per night"),
                dict(passage_id=passage["id"], claim=ClaimType.ACCOMMODATION_PRICE, entity=None,
                     span="Budget hotels cost INR 500-700 per room per night"),
                dict(passage_id="invented", claim=ClaimType.ACCOMMODATION_PRICE, entity=None, span=None),
            ])

    worker = LegacyInterpretationExecutor(ModelProvider(), MemoryCache())
    doc = worker._document(HttpUrl("https://example.com/guide"), Operation.TAVILY, "Jaipur budget",
                           "Budget hotels cost INR 1200-1800 per room per night, and parking costs INR 600.")
    decisions = []
    pool = worker._extract_batch({ResearchKind.ACCOMMODATION: [doc]}, requirements, worker._destination("Jaipur"),
                                 decisions, gap_pass=True)
    assert pool[ResearchKind.ACCOMMODATION].evidence[0].low == 1200
    assert {item.rejection for item in decisions} >= {Rejection.QUOTE_NOT_FOUND, Rejection.UNKNOWN_REFERENCE}


def test_research_queries_use_category_and_class_without_sending_budget(requirements):
    from src.research.executor import public_query

    raw = requirements.model_dump(by_alias=True)
    raw["preferences"]["notes"] = ["Premium dining, vegetarian, AC Chair Car. Private address omitted."]
    raw["accommodation"] = {"category": "premium", "room_type": "private", "room_count": 1, "stay_nights": 3}
    raw["transport"]["intercity"] = {"outbound": {"mode": "train"}}
    trip = ConfirmedTripRequirements.model_validate(raw)
    context = ResearchExecutor(FakeProviders(), MemoryCache())._destination("Jaipur")
    premium = public_query(trip, context, ResearchKind.ACCOMMODATION)
    assert premium == "Jaipur premium hotel private room cost per night"
    raw["accommodation"]["category"] = "budget"
    assert "budget hotel" in public_query(ConfirmedTripRequirements.model_validate(raw), context, ResearchKind.ACCOMMODATION)
    assert public_query(trip, context, ResearchKind.FOOD) == "Jaipur premium vegetarian food cost per person per day"
    assert public_query(trip, context, ResearchKind.OUTBOUND) == "Delhi to Jaipur train fare ac chair car per passenger"
    assert "ac chair car per passenger" in public_query(
        trip, context, ResearchKind.OUTBOUND, missing={ClaimType.INTERCITY_PRICE})
    assert "Private address" not in premium and "30000" not in premium


def test_scoped_class_recovered_from_multi_price_source(requirements):
    from pydantic import HttpUrl
    from src.research.evidence import ClaimType

    raw = requirements.model_dump(by_alias=True)
    raw["preferences"]["notes"] = ["AC Chair Car"]
    raw["transport"]["intercity"] = {"outbound": {"mode": "train"}}
    trip = ConfirmedTripRequirements.model_validate(raw)
    worker = LegacyInterpretationExecutor(FakeProviders(), MemoryCache())
    context = worker._destination("Jaipur")
    doc = worker._document(HttpUrl("https://example.com/tickets"), Operation.TAVILY, "Delhi to Jaipur train fare",
                           "AC Chair Car fare INR 850 per passenger; Sleeper fare INR 330 per passenger.")
    decisions = []
    recovered = worker._extract_batch({ResearchKind.OUTBOUND: [doc], ResearchKind.RETURN: [doc]},
                                      trip, context, decisions)
    fares = recovered[ResearchKind.OUTBOUND].evidence
    assert [(fare.low, fare.applicability.service_class, fare.unit) for fare in fares] == [
        (850, "ac chair car", "per_traveller_direction")]
    assert not recovered[ResearchKind.RETURN].evidence
    assert decisions[0].claim == ClaimType.INTERCITY_PRICE
    for text in ("Sleeper fare INR 330 per passenger; AC Chair Car available.",
                 "Mumbai to Jaipur train AC Chair Car fare INR 850 per passenger."):
        bad = doc.model_copy(update={"text": text})
        assert not worker._extract_batch({ResearchKind.OUTBOUND: [bad]}, trip, context, [])[ResearchKind.OUTBOUND].evidence


def test_dated_tariff_and_category_scope(requirements):
    from pydantic import HttpUrl

    raw = requirements.model_dump(by_alias=True)
    raw["accommodation"] = {"category": "budget", "room_type": "private", "room_count": 1, "stay_nights": 3}
    trip = ConfirmedTripRequirements.model_validate(raw)
    worker = LegacyInterpretationExecutor(FakeProviders(), MemoryCache())
    context = worker._destination("Jaipur")
    text = ("Budget hotels cost INR 1600 per room per night for double occupancy from 01 Oct 2026 to 31 Mar 2027 "
            "including breakfast with GST extra.")
    doc = worker._document(HttpUrl("https://example.com/tariff"), Operation.TAVILY, "Jaipur tariffs", text)
    result = worker._extract_batch({ResearchKind.ACCOMMODATION: [doc]}, trip, context, [])
    rate = result[ResearchKind.ACCOMMODATION].evidence[0]
    assert (rate.low, rate.unit, rate.applicability.occupancy) == (1600, "per_room_night", 2)
    assert rate.applicability.breakfast_included is True
    assert rate.applicability.taxes_included is False
    assert rate.applicability.valid_to == date(2027, 3, 31)
    raw["travel_dates"]["start_date"] = "2027-04-01"
    expired = worker._extract_batch({ResearchKind.ACCOMMODATION: [doc]}, ConfirmedTripRequirements.model_validate(raw),
                                    context, [])
    assert not expired[ResearchKind.ACCOMMODATION].evidence
    package = doc.model_copy(update={"text": "Jaipur accommodation package INR 6000 per package."})
    kept = worker._extract_batch({ResearchKind.ACCOMMODATION: [package]}, trip, context, [])
    item = kept[ResearchKind.ACCOMMODATION].evidence[0]
    assert item.applicability.price_scope == "package" and not item.calculation_ready
    named = worker._document(HttpUrl("https://example.gov.in/stay"), Operation.TAVILY, "Example Hotel | Jaipur",
                             "Example Hotel in Jaipur charges INR 4200 per room per night.")
    property_rate = worker._extract_batch({ResearchKind.ACCOMMODATION: [named]}, trip, context, [])
    item = property_rate[ResearchKind.ACCOMMODATION].evidence[0]
    assert item.applicability.price_scope == "property" and not item.calculation_ready


def test_food_styles_and_local_mode_remain_separate(requirements):
    from pydantic import HttpUrl

    raw = requirements.model_dump(by_alias=True)
    raw["preferences"]["notes"] = ["Budget food"]
    raw["transport"]["local_modes"] = ["public_transport"]
    trip = ConfirmedTripRequirements.model_validate(raw)
    worker = LegacyInterpretationExecutor(FakeProviders(), MemoryCache())
    context = worker._destination("Jaipur")
    docs = [worker._document(HttpUrl("https://example.com/food"), Operation.TAVILY, "Jaipur food", text) for text in (
        "Budget food INR 200-400 per person per day.",
        "Premium food INR 1000-2000 per person per day.",
        "Budget food INR 100-150 per meal.",
    )]
    metro = worker._document(HttpUrl("https://example.com/metro"), Operation.TAVILY, "Jaipur Metro",
                             "Jaipur Metro fare INR 10-30 per ride.")
    result = worker._extract_batch({ResearchKind.FOOD: docs, ResearchKind.LOCAL: [metro]}, trip, context, [])
    food = result[ResearchKind.FOOD].evidence
    assert {(item.unit, item.applicability.spending_style, item.calculation_ready) for item in food} == {
        ("per_traveller_day", "budget", True), ("per_traveller_day", "premium", False), ("per_meal", "budget", False),
    }
    ride = result[ResearchKind.LOCAL].evidence[0]
    assert ride.unit == "per_ride" and ride.applicability.local_mode == "metro" and not ride.calculation_ready


def test_fuel_scale_and_recency_are_checked_before_calculation():
    from pydantic import HttpUrl
    from src.research.evidence import ClaimType, source_passages

    worker = ResearchExecutor(FakeProviders(), MemoryCache())
    for text, expected in (
        ("Jaipur petrol INR 3800-4400 per litre.", Rejection.IMPLAUSIBLE_PRICE),
        ("Jaipur petrol INR 100-110 per litre as of 2020-01-01.", Rejection.APPLICABILITY_UNVERIFIED),
    ):
        document = worker._document(HttpUrl("https://example.com/fuel"), Operation.TAVILY, "Jaipur fuel", text)
        result = worker._interpret(source_passages(document)[0], ClaimType.FUEL_PRICE, None,
                                   ResearchKind.FUEL, (None, "Jaipur", None))
        assert result == expected


@pytest.mark.parametrize("origin_status", ["verified", "ambiguous", "unresolved"])
def test_car_routes_resolve_origin_once_before_optional_geo(requirements, monkeypatch, origin_status):
    from src.research import executor as module
    from src.research.geography import DestinationResolution, RouteResult

    raw = requirements.model_dump(by_alias=True)
    raw["transport"] = {"return_required": True,
                        "intercity": {"outbound": {"mode": "own_car"}, "return": {"mode": "own_car"}},
                        "vehicle": {"use_locally": True, "fuel_type": "petrol"}}
    trip = ConfirmedTripRequirements.model_validate(raw)
    worker = ResearchExecutor(FakeProviders(), MemoryCache())
    context = worker._destination("Jaipur")
    calls, directions = [], []

    def resolve(name):
        calls.append(name)
        if name == "Jaipur":
            return DestinationResolution(status="verified", candidates=[context])
        city = context.model_copy(update={"city": "Delhi", "centroid": (77.2, 28.6), "bounds": (77, 28.4, 77.4, 28.8)})
        return DestinationResolution(status=origin_status, candidates=[city] if origin_status == "verified" else [])

    def route_fixture(_, points, profile):
        if None in points:
            return RouteResult(status="unresolved", profile=profile)
        directions.append(points)
        return RouteResult(status="verified_network", profile=profile, distance_m=270000)

    def places_after_routes(*_):
        assert len(directions) == (2 if origin_status == "verified" else 0)
        return PlacesResponse(features=[])

    monkeypatch.setattr(worker, "_resolve_destination", resolve)
    monkeypatch.setattr(module, "route", route_fixture)
    monkeypatch.setattr(worker.providers, "places", places_after_routes)
    monkeypatch.setattr(module, "locate", lambda *_: module.LocationResult(status="unresolved"))
    tasks = needs(trip, weather_relevant=False, today=date(2027, 2, 1))
    assert {ResearchKind.FUEL, ResearchKind.TOLLS} <= {task.kind for task in tasks}
    result = worker.execute(trip, today=date(2027, 2, 1))
    assert calls == ["Jaipur", "Delhi"]
    if origin_status == "verified":
        assert len(result.road_routes) == 2
        assert directions[0] == directions[1][::-1]
    else:
        assert not directions
        assert not result.searches
        assert result.origin_resolution.status == origin_status
        assert any(gap.reason == f"origin_{origin_status}" for gap in result.gaps)


def test_full_confirmed_expenses_skip_price_research(requirements):
    from uuid import uuid4

    raw = requirements.model_dump(by_alias=True)
    raw["confirmed_expenses"] = [{"id": str(uuid4()), "component": "food", "category": "food",
                                  "amount": "1000", "coverage": "full"}]
    trip = ConfirmedTripRequirements.model_validate(raw)
    assert ResearchKind.FOOD not in {task.kind for task in needs(trip, weather_relevant=False, today=date(2027, 2, 1))}


def test_places_uses_ids_and_expands_once_without_weakening_text_geocoding(requirements):
    from src.research.geography import EntityQuery, match_location
    from src.tools.providers import PlaceFeature

    def place(name, identifier, lon, *, region="Rajasthan", country="in", category="tourism.sights"):
        return PlaceFeature.model_validate({
            "geometry": {"type": "Point", "coordinates": [lon, 26.92]},
            "properties": {"name": name, "place_id": identifier, "city": "Other Village",
                           "country_code": country, "state": region, "categories": [category]},
        })

    nearby = place("Hillside Temple", "poi-1", 75.98)
    expanded = place("Riverside Palace", "poi-2", 76.14)

    class MapProvider(FakeProviders):
        def __init__(self):
            super().__init__()
            self.bounds = []

        def search(self, query):
            return SearchResponse(results=[])

        def guide(self, city):
            return WikiPage(title=city, revid=1, text="<h2>See</h2>")

        def places(self, bounds, *, accommodation=False):
            self.bounds.append(bounds)
            if len(self.bounds) == 1:
                return PlacesResponse(features=[
                    nearby,
                    place("Wrong state", "poi-3", 75.98, region="Gujarat"),
                    place("Wrong country", "poi-4", 75.98, country="np"),
                    place("No identifier", "", 75.97),
                    place("Wrong category", "poi-5", 75.96, category="accommodation.hotel"),
                    expanded,
                ])
            return PlacesResponse(features=[nearby, expanded])

    providers = MapProvider()
    worker = ResearchExecutor(providers, MemoryCache())
    context = worker._destination("Jaipur")
    # The same feature has insufficient evidence as a text-geocoding candidate.
    assert match_location(EntityQuery(name=nearby.properties.name), context, [nearby], "geoapify").point is None
    raw = requirements.model_dump(by_alias=True)
    raw["duration_days"] = 2
    trip = ConfirmedTripRequirements.model_validate(raw)
    result = worker.execute(trip)
    assert [row["expanded"] for row in result.places_discovery] == [False, True]
    assert result.places_discovery[0]["accepted"] == result.places_discovery[1]["accepted"] == 1
    assert len(providers.bounds) == 2
    assert result.itinerary_ready
    assert {row.name for row in result.categories.attractions} == {nearby.properties.name, expanded.properties.name}
