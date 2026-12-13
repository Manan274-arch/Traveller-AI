"""Check Open-Meteo forecast and historical data for two Indian destinations."""

from datetime import date, datetime, timedelta, timezone
from math import isfinite
from statistics import median
from time import perf_counter

import httpx

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
DESTINATIONS = {"Jaipur": (26.915458, 75.818982), "Gokarna": (14.543963, 74.318442)}
DAYS = 7
MAX_REQUESTS = 6
INDIA_OFFSET = timedelta(hours=5, minutes=30)
ARCHIVE_START = date(2025, 12, 13)
FORECAST_UNITS = {
    "temperature_2m_min": "°C",
    "temperature_2m_max": "°C",
    "precipitation_probability_max": "%",
    "precipitation_sum": "mm",
    "weather_code": "wmo code",
    "wind_speed_10m_max": "km/h",
    "sunrise": "iso8601",
    "sunset": "iso8601",
}
ARCHIVE_UNITS = {field: FORECAST_UNITS[field] for field in (
    "temperature_2m_min", "temperature_2m_max", "precipitation_sum",
)}
WEATHER_CODES = {
    0: "Clear", 1: "Mainly clear", 2: "Partly cloudy", 3: "Overcast",
    45: "Fog", 48: "Rime fog",
    51: "Light drizzle", 53: "Moderate drizzle", 55: "Dense drizzle",
    56: "Light freezing drizzle", 57: "Dense freezing drizzle",
    61: "Slight rain", 63: "Moderate rain", 65: "Heavy rain",
    66: "Light freezing rain", 67: "Heavy freezing rain",
    71: "Slight snow", 73: "Moderate snow", 75: "Heavy snow", 77: "Snow grains",
    80: "Slight rain showers", 81: "Moderate rain showers", 82: "Violent rain showers",
    85: "Slight snow showers", 86: "Heavy snow showers",
    95: "Thunderstorm", 96: "Thunderstorm with slight hail", 99: "Thunderstorm with heavy hail",
}


def fetch(client: httpx.Client, url: str, params: dict, timings: list[float]) -> dict | None:
    if len(timings) >= MAX_REQUESTS:
        return None
    started = perf_counter()
    try:
        response = client.get(url, params=params)
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            print("  Unexpected JSON structure.")
            return None
        return payload
    except httpx.HTTPStatusError as exc:
        print(f"  HTTP {exc.response.status_code}")
    except (httpx.RequestError, ValueError) as exc:
        print(f"  Request or decoding error: {type(exc).__name__}")
    finally:
        latency = (perf_counter() - started) * 1000
        timings.append(latency)
        print(f"  Response latency: {latency:.0f} ms")
    return None


def valid_value(field: str, value: object, day: date) -> bool:
    if field in {"sunrise", "sunset"}:
        try:
            timestamp = datetime.fromisoformat(value) if isinstance(value, str) else None
        except ValueError:
            return False
        return bool(timestamp and "T" in value and timestamp.date() == day
                    and timestamp.utcoffset() in {None, INDIA_OFFSET})
    if field == "weather_code":
        return type(value) is int and value in WEATHER_CODES
    if type(value) not in {int, float} or not isfinite(value):
        return False
    if field == "precipitation_probability_max":
        return 0 <= value <= 100
    if field in {"precipitation_sum", "wind_speed_10m_max"}:
        return value >= 0
    return True


def inspect_daily(payload: dict, expected_units: dict[str, str], start: date) -> list[dict] | None:
    daily = payload.get("daily")
    units = payload.get("daily_units")
    if not isinstance(daily, dict) or not isinstance(units, dict):
        print("  Missing daily values or unit metadata.")
        return None

    dates = [start + timedelta(days=index) for index in range(DAYS)]
    timezone_name = payload.get("timezone")
    offset = payload.get("utc_offset_seconds")
    timezone_ok = timezone_name in {"Asia/Kolkata", "Asia/Calcutta"} and offset == 19800
    print(f"  Timezone: {timezone_name}, UTC offset {offset}s ({'OK' if timezone_ok else 'unexpected'})")
    dates_ok = daily.get("time") == [day.isoformat() for day in dates]
    if not dates_ok:
        print(f"  Expected dates starting {start}; API returned {daily.get('time')}.")

    rows = [dict() for _ in dates]
    complete = True
    for field, expected_unit in expected_units.items():
        values = daily.get(field)
        unit = units.get(field)
        unit_ok = isinstance(unit, str) and unit.casefold() == expected_unit.casefold()
        if not isinstance(values, list) or len(values) != DAYS:
            print(f"  {field}: expected {DAYS} values, got {len(values) if isinstance(values, list) else 'none'}")
            complete = False
            continue
        valid_count = 0
        for row, day, value in zip(rows, dates, values):
            if valid_value(field, value, day):
                row[field] = value
                valid_count += 1
        print(f"  {field}: {valid_count}/{DAYS} valid [{unit}]"
              + ("" if unit_ok else f", expected [{expected_unit}]"))
        complete &= valid_count == DAYS and unit_ok
    if not (complete and timezone_ok and dates_ok):
        return None

    if any(row["temperature_2m_min"] > row["temperature_2m_max"] for row in rows):
        print("  Found a minimum temperature above the daily maximum.")
        return None
    if "sunrise" in expected_units and any(
        datetime.fromisoformat(row["sunrise"]).time() >= datetime.fromisoformat(row["sunset"]).time()
        for row in rows
    ):
        print("  Found a sunrise at or after sunset.")
        return None
    return [{"date": day.isoformat(), **row} for day, row in zip(dates, rows)]


