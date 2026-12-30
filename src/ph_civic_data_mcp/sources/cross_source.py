"""Cross-source multi-hazard risk assessment + infra anomaly flagging."""

from __future__ import annotations

import asyncio
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from ph_civic_data_mcp._mcp import mcp
from ph_civic_data_mcp.sources.infra import (
    INFRA_DISCLAIMER,
    PHILGEPS_PORTAL,
    search_infra_projects,
)
from ph_civic_data_mcp.sources.pagasa import get_active_typhoons, get_weather_alerts
from ph_civic_data_mcp.sources.pagasa_warnings import parse_timestamp
from ph_civic_data_mcp.sources.phivolcs import (
    PHIVOLCS_EQ_LIST_URL,
    _fetch_earthquake_list,
    get_latest_earthquakes,
    get_volcano_status,
    parse_phivolcs_time,
)
from ph_civic_data_mcp.sources.psgc import (
    get_location_hierarchy,
    resolve_ph_location,
    unique_area_label,
)
from ph_civic_data_mcp.utils.envelope import (
    DATA_STATUS_EMPTY,
    DATA_STATUS_INDETERMINATE,
    DATA_STATUS_SUCCESS,
    DATA_STATUS_UNAVAILABLE,
    failure_result,
    is_failure,
)
from ph_civic_data_mcp.utils.geo import city_reference, haversine_km


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_dt(raw: object) -> datetime | None:
    return parse_phivolcs_time(raw) if isinstance(raw, (str, datetime)) else None


def _child_failed(result: object) -> bool:
    """True when a gathered child call failed, by exception, envelope, or type.

    `is_failure` only reads a dict envelope. `asyncio.gather(return_exceptions=True)`
    can also hand back a raw exception, so that case is checked here too. A
    child that returns neither a list nor a dict (None, or another wrong
    type) is not a real empty answer either, so it counts as failed too.
    """
    if isinstance(result, BaseException) or is_failure(result):
        return True
    return not isinstance(result, (list, dict))


def _unwrap_list(result: object, caveats: list[str], label: str) -> list:
    """Normalize a gathered upstream result to a list.

    Upstream list tools return a dict failure envelope (results: [],
    upstream_error: true) on outage; exceptions surface via
    asyncio.gather(return_exceptions=True). Both become caveats here. A
    result that is neither a list nor a dict (None, or a wrong type from a
    broken upstream call) is a failed child too, not a quiet empty list.
    """
    if isinstance(result, BaseException):
        caveats.append(f"{label} failed: {type(result).__name__}")
        return []
    if isinstance(result, dict):
        upstream_caveats = result.get("caveats") or []
        caveats.append(f"{label} failed: {'; '.join(upstream_caveats) or 'upstream error'}")
        if result.get("data_status") == DATA_STATUS_INDETERMINATE:
            partial = result.get("results")
            if isinstance(partial, list):
                return partial
        return []
    if isinstance(result, list):
        return result
    caveats.append(f"{label} failed: unexpected result type {type(result).__name__}")
    return []


# Geographic chrome that PHIVOLCS/PAGASA include in location strings but that
# match too broadly against project titles. Compared in lowercase.
#
# Two tiers make up this set. Generic descriptor words, such as city, island,
# and north, plus the Spanish norte, oriental, occidental, and nueva, came
# from the 2026-05-01 false-positive audit. Whole-region and archipelago-
# scale proper names sit here too, such as luzon, manila, mindanao, visayas,
# and metro. On 2026-09-03, 11 more region names joined this set, pulled
# live from the 17 official PSGC regions. One region spans many separate
# provinces, so a shared token there is too broad to prove one earthquake
# overlaps one specific project.
#
# PSGC province names (samar, surigao, batanes, pampanga, and the rest) stay
# OFF this list on purpose. tests/test_v031_fixes.py pins "samar" and
# "surigao" surviving the filter, and tests/test_v030_cross_source.py pins
# "batanes" firing a real hazard_overlap match. A province is specific
# enough that a shared token there is real signal, not chrome.
_HAZARD_STOPWORDS: frozenset[str] = frozenset(
    {
        "area",
        "areas",
        "barangay",
        "barmm",
        "bicol",
        "cagayan",
        "calabarzon",
        "caraga",
        "central",
        "cities",
        "city",
        "coast",
        "coastal",
        "davao",
        "deep",
        "district",
        "east",
        "eastern",
        "ilocos",
        "island",
        "islands",
        "isle",
        "luzon",
        "manila",
        "metro",
        "mimaropa",
        "mindanao",
        "mountain",
        "municipal",
        "municipality",
        "north",
        "northern",
        "norte",
        "nueva",
        "occidental",
        "ocean",
        "oriental",
        "peninsula",
        "philippine",
        "philippines",
        "province",
        "provinces",
        "region",
        "regional",
        "regions",
        "river",
        "sea",
        "soccsksargen",
        "south",
        "southern",
        "valley",
        "visayas",
        "west",
        "western",
        "zamboanga",
    }
)


