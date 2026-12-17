"""Validate locations and routes before handing them to downstream scheduling."""

import unicodedata
from dataclasses import dataclass
from itertools import combinations, pairwise
from math import asin, cos, radians, sin, sqrt
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from src.tools.providers import (
    Bounds, DirectionsResponse, MatrixResponse, PlaceFeature, Point, Profile,
    ProviderError, Providers, Segment,
)


def normalized(value: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKC", value).casefold()
                   if c.isalnum() or unicodedata.category(c).startswith("M"))


def distance_m(first: Point, second: Point) -> float:
    lon1, lat1 = map(radians, first)
    lon2, lat2 = map(radians, second)
    value = sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin((lon2 - lon1) / 2) ** 2
    return 12_742_000 * asin(sqrt(min(1, value)))


class DestinationContext(BaseModel):
    city: str
    region: str
    centroid: Point
    bounds: Bounds
    is_region: bool = False
    county: str | None = None

    @field_validator("city", "region")
    @classmethod
    def require_name(cls, value: str) -> str:
        if not normalized(value):
            raise ValueError("usable city and region are required")
        return value.strip()

    @model_validator(mode="after")
    def validate_bounds(self):
        west, south, east, north = self.bounds
        if not west < east or not south < north or not inside(self.centroid, self.bounds):
            raise ValueError("invalid destination bounds")
        # Prevent a parent region or country-size envelope from passing as a city.
        if east - west > 1.5 or north - south > 1.5:
            raise ValueError("destination scope is too broad")
        return self


class EntityQuery(BaseModel):
    name: str
    aliases: tuple[str, ...] = ()
    address: str | None = None


class LocationResult(BaseModel):
    status: Literal["verified", "unresolved", "ambiguous"]
    point: Point | None = None
    provider: Literal["ors", "geoapify"] | None = None
    rejected: int = 0
    reason: str | None = None


class DestinationResolution(BaseModel):
    status: Literal["verified", "ambiguous", "unresolved"]
    candidates: list[DestinationContext] = Field(default_factory=list)

    @property
    def context(self) -> DestinationContext | None:
        return self.candidates[0] if self.status == "verified" else None


def inside(point: Point, bounds: Bounds) -> bool:
    west, south, east, north = bounds
    return west <= point[0] <= east and south <= point[1] <= north


def is_indian(feature: PlaceFeature) -> bool:
    properties = feature.properties
    return (properties.country_a or properties.country_code or properties.country).casefold() in {
        "ind", "in", "india",
    }


def validate_destination(name: str, features: list[PlaceFeature]) -> DestinationContext | None:
    return resolve_destination(name, features).context


def resolve_destination(name: str, features: list[PlaceFeature]) -> DestinationResolution:
    city, state, county = (name.split(",") + ["", ""])[:3]
    expected_region = "" if normalized(state) == "india" else normalized(state)
    expected_county = normalized(county).removesuffix("district")
    matches = [
        feature for feature in features if is_indian(feature)
        and normalized(feature.properties.name) == normalized(city)
        and (not expected_region
             or normalized(feature.properties.region or feature.properties.state) == expected_region)
        and (not expected_county or normalized(feature.properties.county).removesuffix("district") == expected_county)
        and ((feature.properties.layer or feature.properties.result_type) in {
              "locality", "localadmin", "city", "town", "village", "hamlet", "municipality", "isolated_dwelling"
             }
             or ((feature.properties.layer or feature.properties.result_type) in {"state", "region"}
                 and normalized(feature.properties.region or feature.properties.state) == normalized(city)))
        and (feature.properties.region or feature.properties.state)
    ]
    if not matches:
        return DestinationResolution(status="unresolved")
    candidates = []
    for match in matches:
        lon, lat = match.geometry.coordinates
        prop = match.properties
        candidate = DestinationContext(
            city=prop.name, region=prop.region or prop.state, county=prop.county or None,
            centroid=(lon, lat), bounds=(lon - 0.25, lat - 0.25, lon + 0.25, lat + 0.25),
            is_region=(prop.layer or prop.result_type) in {"state", "region"},
        )
        candidates.append(candidate)
    ambiguous = any(
        normalized(left.region) != normalized(right.region) or distance_m(left.centroid, right.centroid) > 5000
        for left, right in combinations(candidates, 2)
    )
    if not ambiguous:
        return DestinationResolution(status="verified", candidates=candidates[:1])
    distinct = []
    for candidate in candidates:
        if not any(normalized(other.region) == normalized(candidate.region)
                   and distance_m(other.centroid, candidate.centroid) <= 500 for other in distinct):
            distinct.append(candidate)
    return DestinationResolution(status="ambiguous", candidates=distinct)


