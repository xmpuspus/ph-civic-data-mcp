"""Side-by-side comparison of civic indicators across two to five places.

`compare_areas` calls `get_area_profile` for every place, lines up the
requested metrics into one row per place, and flags when the rows are not
truly comparable (different data vintages, different admin levels). It
builds on the same fan-out pattern `autostitch.py` uses, and reuses that
module's disclaimer text so the two tools never drift apart.
"""

from __future__ import annotations

import asyncio
import csv
import io
from datetime import date, datetime, timezone

from ph_civic_data_mcp._mcp import mcp
from ph_civic_data_mcp.sources.autostitch import PROFILE_DISCLAIMER, get_area_profile
from ph_civic_data_mcp.utils.envelope import (
    DATA_STATUS_INDETERMINATE,
    DATA_STATUS_INVALID_REQUEST,
    DATA_STATUS_SUCCESS,
    DATA_STATUS_UNAVAILABLE,
    failure_result,
)

# Keep the original default columns. Extra indicators are opt-in.
COMPARE_METRICS: tuple[str, ...] = (
    "population",
    "population_year",
    "poverty_incidence_pct",
    "poverty_year",
    "headline_inflation_pct",
    "employment_rate_pct",
    "infra_notice_count",
    "earthquake_risk_level",
)

MIN_LOCATIONS = 2
MAX_LOCATIONS = 5

SOURCE = "PSA, PSGC, PhilGEPS, PHIVOLCS via get_area_profile"
SOURCE_URL = (
    "https://psa.gov.ph/classification/psgc, https://openstat.psa.gov.ph/PXWeb/api/v1/en/, "
    "https://www.philgeps.gov.ph/, https://earthquake.phivolcs.dost.gov.ph/, "
    "https://bagong.pagasa.dost.gov.ph/"
)
LICENSE = "Public - PSA OpenSTAT, PSGC, PhilGEPS, PHIVOLCS, PAGASA"

# The two metrics that need a vintage check before rows count as comparable.
_VINTAGE_METRICS = ("population", "poverty_incidence_pct")