def _proper_noun_tokens(text: str) -> list[str]:
    """Extract capitalized proper-noun tokens from a location string.

    Returns lowercase tokens of length >=5 that started with an uppercase
    letter in the original input and are not in the geographic-chrome
    stoplist. Splits on parens, slashes, hyphens, and whitespace. Strips
    trailing punctuation.

    >>> _proper_noun_tokens("012 km N 38° E of San Jose De Buan (Samar)")
    ['samar']
    """
    if not text:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for raw in re.split(r"[\s()/\-,]+", text):
        token = raw.strip(".,;:")
        if not token or len(token) < 5 or not token[0].isupper():
            continue
        # Drop pure-alpha check after stripping punct; allow accented chars by
        # falling back on isalpha for broad compatibility.
        if not token.isalpha():
            continue
        lc = token.lower()
        if lc in _HAZARD_STOPWORDS or lc in seen:
            continue
        seen.add(lc)
        out.append(lc)
    return out


SOURCE = "PHIVOLCS + PAGASA"
SOURCES = "https://earthquake.phivolcs.dost.gov.ph/, https://bagong.pagasa.dost.gov.ph/"
HAZARD_MAP = "https://hazardhunter.georisk.gov.ph/index.php/map"
VOLCANO_SCOPE = "national (PHIVOLCS volcano bulletins)"
DEFAULT_RADIUS_KM = 100.0
MAX_LOCAL_RADIUS_KM = 500.0
# The listing has no publication watermark. Use a recent event as the
# conservative check that the feed reached the end of the requested window.
MAX_EARTHQUAKE_FEED_EVENT_AGE = timedelta(days=1)


async def _earthquake_activity(
    lat: float, lon: float, radius: float, as_of: datetime
) -> tuple[dict | None, str, list[str]]:
    rows = await _fetch_earthquake_list()
    cutoff = as_of - timedelta(days=30)
    dated = [(row, _parse_dt(row.get("datetime_pst"))) for row in rows]
    times = [occurred for _, occurred in dated if occurred is not None and occurred <= as_of]
    if not times:
        return None, DATA_STATUS_INDETERMINATE, ["PHIVOLCS returned no usable event dates."]

    incomplete = any(row.get("feed_rows_incomplete") for row in rows) or len(times) != len(rows)
    start, last_event = min(times), max(times)
    stale = as_of - last_event > MAX_EARTHQUAKE_FEED_EVENT_AGE
    full_window = start <= cutoff and not incomplete and not stale
    matching: list[dict] = []
    seen: set[tuple] = set()
    for row, occurred in dated:
        if occurred is None or not cutoff <= occurred <= as_of:
            continue
        if row["magnitude"] < 1.0:
            continue
        key = (occurred, row["latitude"], row["longitude"], row["magnitude"])
        if key in seen:
            continue
        seen.add(key)
        distance = haversine_km(lat, lon, row["latitude"], row["longitude"])
        if distance <= radius:
            matching.append(
                {
                    "datetime_pst": occurred.isoformat(),
                    "distance_km": round(distance, 2),
                    "magnitude": row["magnitude"],
                    "location": row["location"],
                    "bulletin_url": row["bulletin_url"],
                }
            )

    matching.sort(key=lambda row: row["datetime_pst"], reverse=True)
    retrieved = next(
        (row.get("data_retrieved_at") for row in rows if row.get("data_retrieved_at")), None
    )
    result = {
        "source": "PHIVOLCS",
        "source_url": PHIVOLCS_EQ_LIST_URL,
        "data_retrieved_at": retrieved.isoformat() if isinstance(retrieved, datetime) else None,
        "center_lat": lat,
        "center_lon": lon,
        "radius_km": radius,
        "minimum_magnitude": 1.0,
        "requested_start": cutoff.isoformat(),
        "requested_end": as_of.isoformat(),
        "earliest_event_in_feed": start.isoformat(),
        "latest_event_in_feed": last_event.isoformat(),
        "has_full_30_day_window": full_window,
        "observed_event_count": len(matching),
        "observed_max_magnitude": max((row["magnitude"] for row in matching), default=None),
        "event_sample": matching[:20],
    }
    if not full_window:
        caveats = []
        if incomplete:
            caveats.append("Some PHIVOLCS event rows could not be used.")
        if start > cutoff:
            caveats.append("The PHIVOLCS event list starts within the requested 30 days.")
        if stale:
            caveats.append("The newest PHIVOLCS event is more than one day old.")
        return result, DATA_STATUS_INDETERMINATE, caveats
    return result, DATA_STATUS_SUCCESS, []


