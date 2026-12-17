"""Provider contracts with bounded, accounted attempts and sanitized failures."""

import ipaddress
import json
import time
from datetime import date
from enum import StrEnum
from typing import Annotated, Literal, Protocol, TypeVar

import httpx
from langchain_groq import ChatGroq
from pydantic import BaseModel, Field, FiniteFloat, HttpUrl, SecretStr, TypeAdapter, ValidationError

from src.core.config import ProviderSettings

T = TypeVar("T", bound=BaseModel)
Longitude = Annotated[float, Field(ge=-180, le=180, allow_inf_nan=False)]
Latitude = Annotated[float, Field(ge=-90, le=90, allow_inf_nan=False)]
Point = tuple[Longitude, Latitude]
Metric = Annotated[float, Field(ge=0, allow_inf_nan=False)]
Profile = Literal["foot-walking", "driving-car"]
Bounds = tuple[Longitude, Latitude, Longitude, Latitude]
POINTS = TypeAdapter(list[Point])


class Operation(StrEnum):
    GROQ = "groq"
    TAVILY = "tavily"
    WIKI = "wikivoyage"
    GEOCODE = "ors_geocode"
    MATRIX = "ors_matrix"
    DIRECTIONS = "ors_directions"
    GEOAPIFY = "geoapify"
    WEATHER = "open_meteo"


class ProviderError(Exception):
    def __init__(self, operation: Operation, code: str, status: int | None = None, *, diagnostics: list[dict[str, str]] | None = None):
        self.diagnostics = diagnostics or []
        self.operation, self.code, self.status = operation, code, status
        super().__init__(f"{operation}: {code}" + (f" (HTTP {status})" if status is not None else ""))


def public_url(url: HttpUrl) -> bool:
    host = url.host or ""
    if url.username or url.password or "." not in host or host.endswith((".local", ".internal", ".localhost")):
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return True


class UsageMeter(Protocol):
    def reserve(self, operation: Operation, units: int = 1, *, tokens: int = 0) -> object: ...

    def settle(self, reservation: object, *, units: int | None = None, tokens: int | None = None) -> None: ...


class SearchResult(BaseModel):
    url: HttpUrl
    title: str
    content: str


class SearchResponse(BaseModel):
    results: list[SearchResult]
    usage: dict[str, int] | None = None


class ExtractedPage(BaseModel):
    url: HttpUrl
    raw_content: str


class ExtractResponse(BaseModel):
    results: list[ExtractedPage]
    failed_results: list[dict] = Field(default_factory=list)
    usage: dict[str, int] | None = None


class WikiPage(BaseModel):
    title: str
    revid: int
    text: str


class WikiResponse(BaseModel):
    parse: WikiPage


class PointGeometry(BaseModel):
    type: Literal["Point"]
    coordinates: Point


class PlaceProperties(BaseModel):
    name: str = ""
    place_id: str = ""
    categories: list[str] = Field(default_factory=list)
    website: str | None = None
    label: str = ""
    formatted: str = ""
    country_a: str = ""
    country_code: str = ""
    country: str = ""
    region: str = ""
    region_a: str = ""
    county: str = ""
    locality: str = ""
    city: str = ""
    state: str = ""
    layer: str = ""
    result_type: str = ""
    housenumber: str = ""
    street: str = ""
    postcode: str = ""
    confidence: float | None = None


class PlaceFeature(BaseModel):
    geometry: PointGeometry
    properties: PlaceProperties


class PlacesResponse(BaseModel):
    features: list[PlaceFeature]


class MatrixResponse(BaseModel):
    distances: list[list[Metric | None]]
    durations: list[list[Metric | None]]
    metadata: dict = Field(default_factory=dict)


class Segment(BaseModel):
    distance: Metric
    duration: Metric


class RouteProperties(BaseModel):
    summary: Segment
    segments: list[Segment]
    way_points: list[int]


class RouteGeometry(BaseModel):
    type: Literal["LineString"]
    coordinates: Annotated[list[Point], Field(min_length=2)]


class RouteFeature(BaseModel):
    properties: RouteProperties
    geometry: RouteGeometry


class DirectionsResponse(BaseModel):
    features: Annotated[list[RouteFeature], Field(min_length=1)]


class DailyForecast(BaseModel):
    time: list[date]
    temperature_2m_min: list[FiniteFloat]
    temperature_2m_max: list[FiniteFloat]
    precipitation_probability_max: list[Annotated[int, Field(ge=0, le=100)]]


class ForecastResponse(BaseModel):
    timezone: str
    utc_offset_seconds: int
    daily: DailyForecast
    daily_units: dict[str, str]


def structured_reservation(schema, system: str, payload: dict, max_tokens: int) -> int:
    prompt = json.dumps(payload, ensure_ascii=False)
    return len((system + prompt + json.dumps(schema.model_json_schema())).encode()) + max_tokens + 256


