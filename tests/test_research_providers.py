import json

import httpx
import pytest

from backend.app.core.config import ProviderSettings
from backend.app.tools.providers import Operation, ProviderError, Providers


class Meter:
    def __init__(self):
        self.attempts = []
        self.settled = []

    def reserve(self, operation, units=1, *, tokens=0):
        self.attempts.append(operation)
        return len(self.attempts)

    def settle(self, reservation, *, units=None, tokens=None):
        self.settled.append((reservation, units))


def test_tavily_retries_transient_errors_and_counts_attempts(monkeypatch):
    monkeypatch.setattr("backend.app.tools.providers.time.sleep", lambda _: None)
    meter = Meter()

    def responder(request):
        assert json.loads(request.content)["search_depth"] == "basic"
        assert request.headers["Authorization"] == "Bearer fixture-key"
        return httpx.Response(503) if len(meter.attempts) == 1 else httpx.Response(200, json={
            "results": [], "usage": {"credits": 0},
        })

    with httpx.Client(transport=httpx.MockTransport(responder)) as client:
        provider = Providers(client, ProviderSettings(tavily_api_key="fixture-key"), meter)
        assert provider.search("Jaipur food daily estimate").results == []
    assert meter.attempts == [Operation.TAVILY, Operation.TAVILY]
    assert meter.settled == [(1, None), (2, 0)]


def test_tavily_extract_uses_same_credit_reservation_as_search():
    from pydantic import HttpUrl

    class OneCredit(Meter):
        def reserve(self, operation, units=1, *, tokens=0):
            assert operation == Operation.TAVILY and units == 1
            if self.attempts:
                raise ProviderError(operation, "quota_exhausted")
            return super().reserve(operation, units, tokens=tokens)

    meter = OneCredit()

    def responder(request):
        assert request.url.path == "/extract"
        assert json.loads(request.content)["extract_depth"] == "basic"
        return httpx.Response(200, json={"results": [], "usage": {"credits": 1}})

    with httpx.Client(transport=httpx.MockTransport(responder)) as client:
        provider = Providers(client, ProviderSettings(tavily_api_key="fixture-key"), meter)
        provider.extract([HttpUrl("https://example.com/hotel")])
        with pytest.raises(ProviderError, match="quota_exhausted"):
            provider.search("Jaipur hotels")
    assert meter.settled == [(1, 1)]


def test_ors_410_is_permanent_and_sanitized():
    meter = Meter()

    def responder(request):
        assert request.url.host == "api.heigit.org"
        assert request.url.path == "/pelias/v1/search"
        assert request.url.params["boundary.country"] == "IND"
        return httpx.Response(410, text="fixture-key")

    with httpx.Client(transport=httpx.MockTransport(responder)) as client:
        provider = Providers(client, ProviderSettings(ors_api_key="fixture-key"), meter)
        with pytest.raises(ProviderError) as failure:
            provider.geocode("Jaipur")
    assert failure.value.status == 410
    assert "fixture-key" not in str(failure.value)
    assert meter.attempts == [Operation.GEOCODE]


def test_provider_reports_invalid_json_shape():
    meter = Meter()
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, json={}))) as client:
        with pytest.raises(ProviderError, match="invalid_response"):
            Providers(client, ProviderSettings(), meter).guide("Jaipur")
    assert meter.attempts == [Operation.WIKI]


def test_routing_contract_checks_segment_waypoints_and_fallback():
    from backend.app.research.geography import route, validate_matrix, validate_route
    from backend.app.tools.providers import DirectionsResponse, MatrixResponse

    points = [(75.82, 26.92), (75.821, 26.92)]
    response = DirectionsResponse.model_validate({"features": [{
        "properties": {"summary": {"distance": 110, "duration": 75},
                       "segments": [{"distance": 110, "duration": 75}], "way_points": [0, 1]},
        "geometry": {"type": "LineString", "coordinates": points},
    }]})
    assert validate_route(response, points, "foot-walking").status == "verified_network"
    with pytest.raises(ValueError, match="waypoint"):
        validate_route(response, points[::-1], "foot-walking")
    matrix_response = MatrixResponse(distances=[[0, 120], [None, 0]], durations=[[0, 30], [None, 0]])
    matrix = validate_matrix(matrix_response, points, "driving-car")
    assert matrix.durations_s[1][0] is None
    with pytest.raises(ValueError, match="dimensions"):
        validate_matrix(matrix_response, [*points, (75.822, 26.92)], "driving-car")
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(410))) as client:
        provider = Providers(client, ProviderSettings(ors_api_key="fixture-key"), Meter())
        assert route(provider, points, "driving-car", matrix, (0, 1)).status == "matrix_only"
        fallback = route(provider, points, "driving-car")
        assert fallback.status == "straight_line_only" and fallback.geometry is None and fallback.duration_s is None