def _warning_keys(value: str) -> set[str]:
    normalized = " ".join(re.findall(r"[^\W_]+", value.casefold()))
    keys = {normalized}
    region = re.fullmatch(
        r"((?:region [ivx-]+[ab]?|national capital region|cordillera administrative region|negros island region|bangsamoro autonomous region in muslim mindanao)) \(([^)]+)\)",
        value.strip().casefold(),
    )
    if region:
        for label in region.groups():
            keys.update(_warning_keys(label))
    if normalized.startswith("city of "):
        keys.add(normalized.removeprefix("city of ") + " city")
    elif normalized.endswith(" city"):
        keys.add("city of " + normalized.removesuffix(" city"))
    if normalized in {"ncr", "metro manila", "national capital region"}:
        keys.update({"ncr", "metro manila", "national capital region"})
    return keys


def _scope_alerts(alerts: list, places: list[dict], now: datetime) -> list[dict]:
    """Match named whole areas or PSGC geocodes. Keep free-text fragments out."""
    target_keys = set()
    region_keys = set()
    for place in places:
        level = place.get("level")
        name = place.get("name") or ""
        if level == "region":
            region_keys.update(_warning_keys(name))
        elif level in {"province", "city", "municipality", "barangay"} and unique_area_label(
            name, level
        ):
            target_keys.update(_warning_keys(name))
    target_keys.discard("")
    region_keys.discard("")

    def area_matches(label):
        keys = _warning_keys(label)
        if keys == {"caraga"}:
            return False
        if any(k.startswith("region ") for k in keys):
            return bool(keys & region_keys)
        return bool(keys & (target_keys | region_keys))

    target_codes = {
        str(place[k])
        for place in places
        for k in ("psgc_code", "psgc_10digit_code")
        if place.get(k)
    }

    def affected_area_matches(area):
        codes = area.get("psgc_codes") or []
        if codes:
            return bool(target_codes.intersection(codes))
        description = area.get("area_description")
        return isinstance(description, str) and area_matches(description)

    matched = []
    for alert in alerts:
        issued = parse_timestamp(alert.get("issued_at"))
        effective = parse_timestamp(alert.get("effective_at")) or issued
        expires = parse_timestamp(alert.get("expires_at"))
        if (
            not issued
            or not effective
            or not expires
            or not max(issued, effective) <= now < expires
        ):
            continue
        area_codes = set(alert.get("psgc_codes") or [])
        if isinstance(alert.get("affected_areas"), list):
            applies = any(affected_area_matches(area) for area in alert["affected_areas"])
        elif area_codes:
            applies = bool(area_codes & target_codes)
        else:
            applies = any(area_matches(area) for area in alert.get("areas") or [])
        if applies:
            matched.append(alert)
    return matched


def _bulletin_warnings(typhoons: list) -> list[dict]:
    warnings = []
    for cyclone in typhoons:
        for area, signal in (cyclone.get("signal_numbers") or {}).items():
            if isinstance(signal, int) and 1 <= signal <= 5:
                warnings.append(
                    {
                        "event": "Tropical Cyclone Wind Signal",
                        "storm": cyclone.get("local_name"),
                        "signal_number": signal,
                        "areas": [area],
                        "issued_at": cyclone.get("bulletin_datetime"),
                        "expires_at": cyclone.get("valid_until"),
                        "source": "PAGASA",
                        "source_url": cyclone.get("bulletin_url"),
                        "data_retrieved_at": cyclone.get("data_retrieved_at"),
                    }
                )
    return warnings