class Providers:
    def __init__(self, client: httpx.Client, config: ProviderSettings, meter: UsageMeter):
        self.client, self.config, self.meter = client, config, meter
        self.attempts: list[tuple[Operation, float, int | None, int | None]] = []

    @staticmethod
    def _key(operation: Operation, value: SecretStr | None) -> str:
        if value is None or not value.get_secret_value().strip():
            raise ProviderError(operation, "not_configured")
        return value.get_secret_value().strip()

    def _request(self, operation: Operation, schema: type[T], method: str, url: str, **kwargs) -> T:
        # Retry transient failures only. Each attempt is reserved before any I/O.
        for attempt in range(self.config.provider_retries + 1):
            reservation = self.meter.reserve(operation)
            started = time.perf_counter()
            consumed = None
            status = None
            delay = 0.25 * (attempt + 1)
            retry = False
            try:
                response = self.client.request(
                    method, url, timeout=self.config.provider_timeout_seconds,
                    follow_redirects=False, **kwargs,
                )
                status = response.status_code
                if response.status_code != 200:
                    retry = response.status_code in {429, 500, 502, 503, 504}
                    if response.status_code == 429 or "Retry-After" in response.headers:
                        try:
                            delay = max(delay, float(response.headers["Retry-After"]))
                            retry = retry and delay <= 2
                        except (KeyError, ValueError):
                            retry = False
                    code = "rate_limited" if response.status_code == 429 else "http_error"
                    error = ProviderError(operation, code, response.status_code)
                else:
                    raw = response.json()
                    if operation == Operation.TAVILY and isinstance(raw, dict):
                        usage = raw.get("usage")
                        credits = usage.get("credits") if isinstance(usage, dict) else None
                        if type(credits) is int and credits >= 0:
                            consumed = credits
                            if consumed > 1:
                                raise ProviderError(operation, "unexpected_credit_charge")
                    return schema.model_validate(raw)
            except (httpx.TimeoutException, httpx.NetworkError):
                retry = True
                error = ProviderError(operation, "network_error")
            except httpx.HTTPError:
                error = ProviderError(operation, "transport_error")
            except ValueError:
                error = ProviderError(operation, "invalid_response")
            finally:
                self.attempts.append((operation, time.perf_counter() - started, consumed, status))
                self.meter.settle(reservation, units=consumed)
            if not retry or attempt == self.config.provider_retries:
                raise error from None
            time.sleep(delay)
        raise AssertionError("unreachable")

    def search(self, query: str) -> SearchResponse:
        operation = Operation.TAVILY
        return self._request(operation, SearchResponse, "POST", "https://api.tavily.com/search",
                             headers={"Authorization": "Bearer " + self._key(operation, self.config.tavily_api_key)},
                             json={"query": query, "search_depth": "basic", "topic": "general",
                                   "country": "india", "auto_parameters": False, "max_results": 5,
                                   "include_answer": False, "include_raw_content": False, "include_usage": True})

    def extract(self, sources: list[HttpUrl]) -> ExtractResponse:
        """Retrieve Basic Extract content for up to five previously retrieved public URLs."""
        if not 1 <= len(sources) <= 5 or not all(map(public_url, sources)):
            raise ValueError("extract requires one to five public source URLs")
        operation = Operation.TAVILY
        return self._request(operation, ExtractResponse, "POST", "https://api.tavily.com/extract",
                             headers={"Authorization": "Bearer " + self._key(operation, self.config.tavily_api_key)},
                             json={"urls": [str(url) for url in sources], "extract_depth": "basic",
                                   "format": "text", "include_usage": True})

    def guide(self, title: str) -> WikiPage:
        result = self._request(Operation.WIKI, WikiResponse, "GET", "https://en.wikivoyage.org/w/api.php",
                               headers={"User-Agent": f"TravellerAI/0.1 ({self.config.wikivoyage_contact})"},
                               params={"action": "parse", "page": title, "prop": "text|revid",
                                       "format": "json", "formatversion": 2, "disableeditsection": 1,
                                       "maxlag": 5})
        return result.parse

    def geocode(self, query: str, bounds: Bounds | None = None) -> PlacesResponse:
        operation = Operation.GEOCODE
        params: dict[str, str | int | float] = {"text": query, "boundary.country": "IND", "size": 8}
        if bounds is not None:
            params.update(dict(zip(("boundary.rect.min_lon", "boundary.rect.min_lat",
                                    "boundary.rect.max_lon", "boundary.rect.max_lat"), bounds)))
        return self._request(operation, PlacesResponse, "GET", "https://api.heigit.org/pelias/v1/search",
                             headers={"Authorization": self._key(operation, self.config.ors_api_key)}, params=params)

    def geoapify_geocode(self, query: str) -> PlacesResponse:
        operation = Operation.GEOAPIFY
        return self._request(operation, PlacesResponse, "GET", "https://api.geoapify.com/v1/geocode/search",
                             params={"text": query, "apiKey": self._key(operation, self.config.geoapify_api_key),
                                     "filter": "countrycode:in", "limit": 5})

    def places(self, bounds: Bounds, *, accommodation: bool = False) -> PlacesResponse:
        operation = Operation.GEOAPIFY
        return self._request(operation, PlacesResponse, "GET", "https://api.geoapify.com/v2/places",
                             params={"categories": ("accommodation.hotel,accommodation.guest_house"
                                                    if accommodation else "beach,tourism.sights,tourism.attraction"),
                                     "filter": "rect:" + ",".join(map(str, bounds)), "limit": 20,
                                     "apiKey": self._key(operation, self.config.geoapify_api_key)})

    def matrix(self, points: list[Point], profile: Profile) -> MatrixResponse:
        points = POINTS.validate_python(points)
        if profile not in {"foot-walking", "driving-car"} or not 2 <= len(points) <= 12:
            raise ValueError("unsupported matrix profile or waypoint count")
        operation = Operation.MATRIX
        return self._request(operation, MatrixResponse, "POST",
                             f"https://api.heigit.org/openrouteservice/v2/matrix/{profile}",
                             headers={"Authorization": self._key(operation, self.config.ors_api_key)},
                             json={"locations": points, "metrics": ["distance", "duration"], "units": "m"})

    def directions(self, points: list[Point], profile: Profile) -> DirectionsResponse:
        points = POINTS.validate_python(points)
        if profile not in {"foot-walking", "driving-car"} or not 2 <= len(points) <= 12:
            raise ValueError("unsupported directions profile or waypoint count")
        operation = Operation.DIRECTIONS
        return self._request(operation, DirectionsResponse, "POST",
                             f"https://api.heigit.org/openrouteservice/v2/directions/{profile}/geojson",
                             headers={"Authorization": self._key(operation, self.config.ors_api_key)},
                             json={"coordinates": points, "units": "m", "instructions": True})

    def forecast(self, point: Point, start: date, end: date, *, today: date) -> ForecastResponse:
        if not today <= start <= end or (end - today).days >= 16:
            raise ValueError("forecast dates outside the supported horizon")
        return self._request(Operation.WEATHER, ForecastResponse, "GET", "https://api.open-meteo.com/v1/forecast",
                             params={"longitude": point[0], "latitude": point[1], "timezone": "Asia/Kolkata",
                                     "start_date": start.isoformat(), "end_date": end.isoformat(),
                                     "daily": ",".join(key for key in DailyForecast.model_fields if key != "time")})

    def structured_headroom(self) -> int:
        headroom = getattr(self.meter, "token_headroom", None)
        return max(0, min(8000, headroom())) if headroom else 8000

    def structured(self, schema: type[T], system: str, payload: dict, *, max_tokens: int = 700) -> T:
        operation = Operation.GROQ
        api_key = self._key(operation, self.config.groq_api_key)
        prompt = json.dumps(payload, ensure_ascii=False)
        # UTF-8 byte count is a conservative text-token bound. Include schema and wrapper overhead.
        reserved_tokens = structured_reservation(schema, system, payload, max_tokens)
        if not 1 <= max_tokens <= 1500 or reserved_tokens > 8000:
            raise ProviderError(operation, "prompt_budget_exceeded")
        reservation = self.meter.reserve(operation, tokens=reserved_tokens)
        tokens = None
        started = time.perf_counter()
        status = None
        try:
            model = ChatGroq(model=self.config.groq_model, api_key=SecretStr(api_key),
                             http_client=self.client, max_tokens=max_tokens, temperature=0,
                             timeout=self.config.provider_timeout_seconds, max_retries=0,
                             reasoning_effort="low")
            reply = model.with_structured_output(schema, method="json_schema", strict=True, include_raw=True).invoke(
                [("system", system), ("human", prompt)]
            )
            status = 200
            usage = reply["raw"].usage_metadata or {}
            tokens = usage.get("total_tokens")
            if not isinstance(reply.get("parsed"), schema):
                error = reply.get("parsing_error")
                details = [{"field": ".".join(map(str, item["loc"])), "reason": item["type"]}
                           for item in error.errors(include_input=False, include_context=False, include_url=False)
                           if item["type"] != "extra_forbidden"] if isinstance(error, ValidationError) else []
                raise ProviderError(operation, "invalid_structured_output", status, diagnostics=details)
            return reply["parsed"]
        except ProviderError:
            raise
        except Exception as exc:
            status = getattr(exc, "status_code", None)
            code = "rate_limited" if status == 429 else "request_failed"
            raise ProviderError(operation, code, status if isinstance(status, int) else None) from None
        finally:
            self.attempts.append((operation, time.perf_counter() - started, tokens, status))
            self.meter.settle(reservation, tokens=tokens)
