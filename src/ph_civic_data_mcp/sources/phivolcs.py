"""PHIVOLCS — earthquakes, bulletins, volcano alert levels.

Landmines (from validation log):
- 1: never construct bulletin URLs; always parse hrefs
- 2: PHIVOLCS has broken SSL → use PHIVOLCS_CLIENT with verify=False
- bulletin 404s exist (~2016 era); catch and skip gracefully
"""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, timedelta, timezone
from math import isfinite
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup
from dateutil import parser as date_parser

from ph_civic_data_mcp._mcp import mcp
from ph_civic_data_mcp.models.earthquake import Earthquake
from ph_civic_data_mcp.utils.cache import CACHES, cache_key
from ph_civic_data_mcp.utils.envelope import (
    DATA_STATUS_EMPTY,
    DATA_STATUS_INDETERMINATE,
    failure_envelope,
    failure_result,
)
from ph_civic_data_mcp.utils.geo import haversine_km
from ph_civic_data_mcp.utils.http import PHIVOLCS_CLIENT, fetch_with_retry, log_stderr

PHIVOLCS_LICENSE = "Public — PHIVOLCS public bulletin pages"

# Every URL that reaches PHIVOLCS_CLIENT passes this allowlist first, whether
# an agent supplied it (get_earthquake_bulletin) or an upstream page did
# (the WOVODAT bulletin links). The client skips certificate checks, so a URL
# that escapes to another host would be fetched with no TLS check at all.
ALLOWED_BULLETIN_HOST_SUFFIX = ".phivolcs.dost.gov.ph"
MAX_REDIRECT_HOPS = 3

# Half the Earth's circumference: the largest distance a radius filter can
# ever mean. A bigger value only wastes the caller's own request.
MAX_RADIUS_KM = 20001.6
PHILIPPINE_TIME = timezone(timedelta(hours=8))


class PhivolcsHostError(ValueError):
    """A URL, or a redirect target, is not an https PHIVOLCS host."""


def _is_phivolcs_url(url: str) -> bool:
    """True only for an https URL on a PHIVOLCS host, with no userinfo or odd port.

    Parses the authority instead of matching a string, so
    `https://wovodat.phivolcs.dost.gov.ph@evil.example/` (userinfo),
    `//evil.example/` (scheme-relative), `http://` (downgrade) and
    `https://wovodat.phivolcs.dost.gov.ph.evil.example/` (suffix) all fail.
    """
    try:
        parsed = urlparse(str(url))
        port = parsed.port
    except ValueError:
        return False
    if parsed.scheme != "https":
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    host = (parsed.hostname or "").lower()
    if not (host.endswith(ALLOWED_BULLETIN_HOST_SUFFIX) or host == "phivolcs.dost.gov.ph"):
        return False
    return port in (None, 443)


async def _fetch_phivolcs(url: str) -> httpx.Response:
    """GET through the TLS-relaxed client, checking every hop against the allowlist.

    The client never follows a redirect on its own. Each Location is resolved
    against the URL that sent it and re-checked, so a redirect off
    *.phivolcs.dost.gov.ph, to http://, or to a private address raises
    PhivolcsHostError before any connection is made.
    """
    current = str(url)
    for _ in range(MAX_REDIRECT_HOPS + 1):
        if not _is_phivolcs_url(current):
            raise PhivolcsHostError(f"refusing to fetch non-PHIVOLCS URL {current!r}")
        response = await fetch_with_retry(PHIVOLCS_CLIENT, "GET", current, follow_redirects=False)
        if not response.has_redirect_location:
            return response
        current = urljoin(current, response.headers["location"])
    raise PhivolcsHostError(f"too many redirects fetching {url!r}")


PHIVOLCS_EQ_LIST_URL = "https://earthquake.phivolcs.dost.gov.ph/"
WOVODAT_BULLETIN_LIST_URL = "https://wovodat.phivolcs.dost.gov.ph/bulletin/list-of-bulletin"
WOVODAT_BASE = "https://wovodat.phivolcs.dost.gov.ph"

