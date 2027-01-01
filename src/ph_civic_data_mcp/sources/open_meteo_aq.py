"""Open-Meteo Air Quality API — public, no auth.

Fills the gap left by AQICN removal in v0.1.8. PM2.5, PM10, NO2, SO2, O3, CO
plus European and US AQI, for any lat/lng. Coverage confirmed live for PH.
https://open-meteo.com/en/docs/air-quality-api
"""

from __future__ import annotations

import math
from datetime import datetime, timezone

from ph_civic_data_mcp._mcp import mcp
from ph_civic_data_mcp.models.climate import AirQuality
from ph_civic_data_mcp.utils.cache import CACHES, cache_key
from ph_civic_data_mcp.utils.envelope import failure_result
from ph_civic_data_mcp.utils.geo import GeoResolveError, resolve_to_coords
from ph_civic_data_mcp.utils.http import CLIENT, fetch_with_retry, log_stderr

OPEN_METEO_AQ_URL = "https://air-quality-api.open-meteo.com/v1/air-quality"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aqi_category(aqi: int | None) -> str | None:
    """Open-Meteo uses the US EPA category scale for us_aqi."""
    if aqi is None:
        return None
    if aqi <= 50:
        return "Good"
    if aqi <= 100:
        return "Moderate"
    if aqi <= 150:
        return "Unhealthy for Sensitive Groups"
    if aqi <= 200:
        return "Unhealthy"
    if aqi <= 300:
        return "Very Unhealthy"
    return "Hazardous"


def _first(val: list | None) -> float | int | None:
    if not val:
        return None
    return val[0] if isinstance(val, list) else val


def _to_int(val: float | int | None) -> int | None:
    if val is None:
        return None
    try:
        return int(round(float(val)))
    except (TypeError, ValueError):
        return None


def _as_dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


