"""NOAA IBTrACS — International Best Track Archive for Climate Stewardship.

Historical tropical cyclone tracks from NOAA NCEI. Filters to Western Pacific
basin (WP) and flags tracks that passed through the Philippine Area of
Responsibility. Uses the ERDDAP tabledap CSV endpoint — stable URL, no auth.
https://www.ncei.noaa.gov/products/international-best-track-archive
"""

from __future__ import annotations

import asyncio
import csv
from datetime import datetime, timezone
from math import isfinite

from ph_civic_data_mcp._mcp import mcp
from ph_civic_data_mcp.models.climate import HistoricalTyphoon
from ph_civic_data_mcp.utils.cache import CACHES, cache_key
from ph_civic_data_mcp.utils.envelope import failure_envelope, failure_result
from ph_civic_data_mcp.utils.geo import haversine_km
from ph_civic_data_mcp.utils.http import (
    CLIENT,
    MAX_RETRIES,
    RETRY_DELAYS,
    RETRY_STATUSES,
    RETRYABLE_EXCEPTIONS,
    log_stderr,
)

ERDDAP_LAST3Y_URL = "https://erddap.aoml.noaa.gov/hdb/erddap/tabledap/IBTRACS_last3years.csv"
ERDDAP_SINCE1980_URL = "https://erddap.aoml.noaa.gov/hdb/erddap/tabledap/IBTrACS_since1980_1.csv"

# Columns we want (ERDDAP names them `latitude`/`longitude`, not `lat`/`lon`)
ERDDAP_COLUMNS = [
    "sid",
    "name",
    "season",
    "basin",
    "iso_time",
    "latitude",
    "longitude",
    "wmo_wind",
    "wmo_pres",
    "usa_wind",
    "usa_pres",
    "tokyo_wind",
    "tokyo_pres",
]

PAR_BOUNDARY_URL = "https://www.pagasa.dost.gov.ph/learning-tools/philippine-area-of-responsibility"
MAX_NEARBY_RADIUS_KM = 1_000.0

# Every column _accumulate_storm reads by name. A drifted header missing one
# of these parses every row to nothing, and the old code read that silently
# as a legitimate zero-storm season.
REQUIRED_COLUMNS = {"sid", "name", "season", "basin", "iso_time", "latitude", "longitude"}
WIND_COLUMNS = {"wmo_wind", "usa_wind", "tokyo_wind"}
PRESSURE_COLUMNS = {"wmo_pres", "usa_pres", "tokyo_pres"}


class IBTrACSSchemaError(RuntimeError):
    """The ERDDAP CSV header is missing a column the parser depends on.

    Raised right after the header row is read, so a drifted header returns
    an upstream_error instead of a cached, silently empty result.
    """


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _f(val: str | None) -> float | None:
    if val is None or val == "" or val.upper() == "NAN":
        return None
    try:
        number = float(val)
    except ValueError:
        return None
    return number if isfinite(number) else None


