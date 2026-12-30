"""PAGASA — weather forecast, typhoons, alerts.

Primary: PAGASA TenDay API (requires PAGASA_API_TOKEN).
Fallback: Open-Meteo (free, no key) — automatic when token absent.

Landmines (from validation log):
- 3: PANaHON banned as fallback; use Open-Meteo instead
- 4: PAGASA Excel files discontinued Aug 31, 2025; never reference
"""

from __future__ import annotations

import asyncio
import os
import re
from datetime import date as date_cls
from datetime import datetime, timedelta, timezone
from math import isfinite
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup
from dateutil import parser as date_parser

from ph_civic_data_mcp._mcp import mcp
from ph_civic_data_mcp.models.weather import DailyForecast, Typhoon, WeatherForecast
from ph_civic_data_mcp.sources.pagasa_warnings import (
    CAP_FEED_URL,
    fetch_cap_alerts,
    parse_timestamp,
)
from ph_civic_data_mcp.sources.psgc import exact_area_code
from ph_civic_data_mcp.utils.cache import CACHES, cache_key
from ph_civic_data_mcp.utils.envelope import (
    DATA_STATUS_INDETERMINATE,
    DATA_STATUS_UNAVAILABLE,
    failure_envelope,
    failure_result,
)
from ph_civic_data_mcp.utils.geo import (
    GeoResolveError,
    exact_place,
    normalize_region,
    resolve_to_coords,
)
from ph_civic_data_mcp.utils.http import CLIENT, fetch_with_retry, log_stderr

PAGASA_LICENSE = "Public — PAGASA bulletin pages"

PAGASA_API_BASE = "https://tenday.pagasa.dost.gov.ph/api/v1"
OPEN_METEO_BASE = "https://api.open-meteo.com/v1/forecast"
PAGASA_TC_BULLETIN_URL = (
    "https://bagong.pagasa.dost.gov.ph/tropical-cyclone/severe-weather-bulletin"
)
PAGASA_MAIN_URL = "https://bagong.pagasa.dost.gov.ph/"
OPEN_METEO_LICENSE = "Open-Meteo CC BY 4.0"
_PHILIPPINE_TIME = timezone(timedelta(hours=8))


def _now() -> datetime:
    return datetime.now(timezone.utc)


class OpenMeteoMalformedResponseError(RuntimeError):
    """Open-Meteo sent HTTP 200 with no daily forecast entries.

    days is always 1-10, so an empty or missing daily.time array is never a
    real zero-day forecast. Raised so get_weather_forecast reports this as
    indeterminate and never caches it as a real answer.
    """