def evaluate(client: httpx.Client, name: str, coordinates: tuple[float, float],
             timings: list[float]) -> bool:
    latitude, longitude = coordinates
    common = {
        "latitude": latitude, "longitude": longitude, "timezone": "auto",
        "temperature_unit": "celsius", "wind_speed_unit": "kmh",
        "precipitation_unit": "mm",
    }
    print(f"\n{name} ({latitude}, {longitude})")
    print(" Forecast")
    india_today = datetime.now(timezone(INDIA_OFFSET)).date()
    forecast = fetch(client, FORECAST_URL, {
        **common, "daily": ",".join(FORECAST_UNITS), "forecast_days": DAYS,
    }, timings)
    rows = inspect_daily(forecast, FORECAST_UNITS, india_today) if forecast else None
    if rows:
        print("  Date       | Min / max °C | Max precip % | Precip mm | Max wind km/h | Daylight IST | WMO")
        for row in rows:
            code = row["weather_code"]
            sunrise = datetime.fromisoformat(row["sunrise"]).strftime("%H:%M")
            sunset = datetime.fromisoformat(row["sunset"]).strftime("%H:%M")
            print(f"  {row['date']} | {row['temperature_2m_min']:5.1f} / {row['temperature_2m_max']:4.1f}"
                  f" | {row['precipitation_probability_max']:12.0f} | {row['precipitation_sum']:9.1f}"
                  f" | {row['wind_speed_10m_max']:13.1f} | {sunrise}-{sunset}  | {code} {WEATHER_CODES[code]}")

    history_ok = evaluate_history(client, coordinates, timings)
    return rows is not None and history_ok


def evaluate_history(client: httpx.Client, coordinates: tuple[float, float],
                     timings: list[float]) -> bool:
    latitude, longitude = coordinates
    print(" Historical sample (ERA5 reanalysis)")
    archive = fetch(client, ARCHIVE_URL, {
        "latitude": latitude, "longitude": longitude, "timezone": "auto", "daily": ",".join(ARCHIVE_UNITS), "models": "era5",
        "start_date": ARCHIVE_START.isoformat(),
        "end_date": (ARCHIVE_START + timedelta(days=DAYS - 1)).isoformat(),
    }, timings)
    history = inspect_daily(archive, ARCHIVE_UNITS, ARCHIVE_START) if archive else None
    if history:
        lowest = min(row["temperature_2m_min"] for row in history)
        highest = max(row["temperature_2m_max"] for row in history)
        rain = sum(row["precipitation_sum"] for row in history)
        print(f"  {history[0]['date']} to {history[-1]['date']}: {lowest:.1f}-{highest:.1f} °C,"
              f" {rain:.1f} mm total precipitation.")
    return history is not None


def main() -> int:
    print("Weather data by Open-Meteo (https://open-meteo.com/), CC BY 4.0 "
          "(https://creativecommons.org/licenses/by/4.0/); reformatted for this report.")
    print("Standard forecast: 7 days by default, up to 16 depending on model coverage.")
    print("Free hosted API: non-commercial use; published ceilings of 600/min, 5,000/hour,"
          " 10,000/day, and 300,000/month.")
    print("Historical reanalysis can support multi-year seasonal summaries. "
          "Climate model projections describe long-term patterns, not trip-date weather.")
    timings: list[float] = []
    with httpx.Client(timeout=20.0, follow_redirects=False) as client:
        results = [evaluate(client, name, coords, timings) for name, coords in DESTINATIONS.items()]
    print(f"\nWeather API request attempts: {len(timings)}/{MAX_REQUESTS}.")
    if timings:
        print(f"Latency min / median / max: {min(timings):.0f} / {median(timings):.0f} / {max(timings):.0f} ms.")
    return 0 if all(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