VOLCANO_NAMES = {
    "mayon": "Mayon",
    "taal": "Taal",
    "kanlaon": "Kanlaon",
    "bulusan": "Bulusan",
    "pinatubo": "Pinatubo",
    "hibok-hibok": "Hibok-Hibok",
    "parker": "Parker",
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


# Codex cross-model finding: the parser used to detect the header row by
# name, then read each data row by a fixed cell position (cells[1] for
# latitude, cells[2] for longitude, and so on). A column reorder upstream
# would emit longitude as latitude and vice versa with no error. Each name
# below maps to the keyword the header cell is matched on, so the read
# position always follows the header, never a hardcoded index.
REQUIRED_COLUMNS = {
    "date": "date",
    "latitude": "latitude",
    "longitude": "longitude",
    "depth": "depth",
    "magnitude": "mag",
    "location": "location",
}


def _header_column_map(header_cells: list[str]) -> dict[str, int]:
    """Map each required column name to its index in the header row."""
    column_map: dict[str, int] = {}
    for name, keyword in REQUIRED_COLUMNS.items():
        for idx, cell in enumerate(header_cells):
            if keyword in cell:
                column_map[name] = idx
                break
    return column_map


async def _fetch_earthquake_list() -> list[dict]:
    """Scrape the PHIVOLCS earthquake list table. Returns raw rows."""
    key = cache_key({"endpoint": "eq_list"})
    cache = CACHES["phivolcs_earthquakes"]
    if key in cache:
        return cache[key]

    response = await _fetch_phivolcs(PHIVOLCS_EQ_LIST_URL)
    response.raise_for_status()
    soup = BeautifulSoup(response.text, "lxml")

    target_table = None
    target_header_cells: list[str] = []
    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        if len(rows) < 5:
            continue
        header_cells = [c.get_text(" ", strip=True).lower() for c in rows[0].find_all(["th", "td"])]
        if any("latitude" in h for h in header_cells) and any("mag" in h for h in header_cells):
            target_table = table
            target_header_cells = header_cells
            break

    if target_table is None:
        # Parse drift, not "no earthquakes" — raise so callers report the
        # failure instead of caching a false all-clear.
        raise RuntimeError("PHIVOLCS earthquake table not found on list page (HTML drift?)")

    column_map = _header_column_map(target_header_cells)
    missing = sorted(set(REQUIRED_COLUMNS) - set(column_map))
    if missing:
        raise RuntimeError(
            f"PHIVOLCS earthquake table is missing column(s) {missing} (HTML drift?)"
        )

    results: list[dict] = []
    data_row_count = 0
    retrieved_at = _now()
    rows = target_table.find_all("tr")
    min_cells = max(column_map.values()) + 1
    for row in rows[1:]:
        cells = row.find_all(["td", "th"])
        if len(cells) < min_cells:
            if (
                len(cells) > column_map["date"]
                and parse_phivolcs_time(cells[column_map["date"]].get_text(" ", strip=True))
                is not None
            ):
                data_row_count += 1
            continue
        datetime_text = cells[column_map["date"]].get_text(" ", strip=True)
        if not datetime_text or "date" in datetime_text.lower():
            continue
        data_row_count += 1

        bulletin_href = None
        link = row.find("a", href=True)
        if link:
            href = link["href"].replace("\\", "/").strip()
            target = urljoin(PHIVOLCS_EQ_LIST_URL, href)
            if _is_phivolcs_url(target):
                bulletin_href = target

        try:
            lat = float(cells[column_map["latitude"]].get_text(strip=True))
            lng = float(cells[column_map["longitude"]].get_text(strip=True))
            depth = float(cells[column_map["depth"]].get_text(strip=True))
            mag = float(cells[column_map["magnitude"]].get_text(strip=True))
        except (ValueError, IndexError):
            continue

        if not (-90 <= lat <= 90 and -180 <= lng <= 180):
            continue
        if not (isfinite(depth) and isfinite(mag) and depth >= 0):
            continue
        location = cells[column_map["location"]].get_text(" ", strip=True)
        dt = parse_phivolcs_time(datetime_text)
        if dt is None:
            continue

        results.append(
            {
                "datetime_pst": dt,
                "latitude": lat,
                "longitude": lng,
                "depth_km": depth,
                "magnitude": mag,
                "location": location,
                "bulletin_url": bulletin_href,
                "data_retrieved_at": retrieved_at,
            }
        )

    if not results:
        # Zero parsed rows is HTML drift. A magnitude cell that is not a
        # number causes it, or a layout change that drops every row below
        # min_cells before parsing even starts. This page always carries
        # rows, so it must raise the same way a missing table or column
        # does. It must never cache a false all-clear.
        raise RuntimeError(
            f"PHIVOLCS earthquake table parsed 0 of {data_row_count} data row(s) (HTML drift?)"
        )

    for entry in results:
        entry["feed_rows_incomplete"] = len(results) < data_row_count
    if len(results) == data_row_count:
        cache[key] = results
    return results


def parse_phivolcs_time(value: str | datetime) -> datetime | None:
    """PHIVOLCS timestamp strings without an offset are Philippine time."""
    try:
        if isinstance(value, str) and not re.search(r"\b\d{4}\b", value):
            return None
        dt = value if isinstance(value, datetime) else date_parser.parse(value, fuzzy=True)
    except (ValueError, TypeError, OverflowError):
        return None
    return dt.replace(tzinfo=PHILIPPINE_TIME) if dt.tzinfo is None else dt


@mcp.tool(
    title="Latest PHIVOLCS earthquakes",
    tags={"earthquake", "hazard", "philippines", "phivolcs"},
    annotations={
        "title": "Latest PHIVOLCS earthquakes",
        "readOnlyHint": True,
        "idempotentHint": True,
        "openWorldHint": True,
        "destructiveHint": False,
    },
)
async def get_latest_earthquakes(
    min_magnitude: float = 1.0,
    limit: int = 20,
    region: str | None = None,
    center_lat: float | None = None,
    center_lon: float | None = None,
    radius_km: float | None = None,
) -> list[dict] | dict:
    """Get the latest earthquake events from PHIVOLCS.

    Reads the live PHIVOLCS earthquake list, the same table shown at
    earthquake.phivolcs.dost.gov.ph. Give center_lat, center_lon, and
    radius_km together to filter events near one place, and each matched
    event then carries a distance_km field. Give all three together, or
    leave out all three. Examples:

      get_latest_earthquakes()                             latest events, default filters
      get_latest_earthquakes(min_magnitude=4.0, limit=10)   strong events only
      get_latest_earthquakes(center_lat=14.5995, center_lon=120.9842, radius_km=50)  near Manila

    On failure: an invalid trio, an out-of-range radius_km, center_lat, or
    center_lon gives validation_error true and data_status "invalid_request".
    An unreachable or unparsable PHIVOLCS list gives upstream_error true and
    data_status "unavailable". Both return results: [] with the real error
    in caveats. If some rows are unreadable and the filters return no
    usable events, data_status is "indeterminate".

    Args:
        min_magnitude: Minimum magnitude to include (default 1.0).
        limit: Max events to return (default 20, max 100).
        region: Filter by PH region/province/city name (partial match).
        center_lat: Latitude of a search point. Give with center_lon and
                    radius_km to filter to events near one place instead of
                    the full recent-events list.
        center_lon: Longitude of a search point. Give with center_lat and
                    radius_km.
        radius_km: Keep only events within this distance of
                   (center_lat, center_lon). Give all three of center_lat,
                   center_lon, and radius_km together, or none of them. Each
                   returned event then carries a distance_km field.

    Returns a list of events on success. If the PHIVOLCS upstream is
    unreachable, returns a dict {results: [], upstream_error: true, caveats}
    instead of an empty list, so "outage" is never mistaken for "no quakes".
    """
    have = (center_lat is not None, center_lon is not None, radius_km is not None)
    if any(have) and not all(have):
        return failure_result(
            "PHIVOLCS",
            PHIVOLCS_EQ_LIST_URL,
            "center_lat, center_lon, and radius_km must all be given together, or all left out.",
            license=PHIVOLCS_LICENSE,
            validation_error=True,
            results=[],
        )
    if radius_km is not None and not (0 < radius_km <= MAX_RADIUS_KM):
        return failure_result(
            "PHIVOLCS",
            PHIVOLCS_EQ_LIST_URL,
            f"radius_km must be above 0 and at most {MAX_RADIUS_KM}, got {radius_km}.",
            license=PHIVOLCS_LICENSE,
            validation_error=True,
            results=[],
        )
    if center_lat is not None and not (-90.0 <= center_lat <= 90.0):
        return failure_result(
            "PHIVOLCS",
            PHIVOLCS_EQ_LIST_URL,
            f"center_lat must be between -90 and 90, got {center_lat}.",
            license=PHIVOLCS_LICENSE,
            validation_error=True,
            results=[],
        )
    if center_lon is not None and not (-180.0 <= center_lon <= 180.0):
        return failure_result(
            "PHIVOLCS",
            PHIVOLCS_EQ_LIST_URL,
            f"center_lon must be between -180 and 180, got {center_lon}.",
            license=PHIVOLCS_LICENSE,
            validation_error=True,
            results=[],
        )

    limit = max(1, min(int(limit), 100))
    try:
        rows = await _fetch_earthquake_list()
    except Exception as exc:
        log_stderr(f"get_latest_earthquakes error: {exc}")
        return failure_envelope(
            "PHIVOLCS",
            PHIVOLCS_EQ_LIST_URL,
            f"PHIVOLCS earthquake list unavailable ({type(exc).__name__}: {exc}). "
            "This is an upstream/parse failure, not an absence of earthquakes.",
            license=PHIVOLCS_LICENSE,
        )

    retrieved_at = _now()
    results: list[dict] = []
    region_lc = region.lower().strip() if region else None
    use_radius = radius_km is not None

    for row in rows:
        if row["magnitude"] < min_magnitude:
            continue
        if region_lc and region_lc not in row["location"].lower():
            continue
        distance_km = None
        if use_radius:
            distance_km = haversine_km(center_lat, center_lon, row["latitude"], row["longitude"])
            if distance_km > radius_km:
                continue
        quake = Earthquake(
            datetime_pst=row["datetime_pst"],
            latitude=row["latitude"],
            longitude=row["longitude"],
            depth_km=row["depth_km"],
            magnitude=row["magnitude"],
            location=row["location"],
            bulletin_url=row["bulletin_url"],
            data_retrieved_at=row.get("data_retrieved_at", retrieved_at),
        )
        data = quake.model_dump(mode="json")
        data["source_url"] = row["bulletin_url"] or PHIVOLCS_EQ_LIST_URL
        data["feed_rows_incomplete"] = row.get("feed_rows_incomplete", False)
        data["license"] = PHIVOLCS_LICENSE
        if use_radius:
            data["distance_km"] = round(distance_km, 2)
        results.append(data)
        if len(results) >= limit:
            break
    if not results and any(row.get("feed_rows_incomplete") for row in rows):
        return failure_result(
            "PHIVOLCS",
            PHIVOLCS_EQ_LIST_URL,
            "No usable events match the filters. Some rows in the PHIVOLCS list were unreadable.",
            data_status=DATA_STATUS_INDETERMINATE,
            license=PHIVOLCS_LICENSE,
            results=[],
        )
    return results


@mcp.tool(
    title="PHIVOLCS earthquake bulletin",
    tags={"bulletin", "earthquake", "philippines", "phivolcs"},
    annotations={
        "title": "PHIVOLCS earthquake bulletin",
        "readOnlyHint": True,
        "idempotentHint": True,
        "openWorldHint": True,
        "destructiveHint": False,
    },
)
async def get_earthquake_bulletin(bulletin_url: str) -> dict:
    """Get the full bulletin for a PHIVOLCS earthquake event.

    Parses the bulletin page PHIVOLCS publishes for one event: magnitude,
    depth, location, date and time, and per-municipality intensity reports.
    Give the bulletin_url a prior get_latest_earthquakes call returned. A
    hand-built or off-host URL is refused before any fetch is attempted. Examples:

      get_earthquake_bulletin("https://phivolcs.dost.gov.ph/index.php")  # real bulletin URL shape

    On failure: an empty, malformed, or non-PHIVOLCS bulletin_url, or a 404
    on the page itself, returns a dict with url, source, caveats, and
    data_retrieved_at only, with no data_status, upstream_error, magnitude,
    or location fields. A fetch that raises an exception sets data_status
    "unavailable" and upstream_error true.

    Args:
        bulletin_url: Full URL returned by get_latest_earthquakes.bulletin_url.
    """
    # Both rejections are caller mistakes, so they carry the same
    # invalid_request status every other tool uses, never a bare dict.
    if not bulletin_url or not bulletin_url.startswith("http"):
        return failure_result(
            "PHIVOLCS",
            PHIVOLCS_EQ_LIST_URL,
            "bulletin_url is empty or malformed",
            license=PHIVOLCS_LICENSE,
            validation_error=True,
            url=bulletin_url,
        )
    if not _is_phivolcs_url(bulletin_url):
        return failure_result(
            "PHIVOLCS",
            PHIVOLCS_EQ_LIST_URL,
            "bulletin_url must be a *.phivolcs.dost.gov.ph URL returned by "
            "get_latest_earthquakes. This tool refuses to fetch other hosts.",
            license=PHIVOLCS_LICENSE,
            validation_error=True,
            url=bulletin_url,
        )

    key = cache_key({"bulletin_url": bulletin_url})
    cache = CACHES["phivolcs_bulletins"]
    if key in cache:
        return cache[key]

    try:
        response = await _fetch_phivolcs(bulletin_url)
        if response.status_code == 404:
            result = failure_result(
                "PHIVOLCS",
                bulletin_url,
                "The bulletin returned HTTP 404. PHIVOLCS may have archived it.",
                data_status=DATA_STATUS_EMPTY,
                license=PHIVOLCS_LICENSE,
                url=bulletin_url,
            )
            cache[key] = result
            return result
        response.raise_for_status()
    except Exception as exc:
        log_stderr(f"get_earthquake_bulletin fetch error: {exc}")
        return failure_result(
            "PHIVOLCS",
            bulletin_url,
            f"bulletin fetch failed ({type(exc).__name__}: {exc})",
            url=bulletin_url,
        )

    soup = BeautifulSoup(response.text, "lxml")
    text = soup.get_text("\n", strip=True)

    magnitude: float | None = None
    depth_km: float | None = None
    location: str | None = None
    datetime_pst: str | None = None

    match = re.search(r"Magnitude\s*(?::\s*)?(?:M[sbLwcW]?\s*)?([-\d.]+)", text, re.IGNORECASE)
    if match:
        try:
            magnitude = float(match.group(1))
        except ValueError:
            pass

    match = re.search(r"Depth[^:\n]*:?\s*0*([0-9]+(?:\.[0-9]+)?)", text, re.IGNORECASE)
    if match:
        try:
            depth_km = float(match.group(1))
        except ValueError:
            pass

    match = re.search(r"Location[^:\n]*:?\s*([^\n]+)", text, re.IGNORECASE)
    if match:
        location = match.group(1).strip()

    match = re.search(
        r"Date\s*/\s*Time[^:\n]*:?\s*([0-9]{1,2}\s+\w+\s+\d{4}\s*-\s*[0-9:]+(?:\s*[AP]M)?)",
        text,
        re.IGNORECASE,
    )
    if match:
        datetime_pst = match.group(1).strip()

    parsed_time = parse_phivolcs_time(datetime_pst) if datetime_pst else None
    if magnitude is None or not isfinite(magnitude) or not location or parsed_time is None:
        return failure_result(
            "PHIVOLCS",
            bulletin_url,
            "The page is missing the earthquake magnitude, location, or time.",
            data_status=DATA_STATUS_INDETERMINATE,
            license=PHIVOLCS_LICENSE,
            url=bulletin_url,
        )

    intensity_reports: list[dict] = []
    for tbl in soup.find_all("table"):
        header_text = tbl.get_text(" ", strip=True).lower()
        if "intensity" in header_text and "municipality" not in header_text[:50]:
            for row in tbl.find_all("tr"):
                cells = [c.get_text(" ", strip=True) for c in row.find_all(["td", "th"])]
                if len(cells) == 2 and cells[0] and cells[1]:
                    if "intensity" in cells[0].lower() or "municipality" in cells[0].lower():
                        continue
                    intensity_reports.append({"municipality": cells[0], "intensity": cells[1]})

    result = {
        "url": bulletin_url,
        "magnitude": magnitude,
        "depth_km": depth_km,
        "location": location,
        "datetime_pst": parsed_time.isoformat(),
        "intensity_reports": intensity_reports,
        "full_text": text[:5000],
        "source": "PHIVOLCS",
        "source_url": bulletin_url,
        "license": PHIVOLCS_LICENSE,
        "data_retrieved_at": _now().isoformat(),
    }
    cache[key] = result
    return result


async def _fetch_volcano_bulletin_list() -> dict[str, dict]:
    """Parse WOVODAT bulletin list. Returns {volcano_name: {bulletin_url, bid, date}}."""
    key = cache_key({"endpoint": "volcano_list"})
    cache = CACHES["phivolcs_volcanoes"]
    if key in cache:
        return cache[key]

    result: dict[str, dict] = {}
    # Fetch failures propagate to the caller; never cache an empty list born
    # from an outage for the full success TTL.
    response = await _fetch_phivolcs(WOVODAT_BULLETIN_LIST_URL)
    response.raise_for_status()

    soup = BeautifulSoup(response.text, "lxml")
    vo_map = {
        "mvo": "Mayon",
        "bvo": "Bulusan",
        "kvo": "Kanlaon",
        "tvo": "Taal",
        "pvo": "Pinatubo",
    }

    for a in soup.find_all("a", href=True):
        href = a["href"]
        match = re.search(r"/bulletin/activity-(\w+)\?bid=(\d+)(?:&lang=en)?", href)
        if not match:
            continue
        code = match.group(1)
        if code not in vo_map:
            continue
        text = a.get_text(" ", strip=True)
        is_english = "lang=en" in href or "Summary" in text
        if not is_english:
            continue
        volcano = vo_map[code]
        full_url = urljoin(WOVODAT_BASE, href)
        if not _is_phivolcs_url(full_url):
            # An upstream page that links off-host never steers the
            # certificate-blind client anywhere. Skip the entry.
            log_stderr(f"WOVODAT list linked off-host, skipped: {full_url}")
            continue
        if volcano not in result:
            result[volcano] = {"bulletin_url": full_url, "bid": match.group(2), "title": text}

    if result:
        cache[key] = result
    return result


async def _fetch_volcano_alert(bulletin_url: str) -> tuple[int | None, str | None, str | None]:
    """Fetch a single volcano bulletin and extract (alert_level, status_description, error).

    A failed fetch or an unrecognized level leaves the result unknown.
    """
    try:
        response = await _fetch_phivolcs(bulletin_url)
        response.raise_for_status()
    except Exception as exc:
        log_stderr(f"volcano bulletin fetch error: {exc}")
        return None, None, f"{type(exc).__name__}: {exc}"

    soup = BeautifulSoup(response.text, "lxml")
    text = soup.get_text(" ", strip=True)

    match = re.search(r"ALERT\s*LEVEL(?:\s*\([^)]+\))?\s*(?::\s*)?([0-5])\b", text, re.IGNORECASE)
    alert_level = int(match.group(1)) if match else None

    status = None
    status_match = re.search(r"ALERT\s*LEVEL[^(]*\(([^)]+)\)", text, re.IGNORECASE)
    if status_match:
        status = status_match.group(1).strip()

    if alert_level is None:
        return None, None, "The bulletin contains no usable alert level."
    return alert_level, status, None


@mcp.tool(
    title="Philippine volcano alert levels",
    tags={"hazard", "philippines", "phivolcs", "volcano"},
    annotations={
        "title": "Philippine volcano alert levels",
        "readOnlyHint": True,
        "idempotentHint": True,
        "openWorldHint": True,
        "destructiveHint": False,
    },
)
async def get_volcano_status(volcano_name: str | None = None) -> list[dict] | dict:
    """Get current alert level for Philippine volcanoes.

    Reads the WOVODAT bulletin list PHIVOLCS publishes for its monitored
    volcanoes: Mayon, Taal, Kanlaon, Bulusan, Pinatubo, Hibok-Hibok, and
    Parker. When one volcano's bulletin fetch fails, that entry carries
    upstream_error true and a caveat with the real error, not a null
    alert_level. Examples:

      get_volcano_status()          all monitored volcanoes, one call
      get_volcano_status("Mayon")   one volcano by name
      get_volcano_status("Taal")

    On failure: WOVODAT list unreachable or empty gives data_status
    "unavailable", upstream_error true, results: [], and the real error in
    caveats. An unmatched volcano_name gives a one-item list with
    alert_level null and a caveat, not a failure envelope.

    Args:
        volcano_name: e.g. "Mayon", "Taal", "Kanlaon", "Bulusan".
                      None returns all monitored volcanoes with recent bulletins.

    Returns a list on success. If the WOVODAT bulletin list is unreachable or
    parses to nothing, returns {results: [], upstream_error: true, caveats}.
    A list entry whose own bulletin fetch failed carries upstream_error: true
    and a caveat instead of a null alert_level with no explanation.
    """
    try:
        bulletins = await _fetch_volcano_bulletin_list()
    except Exception as exc:
        log_stderr(f"get_volcano_status list error: {exc}")
        return failure_envelope(
            "PHIVOLCS",
            WOVODAT_BULLETIN_LIST_URL,
            f"WOVODAT volcano bulletin list unavailable ({type(exc).__name__}: {exc}).",
            license=PHIVOLCS_LICENSE,
        )

    if not bulletins:
        return failure_envelope(
            "PHIVOLCS",
            WOVODAT_BULLETIN_LIST_URL,
            "WOVODAT bulletin list parsed to zero entries — likely HTML drift, "
            "not an absence of monitored volcanoes.",
            license=PHIVOLCS_LICENSE,
        )

    target_volcanoes: list[str] = []
    if volcano_name:
        key = volcano_name.strip().lower()
        canonical = VOLCANO_NAMES.get(key, volcano_name.strip().title())
        if canonical in bulletins:
            target_volcanoes = [canonical]
        else:
            return [
                {
                    "name": canonical,
                    "alert_level": None,
                    "status_description": "No recent WOVODAT bulletin found for this volcano",
                    "last_updated": None,
                    "bulletin_url": None,
                    "caveats": [
                        "No matching volcano bulletin in WOVODAT. Try 'Mayon', 'Taal', "
                        "'Kanlaon', 'Bulusan', or omit volcano_name to list all monitored."
                    ],
                    "source": "PHIVOLCS",
                    "source_url": "https://wovodat.phivolcs.dost.gov.ph/bulletin/list-of-bulletin",
                    "license": "Public — PHIVOLCS public bulletin pages",
                    "data_retrieved_at": _now().isoformat(),
                }
            ]
    else:
        target_volcanoes = list(bulletins.keys())

    alerts = await asyncio.gather(
        *(_fetch_volcano_alert(bulletins[name]["bulletin_url"]) for name in target_volcanoes)
    )
    results: list[dict] = []
    for name, (alert_level, status, error) in zip(target_volcanoes, alerts):
        info = bulletins[name]
        entry = {
            "name": name,
            "alert_level": alert_level,
            "status_description": status,
            "last_updated": None,
            "bulletin_url": info["bulletin_url"],
            "bulletin_title": info.get("title"),
            "source": "PHIVOLCS",
            "source_url": info["bulletin_url"],
            "license": PHIVOLCS_LICENSE,
            "data_retrieved_at": _now().isoformat(),
        }
        if error is not None:
            # A fetch failure on one volcano's bulletin must not read as a
            # confirmed normal reading. Reported twice on the v0.6.1 diff.
            entry["upstream_error"] = True
            entry["caveats"] = [
                f"This volcano's bulletin fetch failed ({error}). alert_level and "
                "status_description are unknown, not confirmed normal."
            ]
        results.append(entry)
    return results