def _wind_direction(degrees: float | None) -> str | None:
    if degrees is None:
        return None
    dirs = [
        "N",
        "NNE",
        "NE",
        "ENE",
        "E",
        "ESE",
        "SE",
        "SSE",
        "S",
        "SSW",
        "SW",
        "WSW",
        "W",
        "WNW",
        "NW",
        "NNW",
    ]
    idx = int((degrees + 11.25) // 22.5) % 16
    return dirs[idx]


async def _forecast_point(location: str) -> tuple[float, float] | None:
    return await resolve_to_coords(location)


async def _open_meteo_forecast(location: str, lat: float, lng: float, days: int) -> dict:
    params = {
        "latitude": lat,
        "longitude": lng,
        "daily": ",".join(
            [
                "temperature_2m_max",
                "temperature_2m_min",
                "precipitation_sum",
                "windspeed_10m_max",
                "winddirection_10m_dominant",
                "weathercode",
            ]
        ),
        "timezone": "Asia/Manila",
        "forecast_days": days,
    }
    response = await fetch_with_retry(CLIENT, "GET", OPEN_METEO_BASE, params=params)
    response.raise_for_status()
    try:
        payload = response.json()
    except ValueError as exc:
        raise OpenMeteoMalformedResponseError("Open-Meteo did not return JSON") from exc
    daily = payload.get("daily") if isinstance(payload, dict) else None
    dates = daily.get("time") if isinstance(daily, dict) else None
    if not isinstance(dates, list) or not dates:
        raise OpenMeteoMalformedResponseError("Open-Meteo response carried no daily.time entries")

    daily_forecasts: list[DailyForecast] = []
    for i, d in enumerate(dates[:days]):
        try:
            iso_date = date_cls.fromisoformat(d)
        except (TypeError, ValueError):
            continue
        observation = DailyForecast(
            date=iso_date,
            temp_min_c=_safe_get(daily, "temperature_2m_min", i),
            temp_max_c=_safe_get(daily, "temperature_2m_max", i),
            rainfall_mm=_safe_get(daily, "precipitation_sum", i),
            wind_speed_kph=_safe_get(daily, "windspeed_10m_max", i),
            wind_direction=_wind_direction(_safe_get(daily, "winddirection_10m_dominant", i)),
            weather_description=_weather_code_description(_safe_get(daily, "weathercode", i)),
        )
        if any(
            value is not None for key, value in observation.model_dump().items() if key != "date"
        ):
            daily_forecasts.append(observation)

    if not daily_forecasts:
        raise OpenMeteoMalformedResponseError("Open-Meteo returned no usable dated observations")
    forecast = WeatherForecast(
        location=location,
        forecast_issued=None,
        days=daily_forecasts,
        data_source="open_meteo",
        data_retrieved_at=_now(),
    )
    return {
        **forecast.model_dump(mode="json"),
        "source": "Open-Meteo",
        "source_url": str(response.request.url),
        "license": OPEN_METEO_LICENSE,
        "latitude": lat,
        "longitude": lng,
    }


def _safe_get(d: dict, key: str, idx: int) -> float | None:
    arr = d.get(key)
    if not isinstance(arr, list) or idx >= len(arr):
        return None
    val = arr[idx]
    if val is None or isinstance(val, bool):
        return None
    try:
        number = float(val)
    except (TypeError, ValueError):
        return None
    return number if isfinite(number) else None


def _weather_code_description(code: float | None) -> str | None:
    if code is None:
        return None
    codes = {
        0: "Clear sky",
        1: "Mainly clear",
        2: "Partly cloudy",
        3: "Overcast",
        45: "Fog",
        48: "Depositing rime fog",
        51: "Light drizzle",
        53: "Moderate drizzle",
        55: "Dense drizzle",
        61: "Slight rain",
        63: "Moderate rain",
        65: "Heavy rain",
        71: "Slight snow fall",
        73: "Moderate snow fall",
        75: "Heavy snow fall",
        80: "Slight rain showers",
        81: "Moderate rain showers",
        82: "Violent rain showers",
        95: "Thunderstorm",
        96: "Thunderstorm with slight hail",
        99: "Thunderstorm with heavy hail",
    }
    return codes.get(int(code), f"Weather code {int(code)}")


async def _tenday_matches(record: dict, place: dict) -> bool:
    """Confirm the provider's stated area before assigning the caller's label."""
    province = record.get("province")
    city = record.get("city")
    municipality = record.get("municipality")
    if any(
        value is not None and not isinstance(value, str) for value in (province, city, municipality)
    ):
        return False
    if city and place["level"] != "city":
        return False
    if place["level"] == "province":
        if municipality or city or not province:
            return False
        label = province.strip()
        if not label.lower().endswith(" province") and not label.lower().startswith("province of "):
            label = "Province of " + label
    else:
        if not (city or municipality) or (city and municipality and city != municipality):
            return False
        label = (city or municipality).strip()
        if province:
            label += ", " + province.strip()
    actual = await exact_place(label)
    if not actual or actual["psgc_10digit_code"] != place["psgc_10digit_code"]:
        return False
    accepted = {place.get("psgc_code"), place["psgc_10digit_code"]}
    return all(record.get(k) is None or str(record[k]) in accepted for k in ("psgc_code", "psgc"))


async def _pagasa_api_forecast(
    location: str, days: int, token: str, *, place: dict | None = None
) -> dict | None:
    headers = {"Authorization": f"Bearer {token}"}
    field = "province" if place and place["level"] == "province" else "municipality"
    provider_name = location.strip()
    if place and ("," in provider_name or provider_name.isdigit()):
        # TenDay takes names. Verify the returned PSGC identity even when
        # the provider name is shared by several places.
        provider_name = place["name"]
    params = {field: provider_name}
    response = await fetch_with_retry(
        CLIENT, "GET", f"{PAGASA_API_BASE}/tenday/full", params=params, headers=headers
    )
    response.raise_for_status()
    try:
        payload = response.json()
    except ValueError:
        log_stderr("PAGASA TenDay API returned invalid JSON")
        return None
    if not payload:
        return None

    # `payload.get(...)` before a shape check crashed on a bare list of
    # non-dict items: Python evaluates the first `.get()` call regardless of
    # the isinstance guard later in the same `or` chain, so that guard was
    # dead code. Check the shape before touching `.get()` anywhere.
    if isinstance(payload, dict):
        forecast_record = payload
    elif isinstance(payload, list) and len(payload) == 1 and isinstance(payload[0], dict):
        forecast_record = payload[0]
    else:
        log_stderr(f"PAGASA TenDay API returned an unexpected shape: {type(payload).__name__}")
        return None
    if place is not None and not await _tenday_matches(forecast_record, place):
        return None
    raw_days = forecast_record.get("days") or forecast_record.get("forecast") or []
    if not isinstance(raw_days, list):
        log_stderr(f"PAGASA TenDay API 'days' field is not a list: {type(raw_days).__name__}")
        return None

    daily_forecasts: list[DailyForecast] = []
    for entry in raw_days[:days]:
        if not isinstance(entry, dict):
            continue
        try:
            d = date_cls.fromisoformat(str(entry.get("date", ""))[:10])
        except ValueError:
            continue
        # A real 0mm rainfall reading is falsy, so `entry.get("rainfall") or
        # entry.get("precip")` silently replaced it with the fallback key.
        rainfall = entry.get("rainfall")
        if rainfall is None:
            rainfall = entry.get("precip")
        # Same falsy-zero bug for temperature: a real 0 degree reading (rare
        # in the lowlands, real on Mount Pulag) fell through to the fallback.
        temp_min = entry.get("min_temp")
        if temp_min is None:
            temp_min = entry.get("tmin")
        temp_max = entry.get("max_temp")
        if temp_max is None:
            temp_max = entry.get("tmax")
        measurements = (temp_min, temp_max, rainfall, entry.get("wind_speed"))
        if any(isinstance(v, bool) for v in measurements):
            continue
        try:
            observation = DailyForecast(
                date=d,
                temp_min_c=temp_min,
                temp_max_c=temp_max,
                rainfall_mm=rainfall,
                wind_speed_kph=entry.get("wind_speed"),
                wind_direction=entry.get("wind_direction"),
                weather_description=entry.get("weather") or entry.get("description"),
            )
        except (ValueError, TypeError, OverflowError):
            continue
        values = observation.model_dump(exclude={"date"}, exclude_none=True)
        if any(isinstance(v, float) and not isfinite(v) for v in values.values()):
            continue
        if any(v != "" for v in values.values()):
            daily_forecasts.append(observation)

    if not daily_forecasts:
        return None

    forecast = WeatherForecast(
        location=location,
        forecast_issued=parse_timestamp(forecast_record.get("issued_at")),
        days=daily_forecasts,
        data_source="pagasa_api",
        data_retrieved_at=_now(),
    )
    return {
        **forecast.model_dump(mode="json"),
        "source": "PAGASA",
        "source_url": str(response.request.url),
        "license": PAGASA_LICENSE,
    }


@mcp.tool(
    title="Philippine weather forecast",
    tags={"forecast", "pagasa", "philippines", "weather"},
    annotations={
        "title": "Philippine weather forecast",
        "readOnlyHint": True,
        "idempotentHint": True,
        "openWorldHint": True,
        "destructiveHint": False,
    },
)
async def get_weather_forecast(
    location: str,
    days: int = 3,
    latitude: float | None = None,
    longitude: float | None = None,
) -> dict:
    """Get the weather forecast for a Philippine location.

    Uses the PAGASA TenDay API when PAGASA_API_TOKEN is set, and falls
    back to Open-Meteo when the token is absent or the PAGASA call fails.
    Supply latitude and longitude for a location outside the coordinate index.
    Examples:

      get_weather_forecast("Manila")             3-day default forecast
      get_weather_forecast("Cebu City", days=2)  2-day forecast
      get_weather_forecast("Wakanda")             unknown location, no coordinates found

    On failure, a missing coordinate returns data_status "empty". An Open-Meteo
    fetch failure, or a PSGC outage during location resolution, returns
    data_status "unavailable", upstream_error: true, days: [], and the
    real error in caveats. An Open-Meteo response with no daily forecast
    entries returns data_status "indeterminate" instead, and is never cached.

    Args:
        location: Municipality, city, or province name.
        days: Forecast days (1-10, default 3).
        latitude: Optional forecast point latitude. Supply longitude as well.
        longitude: Optional forecast point longitude. Explicit points use Open-Meteo.

    Returns: location, forecast_issued, days (date, temp_min_c, temp_max_c,
    rainfall_mm, wind_speed_kph, wind_direction, weather_description),
    data_source (pagasa_api|open_meteo), data_retrieved_at. The issue time is
    null when the provider does not publish it in its response.
    """
    days = max(1, min(int(days), 10))
    explicit_point = latitude is not None or longitude is not None
    if explicit_point and (
        latitude is None
        or longitude is None
        or not (-90 <= latitude <= 90 and -180 <= longitude <= 180)
    ):
        return failure_result(
            "Open-Meteo",
            OPEN_METEO_BASE,
            "Supply latitude and longitude together and in range.",
            validation_error=True,
            location=location,
            days=[],
            data_source="open_meteo",
        )
    key = cache_key(
        {
            "tool": "weather",
            "location": location.lower(),
            "days": days,
            "latitude": latitude,
            "longitude": longitude,
        }
    )
    cache = CACHES["pagasa_forecast"]
    if key in cache:
        return cache[key]

    token = os.environ.get("PAGASA_API_TOKEN")
    attempted_tenday = False
    tenday_error = None
    try:
        if not explicit_point and token:
            place = await exact_place(location)
            if place and place["level"] in {"city", "municipality", "province"}:
                attempted_tenday = True
                try:
                    result = await _pagasa_api_forecast(location, days, token, place=place)
                except (httpx.HTTPError, OSError) as exc:
                    tenday_error = type(exc).__name__
                    log_stderr(f"PAGASA TenDay request failed ({tenday_error})")
                else:
                    if result:
                        cache[key] = result
                        return result
        coords = (latitude, longitude) if explicit_point else await _forecast_point(location)
    except GeoResolveError as exc:
        log_stderr(f"get_weather_forecast PSGC resolve error: {exc}")
        return failure_result(
            "Open-Meteo",
            OPEN_METEO_BASE,
            f"PSGC location resolution failed ({exc}). Could not resolve '{location}'.",
            location=location,
            days=[],
            data_source="open_meteo",
        )
    if coords is None and attempted_tenday:
        caveat = (
            f"PAGASA TenDay request failed ({tenday_error})."
            if tenday_error
            else "PAGASA could not verify this forecast."
        )
        return failure_result(
            "PAGASA",
            PAGASA_API_BASE,
            f"{caveat} Supply coordinates to try Open-Meteo.",
            location=location,
            days=[],
            data_source="pagasa_api",
            data_status=DATA_STATUS_UNAVAILABLE if tenday_error else DATA_STATUS_INDETERMINATE,
            license=PAGASA_LICENSE,
        )
    if coords is None:
        return failure_result(
            "Open-Meteo",
            OPEN_METEO_BASE,
            f"No coordinates known for '{location}'. Provide latitude and longitude.",
            location=location,
            days=[],
            data_source="open_meteo",
            data_status="empty",
            license="Open-Meteo CC-BY 4.0",
        )

    lat, lng = coords
    try:
        result = await _open_meteo_forecast(location, lat, lng, days)
    except OpenMeteoMalformedResponseError as exc:
        log_stderr(f"get_weather_forecast malformed response: {exc}")
        return failure_result(
            "Open-Meteo",
            OPEN_METEO_BASE,
            f"Open-Meteo returned malformed data ({exc})",
            location=location,
            days=[],
            data_source="open_meteo",
            data_status=DATA_STATUS_INDETERMINATE,
        )
    except Exception as exc:
        log_stderr(f"get_weather_forecast error: {exc}")
        return failure_result(
            "Open-Meteo",
            OPEN_METEO_BASE,
            f"Open-Meteo fetch failed ({type(exc).__name__}: {exc})",
            location=location,
            days=[],
            data_source="open_meteo",
        )

    cache[key] = result
    return result


_CYCLONE_CATEGORY = (
    r"Super Typhoon|Severe Tropical Storm|Tropical Depression|Tropical Storm|Typhoon"
)
_CYCLONE_TITLE = re.compile(
    rf'\b({_CYCLONE_CATEGORY})\s+["“]?([A-Z][A-Za-z-]+)["”]?', re.IGNORECASE
)
_BULLETIN_TIME = r"(\d{1,2}:\d{2}\s*[AP]M)(?:\s+PHT)?\s+(\d{1,2}\s+[A-Za-z]+\s+\d{4})"
_BULLETIN_NUMBER = re.compile(r"Tropical Cyclone Bulletin\s+(?:No|Nr)\.?\s*(\d+)\b", re.I)
_CYCLONE_PAGE = ".tropical-cyclone-weather-bulletin-page .article-content"
_NO_CYCLONE = "no active tropical cyclone within the philippine area of responsibility"
_NO_WARNINGS = "no active warnings"


def _official_bulletin_link(href: str) -> str | None:
    url = urljoin(PAGASA_TC_BULLETIN_URL, href)
    try:
        parts = urlsplit(url)
        if (
            parts.scheme == "https"
            and parts.hostname
            in {
                "bagong.pagasa.dost.gov.ph",
                "www.pagasa.dost.gov.ph",
                "pagasa.dost.gov.ph",
                "pubfiles.pagasa.dost.gov.ph",
            }
            and parts.port in {None, 443}
            and parts.username is None
            and parts.password is None
        ):
            return url
    except ValueError:
        pass
    return None


def _bulletin_timestamp(text: str, marker: str) -> datetime | None:
    match = re.search(marker + r"\s+" + _BULLETIN_TIME, text, re.I)
    if not match:
        return None
    try:
        result = date_parser.parse(f"{match[2]} {match[1]}")
    except (ValueError, OverflowError):
        return None
    return result.replace(tzinfo=_PHILIPPINE_TIME)


def _signal_numbers(lines: list[str]) -> dict[str, int]:
    """Accept explicitly labelled whole areas in wind-signal rows."""
    numbers = {}
    for line in lines:
        match = re.fullmatch(
            r"(?:TCWS|(?:Tropical Cyclone Wind )?Signal)\s*(?:No\.?)?\s*([1-5])"
            r"\s*[-:]\s*([^:]{1,250})",
            line,
            re.I,
        )
        if not match or re.search(
            r"\b(?:portions?|including|except|exceptions?|excluding|remaining|"
            r"part of|mainland|coastal)\b",
            match[2],
            re.I,
        ):
            continue
        for area in re.split(r",\s*|;\s*|\s+and\s+", match[2].rstrip(".")):
            if re.fullmatch(r"[\w][\w .'-]{1,70}", area):
                numbers[area.strip()] = int(match[1])
    return numbers


def _parse_cyclone_card(content, now: datetime) -> dict | None:
    lines = [" ".join(line.split()) for line in content.stripped_strings]
    text = " ".join(lines)
    number = _BULLETIN_NUMBER.search(text)
    title = next(
        (
            match
            for line in lines
            if (match := _CYCLONE_TITLE.fullmatch(line))
            and match[2].lower() not in {"bulletin", "warning", "advisory", "information"}
        ),
        None,
    )
    issued = _bulletin_timestamp(text, r"\bIssued at")
    valid_until = _bulletin_timestamp(text, r"\b(?:Valid for broadcast until|Valid until)")
    if not (number and title and issued and valid_until):
        return None

    # A final bulletin, an archived bulletin, or a future bulletin cannot
    # establish an active signal. The current page must confirm any all-clear.
    if re.search(r"\b(?:final bulletin|terminated bulletin issuances)\b", text, re.I):
        return None
    if not issued <= now < valid_until:
        return None

    wind_match = re.search(
        r"maximum (?:sustained )?winds of\s*([\d,.]+)\s*(?:km/?h|kph)", text, re.I
    )
    wind = None
    if wind_match:
        try:
            wind = float(wind_match[1].replace(",", ""))
        except ValueError:
            pass
    outside = re.search(r"\boutside (?:the )?PAR\b", text, re.I)
    inside = re.search(r"\b(?:inside|within) (?:the )?PAR\b", text, re.I)
    within_par = bool(inside) if bool(inside) != bool(outside) else None

    # Keep inline markup together so it cannot separate an exclusion from its area.
    signal_rows = [
        " ".join(row.get_text(" ", strip=True).split())
        for row in content.select("p, li, tr")
        if not row.select_one("p, li, tr")
    ]
    signals = _signal_numbers(signal_rows)
    if re.search(r"\ball (?:wind )?signals (?:are|have been) lifted\b", text, re.I):
        signals = {}

    source_url = next(
        (
            url
            for a in content.find_all("a", href=True)
            if a["href"].lower().split("?")[0].endswith(".pdf")
            and (url := _official_bulletin_link(a["href"]))
        ),
        PAGASA_TC_BULLETIN_URL,
    )
    storm = Typhoon(
        local_name=title[2],
        category=title[1],
        max_winds_kph=wind,
        within_par=within_par,
        signal_numbers=signals,
        bulletin_datetime=issued,
    )
    return {
        **storm.model_dump(mode="json"),
        "bulletin_number": int(number[1]),
        "valid_until": valid_until.isoformat(),
        "source": "PAGASA",
        "source_url": source_url,
        "bulletin_url": source_url,
        "license": PAGASA_LICENSE,
        "data_retrieved_at": now.isoformat(),
    }


@mcp.tool(
    title="Active tropical cyclones in the PAR",
    tags={"hazard", "pagasa", "philippines", "typhoon"},
    annotations={
        "title": "Active tropical cyclones in the PAR",
        "readOnlyHint": True,
        "idempotentHint": True,
        "openWorldHint": True,
        "destructiveHint": False,
    },
)
async def get_active_typhoons() -> list[dict] | dict:
    """Read PAGASA's current cyclone bulletin page.

    Return a list of verified bulletins with their issue and validity times.
    An empty list requires the official page's explicit no-cyclone marker.
    Expired or unreadable bulletins return an indeterminate status. Check
    each original bulletin before using its warning or coverage details.
    """
    key = cache_key({"endpoint": "typhoons"})
    cache = CACHES["pagasa_typhoons"]
    now = _now()
    if key in cache:
        cached = cache[key]
        if not cached or all(datetime.fromisoformat(item["valid_until"]) > now for item in cached):
            return cached
        cache.pop(key, None)

    try:
        response = await fetch_with_retry(CLIENT, "GET", PAGASA_TC_BULLETIN_URL)
        response.raise_for_status()
    except Exception as exc:
        log_stderr(f"get_active_typhoons error: {exc}")
        return failure_envelope(
            "PAGASA",
            PAGASA_TC_BULLETIN_URL,
            f"PAGASA tropical cyclone bulletin unavailable ({type(exc).__name__}: {exc}).",
            license=PAGASA_LICENSE,
        )

    soup = BeautifulSoup(response.text, "lxml")
    sections = soup.select(_CYCLONE_PAGE)
    cards = [card for section in sections for card in (section.select(".panel-body") or [section])]
    if len(cards) == 1 and any(
        " ".join(h.get_text(" ", strip=True).lower().split()).rstrip(".") == _NO_CYCLONE
        for h in cards[0].select("h3")
    ):
        cache[key] = []
        return []

    results = [parsed for card in cards if (parsed := _parse_cyclone_card(card, now))]
    if results and len(results) == len(cards):
        cache[key] = results
        return results

    return failure_result(
        "PAGASA",
        PAGASA_TC_BULLETIN_URL,
        "PAGASA's current cyclone bulletin was not recognized or did not verify its validity.",
        data_status=DATA_STATUS_INDETERMINATE,
        license=PAGASA_LICENSE,
        results=results,
    )


@mcp.tool(
    title="PAGASA weather alerts",
    tags={"alert", "pagasa", "philippines", "weather"},
    annotations={
        "title": "PAGASA weather alerts",
        "readOnlyHint": True,
        "idempotentHint": True,
        "openWorldHint": True,
        "destructiveHint": False,
    },
)
async def get_weather_alerts(region: str | None = None) -> list[dict] | dict:
    """Read current public warnings published by PAGASA.

    Active warning records carry their affected areas, issue time, expiry
    and source URL. A region filter uses each area's PSGC codes before its description.
    An empty filtered result means the feed contained no matching record.
    Refer to PAGASA for warnings published outside the public alert feed.
    """
    key = cache_key({"endpoint": "alerts"})
    cache = CACHES["pagasa_alerts"]
    now = _now()
    try:
        response = await fetch_with_retry(CLIENT, "GET", PAGASA_MAIN_URL)
        response.raise_for_status()
        page_error = None
    except Exception as exc:
        log_stderr(f"get_weather_alerts error: {exc}")
        page_error = type(exc).__name__
    else:
        # Reuse a negative parse only if the just-fetched page is identical.
        if cache.get(key) == response.text:
            return []
        page = BeautifulSoup(response.text, "lxml")
        panels = page.select(".active-alerts")
        if panels and all(
            any(
                _NO_WARNINGS == " ".join(node.get_text(" ", strip=True).lower().split())
                for node in panel.select(".no-active-warnings")
            )
            for panel in panels
        ):
            cache[key] = response.text
            return []

    try:
        async with asyncio.timeout(8):
            records, complete = await fetch_cap_alerts(now)
    except Exception as exc:
        log_stderr(f"get_weather_alerts CAP error: {exc}")
        detail = f"{type(exc).__name__}: {exc}"
    else:
        if complete and records:
            # A snapshot of active rows omits pending warnings and later cancellations.
            try:
                return await _filter_warnings(records, region)
            except GeoResolveError:
                return failure_result(
                    "PSGC", CAP_FEED_URL, "Could not verify the requested area.", results=[]
                )
        detail = "The CAP documents did not verify any active warning."

    return failure_result(
        "PAGASA",
        CAP_FEED_URL,
        f"Warning state could not be verified. Homepage: {page_error or 'no confirmed marker'}. "
        f"CAP feed: {detail}",
        data_status=DATA_STATUS_UNAVAILABLE if page_error else DATA_STATUS_INDETERMINATE,
        license=PAGASA_LICENSE,
        results=[],
    )


async def _filter_warnings(records: list[dict], region: str | None) -> list[dict]:
    if not region:
        return records
    wanted = (normalize_region(region) or "").casefold()
    place = await exact_place(region) or {}
    codes = {region.strip(), place.get("psgc_code"), place.get("psgc_10digit_code")}

    def matches(area):
        if area["psgc_codes"]:
            return bool(codes.intersection(area["psgc_codes"]))
        label = area["area_description"]
        if (normalize_region(label) or "").casefold() == wanted:
            return True
        code = place.get("psgc_10digit_code")
        return bool(code and exact_area_code(normalize_region(label) or "") == code)

    return [w for w in records if any(matches(area) for area in w["affected_areas"])]