# Which get_area_profile block each metric reads. The health rollup checks
# these blocks, so a failed PSA fetch inside a resolved profile cannot hide
# behind `matched: true`.
_METRIC_BLOCK: dict[str, str] = {
    "population": "population",
    "population_year": "population",
    "poverty_incidence_pct": "poverty",
    "poverty_year": "poverty",
    "headline_inflation_pct": "inflation",
    "employment_rate_pct": "labor",
    "infra_notice_count": "infra",
    "earthquake_risk_level": "hazard",
    "population_poverty_pct": "people",
    "local_employment_rate_pct": "local_labor",
    "revenue_php": "finance",
    "expenses_php": "finance",
    "assets_php": "finance",
    "liabilities_php": "finance",
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _extract_metric(profile: dict, metric: str) -> object:
    """Read one compare metric from a get_area_profile response.

    Returns None when the profile block that carries this metric never
    resolved. That is the correct output, not an error: the row still shows
    every other metric it could supply.
    """
    demographics = profile.get("demographics") or {}
    economy = profile.get("economy") or {}
    correlations = profile.get("correlations") or {}
    hazard = profile.get("hazard") or {}
    if metric == "population":
        return demographics.get("population")
    if metric == "population_year":
        return demographics.get("population_year")
    if metric == "poverty_incidence_pct":
        if demographics.get("poverty_psgc_code") and demographics["poverty_psgc_code"] != (
            profile.get("resolved") or {}
        ).get("psgc_10digit_code"):
            return None
        return demographics.get("poverty_incidence_pct")
    if metric == "poverty_year":
        return demographics.get("poverty_reference_year")
    if metric == "headline_inflation_pct":
        return economy.get("headline_inflation_pct")
    if metric == "employment_rate_pct":
        return economy.get("employment_rate_pct")
    if metric == "infra_notice_count":
        return correlations.get("infra_notice_count")
    if metric == "earthquake_risk_level":
        return hazard.get("earthquake_risk_level")
    return profile.get("observations", {}).get(metric, {}).get("value")


def _label(value: object) -> str:
    return " ".join(value.strip(" .").casefold().split()) if isinstance(value, str) else ""


def _city_label(name: str) -> str:
    return name.removeprefix("city of ").removesuffix(" city")


def _census_matches(row: dict, obs: dict) -> bool:
    level = row["level"]
    if level not in ("region", "province", "city", "municipality", "barangay"):
        return False
    allowed = {level}
    if level in ("city", "municipality"):
        allowed.add("city_or_municipality")
    if level == "city":
        allowed.add("highly_urbanized_city")
    if _label(obs["observation_level"]) not in allowed:
        return False
    # A legacy nine-digit PSGC can resolve to a ten-digit census code.
    code, row_code = obs["observation_psgc_code"], row["psgc_code"]
    if obs.get("row_psgc_10digit_code") and code not in {obs["row_psgc_10digit_code"], row_code}:
        return False
    if code is not None:
        if not isinstance(code, str) or not code.isdigit() or not isinstance(row_code, str):
            return False
        if len(code) == len(row_code) and code != row_code:
            return False
        if len(code) != len(row_code) and (len(row_code), len(code)) != (9, 10):
            return False
    area, name = _label(obs["observation_geography"]), _label(row["resolved_name"])
    if level == "city":
        area, name = _city_label(area), _city_label(name)
    return bool(area) and area == name


def _demographic_receipt(metric: str, rows: list[dict], profiles: list) -> list[dict]:
    """Keep PSA observations in row order, even for aliases or repeated inputs."""
    population = metric == "population"
    block = _METRIC_BLOCK[metric]
    observations = []
    for row, profile in zip(rows, profiles):
        failed = isinstance(profile, BaseException)
        data = {} if failed else profile.get("demographics") or {}
        status = DATA_STATUS_UNAVAILABLE if failed else (profile.get("blocks") or {}).get(block)
        year = data.get("population_year" if population else "poverty_reference_year")
        geography = data.get("population_geography" if population else "poverty_area")
        obs = {
            "source": "PSA Census" if population else "PSA Full Year Poverty Statistics",
            "source_table": data.get(f"{block}_source_table"),
            "unit": "persons" if population else "percent",
            "row_psgc_code": row["psgc_code"],
            "observation_geography": geography,
            "reference_period": year,
            "block_status": status,
            "missing": row[metric] is None,
        }
        if not failed:
            canonical = (profile.get("resolved") or {}).get("psgc_10digit_code")
            if canonical:
                obs["row_psgc_10digit_code"] = canonical
                if not population:
                    obs["observation_psgc_code"] = data.get("poverty_psgc_code")
        observations.append(obs)
        if population:
            obs.update(
                observation_level=data.get("population_geography_level"),
                observation_psgc_code=data.get("population_psgc_code"),
                reference_date=data.get("population_reference_date"),
                census=data.get("population_census"),
            )
        else:
            obs["denominator"] = "families"
    return observations


def _demographic_issues(metric: str, rows: list[dict], observations: list[dict]) -> list[str]:
    issues = []
    unknown = []
    for row, obs in zip(rows, observations):
        year = str(obs["reference_period"])
        if not year.isdigit() or len(year) != 4 or year == "0000":
            unknown.append(row["location"])
        status = obs["block_status"]
        if obs["missing"] or status != DATA_STATUS_SUCCESS:
            issues.append("a requested observation is missing or its block did not succeed")
        if not _label(obs["source_table"]):
            issues.append("PSA source table is unknown")
        if metric == "population":
            if not _label(obs["census"]):
                issues.append("census is unknown")
            if not _census_matches(row, obs):
                issues.append("census geography does not match the row")
            try:
                reference = date.fromisoformat(obs["reference_date"] or "")
                if str(reference.year) != year:
                    issues.append("census date disagrees with the reported year")
            except (ValueError, TypeError):
                issues.append("census reference date is unknown")
        elif obs.get("row_psgc_10digit_code"):
            if obs.get("observation_psgc_code") != obs["row_psgc_10digit_code"]:
                issues.append("the observed place differs from the requested PSGC")
        elif row["level"] not in ("province", "region") or (
            _label(obs["observation_geography"]) != _label(row["resolved_name"])
        ):
            issues.append("province or region context cannot establish a local poverty rate")

    if unknown:
        issues.append("vintage is unknown for " + ", ".join(unknown))
    years = {str(o["reference_period"]) for o in observations if o["reference_period"] is not None}
    if len(years) > 1:
        issues.append(f"vintage differs across locations: {sorted(years)}")
    areas = [_label(o["observation_geography"]) for o in observations]
    if metric == "population" and all(row["level"] == "city" for row in rows):
        areas = [_city_label(area) for area in areas]
    codes = [
        _label(o.get("observation_psgc_code"))
        for o in observations
        if o.get("observation_psgc_code")
    ]
    if not all(areas) or len(set(areas)) != len(rows) or len(set(codes)) != len(codes):
        issues.append("observation areas are shared or unknown")
    for key in ("source_table", "reference_date", "census", "observation_level"):
        if len({str(o.get(key)) for o in observations}) > 1:
            issues.append(f"{key} differs across locations")
    return [f"{metric}: {issue}." for issue in dict.fromkeys(issues)]


def _economic_receipt(metric: str, rows: list[dict], profiles: list) -> list[dict]:
    block = _METRIC_BLOCK[metric]
    labor = block == "labor"
    observations = []
    for row, profile in zip(rows, profiles):
        failed = isinstance(profile, BaseException)
        economy = {} if failed else profile.get("economy") or {}
        status = DATA_STATUS_UNAVAILABLE if failed else (profile.get("blocks") or {}).get(block)
        missing = row[metric] is None
        geography = None
        if not missing and status == DATA_STATUS_SUCCESS:
            geography = "Philippines" if labor else economy.get("inflation_area")
        observations.append(
            {
                "source": "PSA LFS" if labor else "PSA CPI",
                "unit": "percent",
                "row_psgc_code": row["psgc_code"],
                "observation_geography": geography,
                "reference_period": economy.get(f"{block}_reference_period"),
                "block_status": status,
                "missing": missing,
            }
        )
    return observations


def _validate_request(locations: object, metrics: object, format: object) -> str | None:
    """Check the request before any network call. Return the problem, or None."""
    if not isinstance(locations, list) or not (MIN_LOCATIONS <= len(locations) <= MAX_LOCATIONS):
        got = len(locations) if isinstance(locations, list) else type(locations).__name__
        return (
            f"locations must be a list of {MIN_LOCATIONS} to {MAX_LOCATIONS} place names, got {got}"
        )
    for loc in locations:
        if not isinstance(loc, str) or not loc.strip():
            return "every entry in locations must be a non-empty string"
    if metrics is not None:
        if not isinstance(metrics, list) or not metrics:
            return "metrics must be a non-empty list when given"
        if len(metrics) > len(_METRIC_BLOCK):
            return f"metrics must have at most {len(_METRIC_BLOCK)} entries, got {len(metrics)}"
        bad = [m for m in metrics if not isinstance(m, str) or m not in _METRIC_BLOCK]
        if bad:
            return f"unknown metric(s) {bad}; pick from {list(_METRIC_BLOCK)}"
        if len(set(metrics)) != len(metrics):
            return "metrics must not repeat an entry"
    if format not in ("json", "csv", "csv_long"):
        return f"format must be 'json', 'csv' or 'csv_long', got {format!r}"
    return None


# A cell that starts with one of these reads as a formula in Excel or
# Sheets, not as text. `location` comes straight from the caller, so the
# CSV export must neutralize it. The JSON `rows` stay untouched, since JSON
# never runs a formula.
_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@")

# A spreadsheet skips leading whitespace before it decides a cell is a
# formula, so a value that starts with a tab and then "=" still evaluates.
# Strip these before the prefix check, and add the quote to the real value.
_CSV_LEADING_WHITESPACE = "\t\r\n "


def _csv_safe_cell(value: object) -> object:
    if isinstance(value, str) and value.lstrip(_CSV_LEADING_WHITESPACE).startswith(
        _CSV_FORMULA_PREFIXES
    ):
        return "'" + value
    return value


def _rows_to_csv(rows: list[dict], metrics: list[str]) -> str:
    fieldnames = ["location", "resolved_name", "psgc_code", "level", *metrics]
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fieldnames)
    writer.writeheader()
    for row in rows:
        writer.writerow({key: _csv_safe_cell(row.get(key)) for key in fieldnames})
    return buf.getvalue()


