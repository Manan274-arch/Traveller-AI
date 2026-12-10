import sys
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from importlib.metadata import version
from math import asin, cos, isfinite, radians, sin, sqrt
from pathlib import Path
from time import perf_counter, sleep

from dotenv import dotenv_values
from openrouteservice import Client, exceptions
from requests import Response
from requests.exceptions import ConnectionError, HTTPError, RequestException, SSLError


Coordinate = tuple[float, float]
JAIPUR_NAMES = ("Hawa Mahal", "Amber Fort", "City Palace")
CITY_BOUNDS = {
    "Jaipur": (75.65, 26.75, 76.00, 27.10),
    "Kyoto": (135.60, 34.87, 135.90, 35.15),
}
QUOTA_HEADERS = ("X-RateLimit-Limit", "X-RateLimit-Remaining", "X-RateLimit-Reset", "Retry-After")


@dataclass(frozen=True)
class Landmark:
    name: str
    city: str
    country: str
    country_code: str
    aliases: tuple[str, ...]


LANDMARKS = (
    Landmark("Hawa Mahal", "Jaipur", "India", "IND", ("Palace of Winds", "Hawa Mahal Palace")),
    Landmark("Amber Fort", "Jaipur", "India", "IND", ("Amer Fort", "Amber Palace", "Amer Palace")),
    Landmark("City Palace", "Jaipur", "India", "IND", ("Jaipur City Palace", "City Palace Jaipur")),
    Landmark("Kinkaku-ji", "Kyoto", "Japan", "JPN", ("Kinkakuji", "Golden Pavilion", "金閣寺")),
    Landmark("Nishiki Market", "Kyoto", "Japan", "JPN", ("Nishiki Ichiba", "錦市場")),
)


class CheckFailed(Exception):
    """An API or validation failure with a safe diagnostic."""


class CheckSkipped(Exception):
    """A check that cannot proceed without a prerequisite."""


@dataclass
class Attempt:
    endpoint: str
    latency: float
    status: int | None
    quota: dict[str, str]
    error: str


@dataclass
class TestResult:
    name: str
    status: str
    detail: str
    attempts: list[Attempt]