def _list_status(result: object) -> str:
    if isinstance(result, list):
        return DATA_STATUS_SUCCESS
    if isinstance(result, dict) and result.get("data_status") == DATA_STATUS_INDETERMINATE:
        return DATA_STATUS_INDETERMINATE
    return DATA_STATUS_UNAVAILABLE


def _hazard_fields(location: str) -> dict:
    return {
        "location": location,
        "resolved": None,
        "earthquake_risk_level": None,
        "recent_earthquakes_30d": None,
        "max_magnitude_30d": None,
        "earthquake_activity": None,
        "typhoon_signal_active": None,
        "active_typhoon_name": None,
        "active_alerts": [],
        "local_wind_signals": [],
        "volcano_alerts": [],
        "volcano_alerts_scope": VOLCANO_SCOPE,
        "blocks": {},
        "site_hazard_assessment_url": HAZARD_MAP,
        "note": (
            "The earthquake section shows recorded events near a point. "
            "Use HazardHunterPH for long-term site hazards and official agency bulletins "
            "for current emergency information."
        ),
    }


@mcp.tool(
    title="Recorded hazards and official warnings near a place",
    tags={"composite", "hazard", "philippines", "risk"},
    annotations={
        "title": "Recorded hazards and official warnings near a place",
        "readOnlyHint": True,
        "idempotentHint": True,
        "openWorldHint": True,
        "destructiveHint": False,
    },
)
async def assess_area_risk(
    location: str,
    radius_km: float = DEFAULT_RADIUS_KM,
    center_lat: float | None = None,
    center_lon: float | None = None,
) -> dict:
    """Report recorded events and time-scoped official warnings for a resolved place.

    Give a qualified place name or PSGC code. Provide both center coordinates
    to select a specific earthquake search point. Otherwise a known city point
    or verified PSGC point supplies the center. Provinces and other places
    without a known point still report the other sources. The default radius
    is 100 km. Thirty-day totals require a feed reaching the start of the
    window and containing an event from the last day. A null
    local wind signal means the current local state could not be confirmed.
    Volcano alerts retain national scope. Use the site-hazard map for exposure.
    """
    as_of = _now()
    fields = _hazard_fields(location)
    fields["assessment_datetime"] = as_of.isoformat()
    if (
        (center_lat is None) != (center_lon is None)
        or (center_lat is not None and not -90 <= center_lat <= 90)
        or (center_lon is not None and not -180 <= center_lon <= 180)
        or not 0 < radius_km <= MAX_LOCAL_RADIUS_KM
    ):
        return failure_result(
            SOURCE,
            SOURCES,
            "Give both center coordinates in range and a radius greater than 0 and at most 500 km.",
            validation_error=True,
            **fields,
        )

    try:
        place = await resolve_ph_location(location)
    except Exception as exc:
        return failure_result(
            SOURCE, SOURCES, f"PSGC lookup failed ({type(exc).__name__}).", **fields
        )
    fields["resolved"] = place
    if not place.get("matched") or place.get("ambiguous"):
        status = (
            DATA_STATUS_UNAVAILABLE
            if place.get("upstream_error")
            else DATA_STATUS_INDETERMINATE
            if place.get("ambiguous")
            else DATA_STATUS_EMPTY
        )
        return failure_result(
            SOURCE,
            SOURCES,
            place.get("caveats") or ["Choose a recognized, unambiguous PSGC area."],
            data_status=status,
            **fields,
        )

    if center_lat is not None:
        point = (center_lat, center_lon)
        point_source = "caller coordinates"
    elif place.get("lat") is not None and place.get("lng") is not None:
        point = (place["lat"], place["lng"])
        point_source = "PSGC-resolved point"
    elif place.get("level") == "city":
        point = city_reference(place)
        point_source = "city reference point" if point else None
    else:
        point = None
        point_source = None

    jobs = {
        "typhoons": get_active_typhoons(),
        "alerts": get_weather_alerts(),
        "volcanoes": get_volcano_status(),
        "hierarchy": get_location_hierarchy(place.get("psgc_10digit_code") or place["psgc_code"]),
    }
    if point is not None:
        jobs["earthquakes"] = _earthquake_activity(*point, radius_km, as_of)
    results = dict(zip(jobs, await asyncio.gather(*jobs.values(), return_exceptions=True)))

    caveats: list[str] = []
    blocks: dict[str, str] = {}
    fields["blocks"] = blocks
    quake_result = results.get("earthquakes")
    if quake_result is None:
        blocks["earthquakes"] = DATA_STATUS_INDETERMINATE
        caveats.append("Give exact center coordinates to search for earthquakes near this area.")
    elif isinstance(quake_result, BaseException):
        blocks["earthquakes"] = DATA_STATUS_UNAVAILABLE
        detail = type(quake_result).__name__
        caveats.append(f"PHIVOLCS earthquake query failed ({detail}).")
    else:
        activity, blocks["earthquakes"], detail = quake_result
        caveats.extend(detail)
        if activity is not None:
            fields["earthquake_activity"] = {**activity, "center_source": point_source}
            if activity["has_full_30_day_window"]:
                fields["recent_earthquakes_30d"] = activity["observed_event_count"]
                fields["max_magnitude_30d"] = activity["observed_max_magnitude"]

    places = [place]
    hierarchy = results["hierarchy"]
    if isinstance(hierarchy, dict) and not is_failure(hierarchy):
        places.extend(hierarchy.get("chain") or [])
    else:
        caveats.append(
            "PSGC hierarchy is unavailable. Warning matches use the resolved place only."
        )

    labels = {
        "typhoons": "PAGASA typhoons",
        "alerts": "PAGASA warnings",
        "volcanoes": "PHIVOLCS volcanoes",
    }
    for key, label in labels.items():
        blocks[key] = _list_status(results[key])
        results[key] = _unwrap_list(results[key], caveats, label)

    active_alerts = _scope_alerts(results["alerts"], places, as_of)
    fields["active_alerts"] = active_alerts
    wind_signals = _scope_alerts(_bulletin_warnings(results["typhoons"]), places, as_of)
    for alert in active_alerts:
        event = re.fullmatch(
            r"(?:Tropical\s+Cyclone\s+Wind\s+Signal|TCWS)\s*(?:No\.?\s*)?([1-5])",
            alert.get("event") or "",
            re.I,
        )
        if event:
            wind_signals.append({**alert, "signal_number": int(event[1]), "storm": None})
    fields["local_wind_signals"] = wind_signals
    if wind_signals:
        fields["typhoon_signal_active"] = True
        fields["active_typhoon_name"] = wind_signals[0]["storm"]
    elif (
        blocks["typhoons"] == blocks["alerts"] == DATA_STATUS_SUCCESS
        and not results["typhoons"]
        and not any(
            re.search(
                r"\b(?:tropical\s+cyclone\s+wind\s+signal|tcws)", alert.get("event") or "", re.I
            )
            for alert in results["alerts"]
        )
    ):
        fields["typhoon_signal_active"] = False
    elif blocks["typhoons"] == DATA_STATUS_SUCCESS:
        caveats.append("The warning feeds could not confirm the local scope of wind signals.")

    for volcano in results["volcanoes"]:
        level = volcano.get("alert_level")
        if volcano.get("upstream_error") or not isinstance(level, int):
            blocks["volcanoes"] = DATA_STATUS_INDETERMINATE
            caveats.extend(volcano.get("caveats") or ["A PHIVOLCS volcano alert level is unknown."])
        elif level >= 1:
            fields["volcano_alerts"].append(volcano)

    if all(value == DATA_STATUS_SUCCESS for value in blocks.values()) and not caveats:
        status = DATA_STATUS_SUCCESS
    elif all(value == DATA_STATUS_UNAVAILABLE for value in blocks.values()):
        status = DATA_STATUS_UNAVAILABLE
    else:
        status = DATA_STATUS_INDETERMINATE
    if status != DATA_STATUS_SUCCESS:
        return failure_result(SOURCE, SOURCES, caveats, data_status=status, **fields)
    return {
        **fields,
        "data_status": DATA_STATUS_SUCCESS,
        "upstream_error": False,
        "validation_error": False,
        "caveats": caveats,
        "source": SOURCE,
        "source_url": SOURCES,
        "data_retrieved_at": as_of.isoformat(),
    }