def _evidence(rows, profiles, metrics, receipt):
    """Keep a row for each requested measurement even when the provider failed."""
    evidence = []
    checks = {}
    for metric in metrics:
        series = []
        block = _METRIC_BLOCK[metric]
        base = {"population_year": "population", "poverty_year": "poverty_incidence_pct"}.get(
            metric, metric
        )
        issues = []
        for row, result in zip(rows, profiles):
            profile = result if isinstance(result, dict) else {}
            obs = profile.get("observations", {}).get(base, {})
            entry = {
                "location": row["location"],
                "resolved_name": row["resolved_name"],
                "row_psgc_code": row["psgc_code"],
                "level": row["level"],
                "requested_psgc": profile.get("resolved", {}).get("psgc_10digit_code"),
                "psgc_edition": profile.get("resolved", {}).get("psgc_edition"),
                "metric": metric,
                "value": row[metric],
                "block_status": profile.get("blocks", {}).get(block, "unavailable"),
            }
            for field in (
                "geography",
                "psgc_code",
                "reference_period",
                "reference_date",
                "unit",
                "denominator",
                "method",
                "release",
                "revenue_includes_transfers",
                "lower",
                "upper",
                "interval_level_pct",
                "cv_pct",
                "qualifier",
                "source",
                "source_table",
                "source_page",
                "source_url",
                "data_retrieved_at",
            ):
                entry[field] = obs.get(field)
            if base != metric:
                entry["unit"] = "year"
            series.append(entry)
        if len({r["level"] for r in rows}) != 1 or not all(r["resolved_name"] for r in rows):
            issues.append(f"{metric} requires resolved places at the same administrative level.")
        elif metric in _VINTAGE_METRICS:
            issues.extend(_demographic_issues(metric, rows, receipt[metric]))
        elif base != metric:
            issues.append("Year columns provide reference metadata.")
        elif block in ("infra", "hazard", "labor"):
            issues.append(f"{metric} cannot support a local ranking.")
        elif block == "inflation":
            obs = receipt[metric]
            if (
                any(r["level"] != "region" for r in rows)
                or len({r["reference_period"] for r in obs}) != 1
                or len({r["observation_geography"] for r in obs}) != len(rows)
                or any(
                    r["missing"]
                    or not r["reference_period"]
                    or not r["observation_geography"]
                    or r["block_status"] != "success"
                    for r in obs
                )
            ):
                issues.append("Regional CPI requires distinct regions and a common month.")
        else:
            if any(
                r["value"] is None
                or r["block_status"] != "success"
                or not r["requested_psgc"]
                or r["psgc_code"] != r["requested_psgc"]
                for r in series
            ):
                issues.append(f"{metric} requires an exact observation for each place.")
            if len({r["psgc_code"] for r in series}) != len(rows):
                issues.append(f"{metric} requires distinct observed places.")
            fields = ["reference_period", "unit", "method"]
            if block == "finance":
                if metric == "revenue_php":
                    fields.append("revenue_includes_transfers")
            else:
                fields.append("denominator")
            for field in fields:
                values = {r[field] for r in series}
                if None in values or len(values) != 1:
                    issues.append(f"{metric} has different or unknown {field}.")
        checks[metric] = {"comparable": not issues, "reasons": issues}
        for entry in series:
            entry.update(comparable=not issues, reason=" ".join(issues))
        evidence.extend(series)
    return evidence, checks