@mcp.tool(
    title="Air quality at a Philippine location",
    tags={"air-quality", "environment", "open-meteo", "philippines"},
    annotations={
        "title": "Air quality at a Philippine location",
        "readOnlyHint": True,
        "idempotentHint": True,
        "openWorldHint": True,
        "destructiveHint": False,
    },
)
async def get_air_quality(location: str) -> dict:
    """Current modeled air quality for a Philippine city via Open-Meteo (no API key).

    Returns PM2.5, PM10, CO, NO2, SO2, and O3, plus European AQI and US AQI
    with category interpretation. Covers about 80 major PH cities through a
    local coordinate table. measured_at is always UTC, never Asia/Manila
    time. Examples:

      get_air_quality("Manila")     # modeled estimates for Metro Manila
      get_air_quality("Cebu City")  # modeled estimates for Cebu City
      get_air_quality("Davao")      # modeled estimates for Davao City

    On failure: a location not in the coordinate table returns data_status
    "invalid_request", with validation_error true and a caveat naming the
    location. An Open-Meteo fetch failure returns data_status
    "unavailable", with upstream_error true and the real error text in
    caveats. A response with no time, an unparseable time, no pollutant, or an
    invalid pollutant or AQI value returns data_status "indeterminate", with upstream_error true and
    a caveat naming the problem.

    Args:
        location: City or municipality name, such as "Manila", "Cebu City", or "Davao".
    """
    ckey = cache_key({"tool": "aq", "loc": location.strip().lower()})
    cache = CACHES["open_meteo_aq"]
    if ckey in cache:
        return cache[ckey]

    try:
        coords = await resolve_to_coords(location)
    except GeoResolveError as exc:
        return failure_result(
            "Open-Meteo Air Quality",
            OPEN_METEO_AQ_URL,
            f"Could not resolve coordinates ({exc}).",
            location=location,
        )
    if coords is None:
        return failure_result(
            "Open-Meteo Air Quality",
            OPEN_METEO_AQ_URL,
            f"No coordinates known for '{location}'. Try a major PH city.",
            validation_error=True,
            location=location,
        )

    lat, lng = coords
    params = {
        "latitude": lat,
        "longitude": lng,
        "current": ",".join(
            [
                "pm10",
                "pm2_5",
                "carbon_monoxide",
                "nitrogen_dioxide",
                "sulphur_dioxide",
                "ozone",
                "european_aqi",
                "us_aqi",
            ]
        ),
        # UTC, not Asia/Manila: Open-Meteo's "current.time" carries no offset
        # of its own, so whatever zone we request is the zone we get back.
        # Requesting Manila local time and then labelling it UTC below shifted
        # every reading 8 hours into the future.
        "timezone": "UTC",
    }

    try:
        response = await fetch_with_retry(CLIENT, "GET", OPEN_METEO_AQ_URL, params=params)
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError(f"Open-Meteo AQ returned a non-object body: {type(payload).__name__}")
    except Exception as exc:
        log_stderr(f"Open-Meteo AQ error: {exc}")
        return failure_result(
            "Open-Meteo Air Quality",
            OPEN_METEO_AQ_URL,
            f"Open-Meteo AQ fetch failed: {type(exc).__name__}: {exc}",
            location=location,
            latitude=lat,
            longitude=lng,
        )

    current = _as_dict(payload.get("current"))
    pollutant_fields = (
        "pm2_5",
        "pm10",
        "carbon_monoxide",
        "nitrogen_dioxide",
        "sulphur_dioxide",
        "ozone",
    )
    missing_pollutants = [f for f in pollutant_fields if current.get(f) is None]
    if "time" not in current or len(missing_pollutants) == len(pollutant_fields):
        # A missing time or an all-None current block is not a real reading.
        # Assigning the server clock to measured_at fabricated a timestamp
        # for a measurement that never came back.
        missing = (["time"] if "time" not in current else []) + missing_pollutants
        return failure_result(
            "Open-Meteo Air Quality",
            OPEN_METEO_AQ_URL,
            f"Open-Meteo AQ sent no usable reading. Missing fields: {', '.join(missing)}.",
            data_status="indeterminate",
            location=location,
            latitude=lat,
            longitude=lng,
        )

    measured_at_raw = current.get("time")
    try:
        measured_at = datetime.fromisoformat(measured_at_raw)
        if measured_at.tzinfo is None:
            measured_at = measured_at.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        # A present but unparseable time is not a real reading either. Falling
        # back to the server clock published a made-up measured_at and cached
        # it, same failure shape as the missing-time case above.
        return failure_result(
            "Open-Meteo Air Quality",
            OPEN_METEO_AQ_URL,
            f"Open-Meteo AQ sent an unparseable current.time value: {measured_at_raw!r}.",
            data_status="indeterminate",
            location=location,
            latitude=lat,
            longitude=lng,
        )

    # Validate before rounding so a negative fraction cannot become a Good AQI.
    for field in (*pollutant_fields, "us_aqi", "european_aqi"):
        value = current.get(field)
        if value is None:
            continue
        try:
            if type(value) in (int, float) and value >= 0 and math.isfinite(value):
                continue
        except OverflowError:
            pass
        return failure_result(
            "Open-Meteo Air Quality",
            OPEN_METEO_AQ_URL,
            f"Open-Meteo AQ sent invalid current.{field}. Expected a finite nonnegative number.",
            data_status="indeterminate",
            location=location,
            latitude=lat,
            longitude=lng,
        )

    us_aqi = _to_int(current.get("us_aqi"))
    eu_aqi = _to_int(current.get("european_aqi"))

    aq = AirQuality(
        location=location,
        latitude=lat,
        longitude=lng,
        measured_at=measured_at,
        pm2_5=current.get("pm2_5"),
        pm10=current.get("pm10"),
        carbon_monoxide=current.get("carbon_monoxide"),
        nitrogen_dioxide=current.get("nitrogen_dioxide"),
        sulphur_dioxide=current.get("sulphur_dioxide"),
        ozone=current.get("ozone"),
        european_aqi=eu_aqi,
        us_aqi=us_aqi,
        aqi_category=_aqi_category(us_aqi),
        data_retrieved_at=_now(),
    ).model_dump(mode="json")

    cache[ckey] = aq
    return aq
