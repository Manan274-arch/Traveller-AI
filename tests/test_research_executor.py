from datetime import date

import pytest

from backend.app.research.evidence import PassageChoices, Rejection, ResearchKind
from backend.app.research.executor import ResearchExecutor, ResearchTask, needs, validate_plan
from backend.app.schemas.trip import ConfirmedTripRequirements
from backend.app.tools.providers import (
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
    assert {task.kind for task in validate_plan(tasks)} == set(ResearchKind)


def test_executor_uses_cache_and_bounds_gap_research(requirements, monkeypatch):
    # This test isolates task execution; separate geography fixtures cover actual location matching.
    from backend.app.research import executor
    from backend.app.research.geography import LocationResult

    monkeypatch.setattr(executor, "locate", lambda *_: LocationResult(status="unresolved"))
    providers = FakeProviders()
    cache = MemoryCache()
    researcher = ResearchExecutor(providers, cache)
    result = researcher.execute(requirements, today=date(2027, 1, 1))
    assert result.coverage[ResearchKind.FOOD]
    assert not result.coverage[ResearchKind.OUTBOUND]
    assert any(gap.reason == "quota_exhausted" for gap in result.gaps)
    assert {item.name for item in result.evidence.entities} == {"Jaipur", "Amber Fort", "Hawa Mahal"}
    assert len(providers.queries) == 3
    assert providers.model_calls == []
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
    from backend.app.research.executor import public_city_name, public_query
    from backend.app.research.geography import DestinationContext

    raw = requirements.model_dump(by_alias=True)
    raw["destination"] = "Example Village, Karnataka"
    raw["transport"]["intercity"] = {"outbound": {"mode": "bus"}}
    trip = ConfirmedTripRequirements.model_validate(raw)
    context = DestinationContext(city="Example Village", region="Karnataka", centroid=(75, 15),
                                 bounds=(74.75, 14.75, 75.25, 15.25))
    assert public_city_name(trip.destination)
    assert not public_city_name("14 Private Lane, Example Village")
    assert not public_city_name("Example Village, Karnataka, India")
    assert public_query(trip, context, ResearchKind.OUTBOUND) == "Delhi to Example Village bus fare"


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


def test_empty_search_uses_one_alternative_and_preserves_partial_evidence(requirements, monkeypatch):
    from backend.app.research import executor as module
    from backend.app.research.geography import LocationResult

    class EmptyFirst(FakeProviders):
        def search(self, query):
            if query == "Jaipur food cost per day":
                self.queries.append(query)
                return SearchResponse(results=[])
            return super().search(query)

    monkeypatch.setattr(module, "locate", lambda *_: LocationResult(status="unresolved"))
    providers = EmptyFirst()
    result = ResearchExecutor(providers, MemoryCache()).execute(requirements)
    assert [query for query in providers.queries if "food" in query] == [
        "Jaipur food cost per day", "Jaipur daily food budget per person",
    ]
    assert result.categories.food[0].low == 200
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
    from backend.app.research.evidence import ClaimType, source_passages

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
    from backend.app.research.evidence import ClaimType
    from backend.app.tools.providers import ExtractResponse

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
    assert len(enriched) == 2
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
    worker = ResearchExecutor(NoModel(), MemoryCache())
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
                               "country_code": "in", "state": "Rajasthan", "categories": ["accommodation.hotel"]},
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
    from backend.app.research.evidence import ClaimType, source_passages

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
    from backend.app.research.evidence import ClaimType, source_passages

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
    from backend.app.research.evidence import ClaimType, source_passages

    worker = ResearchExecutor(FakeProviders(), MemoryCache())
    doc = worker._document(HttpUrl("https://example.com/jaipur"), Operation.TAVILY,
                           "Jaipur hotels", "Jaipur offers many hotels.")
    assert worker._interpret(source_passages(doc)[0], ClaimType.LODGING, "Jaipur",
                             ResearchKind.ACCOMMODATION, (None, "Jaipur", None)) == Rejection.ENTITY_NOT_SUPPORTED


def test_generic_sight_labels_are_not_place_names():
    from backend.app.research.executor import named_attraction

    assert not named_attraction("wax museum on Indian culture")
    assert not named_attraction("heritage museum")
    assert named_attraction("Goa Chitra Museum")


def test_structured_sights_allow_itinerary_with_unknown_food_budget(requirements):
    class MapProvider(FakeProviders):
        def places(self, bounds, *, accommodation=False):
            return PlacesResponse.model_validate({"features": [{
                "geometry": {"type": "Point", "coordinates": [75.82 + i * 0.01, 26.92]},
                "properties": {"name": name, "city": "Jaipur", "country_code": "in",
                               "state": "Rajasthan", "categories": ["tourism.sights"]},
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
    from backend.app.research.evidence import ClaimType, source_passages

    worker = ResearchExecutor(FakeProviders(), MemoryCache())
    doc = worker._document(HttpUrl("https://example.com/jaipur"), Operation.TAVILY,
                           "Jaipur travel costs", "## Budget hotels\nINR 1200-2500 per night.")
    passage = source_passages(doc)[0]
    _, item = worker._interpret(passage, ClaimType.ACCOMMODATION_PRICE, None,
                                ResearchKind.ACCOMMODATION, (None, "Jaipur", None))
    assert (item.low, item.high, item.unit) == (1200, 2500, "per_night")


def test_semantic_follow_up_requires_a_verbatim_grounded_span(requirements):
    from pydantic import HttpUrl
    from backend.app.research.evidence import ClaimType

    class ModelProvider(FakeProviders):
        def structured(self, schema, system, payload, *, max_tokens):
            passage = payload["passages"][0]
            return schema(claims=[
                dict(passage_id=passage["id"], claim=ClaimType.ACCOMMODATION_PRICE, entity=None,
                     span="Budget hotels cost INR 1200-1800 per room per night"),
                dict(passage_id=passage["id"], claim=ClaimType.ACCOMMODATION_PRICE, entity=None,
                     span="Budget hotels cost INR 500-700 per room per night"),
            ])

    worker = ResearchExecutor(ModelProvider(), MemoryCache())
    doc = worker._document(HttpUrl("https://example.com/guide"), Operation.TAVILY, "Jaipur budget",
                           "Budget hotels cost INR 1200-1800 per room per night, and parking costs INR 600.")
    decisions = []
    pool = worker._extract_batch({ResearchKind.ACCOMMODATION: [doc]}, requirements, worker._destination("Jaipur"),
                                 decisions, gap_pass=True)
    assert pool[ResearchKind.ACCOMMODATION].evidence[0].low == 1200
    assert any(item.rejection == Rejection.QUOTE_NOT_FOUND for item in decisions)