def _parse_time(val: str | None) -> datetime | None:
    if not val:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(val, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _in_par(lat: float | None, lng: float | None) -> bool:
    if lat is None or lng is None:
        return False
    # West edge follows (5N 115E), (15N 115E), (21N 120E), (25N 120E).
    # The other three edges close the polygon at 135E and 5N.
    if not 5.0 <= lat <= 25.0 or lng > 135.0:
        return False
    progress_along_diagonal = min(1.0, max(0.0, (lat - 15.0) / 6.0))
    return lng >= 115.0 + 5.0 * progress_along_diagonal


def _accumulate_storm(
    header: list[str],
    row: list[str],
    storms: dict[str, dict],
    search_center: tuple[float, float] | None = None,
) -> bool:
    """Parse one IBTrACS CSV data row and fold it into its storm's aggregate.

    Returns True when the row carried a sid and was folded into a storm,
    False when it was skipped. The caller counts the True rows, so a header
    plus a units row plus an empty data row is not read as real data.
    """

    def col(name: str) -> str | None:
        if name not in header:
            return None
        idx = header.index(name)
        return row[idx] if idx < len(row) else None

    sid = col("sid")
    if not sid:
        return False
    lat = _f(col("latitude"))
    lng = _f(col("longitude"))
    # wmo_wind is often null for WP storms; fall back to JTWC (usa) then JMA (tokyo).
    wind = _f(col("wmo_wind"))
    if wind is None:
        wind = _f(col("usa_wind"))
    if wind is None:
        wind = _f(col("tokyo_wind"))
    pres = _f(col("wmo_pres"))
    if pres is None:
        pres = _f(col("usa_pres"))
    if pres is None:
        pres = _f(col("tokyo_pres"))
    t = _parse_time(col("iso_time"))
    season = _f(col("season"))
    if (
        lat is None
        or lng is None
        or not (-90 <= lat <= 90 and -180 <= lng <= 360)
        or not t
        or season is None
        or not season.is_integer()
        or col("basin") != "WP"
    ):
        return False
    if lng > 180:
        lng -= 360

    entry = storms.setdefault(
        sid,
        {
            "sid": sid,
            "name": col("name") or "UNNAMED",
            "season": int(season),
            "basin": col("basin") or "WP",
            "max_wind_kt": None,
            "min_pressure_mb": None,
            "start_time_utc": None,
            "end_time_utc": None,
            "track_points": 0,
            "passed_within_par": False,
            "closest_sample_km": None,
            "closest_sample_time_utc": None,
        },
    )
    entry["track_points"] += 1
    if wind is not None:
        prev = entry["max_wind_kt"]
        if prev is None or wind > prev:
            entry["max_wind_kt"] = wind
    if pres is not None:
        prev = entry["min_pressure_mb"]
        if prev is None or pres < prev:
            entry["min_pressure_mb"] = pres
    if t is not None:
        if entry["start_time_utc"] is None or t < entry["start_time_utc"]:
            entry["start_time_utc"] = t
        if entry["end_time_utc"] is None or t > entry["end_time_utc"]:
            entry["end_time_utc"] = t
    if _in_par(lat, lng):
        entry["passed_within_par"] = True
    if search_center is not None:
        distance = haversine_km(*search_center, lat, lng)
        previous = entry["closest_sample_km"]
        if previous is None or distance < previous:
            entry["closest_sample_km"] = distance
            entry["closest_sample_time_utc"] = t
    return True


async def _stream_storms(
    url: str, search_center: tuple[float, float] | None = None
) -> tuple[int, dict[str, dict]]:
    """Stream the ERDDAP CSV and aggregate storms row by row.

    Reads response.aiter_lines() instead of buffering the whole body into
    response.text and then a full list(reader) of every row, which is what
    the old code did before parsing a single one. The since-1980 file runs
    to tens of thousands of rows, most for storms nobody asked for.

    No early exit once `limit` storms match: the caller sorts matches by
    start_time_utc descending and keeps the most recent `limit`, and this
    feed arrives in the archive's own (oldest-first) row order, so stopping
    early would silently swap "the `limit` most recent PAR storms" for "the
    first `limit` PAR storms encountered", the wrong set, not just a
    truncated one. This function still reads every row; it only avoids
    holding the whole body and every parsed row in memory at once.

    Retries the connection the way fetch_with_retry does, reusing the same
    status codes, exception classes, and delay ladder. fetch_with_retry
    itself can't wrap a streaming response, and a streaming read can't be
    resumed mid-body, so a retry here restarts the whole read and resets its
    own row count and storms dict per attempt.
    """
    last_exc: Exception | None = None
    for attempt in range(MAX_RETRIES):
        parsed_rows = 0
        header: list[str] | None = None
        seen_units_row = False
        storms: dict[str, dict] = {}
        try:
            async with CLIENT.stream("GET", url) as response:
                if response.status_code in RETRY_STATUSES and attempt < MAX_RETRIES - 1:
                    await asyncio.sleep(RETRY_DELAYS[attempt])
                    continue
                response.raise_for_status()
                async for raw_line in response.aiter_lines():
                    row = next(csv.reader([raw_line]))
                    if header is None:
                        header = row
                        missing = REQUIRED_COLUMNS - set(header)
                        if missing:
                            raise IBTrACSSchemaError(
                                f"ERDDAP header is missing required column(s): {sorted(missing)}."
                            )
                        if not (WIND_COLUMNS & set(header)):
                            raise IBTrACSSchemaError(
                                "ERDDAP header has no wind column "
                                "(wmo_wind, usa_wind, or tokyo_wind)."
                            )
                        if not (PRESSURE_COLUMNS & set(header)):
                            raise IBTrACSSchemaError(
                                "ERDDAP header has no pressure column "
                                "(wmo_pres, usa_pres, or tokyo_pres)."
                            )
                        continue
                    if not seen_units_row:
                        seen_units_row = True
                        continue
                    if _accumulate_storm(header, row, storms, search_center):
                        parsed_rows += 1
            return parsed_rows, storms
        except RETRYABLE_EXCEPTIONS as exc:
            last_exc = exc
            if attempt < MAX_RETRIES - 1:
                await asyncio.sleep(RETRY_DELAYS[attempt])
                continue
            raise
    if last_exc:
        raise last_exc
    raise RuntimeError("unreachable")


@mcp.tool(
    title="Historical typhoon tracks through the PAR",
    tags={"ibtracs", "noaa", "philippines", "typhoon"},
    annotations={
        "title": "Historical typhoon tracks through the PAR",
        "readOnlyHint": True,
        "idempotentHint": True,
        "openWorldHint": True,
        "destructiveHint": False,
    },
)
async def get_historical_typhoons_ph(
    year: int | None = None,
    limit: int = 30,
    start_year: int | None = None,
    end_year: int | None = None,
    center_lat: float | None = None,
    center_lon: float | None = None,
    radius_km: float | None = None,
) -> list[dict] | dict:
    """Historical tropical cyclone tracks that passed through the Philippine AOR.

    Sourced from NOAA IBTrACS (International Best Track Archive), the
    authoritative global archive for tropical cyclone tracks. Filtered to the
    Western Pacific basin and coordinates inside the Philippine Area of
    Responsibility, aggregated per storm. The result streams the source CSV
    row by row and returns the most recent storms that crossed the PAR,
    sorted by start time. Returns peak intensity, minimum pressure, and
    track period. Examples:

      get_historical_typhoons_ph()                     # last 3 years, up to 30 storms
      get_historical_typhoons_ph(year=2024)             # season 2024, up to 30 storms
      get_historical_typhoons_ph(year=2024, limit=10)   # season 2024, up to 10 storms

    On failure: a stream error, a response with no data rows, or a CSV
    header missing a required column returns a dict. data_status is
    "unavailable", upstream_error is true, and results is empty, with the
    real error text in caveats.

    Args:
        year: Season year. None returns recent (last 3 years).
        limit: Max storms to return (default 30).
        start_year: First included season, 1980 onward. Omit year if set.
        end_year: Last included season. Defaults to the current year when
                  start_year is set.
        center_lat: Latitude of a search point. Supply center_lon and radius_km.
        center_lon: Longitude of a search point.
        radius_km: Match storms with a published track point in this radius.
                   Nearby filtering includes points outside the PAR. The
                   distance is to a sampled point, and does not measure impact.
    """
    limit = max(1, min(int(limit), 100))
    current_year = _now().year
    if (
        (year is not None and (start_year is not None or end_year is not None))
        or (start_year is None and end_year is not None)
        or any(
            requested is not None and not 1980 <= requested <= current_year
            for requested in (year, start_year, end_year)
        )
        or (start_year is not None and end_year is not None and start_year > end_year)
    ):
        return failure_result(
            "NOAA IBTrACS",
            ERDDAP_SINCE1980_URL,
            "Give one year or a start_year and optional end_year, from 1980 through this season.",
            validation_error=True,
            results=[],
        )
    supplied = (center_lat is not None, center_lon is not None, radius_km is not None)
    if (
        (any(supplied) and not all(supplied))
        or (center_lat is not None and not -90 <= center_lat <= 90)
        or (center_lon is not None and not -180 <= center_lon <= 180)
        or (radius_km is not None and not 0 < radius_km <= MAX_NEARBY_RADIUS_KM)
    ):
        return failure_result(
            "NOAA IBTrACS",
            ERDDAP_SINCE1980_URL,
            "Supply center_lat, center_lon, and radius_km together and in range (up to 1,000 km).",
            validation_error=True,
            results=[],
        )
    search_center = (center_lat, center_lon) if all(supplied) else None
    ckey = cache_key(
        {
            "tool": "ibtracs",
            "year": year,
            "limit": limit,
            "start_year": start_year,
            "end_year": end_year,
            "search_center": search_center,
            "radius_km": radius_km,
        }
    )
    cache = CACHES["ibtracs_tracks"]
    if ckey in cache:
        return cache[ckey]

    historical = year is not None or start_year is not None
    base_url = ERDDAP_SINCE1980_URL if historical else ERDDAP_LAST3Y_URL
    # ERDDAP tabledap query: cols after ?, filters after & (column names raw, values quoted if string)
    query_parts = [",".join(ERDDAP_COLUMNS), 'basin="WP"']
    if year is not None:
        query_parts.append(f"season={int(year)}")
    if start_year is not None:
        query_parts.extend(
            [f"season>={int(start_year)}", f"season<={int(end_year or current_year)}"]
        )
    full_url = f"{base_url}?{'&'.join(query_parts)}"

    try:
        parsed_rows, storms = await _stream_storms(full_url, search_center)
    except Exception as exc:
        log_stderr(f"IBTrACS error: {exc}")
        return failure_envelope(
            "NOAA IBTrACS",
            base_url,
            f"IBTrACS ERDDAP endpoint unavailable ({type(exc).__name__}: {exc}).",
            license="Public domain (NOAA)",
        )

    # Codex cross-model finding: line_count counted physical CSV lines, so a
    # header, a units row, and one empty data row all passed a `< 3` check
    # and cached a bare []. Count rows that actually reached a storm instead.
    if parsed_rows == 0:
        return failure_envelope(
            "NOAA IBTrACS",
            base_url,
            "IBTrACS response had no data rows — likely an upstream/format issue.",
            license="Public domain (NOAA)",
        )

    results: list[dict] = []
    if radius_km is None:
        matches = [s for s in storms.values() if s["passed_within_par"]]
    else:
        matches = [
            s
            for s in storms.values()
            if s["closest_sample_km"] is not None and s["closest_sample_km"] <= radius_km
        ]
    matches.sort(
        key=lambda s: s.get("start_time_utc") or datetime.min.replace(tzinfo=timezone.utc),
        reverse=True,
    )
    retrieved_at = _now()
    for entry in matches[:limit]:
        storm = HistoricalTyphoon(
            sid=entry["sid"],
            name=entry["name"],
            season=entry["season"],
            basin=entry["basin"],
            max_wind_kt=entry["max_wind_kt"],
            min_pressure_mb=entry["min_pressure_mb"],
            start_time_utc=entry["start_time_utc"],
            end_time_utc=entry["end_time_utc"],
            track_points=entry["track_points"],
            passed_within_par=entry["passed_within_par"],
            data_retrieved_at=retrieved_at,
        )
        result = {
            **storm.model_dump(mode="json"),
            "source_url": full_url,
            "license": "Public domain (NOAA)",
            "par_boundary_source_url": PAR_BOUNDARY_URL,
            "selection": "recorded PAR track point"
            if search_center is None
            else "nearby recorded track point",
        }
        if search_center is not None:
            result.update(
                center_lat=center_lat,
                center_lon=center_lon,
                radius_km=radius_km,
                closest_sample_km=round(entry["closest_sample_km"], 2),
                closest_sample_time_utc=entry["closest_sample_time_utc"].isoformat(),
            )
        results.append(result)

    cache[ckey] = results
    return results