def attraction_place(feature: PlaceFeature, context: DestinationContext, *,
                     expanded: bool = False) -> LocationResult | None:
    """Validate an identified Places record independently of text geocoding."""
    props = feature.properties
    point = feature.geometry.coordinates
    countries = {normalized(value) for value in (props.country_a, props.country_code, props.country) if value}
    regions = {normalized(value) for value in (props.region, props.state) if value}
    categories = ("tourism.sights", "tourism.attraction", "beach")
    if (not props.place_id.strip() or not normalized(props.name) or not countries
            or not countries <= {"in", "ind", "india"}
            or regions - {normalized(context.region)}
            or not any(value == category or value.startswith(category + ".")
                       for value in props.categories for category in categories)
            or not (68 <= point[0] <= 98 and 6 <= point[1] <= 38)
            or not inside(point, sightseeing_bounds(context, expanded=expanded))
            or distance_m(context.centroid, point) > (35000 if expanded else 25000)):
        return None
    return LocationResult(status="verified", point=point, provider="geoapify", reason="structured_places")


def sightseeing_bounds(context: DestinationContext, *, expanded: bool = False) -> Bounds:
    if not expanded:
        return context.bounds
    lon, lat = context.centroid
    # The rectangle is only a provider filter. A separate radial check caps sightseeing distance.
    width = min(0.5, 35 / (111 * cos(radians(lat))))
    height = 35 / 111
    return lon - width, lat - height, lon + width, lat + height


def match_location(query: EntityQuery, context: DestinationContext,
                   features: list[PlaceFeature], provider: Literal["ors", "geoapify"]) -> LocationResult:
    names = {normalized(name) for name in (query.name, *query.aliases) if normalized(name)}
    city, region = normalized(context.city), normalized(context.region)
    candidates = []
    for feature in features:
        prop = feature.properties
        label = prop.label or prop.formatted
        contexts = {normalized(value) for value in (prop.city, prop.locality, prop.county, *label.split(","))}
        if not is_indian(feature) or not inside(feature.geometry.coordinates, context.bounds):
            continue
        feature_region = normalized(prop.region or prop.state)
        local_match = any(value == city or value.startswith(city + "zone") for value in contexts)
        distance = distance_m(context.centroid, feature.geometry.coordinates)
        near = distance <= 12000
        same_district = bool(context.county and any(
            value.removesuffix("district") == normalized(context.county).removesuffix("district")
            for value in contexts)) and distance <= 25000
        if (feature_region and feature_region != region
                or not local_match and not (feature_region == region and (near or same_district or context.is_region))):
            continue
        if (prop.layer or prop.result_type) in {
                "locality", "localadmin", "county", "region", "country", "street", "neighbourhood", "city", "suburb",
        }:
            continue
        if not names.intersection({normalized(prop.name), normalized(label.split(",")[0])}):
            continue
        if query.address and normalized(query.address) not in normalized(label):
            continue
        candidates.append(feature)
    rejected = len(features) - len(candidates)
    if not candidates:
        return LocationResult(status="unresolved", rejected=rejected, reason="no_matching_entity")
    if any(distance_m(left.geometry.coordinates, right.geometry.coordinates) > 500
           for left, right in combinations(candidates, 2)):
        return LocationResult(status="ambiguous", rejected=rejected, reason="separated_same_name_matches")
    best = max(candidates, key=lambda item: item.properties.confidence or 0)
    return LocationResult(status="verified", point=best.geometry.coordinates, provider=provider, rejected=rejected)


def locate(providers: Providers, query: EntityQuery, context: DestinationContext) -> LocationResult:
    search = ", ".join(part for part in (query.name, query.address, context.city, context.region, "India") if part)
    errors = []
    rejected = 0
    ambiguous = False
    for source, request in (
        ("ors", lambda: providers.geocode(search, context.bounds)),
        ("geoapify", lambda: providers.geoapify_geocode(search)),
    ):
        try:
            result = match_location(query, context, request().features, source)
        except ProviderError as exc:
            errors.append(f"{source}:{exc.code}")
            continue
        rejected += result.rejected
        if result.status == "verified":
            return result.model_copy(update={"rejected": rejected})
        ambiguous |= result.status == "ambiguous"
    return LocationResult(status="ambiguous" if ambiguous else "unresolved", rejected=rejected,
                          reason=";".join(errors) or "no_unique_geocode")


@dataclass(frozen=True)
class NetworkMatrix:
    distances_m: list[list[float | None]]
    durations_s: list[list[float | None]]
    profile: Profile
    points: tuple[Point, ...]