@mcp.tool(
    title="Flag infrastructure spending anomalies",
    tags={"accountability", "heuristics", "infrastructure", "philippines"},
    annotations={
        "title": "Flag infrastructure spending anomalies",
        "readOnlyHint": True,
        "idempotentHint": True,
        "openWorldHint": True,
        "destructiveHint": False,
    },
)
async def flag_infra_anomalies(
    region: str | None = None,
    province: str | None = None,
    min_cost_php: float = 50_000_000,
) -> dict:
    """Flag PhilGEPS infrastructure projects that warrant further review by
    cross-referencing PHIVOLCS earthquakes and PAGASA typhoon footprints.

    Each flagged item includes the rule and its evidence. The response
    includes one disclaimer for the entire list. Review the original records
    before drawing conclusions because patterns can have legitimate explanations.

    Heuristic rules:
    - duplicate_titles_same_agency: same agency files multiple notices with
      effectively identical titles (case-insensitive) within the window
    - high_cost_no_published_progress: cost_php exceeds min_cost_php. The
      PhilGEPS open listing publishes no progress data for ANY notice, so
      this is a cost-threshold transparency flag, not a project-specific
      "progress is missing" finding.
    - hazard_overlap: project location keywords overlap with a recent
      PHIVOLCS earthquake (>=M4.0 in last 30d) or an active PAGASA typhoon
      footprint, suggesting urgency or post-disaster reconstruction
      context. Examples:

      flag_infra_anomalies()
      flag_infra_anomalies(min_cost_php=100_000_000)

    On failure: this tool never raises. data_status is "success" when
    PhilGEPS, PHIVOLCS, and PAGASA all load, "indeterminate" when one or two
    fail, and "unavailable" when all three fail; upstream_error is true for
    the last two. A failed sub-call shows up as a caveats entry naming the
    source, and the flagged list still returns data from every source that
    did respond.

    Args:
        region: PH region filter for the project list.
        province: Province filter (partial match).
        min_cost_php: Threshold for the high_cost_no_published_progress rule
                      (default 50,000,000 PHP).

    Returns: flagged list with each entry containing project_id, title,
    agency, rule_fired, evidence, source_url, plus the global disclaimer.
    """
    retrieved_at = _now()
    caveats: list[str] = []

    projects_task = asyncio.create_task(
        search_infra_projects(region=region, province=province, limit=100)
    )
    earthquakes_task = asyncio.create_task(get_latest_earthquakes(min_magnitude=4.0, limit=50))
    typhoons_task = asyncio.create_task(get_active_typhoons())

    projects_result, earthquakes_result, typhoons_result = await asyncio.gather(
        projects_task, earthquakes_task, typhoons_task, return_exceptions=True
    )

    child_results = (projects_result, earthquakes_result, typhoons_result)
    failed_count = sum(_child_failed(r) for r in child_results)
    if failed_count == 0:
        data_status = DATA_STATUS_SUCCESS
    elif failed_count == len(child_results):
        data_status = DATA_STATUS_UNAVAILABLE
    else:
        data_status = DATA_STATUS_INDETERMINATE
    upstream_error = data_status in (DATA_STATUS_UNAVAILABLE, DATA_STATUS_INDETERMINATE)

    projects = _unwrap_list(projects_result, caveats, "PhilGEPS fetch")
    earthquakes = _unwrap_list(earthquakes_result, caveats, "PHIVOLCS fetch")
    typhoons = _unwrap_list(typhoons_result, caveats, "PAGASA fetch")

    # Hazard footprint: proper-noun location tokens from recent quakes + typhoons.
    # Use only capitalized words from the original (un-lowercased) location string
    # to keep generic words ("city", "road", "area") out of the keyword set, then
    # apply an explicit stoplist of common geographic chrome that survives the
    # capitalization filter. Audit 2026-05-01 found "city" matching an
    # unrelated project titled "Pasig City" with no real overlap.
    # _HAZARD_STOPWORDS documents which words this stoplist excludes, and why
    # province names such as "surigao" stay in the keyword set on purpose.
    cutoff = retrieved_at - timedelta(days=30)
    hazard_keywords: set[str] = set()
    recent_quake_count_30d = 0
    for quake in earthquakes:
        dt = _parse_dt(quake.get("datetime_pst"))
        if dt is None or not cutoff <= dt <= retrieved_at:
            continue
        recent_quake_count_30d += 1
        loc = quake.get("location") or ""
        for token in _proper_noun_tokens(loc):
            hazard_keywords.add(token)

    for typhoon in typhoons:
        for area in (typhoon.get("signal_numbers") or {}).keys():
            for token in _proper_noun_tokens(area or ""):
                hazard_keywords.add(token)

    # Duplicate-title detector by (agency, normalised title).
    seen_titles: defaultdict[tuple[str, str], list[dict]] = defaultdict(list)
    for project in projects:
        agency = (project.get("agency") or "").lower().strip()
        norm_title = " ".join((project.get("title") or "").lower().split())
        if agency and norm_title:
            seen_titles[(agency, norm_title)].append(project)

    flags: list[dict] = []

    for project in projects:
        cost = project.get("cost_php")
        if cost is not None and cost >= min_cost_php and project.get("progress_pct") is None:
            flags.append(
                {
                    "project_id": project.get("project_id"),
                    "title": project.get("title"),
                    "agency": project.get("agency"),
                    "region": project.get("region"),
                    "rule_fired": "high_cost_no_published_progress",
                    "evidence": (
                        f"approved_budget = ₱{cost:,.0f} exceeds the "
                        f"₱{min_cost_php:,.0f} threshold. Note: the PhilGEPS "
                        "open listing publishes no progress data for any "
                        "notice, so this is a cost-threshold transparency "
                        "flag, not a project-specific progress finding."
                    ),
                    "source_url": project.get("source_url"),
                }
            )

        title_text = (project.get("title") or "").lower()
        matching_keywords = [kw for kw in hazard_keywords if kw in title_text]
        if matching_keywords:
            flags.append(
                {
                    "project_id": project.get("project_id"),
                    "title": project.get("title"),
                    "agency": project.get("agency"),
                    "region": project.get("region"),
                    "rule_fired": "hazard_overlap",
                    "evidence": (
                        f"project title overlaps with recent hazard footprint "
                        f"keywords: {sorted(set(matching_keywords))[:5]}"
                    ),
                    "source_url": project.get("source_url"),
                }
            )

    for (_, _), bucket in seen_titles.items():
        if len(bucket) >= 2:
            for project in bucket:
                flags.append(
                    {
                        "project_id": project.get("project_id"),
                        "title": project.get("title"),
                        "agency": project.get("agency"),
                        "region": project.get("region"),
                        "rule_fired": "duplicate_titles_same_agency",
                        "evidence": (
                            f"{len(bucket)} notices with the same title from this agency "
                            "in the current window"
                        ),
                        "source_url": project.get("source_url"),
                    }
                )

    # Deduplicate so the same project isn't reported twice for the same rule.
    seen_keys: set[tuple] = set()
    unique_flags: list[dict] = []
    for flag in flags:
        key = (flag.get("project_id"), flag.get("rule_fired"))
        if key in seen_keys:
            continue
        seen_keys.add(key)
        unique_flags.append(flag)

    rule_counts: dict[str, int] = {}
    for flag in unique_flags:
        rule_counts[flag["rule_fired"]] = rule_counts.get(flag["rule_fired"], 0) + 1

    return {
        "filters": {
            "region": region,
            "province": province,
            "min_cost_php": min_cost_php,
        },
        "projects_examined": len(projects),
        "flagged_count": len(unique_flags),
        "rules_summary": rule_counts,
        "flagged": unique_flags,
        "hazard_inputs": {
            "recent_earthquake_count_30d": recent_quake_count_30d,
            "active_typhoon_count": len(typhoons),
        },
        "caveats": caveats,
        "data_status": data_status,
        "upstream_error": upstream_error,
        "assessment_datetime": retrieved_at.isoformat(),
        "source": "PhilGEPS + PHIVOLCS + PAGASA",
        "source_url": (
            f"{PHILGEPS_PORTAL}, https://earthquake.phivolcs.dost.gov.ph/, "
            "https://bagong.pagasa.dost.gov.ph/"
        ),
        "license": "Public — PhilGEPS, PHIVOLCS, PAGASA notice and bulletin pages",
        "disclaimer": INFRA_DISCLAIMER,
    }
