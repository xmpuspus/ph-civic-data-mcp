"""Resolve one place, fetch requested sections and keep evidence per observation."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from ph_civic_data_mcp._mcp import mcp
from ph_civic_data_mcp.sources import local_statistics as local
from ph_civic_data_mcp.sources.cross_source import assess_area_risk
from ph_civic_data_mcp.sources.finance import accounts
from ph_civic_data_mcp.sources.infra import infra_sample_coverage, search_infra_projects
from ph_civic_data_mcp.sources.pagasa import get_weather_forecast
from ph_civic_data_mcp.sources.psa import (
    get_inflation_stats,
    get_labor_stats,
    get_population_stats,
    get_poverty_stats,
)
from ph_civic_data_mcp.sources.psgc import get_location_hierarchy, resolve_ph_location
from ph_civic_data_mcp.utils import health
from ph_civic_data_mcp.utils.envelope import (
    DATA_STATUS_INDETERMINATE,
    DATA_STATUS_SUCCESS,
    DATA_STATUS_UNAVAILABLE,
    failure_result,
    is_failure,
)

# The only statuses that mean "a source was actually unreachable or its
# answer could not be trusted". A block a sibling tool rejected as an
# invalid request, or answered as genuinely empty, is neither, and must not
# flip the profile's top-level upstream_error.
_OUTAGE_STATUSES = frozenset({DATA_STATUS_UNAVAILABLE, DATA_STATUS_INDETERMINATE})

PROFILE_DISCLAIMER = (
    "Statistical indicators derived from public data. Patterns may have "
    "legitimate explanations. Each block carries its own reference period; "
    "PSA series are published with a lag and are not real-time."
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


BLOCK_SKIPPED = "skipped"


def _unwrap(result: object, caveats: list[str], label: str) -> tuple[dict | list | None, str]:
    """Normalize a gathered result into (data, status).

    Both a raised exception and a returned failure envelope land in `caveats`
    with the real error text, so a block that reads null downstream always has
    a caveat naming why. Before v0.6.1 only the exception branch existed: a
    sibling that returned `{upstream_error: true}` passed through as data, and
    the profile showed `population: null` beside an empty caveat list.

    The block status is the child's own `data_status` when it set one, not a
    blanket "unavailable". Codex cross-model finding on the v0.6.1 diff: an
    earlier version collapsed a sibling's `validation_error` (a mismatched
    region name, never an outage) into the same status as a real outage, so
    a profile flagged its top-level `upstream_error` for a call that never
    left the process.

    A child that reports `data_status="empty"` (a genuine no-data answer, not
    an outage) does not set `upstream_error` or `validation_error`, so
    `is_failure` alone missed it and the block read as "success" with no
    caveat. Every non-success `data_status`, whatever its own name, now
    propagates as-is and always lifts the child's caveats.
    """
    if isinstance(result, BaseException):
        caveats.append(f"{label} failed: {type(result).__name__}: {result}")
        return None, DATA_STATUS_UNAVAILABLE
    status = result.get("data_status") if isinstance(result, dict) else None  # type: ignore[union-attr]
    if status and status != DATA_STATUS_SUCCESS:
        detail = result.get("caveats") or ["upstream error with no detail"]  # type: ignore[union-attr]
        for c in detail:
            caveats.append(f"{label}: {c}")
        return None, status
    if status is None and is_failure(result):
        detail = result.get("caveats") or ["upstream error with no detail"]  # type: ignore[union-attr]
        for c in detail:
            caveats.append(f"{label}: {c}")
        return None, DATA_STATUS_UNAVAILABLE
    return result, DATA_STATUS_SUCCESS  # type: ignore[return-value]


SECTIONS = {
    "population",
    "poverty",
    "people",
    "local_labor",
    "inflation",
    "labor",
    "finance",
    "hazard",
    "weather",
    "infra",
    "national_reference",
}


async def _bounded(coro):
    async with asyncio.timeout(35):
        return await coro


def _brief(name, observations, language, weather, hazard, national=None):
    headings, missing = {
        "en": (
            [
                "Population",
                "Families below the poverty line",
                "People below the poverty line",
                "Employment rate",
                "Revenue",
                "Expenses",
            ],
            "Data unavailable for this selection",
        ),
        "fil": (
            [
                "Populasyon",
                "Mga pamilyang nasa ilalim ng hangganan ng kahirapan",
                "Mga taong nasa ilalim ng hangganan ng kahirapan",
                "Antas ng empleyo",
                "Kita",
                "Gastos",
            ],
            "Walang makuhang datos para sa napiling lugar at sukatan",
        ),
        "ceb": (
            [
                "Populasyon",
                "Mga pamilyang ubos sa utlanan sa kakabos",
                "Mga tawo nga ubos sa utlanan sa kakabos",
                "Porsiyento sa mga adunay trabaho",
                "Kita",
                "Gasto",
            ],
            "Walay makuhang datos alang sa gipili nga lugar ug sukod",
        ),
    }[language]
    lines = []
    for key, heading in zip(
        ["population", local.FAMILY, local.PEOPLE, local.EMPLOYMENT, "revenue_php", "expenses_php"],
        headings,
    ):
        obs = observations.get(key, {})
        value = obs.get("value")
        if (value is None and not obs.get("qualifier")) or not obs.get("exact_place"):
            continue
        unit = {"percent": "%", "PHP": " PHP"}.get(obs.get("unit"), "")
        display = f"{value:,}{unit}" if value is not None else "<0.05%"
        area = obs.get("geography") or name
        lines.append(
            f"{heading} ({area}, {obs['reference_period']}) {display} "
            f"[{obs.get('source')}]({obs.get('source_url')})"
        )
    weather_label, hazard_label, more = {
        "en": ("Forecast", "Recorded earthquakes", "See the selected sections and coverage notes"),
        "fil": (
            "Taya ng panahon",
            "Mga naitalang lindol",
            "Tingnan ang mga napiling seksiyon at saklaw",
        ),
        "ceb": (
            "Banabana sa panahon",
            "Mga natala nga linog",
            "Tan-awa ang gipiling seksiyon ug sakop",
        ),
    }[language]
    if weather.get("days"):
        day = weather["days"][0]
        temps = [f"{day[k]} °C" for k in ("temp_min_c", "temp_max_c") if day.get(k) is not None]
        lines.append(
            f"{weather_label} ({day.get('date')}) {' / '.join(temps)} "
            f"[{weather.get('source')}]({weather.get('source_url')})"
        )
    activity = hazard.get("earthquake_activity") or {}
    if activity.get("has_full_30_day_window") and hazard.get("recent_earthquakes_30d") is not None:
        lines.append(
            f"{hazard_label} ({activity['requested_start']} / {activity['requested_end']}, "
            f"{activity['radius_km']} km, {activity['center_lat']}, {activity['center_lon']}, "
            f"M ≥ {activity['minimum_magnitude']}) {hazard['recent_earthquakes_30d']} "
            f"[PHIVOLCS]({activity['source_url']})"
        )
    if not lines and (
        hazard
        or any((national or {}).get(k) is not None for k in ("population", "poverty_incidence_pct"))
        or any(x.get("value") is not None for x in observations.values())
    ):
        lines.append(more)
    return {"language": language, "place": name, "lines": lines or [missing]}


@mcp.tool(
    title="One-call civic profile for a place",
    tags={"civic", "composite", "philippines", "profile"},
    annotations={
        "title": "One-call civic profile for a place",
        "readOnlyHint": True,
        "idempotentHint": True,
        "openWorldHint": True,
        "destructiveHint": False,
    },
)
async def get_area_profile(
    location: str,
    sections: list[str] | None = None,
    language: str = "en",
    latitude: float | None = None,
    longitude: float | None = None,
) -> dict:
    """One-call civic profile for a Philippine location. Use a qualified name or PSGC.

    Examples: get_area_profile("Tacloban"), get_area_profile("NCR", sections=["population"]).
    On failure: read blocks and caveats. Select population, poverty (families), people
    (poverty among people), local_labor, finance, labor (national), inflation (regional),
    national_reference, weather, hazard or infra. Omit sections for all applicable blocks.
    Notice matches describe a sample. Hazard observations cannot establish safety.
    Optional latitude and longitude select a weather and earthquake point.
    Language en, fil or ceb selects a short sourced statistical briefing.
    """
    if (
        sections is not None and (not sections or not set(sections) <= SECTIONS)
    ) or language not in {"en", "fil", "ceb"}:
        return failure_result(
            "PSGC + PSA",
            local.REPORT,
            f"Choose sections from {sorted(SECTIONS)} and language en, fil or ceb.",
            validation_error=True,
        )
    if (latitude is None) != (longitude is None) or (
        latitude is not None and not (-90 <= latitude <= 90 and -180 <= longitude <= 180)
    ):
        return failure_result(
            "PSGC", local.REPORT, "Supply both valid point coordinates.", validation_error=True
        )
    selected = set(sections or SECTIONS)
    if "national_reference" in selected:
        selected.update({"population", "poverty"})
    retrieved_at = _now()
    caveats: list[str] = []
    resolve_status = DATA_STATUS_SUCCESS
    hierarchy_status: str | None = None

    resolved = await resolve_ph_location(location)
    if is_failure(resolved):
        # A resolver outage must never read as "no such place". Codex
        # cross-model finding on the v0.6.1 diff: the old code only checked
        # `matched`, so a PSGC API outage looked identical to an unknown name.
        for c in resolved.get("caveats") or ["PSGC resolver unavailable"]:
            caveats.append(f"PSGC resolve: {c}")
        resolve_status = (
            "invalid_request" if resolved.get("validation_error") else DATA_STATUS_UNAVAILABLE
        )
    matched = bool(resolved.get("matched"))
    region_name: str | None = None
    province_name: str | None = None
    locality_name: str | None = resolved.get("name")
    chain: list[dict] = []

    if matched and resolved.get("psgc_code"):
        if (resolved.get("level") or "") == "region":
            region_name = resolved.get("name")
        hierarchy = await get_location_hierarchy(resolved["psgc_code"])
        if is_failure(hierarchy):
            for c in hierarchy.get("caveats") or ["PSGC hierarchy unavailable"]:
                caveats.append(f"PSGC hierarchy: {c}")
            hierarchy_status = DATA_STATUS_UNAVAILABLE
        else:
            hierarchy_status = DATA_STATUS_SUCCESS
        chain = hierarchy.get("chain") or []
        for node in chain:
            lvl = node.get("level")
            if lvl == "region":
                region_name = node.get("name")
            elif lvl == "province":
                province_name = node.get("name")
            elif lvl in ("city", "municipality") and not locality_name:
                locality_name = node.get("name")
    elif not matched and resolve_status == DATA_STATUS_SUCCESS:
        caveats.append(
            f"'{location}' did not resolve uniquely. Choose an alternative or provide a PSGC code."
        )

    tasks = {}

    def add(key, fn, *args, **kwargs):
        if key in selected and matched:
            tasks[key] = _bounded(fn(*args, **kwargs))

    canonical = resolved.get("psgc_10digit_code")
    province_name = province_name or resolved.get("geographic_province_name")
    poverty_area = province_name or region_name
    if matched:
        center = {} if latitude is None else dict(center_lat=latitude, center_lon=longitude)
        point = {} if latitude is None else dict(latitude=latitude, longitude=longitude)
        add("hazard", assess_area_risk, location, **center)
        add("weather", get_weather_forecast, location, days=3, **point)
        add("labor", get_labor_stats)
        if resolved.get("level") != "region" and resolved.get("psgc_code"):
            add("population", get_population_stats, psgc_code=resolved["psgc_code"])
        elif region_name:
            add("population", get_population_stats, region=region_name)
        if region_name:
            add("inflation", get_inflation_stats, area=region_name)
        if resolved.get("level") != "barangay":
            add(
                "infra",
                search_infra_projects,
                province=None if resolved["level"] == "region" else province_name or locality_name,
                region=region_name,
                limit=100,
            )
        if canonical:
            if "poverty" in selected:
                tasks["poverty"] = asyncio.sleep(0, result=local.family_result(canonical))
            if "people" in selected:
                tasks["people"] = _bounded(local.observations(resolved, [local.PEOPLE]))
            if "local_labor" in selected:
                tasks["local_labor"] = _bounded(local.observations(resolved, [local.EMPLOYMENT]))
            if resolved["level"] in {"city", "municipality", "province"}:
                add("finance", accounts, resolved)
        elif poverty_area:
            add("poverty", get_poverty_stats, region=poverty_area)
        if "national_reference" in selected:
            tasks["national_population"] = _bounded(get_population_stats())
            tasks["national_poverty"] = (
                asyncio.sleep(0, result=local.family_result("PH"))
                if canonical
                else _bounded(get_poverty_stats())
            )

    gathered = await asyncio.gather(*tasks.values(), return_exceptions=True)
    results = dict(zip(tasks.keys(), gathered))
    blocks: dict[str, str] = {"resolve": resolve_status}
    if hierarchy_status is not None:
        blocks["hierarchy"] = hierarchy_status

    def _take(name: str, label: str) -> dict | list | None:
        if name not in results:
            if matched and sections and name in selected and name in {"finance", "infra"}:
                blocks[name] = "empty"
                caveats.append(f"{label} does not cover this administrative level.")
            else:
                blocks[name] = BLOCK_SKIPPED
            return None
        data, status = _unwrap(results[name], caveats, label)
        blocks[name] = status
        raw = results[name]
        if isinstance(raw, dict) and (
            (name == "hazard" and raw.get("blocks")) or name == "weather"
        ):
            data = raw
        if isinstance(raw, dict) and status == "success":
            caveats.extend(f"{label}: {c}" for c in raw.get("caveats", []))
        if name in {
            "hazard",
            "weather",
            "infra",
            "population",
            "poverty",
            "inflation",
            "labor",
        } and not isinstance(raw, dict):
            health.record_observation(label, status)
        if isinstance(raw, dict) and name in {
            "population",
            "poverty",
            "inflation",
            "labor",
            "hazard",
            "weather",
            "infra",
        }:
            period = (
                raw.get("forecast_issued")
                or raw.get("year")
                or raw.get("reference_period")
                or raw.get("reference_year")
            )
            health.record_observation(label, status, period, raw.get("data_retrieved_at"))
        return data

    population = _take("population", "PSA population") or {}
    poverty = _take("poverty", "PSA poverty") or {}
    inflation = _take("inflation", "PSA inflation") or {}
    labor = _take("labor", "PSA labor") or {}
    hazard = _take("hazard", "Hazard assessment") or {}
    weather = _take("weather", "Weather forecast") or {}
    national_population = _take("national_population", "PSA national population") or {}
    national_poverty = _take("national_poverty", "PSA national poverty") or {}
    infra = _take("infra", "PhilGEPS infra search")
    if not isinstance(infra, list):
        infra = None
    if not isinstance(population, dict):
        population = {}
    if not isinstance(national_population, dict):
        national_population = {}
    if not isinstance(national_poverty, dict):
        national_poverty = {}

    pop_value = population.get("population")
    infra_count: int | None = len(infra) if infra is not None else None
    coverage = infra_sample_coverage(infra_count) if infra_count is not None else None
    correlations = {
        "infra_notice_count": infra_count,
        "infra_notices_per_100k_population": None,
        "infra_sample_size": infra_count,
        "note": "Matches in a rolling PhilGEPS listing. Coverage does not support a per-capita rate.",
    }
    if coverage:
        warning = coverage.get("coverage_caveat") or correlations["note"]
        correlations["infra_coverage_caveat"] = warning
        caveats.append(warning)
    finance = _take("finance", "COA accounts") or {}
    reports = finance.get("reports") or []
    latest = reports[-1] if reports else {}
    observations = {}
    for section, metric in [("people", local.PEOPLE), ("local_labor", local.EMPLOYMENT)]:
        bundle = _take(section, metric) or {}
        if bundle:
            blocks[section] = bundle["blocks"][metric]
            if bundle["observations"]:
                row = bundle["observations"][-1]
                observations[metric] = {**row, "reference_period": row["year"], "exact_place": True}
    for key in ("revenue_php", "expenses_php", "assets_php", "liabilities_php"):
        if latest:
            observations[key] = {k: v for k, v in latest.items() if not k.endswith("_php")}
            observations[key].update(
                value=latest.get(key),
                exact_place=True,
                reference_period=latest["year"],
                method=latest["standard"],
                metric=key,
            )
    exact_poverty = bool(canonical and canonical == poverty.get("psgc_code")) or (
        not canonical
        and resolved.get("level") in {"province", "region"}
        and poverty.get("region") == locality_name
    )
    for key, block, raw, value, area, period, unit, exact in [
        (
            "population",
            "population",
            population,
            pop_value,
            population.get("geography"),
            population.get("year"),
            "persons",
            bool(
                canonical
                and population.get("psgc_code") in {canonical, resolved.get("psgc_code")}
                and population.get("psgc_code")
            ),
        ),
        (
            local.FAMILY,
            "poverty",
            poverty,
            poverty.get(local.FAMILY),
            poverty.get("region"),
            poverty.get("reference_year"),
            "percent",
            exact_poverty,
        ),
        (
            "headline_inflation_pct",
            "inflation",
            inflation,
            inflation.get("headline_inflation_pct"),
            inflation.get("area"),
            inflation.get("reference_period"),
            "percent",
            resolved.get("level") == "region",
        ),
        (
            "employment_rate_pct",
            "labor",
            labor,
            labor.get("employment_rate_pct"),
            "Philippines",
            labor.get("reference_period"),
            "percent",
            False,
        ),
    ]:
        if block in tasks:
            observations[key] = {
                k: raw.get(k)
                for k in (
                    "source",
                    "source_table",
                    "source_page",
                    "psgc_code",
                    "denominator",
                    "method",
                    "cv_pct",
                    "lower",
                    "upper",
                    "interval_level_pct",
                    "qualifier",
                    "reference_date",
                    "data_retrieved_at",
                )
            }
            observations[key].update(
                value=value,
                geography=area,
                reference_period=period,
                unit=unit,
                exact_place=exact,
                metric=key,
                source_url=raw.get("source_url") or raw.get("source_table"),
                data_status=blocks[block],
            )
    if "infra" in tasks:
        observations["infra_notice_count"] = dict(
            value=infra_count,
            unit="notice matches",
            source="PhilGEPS",
            geography=province_name or locality_name,
            reference_period="rolling listing",
            method="sample",
            source_url="https://www.philgeps.gov.ph/",
            data_retrieved_at=retrieved_at.isoformat(),
            exact_place=False,
        )
    if "hazard" in tasks:
        observations["earthquake_risk_level"] = dict(
            value=None,
            source=hazard.get("source"),
            source_url=hazard.get("source_url"),
            data_retrieved_at=hazard.get("data_retrieved_at"),
            exact_place=False,
            method="Activity cannot establish risk",
        )
    # national_reference reads the place's own numbers against the country's.
    # A share or a gap is only meaningful when both sides come from the same
    # census or survey round, so a vintage mismatch withholds the figure and
    # names both years instead of comparing numbers that do not line up.
    national_pop_value = national_population.get("population")
    national_pop_year = national_population.get("year")
    national_poverty_pct = national_poverty.get("poverty_incidence_pct")
    national_poverty_year = national_poverty.get("reference_year")

    population_share_pct: float | None = None
    place_pop_year = population.get("year")
    if (
        isinstance(pop_value, (int, float))
        and isinstance(national_pop_value, (int, float))
        and national_pop_value
    ):
        if place_pop_year is None or national_pop_year is None:
            caveats.append(
                "national_reference: population vintage unknown (place "
                f"{place_pop_year}, national {national_pop_year}); "
                "population_share_pct withheld."
            )
        elif place_pop_year == national_pop_year:
            population_share_pct = round(pop_value / national_pop_value * 100, 2)
        else:
            caveats.append(
                "national_reference: population vintages differ (place "
                f"{place_pop_year}, national {national_pop_year}); "
                "population_share_pct withheld."
            )

    place_poverty_pct = poverty.get("poverty_incidence_pct")
    place_poverty_year = poverty.get("reference_year")
    poverty_gap_pct_points: float | None = None
    if isinstance(place_poverty_pct, (int, float)) and isinstance(
        national_poverty_pct, (int, float)
    ):
        if place_poverty_year is None or national_poverty_year is None:
            caveats.append(
                "national_reference: poverty vintage unknown (place "
                f"{place_poverty_year}, national {national_poverty_year}); "
                "poverty_gap_pct_points withheld."
            )
        elif place_poverty_year == national_poverty_year and (
            not exact_poverty
            or poverty.get("denominator", "families") != "families"
            or national_poverty.get("denominator", "families") != "families"
        ):
            caveats.append("Family poverty gap withheld because geography or denominator differs.")
        elif place_poverty_year == national_poverty_year:
            poverty_gap_pct_points = round(place_poverty_pct - national_poverty_pct, 1)
        else:
            caveats.append(
                "national_reference: poverty vintages differ (place "
                f"{place_poverty_year}, national {national_poverty_year}); "
                "poverty_gap_pct_points withheld."
            )

    national_reference = {
        "population": national_pop_value,
        "population_year": national_pop_year,
        "poverty_incidence_pct": national_poverty_pct,
        "poverty_year": national_poverty_year,
        "population_share_pct": population_share_pct,
        "poverty_gap_pct_points": poverty_gap_pct_points,
    }

    return {
        "query": location,
        "resolved": {
            **resolved,
            "matched": matched,
            "name": locality_name,
            "region": region_name,
            "province": province_name,
            "psgc_code": resolved.get("psgc_code"),
            "level": resolved.get("level"),
            "alternatives": resolved.get("alternatives") or [],
            "hierarchy": chain,
        },
        "demographics": {
            "population": pop_value,
            "population_year": population.get("year"),
            "population_source_table": population.get("source_table"),
            "population_census": population.get("census"),
            "population_reference": population.get("reference_note"),
            "population_geography": population.get("geography"),
            "population_geography_level": population.get("geography_level"),
            "population_psgc_code": population.get("psgc_code"),
            "population_reference_date": population.get("reference_date"),
            "poverty_incidence_pct": poverty.get("poverty_incidence_pct"),
            "poverty_reference_year": poverty.get("reference_year"),
            "poverty_source_table": poverty.get("source_table"),
            "poverty_area": poverty.get("region"),
            "poverty_psgc_code": poverty.get("psgc_code"),
            local.PEOPLE: observations.get(local.PEOPLE, {}).get("value"),
        },
        "observations": observations,
        "briefing": _brief(
            locality_name, observations, language, weather, hazard, national_reference
        ),
        "finance": latest,
        "economy": {
            local.EMPLOYMENT: observations.get(local.EMPLOYMENT, {}).get("value"),
            "headline_inflation_pct": inflation.get("headline_inflation_pct"),
            "inflation_area": inflation.get("area"),
            "inflation_reference_period": inflation.get("reference_period"),
            "labor_force_participation_rate_pct": labor.get("labor_force_participation_rate_pct"),
            "employment_rate_pct": labor.get("employment_rate_pct"),
            "unemployment_rate_pct": labor.get("unemployment_rate_pct"),
            "underemployment_rate_pct": labor.get("underemployment_rate_pct"),
            "labor_reference_period": labor.get("reference_period"),
            "labor_scope": "national (PSA LFS key-indicator table has no regional breakdown)",
        },
        "procurement": {
            "infra_notice_count": infra_count,
            "sample": infra[:5] if infra else [],
        },
        "hazard": {
            **hazard,
            "earthquake_risk_level": None,
            "recent_earthquakes_30d": hazard.get("recent_earthquakes_30d"),
            "max_magnitude_30d": hazard.get("max_magnitude_30d"),
            "typhoon_signal_active": hazard.get("typhoon_signal_active"),
            "active_typhoon_name": hazard.get("active_typhoon_name"),
            "volcano_alerts": hazard.get("volcano_alerts") or [],
            "volcano_alerts_scope": hazard.get("volcano_alerts_scope"),
        },
        "weather": {
            **weather,
            "data_source": weather.get("data_source"),
            "forecast_issued": weather.get("forecast_issued"),
            "days": weather.get("days", []),
        },
        "correlations": correlations,
        "national_reference": national_reference,
        "blocks": blocks,
        "data_status": (
            "unavailable"
            if resolve_status == "unavailable"
            else "invalid_request"
            if not matched
            else "indeterminate"
            if any(v in _OUTAGE_STATUSES for v in blocks.values())
            else "empty"
            if all(
                status in {"empty", BLOCK_SKIPPED}
                for key, status in blocks.items()
                if key not in {"resolve", "hierarchy"}
            )
            else "success"
        ),
        "validation_error": not matched and resolve_status != "unavailable",
        "upstream_error": any(v in _OUTAGE_STATUSES for v in blocks.values()),
        "caveats": caveats,
        "assessment_datetime": retrieved_at.isoformat(),
        "source": "PSGC + PSA + PhilGEPS + PHIVOLCS + PAGASA",
        "source_url": (
            "https://psa.gov.ph/classification/psgc, https://openstat.psa.gov.ph/PXWeb/api/v1/en/, "
            "https://www.philgeps.gov.ph/, https://earthquake.phivolcs.dost.gov.ph/, "
            "https://bagong.pagasa.dost.gov.ph/"
        ),
        "license": "Public — PSA OpenSTAT, PSGC, PhilGEPS, PHIVOLCS, PAGASA",
        "disclaimer": PROFILE_DISCLAIMER,
        "data_retrieved_at": retrieved_at.isoformat(),
    }