def validate_matrix(response: MatrixResponse, points: list[Point], profile: Profile) -> NetworkMatrix:
    size = len(points)
    if len(set(points)) != size or size < 2:
        raise ValueError("matrix requires distinct waypoints")
    query = response.metadata.get("query", {})
    if not isinstance(query, dict) or query.get("units", "m") != "m":
        raise ValueError("unexpected matrix units")
    grids = (response.distances, response.durations)
    if any(len(grid) != size or any(len(row) != size for row in grid) for grid in grids):
        raise ValueError("invalid matrix dimensions")
    for i in range(size):
        for j in range(size):
            distance, duration = response.distances[i][j], response.durations[i][j]
            if i == j and (distance != 0 or duration != 0):
                raise ValueError("matrix diagonal must be zero")
            if (distance is None) != (duration is None):
                raise ValueError("matrix reachability is inconsistent")
            if i != j and distance is not None and (
                not distance or not duration or distance + 1000 < distance_m(points[i], points[j])
            ):
                raise ValueError("invalid network matrix cell")
    return NetworkMatrix(response.distances, response.durations, profile, tuple(points))


class RouteResult(BaseModel):
    status: Literal["verified_network", "matrix_only", "straight_line_only", "unresolved"]
    profile: Profile
    distance_m: float | None = None
    duration_s: float | None = None
    geometry: list[Point] | None = None
    segments: list[Segment] | None = None


def validate_route(response: DirectionsResponse, points: list[Point], profile: Profile) -> RouteResult:
    feature = response.features[0]
    geometry = feature.geometry.coordinates
    props = feature.properties
    segments = props.segments
    indices = props.way_points
    if len(indices) != len(points) or len(segments) != len(points) - 1 or not points:
        raise ValueError("missing route segments or waypoints")
    if indices[0] != 0 or indices[-1] != len(geometry) - 1 or any(
        a >= b for a, b in pairwise(indices)
    ):
        raise ValueError("route waypoint indices do not match geometry")
    snap_limit = 150 if profile == "foot-walking" else 350
    if any(distance_m(point, geometry[index]) > snap_limit for point, index in zip(points, indices)):
        raise ValueError("route snapped too far from the requested waypoints")
    if distance_m(points[0], geometry[0]) + distance_m(points[-1], geometry[-1]) > (
        distance_m(points[0], geometry[-1]) + distance_m(points[-1], geometry[0]) + 5
    ):
        raise ValueError("route waypoint order is reversed")
    for segment, left, right in zip(segments, indices, indices[1:]):
        if not segment.distance or not segment.duration or (
            segment.distance + 5 < distance_m(geometry[left], geometry[right])
        ):
            raise ValueError("invalid route segment")
    if (abs(sum(leg.distance for leg in segments) - props.summary.distance) > 2
            or abs(sum(leg.duration for leg in segments) - props.summary.duration) > 2):
        raise ValueError("route summary and segments disagree")
    return RouteResult(status="verified_network", profile=profile, distance_m=props.summary.distance,
                       duration_s=props.summary.duration, geometry=geometry, segments=segments)


def route_legs(providers: Providers, points: list[Point], profile: Profile) -> list[RouteResult]:
    """Verify one ordered directions response and retain geometry for each segment."""
    response = providers.directions(points, profile)
    validated = validate_route(response, points, profile)
    feature = response.features[0]
    indices = feature.properties.way_points
    return [
        RouteResult(status="verified_network", profile=profile, distance_m=segment.distance,
                    duration_s=segment.duration, geometry=validated.geometry[left:right + 1], segments=[segment])
        for segment, (left, right) in zip(feature.properties.segments, pairwise(indices))
    ]


def route(providers: Providers, points: list[Point | None], profile: Profile,
          matrix: NetworkMatrix | None = None, indices: tuple[int, int] | None = None) -> RouteResult:
    if len(points) < 2 or any(point is None for point in points):
        return RouteResult(status="unresolved", profile=profile)
    known = [point for point in points if point is not None]
    try:
        return validate_route(providers.directions(known, profile), known, profile)
    except (ProviderError, ValueError):
        if matrix and indices and len(known) == 2 and matrix.profile == profile:
            a, b = indices
            if (0 <= a < len(matrix.points) and 0 <= b < len(matrix.points)
                    and (matrix.points[a], matrix.points[b]) == tuple(known)):
                distance, duration = matrix.distances_m[a][b], matrix.durations_s[a][b]
                if distance is not None and duration is not None and distance > 0 and duration > 0:
                    return RouteResult(status="matrix_only", profile=profile, distance_m=distance, duration_s=duration)
        return RouteResult(status="straight_line_only", profile=profile,
                           distance_m=sum(distance_m(first, second) for first, second in pairwise(known)))