def test_wrong_city_matches_trigger_geoapify_fallback():
    from backend.app.research.geography import DestinationContext, EntityQuery, locate

    meter = Meter()

    def responder(request):
        if request.url.host == "api.heigit.org":
            properties = {"name": "Jantar Mantar", "country_a": "IND", "region": "Delhi", "locality": "Delhi"}
            point = [77.21, 28.62]
        else:
            properties = {"name": "Jantar Mantar", "country_code": "in", "state": "Rajasthan", "city": "Jaipur"}
            point = [75.82, 26.92]
        return httpx.Response(200, json={"features": [{
            "geometry": {"type": "Point", "coordinates": point}, "properties": properties,
        }]})

    with httpx.Client(transport=httpx.MockTransport(responder)) as client:
        provider = Providers(client, ProviderSettings(ors_api_key="ors", geoapify_api_key="geo"), meter)
        result = locate(provider, EntityQuery(name="Jantar Mantar"), DestinationContext(
            city="Jaipur", region="Rajasthan", centroid=(75.82, 26.92), bounds=(75.6, 26.7, 76, 27.1),
        ))
    assert result.status == "verified" and result.provider == "geoapify" and result.rejected == 1
    assert meter.attempts == [Operation.GEOCODE, Operation.GEOAPIFY]


def test_exact_indian_village_can_be_verified_without_accepting_a_different_name():
    from backend.app.research.geography import validate_destination
    from backend.app.tools.providers import PlacesResponse

    features = PlacesResponse.model_validate({"features": [{
        "properties": {"name": "Example Village", "country_code": "in",
                       "state": "Karnataka", "result_type": "village"},
        "geometry": {"type": "Point", "coordinates": [74.31, 14.54]},
    }]}).features
    assert validate_destination("Example Village", features).city == "Example Village"
    assert validate_destination("Different Village", features) is None


def test_region_qualifier_resolves_only_the_requested_domestic_locality():
    from backend.app.research.geography import validate_destination
    from backend.app.tools.providers import PlacesResponse

    features = PlacesResponse.model_validate({"features": [{
        "properties": {"name": "Example Town", "country_code": country,
                       "state": state, "result_type": kind},
        "geometry": {"type": "Point", "coordinates": point},
    } for state, country, kind, point in [
        ("Karnataka", "in", "village", (75, 15)),
        ("West Bengal", "in", "town", (88, 24)),
        ("Kerala", "in", "amenity", (76, 10)),
        ("Tamil Nadu", "us", "town", (77, 12)),
    ]]}).features
    assert validate_destination("Example Town", features) is None
    assert validate_destination("Example Town, Karnataka", features).centroid == (75, 15)
    assert validate_destination("Example Town, West Bengal", features).centroid == (88, 24)
    for state in ("Kerala", "Tamil Nadu", "Goa"):
        assert validate_destination(f"Example Town, {state}", features) is None


def test_groq_structured_contract_and_usage_are_accounted():
    from pydantic import BaseModel
    from backend.app.research.evidence import PassageChoices

    meter = Meter()
    usage = []

    class TokenMeter(Meter):
        def settle(self, reservation, *, units=None, tokens=None):
            usage.append(tokens)

    def responder(request):
        assert request.url.host == "api.groq.com"
        assert request.headers["Authorization"] == "Bearer fixture-key"
        body = json.loads(request.content)
        assert body["response_format"]["type"] == "json_schema"
        return httpx.Response(200, json={
            "id": "fixture", "object": "chat.completion", "created": 1,
            "model": "openai/gpt-oss-120b",
            "choices": [{"index": 0, "finish_reason": "stop", "message": {
                "role": "assistant", "content": '{"claims":[]}',
            }}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110},
        })

    meter = TokenMeter()
    with httpx.Client(transport=httpx.MockTransport(responder)) as client:
        provider = Providers(client, ProviderSettings(groq_api_key="fixture-key"), meter)
        result: BaseModel = provider.structured(PassageChoices, "Select passages", {"passages": []})
    assert result.model_dump(mode="json") == {"claims": []}
    assert usage == [110]
    assert meter.attempts == [Operation.GROQ]


def test_open_meteo_declines_out_of_horizon_before_accounting():
    from datetime import date

    meter = Meter()
    with httpx.Client(transport=httpx.MockTransport(lambda _: pytest.fail("unexpected API call"))) as client:
        provider = Providers(client, ProviderSettings(), meter)
        with pytest.raises(ValueError, match="forecast dates"):
            provider.forecast((75.82, 26.92), date(2027, 2, 1), date(2027, 2, 4),
                              today=date(2027, 1, 1))
    assert not meter.attempts


def test_lodging_geocode_requires_address_match_and_rejects_ambiguity():
    from backend.app.research.geography import DestinationContext, EntityQuery, match_location
    from backend.app.tools.providers import PlacesResponse

    context = DestinationContext(city="Jaipur", region="Rajasthan", centroid=(75.82, 26.92),
                                 bounds=(75.60, 26.70, 76, 27.10))
    features = PlacesResponse.model_validate({"features": [
        {"geometry": {"type": "Point", "coordinates": [longitude, 26.92]},
         "properties": {"name": "Example Guest House", "country_code": "in", "state": "Rajasthan",
                        "city": "Jaipur", "formatted": f"Example Guest House, {street}, Jaipur, India"}}
        for longitude, street in ((75.82, "MI Road"), (75.84, "Ajmer Road"))
    ]}).features
    query = EntityQuery(name="Example Guest House")
    assert match_location(query, context, features, "geoapify").status == "ambiguous"
    verified = match_location(query.model_copy(update={"address": "MI Road"}), context, features, "geoapify")
    assert verified.status == "verified" and verified.point == (75.82, 26.92) and verified.rejected == 1