@mcp.tool(
    title="Compare civic indicators across places",
    tags={"civic", "composite", "philippines", "compare"},
    annotations={
        "title": "Compare civic indicators across places",
        "readOnlyHint": True,
        "idempotentHint": True,
        "openWorldHint": True,
        "destructiveHint": False,
    },
)
async def compare_areas(
    locations: list[str],
    metrics: list[str] | None = None,
    format: str = "json",
) -> dict:
    """Compare civic indicators for two to five Philippine places, side by side.

    Calls get_area_profile for each place and builds one row per place, so an
    agent does not have to call the profile tool once per place and merge the
    results itself. locations needs 2 to 5 entries. metrics, when given, must
    come from the choices below. The default keeps the eight original columns.
    population_year and poverty_year alone are reference metadata. A year
    does not establish that a city statistic exists or is comparable.
    Use csv for wide rows or csv_long for one sourced observation per row.
    Examples:

      compare_areas(["Cebu City", "Davao City"])
      compare_areas(["Cebu City", "Davao City"], metrics=["population"])

    On failure: a rejected request, such as a wrong location count, too many
    or duplicate metrics, an unknown metric, or a bad format, never calls
    get_area_profile. It returns validation_error: true and data_status
    "invalid_request". A place that fails to resolve still gets a row, with
    resolved_name None, the overall data_status becomes "indeterminate" or
    "unavailable", and comparable turns false with a caveat naming the
    unresolved place.

    Args:
        locations: 2 to 5 place names, e.g. ["Cebu City", "Davao City"].
        metrics: Names to compare, from population, population_year,
                 poverty_incidence_pct, poverty_year, headline_inflation_pct,
                 employment_rate_pct, infra_notice_count,
                 earthquake_risk_level. Defaults to all eight.
                 Additional choices include population_poverty_pct, local_employment_rate_pct,
                 revenue_php, expenses_php, assets_php and liabilities_php.
        format: "json" (default), "csv" or "csv_long" with sources and comparability.

    Returns: rows (one per place, with resolved_name, psgc_code, level, and
    one column per metric), comparison_receipt (population, poverty and economic
    observations by metric in row order), the effective metrics list, comparable,
    a blocks dict per place, caveats, data_status, upstream_error, validation_error,
    source, source_url, license, disclaimer, data_retrieved_at. csv format
    also returns export, a CSV string with a header row.
    """
    problem = _validate_request(locations, metrics, format)
    if problem is not None:
        return failure_result(
            SOURCE,
            SOURCE_URL,
            problem,
            license=LICENSE,
            data_status=DATA_STATUS_INVALID_REQUEST,
            comparable=None,
            metrics=list(metrics) if isinstance(metrics, list) else [],
            rows=[],
            blocks={},
        )

    effective_metrics = list(metrics) if metrics is not None else list(COMPARE_METRICS)

    sections = sorted({_METRIC_BLOCK[m] for m in effective_metrics})
    distinct = dict.fromkeys(locations)
    results = await asyncio.gather(
        *(get_area_profile(loc, sections=sections) for loc in distinct), return_exceptions=True
    )
    lookup = dict(zip(distinct, results))
    gathered = [lookup[loc] for loc in locations]

    rows: list[dict] = []
    blocks: dict[str, object] = {}
    caveats: list[str] = []
    resolved_count = 0
    had_exception = False
    unresolved_failed = 0

    for location, result in zip(locations, gathered):
        if isinstance(result, BaseException):
            had_exception = True
            caveats.append(
                f"{location}: get_area_profile failed: {type(result).__name__}: {result}"
            )
            blocks[location] = {"profile": DATA_STATUS_UNAVAILABLE}
            row = {"location": location, "resolved_name": None, "psgc_code": None, "level": None}
            for metric in effective_metrics:
                row[metric] = None
            rows.append(row)
            continue

        resolved = result.get("resolved") or {}
        matched = bool(resolved.get("matched"))
        result_blocks = result.get("blocks") or {}
        blocks[location] = result_blocks
        row = {
            "location": location,
            "resolved_name": resolved.get("name"),
            "psgc_code": resolved.get("psgc_code"),
            "level": resolved.get("level"),
        }
        for metric in effective_metrics:
            row[metric] = _extract_metric(result, metric)
        rows.append(row)

        if matched:
            resolved_count += 1
        else:
            for c in result.get("caveats") or [f"'{location}' did not resolve to a place"]:
                caveats.append(f"{location}: {c}")
            # A resolve block that reports "success" still searched and
            # found no match; that is the caller's place name, not an
            # outage. Any other resolve status is a real upstream failure.
            if result_blocks.get("resolve") in {DATA_STATUS_UNAVAILABLE, DATA_STATUS_INDETERMINATE}:
                unresolved_failed += 1

    comparable = True
    unresolved_rows = [row["location"] for row in rows if row["resolved_name"] is None]
    if unresolved_rows:
        comparable = False
        caveats.append(
            "comparability needs every place to resolve; unresolved: " + ", ".join(unresolved_rows)
        )

    receipt = {}
    for metric in effective_metrics:
        if metric not in ("employment_rate_pct", "headline_inflation_pct"):
            continue
        observations = _economic_receipt(metric, rows, gathered)
        receipt[metric] = observations
        periods = {obs["reference_period"] for obs in observations}
        if len(periods) != 1 or not all(periods):
            comparable = False
            caveats.append(f"{metric}: reference periods differ or are unknown.")
        if any(
            obs["missing"] or obs["block_status"] != DATA_STATUS_SUCCESS for obs in observations
        ):
            comparable = False
            caveats.append(
                f"{metric}: a requested observation is missing or its block did not succeed."
            )
        if metric == "employment_rate_pct":
            comparable = False
            caveats.append("PSA LFS employment is shared national context for all places.")
        else:
            caveats.append("PSA CPI compares regional inflation and cannot measure city inflation.")
            areas = {obs["observation_geography"] for obs in observations}
            if not all(areas) or len(areas) != len(rows):
                comparable = False
                caveats.append("CPI observation areas are shared or unknown.")

    for metric in _VINTAGE_METRICS:
        if metric not in effective_metrics:
            continue
        receipt[metric] = _demographic_receipt(metric, rows, gathered)
        issues = _demographic_issues(metric, rows, receipt[metric])
        if issues:
            comparable = False
            caveats.extend(issues)

    if set(effective_metrics) <= {"population_year", "poverty_year"}:
        caveats.append(
            "Years are reference metadata only. They do not establish a comparable city statistic."
        )

    levels = {row["level"] for row in rows if row["level"] is not None}
    if len(levels) > 1:
        comparable = False
        caveats.append(
            f"locations differ in admin level: {sorted(levels)}. "
            "Comparing across scales, such as a city next to a region, "
            "is a scale mismatch."
        )

    # Codex cross-model finding on the v0.7.0 diff: a resolved profile can
    # still carry a failed block (PSA down, population None). Health must
    # read the blocks a requested metric depends on, not only resolution.
    degraded_blocks: set[str] = set()
    for location, result in zip(locations, gathered):
        if isinstance(result, BaseException):
            continue
        result_blocks = result.get("blocks") or {}
        for metric in effective_metrics:
            block = _METRIC_BLOCK.get(metric)
            status = result_blocks.get(block) if block else None
            if status in (DATA_STATUS_UNAVAILABLE, DATA_STATUS_INDETERMINATE):
                degraded_blocks.add(f"{location}:{block}")
    if degraded_blocks:
        caveats.append(
            "one or more requested metrics come from a block that failed upstream: "
            + ", ".join(sorted(degraded_blocks))
        )

    # An unmatched place with no failed block behind it is a caller mistake,
    # not an outage: no exception, no failed resolve block, no degraded
    # block for a requested metric. Codex cross-model finding: two clean
    # no-matches used to read as an "unavailable" outage.
    all_unresolved_are_clean = not had_exception and unresolved_failed == 0 and not degraded_blocks

    if resolved_count == len(locations) and not degraded_blocks:
        all_empty = all(
            row[m] is None and not (profile.get("observations") or {}).get(m, {}).get("qualifier")
            for row, profile in zip(rows, gathered)
            for m in effective_metrics
        )
        data_status = "empty" if all_empty else DATA_STATUS_SUCCESS
        validation_error = False
        upstream_error = False
    elif resolved_count == 0 and all_unresolved_are_clean:
        data_status = DATA_STATUS_INVALID_REQUEST
        validation_error = True
        upstream_error = False
    elif resolved_count == 0:
        data_status = DATA_STATUS_UNAVAILABLE
        validation_error = False
        upstream_error = True
    else:
        data_status = DATA_STATUS_INDETERMINATE
        validation_error = False
        upstream_error = not all_unresolved_are_clean

    evidence, checks = _evidence(rows, gathered, effective_metrics, receipt)
    for obs in evidence:
        if "(w/o " in str(obs.get("geography")):
            caveats.append(f"{obs['metric']} covers {obs['geography']} as defined by PSA.")
    for metric, check in checks.items():
        if not check["comparable"] and metric not in ("population_year", "poverty_year"):
            comparable = False
            for issue in check["reasons"]:
                if issue not in caveats:
                    caveats.append(issue)
    out = {
        "resolutions": [r.get("resolved", {}) if isinstance(r, dict) else {} for r in gathered],
        "observation_rows": evidence,
        "comparability": checks,
        "rows": rows,
        "comparison_receipt": receipt,
        "metrics": effective_metrics,
        "comparable": comparable,
        "blocks": blocks,
        "caveats": caveats,
        "data_status": data_status,
        "upstream_error": upstream_error,
        "validation_error": validation_error,
        "source": SOURCE,
        "source_url": SOURCE_URL,
        "license": LICENSE,
        "disclaimer": PROFILE_DISCLAIMER,
        "data_retrieved_at": _now().isoformat(),
    }
    if format == "csv_long":
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=list(evidence[0]))
        writer.writeheader()
        for obs in evidence:
            writer.writerow({k: _csv_safe_cell(v) for k, v in obs.items()})
        out["export"] = buf.getvalue()
    if format == "csv":
        out["export"] = _rows_to_csv(rows, effective_metrics)
    return out