def retry_delay(value: str | None) -> float:
    if value is None:
        return 2.0
    try:
        return max(2.0, float(int(value)))
    except (ValueError, OverflowError):
        try:
            return max(2.0, (parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return float("inf")


class OrsRun:
    def __init__(self, api_key: str) -> None:
        self.api_key = api_key
        self.attempts: list[Attempt] = []
        self.last_response: Response | None = None
        self.blocked_endpoints: set[str] = set()
        self.authentication_failed = False
        self.client = Client(
            key=api_key,
            timeout=20,
            retry_over_query_limit=False,
            requests_kwargs={
                "allow_redirects": False,
                "hooks": {"response": self.capture_response},
            },
        )

    def capture_response(self, response: Response, **kwargs: object) -> None:
        self.last_response = response
        # Surface HTTP errors here so the SDK cannot perform hidden 503 retries.
        if response.status_code != 200:
            raise HTTPError(response=response)

    def request(self, endpoint: str, call: Callable[[], dict]) -> dict:
        if self.authentication_failed:
            raise CheckSkipped("The shared ORS key was rejected.")
        if endpoint in self.blocked_endpoints:
            raise CheckSkipped("ORS reported a rate limit or quota error for this endpoint.")

        for attempt in range(2):
            self.last_response = None
            started = perf_counter()
            error = ""
            retryable = False
            try:
                data = call()
            except HTTPError as failure:
                response = failure.response
                status = response.status_code if response is not None else None
                code = None
                if response is not None:
                    try:
                        body = response.json()
                        api_error = body.get("error") if isinstance(body, dict) else None
                        code = api_error.get("code") if isinstance(api_error, dict) else None
                    except ValueError:
                        pass
                if status in {401, 403}:
                    self.authentication_failed = True
                    error = f"ORS denied access (HTTP {status}). Check the key and its permissions."
                elif status == 429:
                    self.blocked_endpoints.add(endpoint)
                    error = "ORS rate limit or quota reached (HTTP 429)."
                elif endpoint == "Directions" and (status == 404 or code in (2009, 2010)):
                    error = f"No route or routable waypoint found (HTTP {status})."
                else:
                    retryable = status in {500, 502, 503, 504}
                    error = f"ORS request failed (HTTP {status})."
                    if type(code) is int:
                        error += f" ORS error code {code}."
            except (exceptions.Timeout, ConnectionError) as failure:
                error = f"Network failure ({type(failure).__name__})."
                retryable = not isinstance(failure, SSLError)
            except (exceptions.HTTPError, ValueError, KeyError):
                error = "ORS returned malformed JSON or unexpected response metadata."
            except (exceptions.ValidationError, RequestException) as failure:
                error = f"ORS request failed ({type(failure).__name__})."
            finally:
                elapsed = perf_counter() - started
                response = self.last_response
                status = response.status_code if response is not None else None
                quota = {
                    name: response.headers[name].replace(self.api_key, "[REDACTED]")
                    for name in QUOTA_HEADERS if response is not None and name in response.headers
                }
                self.attempts.append(Attempt(endpoint, elapsed, status, quota, error))

            if not error:
                if not isinstance(data, dict):
                    raise CheckFailed("ORS returned an unexpected JSON structure.")
                return data
            if retryable and attempt == 0:
                delay = retry_delay(quota.get("Retry-After"))
                if delay <= 10:
                    print(f"  {error} Retrying once in {delay:.1f}s.")
                    sleep(delay)
                    continue
            raise CheckFailed(error)

        raise AssertionError("An ORS request must finish within two attempts.")


def is_number(value: object) -> bool:
    return type(value) in (int, float) and isfinite(value)


def read_coordinate(value: object) -> Coordinate:
    if not isinstance(value, (tuple, list)) or len(value) != 2 or not all(map(is_number, value)):
        raise CheckFailed("Expected a finite [longitude, latitude] coordinate pair.")
    longitude, latitude = value
    if not -180 <= longitude <= 180 or not -90 <= latitude <= 90:
        raise CheckFailed("Coordinate is outside longitude or latitude bounds.")
    return float(longitude), float(latitude)


def distance_km(first: Coordinate, second: Coordinate) -> float:
    lon1, lat1 = map(radians, first)
    lon2, lat2 = map(radians, second)
    angle = sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin((lon2 - lon1) / 2) ** 2
    return 6371 * 2 * asin(sqrt(min(1.0, angle)))


def normalized_name(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return "".join(character for character in unicodedata.normalize("NFKD", value.casefold())
                   if character.isalnum())


def geocode_landmark(run: OrsRun, landmark: Landmark, resolved: dict[str, Coordinate]) -> str:
    response = run.request("Geocoding", lambda: run.client.pelias_search(
        text=f"{landmark.name}, {landmark.city}, {landmark.country}",
        country=landmark.country_code, size=5,
    ))
    features = response.get("features")
    if not isinstance(features, list) or not features:
        raise CheckFailed("No geocoding results were returned.")
    names = {normalized_name(name) for name in (landmark.name, *landmark.aliases)}
    west, south, east, north = CITY_BOUNDS[landmark.city]
    candidates: list[tuple[Coordinate, str, float | None]] = []
    for feature in features:
        if not isinstance(feature, dict):
            continue
        properties = feature.get("properties")
        geometry = feature.get("geometry")
        if not isinstance(properties, dict) or not isinstance(geometry, dict):
            continue
        label = properties.get("label")
        if not isinstance(label, str) or not label.strip() or geometry.get("type") != "Point":
            continue
        if not names.intersection({
            normalized_name(properties.get("name")), normalized_name(label.split(",")[0])
        }):
            continue
        country = properties.get("country")
        country_code = properties.get("country_a")
        if country_code is not None:
            if not isinstance(country_code, str) or country_code.upper() != landmark.country_code:
                continue
        elif normalized_name(country) != normalized_name(landmark.country):
            continue
        try:
            longitude, latitude = read_coordinate(geometry.get("coordinates"))
        except CheckFailed:
            continue
        if not (west <= longitude <= east and south <= latitude <= north):
            continue
        confidence = properties.get("confidence")
        candidates.append(((longitude, latitude), label, confidence if is_number(confidence) else None))

    if not candidates:
        raise CheckFailed("No result matched the landmark name, country, and intended city bounds.")
    coordinate, label, confidence = candidates[0]
    if any(distance_km(coordinate, candidate[0]) > 0.5 for candidate in candidates[1:]):
        raise CheckFailed("Ambiguous geocode. Matching results were more than 500 m apart.")
    resolved[landmark.name] = coordinate
    score = f"{confidence:.3f}" if confidence is not None else "unavailable"
    return f"{label.replace(run.api_key, '[REDACTED]')} | [lon, lat] {coordinate} | confidence {score}"


def get_locations(resolved: dict[str, Coordinate], names: tuple[str, ...]) -> list[Coordinate]:
    missing = [name for name in names if name not in resolved]
    if missing:
        raise CheckSkipped(f"Missing validated geocodes: {', '.join(missing)}.")
    locations = [read_coordinate(resolved[name]) for name in names]
    if len(set(locations)) != len(locations):
        raise CheckFailed("Different attractions resolved to identical coordinates.")
    return locations


def test_directions(
    run: OrsRun, resolved: dict[str, Coordinate], names: tuple[str, str], profile: str
) -> str:
    locations = get_locations(resolved, names)
    response = run.request("Directions", lambda: run.client.directions(
        locations, profile=profile, format="geojson", units="m", instructions=False,
    ))
    features = response.get("features")
    if not isinstance(features, list) or not features or not isinstance(features[0], dict):
        raise CheckFailed("No route was returned.")
    route = features[0]
    geometry = route.get("geometry")
    points = geometry.get("coordinates") if isinstance(geometry, dict) else None
    if not isinstance(points, list) or len(points) < 2 or geometry.get("type") != "LineString":
        raise CheckFailed("Route geometry was not a valid GeoJSON LineString.")
    line = [read_coordinate(point) for point in points]
    if distance_km(locations[0], line[0]) > 1 or distance_km(locations[1], line[-1]) > 1:
        raise CheckFailed("Geometry endpoints did not match the requested waypoint order within 1 km.")
    properties = route.get("properties")
    summary = properties.get("summary") if isinstance(properties, dict) else None
    metres = summary.get("distance") if isinstance(summary, dict) else None
    seconds = summary.get("duration") if isinstance(summary, dict) else None
    if not is_number(metres) or not is_number(seconds) or metres <= 0 or seconds <= 0:
        raise CheckFailed("Route distance or duration was missing or invalid.")
    if metres / 1000 + 0.05 < distance_km(line[0], line[-1]):
        raise CheckFailed("Reported route distance was shorter than its straight-line geometry.")
    print(f"  Geometry: {len(line)} vertices in [lon, lat] order, from {line[0]} to {line[-1]}")
    return f"{metres / 1000:.2f} km | {seconds / 60:.2f} min | {len(line)} geometry vertices"


def test_matrix(run: OrsRun, resolved: dict[str, Coordinate]) -> str:
    locations = get_locations(resolved, JAIPUR_NAMES)
    response = run.request("Matrix", lambda: run.client.distance_matrix(
        locations, profile="driving-car", metrics=["distance", "duration"], units="m",
    ))
    size = len(JAIPUR_NAMES)
    distances, durations = response.get("distances"), response.get("durations")
    for values in (distances, durations):
        if not isinstance(values, list) or len(values) != size or any(
            not isinstance(row, list) or len(row) != size for row in values
        ):
            raise CheckFailed("Both matrix metrics must be 3x3.")
        for index, row in enumerate(values):
            if not is_number(row[index]) or abs(row[index]) > 0.01:
                raise CheckFailed("Expected zero on the diagonal of both matrices.")
            if any(value is not None and (not is_number(value) or value < 0) for value in row):
                raise CheckFailed("Matrix contained invalid distance or duration values.")

    unreachable = []
    for row in range(size):
        for column in range(size):
            distance_missing = distances[row][column] is None
            duration_missing = durations[row][column] is None
            if distance_missing != duration_missing:
                raise CheckFailed("Distance and duration disagree about reachability.")
            if distance_missing:
                unreachable.append(f"{JAIPUR_NAMES[row]} to {JAIPUR_NAMES[column]}")
            elif row != column and (distances[row][column] <= 0 or durations[row][column] <= 0):
                raise CheckFailed("Distinct attractions had a zero-distance or zero-duration route.")

    for label, values, divisor in (("Distance (km)", distances, 1000), ("Duration (min)", durations, 60)):
        print(f"  {label} | rows are origins, columns are destinations")
        print(f"  {'From / To':<15}" + "".join(f"{name:>15}" for name in JAIPUR_NAMES))
        for name, row in zip(JAIPUR_NAMES, values):
            cells = ["unreachable" if value is None else f"{value / divisor:.2f}" for value in row]
            print(f"  {name:<15}" + "".join(f"{cell:>15}" for cell in cells))
    if unreachable:
        raise CheckFailed(f"Unreachable pairs: {', '.join(unreachable)}.")
    return "Both 3x3 matrices have zero diagonals and all six directed pairs are reachable."


def run_test(run: OrsRun, name: str, test: Callable[[], str]) -> TestResult:
    print(f"\n{name}")
    start = len(run.attempts)
    try:
        detail, status = test(), "PASS"
    except CheckFailed as error:
        detail, status = str(error), "FAIL"
    except CheckSkipped as error:
        detail, status = str(error), "SKIPPED"
    return TestResult(name, status, detail, run.attempts[start:])


def print_report(results: list[TestResult], attempts: list[Attempt], missing_key: bool) -> None:
    print(f"\nOpenRouteService feasibility report (SDK {version('openrouteservice')})")
    if any(attempt.status == 200 for attempt in attempts):
        print("PASS | Authentication | ORS accepted the key on an endpoint request.")
    elif any(attempt.status in {401, 403} for attempt in attempts):
        print("FAIL | Authentication | Key or permissions rejected.")
    else:
        reason = "ORS_API_KEY is missing in the root .env." if missing_key else "No successful HTTP response."
        print(f"SKIPPED | Authentication | {reason}")
    for result in results:
        print(f"{result.status} | {result.name} | {result.detail}")
        for number, attempt in enumerate(result.attempts, start=1):
            quota = ", ".join(f"{name}={value}" for name, value in attempt.quota.items())
            status = f"HTTP {attempt.status}" if attempt.status is not None else "no HTTP response"
            print(f"  Attempt {number} | {attempt.latency:.2f}s | {status} | {quota or 'quota headers unavailable'}")
            if attempt.error:
                print(f"  {attempt.error}")
    for endpoint in ("Geocoding", "Directions", "Matrix"):
        calls = [attempt for attempt in attempts if attempt.endpoint == endpoint]
        print(f"{endpoint}: {len(calls)} calls | {sum(call.latency for call in calls):.2f}s request time")
    print(f"Total API calls attempted: {len(attempts)}. Request times exclude retry waits.")
    if all(result.status == "PASS" for result in results):
        print("Technical conclusion: geocoding, driving, walking, and the driving matrix passed.")
    else:
        print("Technical conclusion: ORS technical feasibility remains incomplete.")
    print("Quota headers are reported as returned. Their windows and account allowances may differ.")
    print("Durations are routing estimates. Live traffic, train, flight, and public transport schedules were not tested.")


def main() -> int:
    env_path = Path(__file__).resolve().parents[1] / ".env"
    api_key = (dotenv_values(env_path).get("ORS_API_KEY") or "").strip()
    result_names = [f"Geocode: {landmark.name}" for landmark in LANDMARKS]
    result_names += ["Drive: Hawa Mahal to Amber Fort", "Walk: Hawa Mahal to City Palace", "Jaipur driving matrix"]
    if not api_key:
        results = [TestResult(name, "SKIPPED", "ORS_API_KEY is missing in the root .env.", []) for name in result_names]
        print_report(results, [], missing_key=True)
        return 1

    run = OrsRun(api_key)
    resolved: dict[str, Coordinate] = {}
    results = []
    for name, landmark in zip(result_names, LANDMARKS):
        results.append(run_test(run, name, lambda: geocode_landmark(run, landmark, resolved)))
    results.append(run_test(run, result_names[-3], lambda: test_directions(
        run, resolved, ("Hawa Mahal", "Amber Fort"), "driving-car",
    )))
    results.append(run_test(run, result_names[-2], lambda: test_directions(
        run, resolved, ("Hawa Mahal", "City Palace"), "foot-walking",
    )))
    results.append(run_test(run, result_names[-1], lambda: test_matrix(run, resolved)))
    print_report(results, run.attempts, missing_key=False)
    return 0 if all(result.status == "PASS" for result in results) else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    raise SystemExit(main())
