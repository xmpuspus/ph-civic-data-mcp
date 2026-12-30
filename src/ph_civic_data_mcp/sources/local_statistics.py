"""Exact-place observations. A PSGC join key never redefines a survey boundary."""

from __future__ import annotations

import asyncio
import csv
import math
import re
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

import httpx
from cachetools import TTLCache

from ph_civic_data_mcp._mcp import mcp
from ph_civic_data_mcp.sources.psgc import resolve_ph_location
from ph_civic_data_mcp.utils import health
from ph_civic_data_mcp.utils.envelope import failure_result
from ph_civic_data_mcp.utils.http import CLIENT, fetch_with_retry

DATA = Path(__file__).parent.parent / "data"
REPORT = "https://psa.gov.ph/sites/default/files/phdsd/2025%20Full%20Year%20Official%20Poverty%20Statistics%20Report.pdf"
SAE = "https://placecheck.bettergov.ph/data/poverty/sae.json"
LFS = (
    "https://psa.gov.ph/content/2025-annual-provincial-labor-market-statistics-preliminary-results"
)
FAMILY = "poverty_incidence_pct"
PEOPLE = "population_poverty_pct"
EMPLOYMENT = "local_employment_rate_pct"
METRICS = (FAMILY, PEOPLE, EMPLOYMENT)
DISCLAIMER = (
    "Statistical indicators derived from public data. Patterns may have legitimate explanations."
)
_saes = TTLCache(maxsize=1, ttl=86400)
_gate = asyncio.Lock()
READ = {
    "readOnlyHint": True,
    "idempotentHint": True,
    "openWorldHint": True,
    "destructiveHint": False,
}


def now():
    return datetime.now(timezone.utc).isoformat()


@lru_cache(maxsize=2)
def _index(filename):
    grouped = {}
    with (DATA / filename).open(encoding="utf-8", newline="") as stream:
        for row in csv.DictReader(stream):
            if not row["psgc"] or not row["geography"] or not row["year"].isdigit():
                raise ValueError("Incomplete local statistics row")
            if filename == "employment.csv":
                if not 0 <= float(row["estimate"]) <= 100 or not row["source_url"]:
                    raise ValueError("Invalid employment observation")
            else:
                if not row["page"].isdigit() or row["denominator"] not in ("people", "families"):
                    raise ValueError("Missing poverty source or population")
                for key in ("estimate", "cv", "lower", "upper"):
                    if row[key] != "*" and not math.isfinite(float(row[key])):
                        raise ValueError("Invalid poverty observation")
            grouped.setdefault(row["psgc"], []).append(row)
    if not grouped:
        raise ValueError("Empty statistics file")
    return grouped


SNAPSHOT_ERRORS = (OSError, csv.Error, ValueError, KeyError, TypeError, AttributeError)


def snapshot_failure(exc: Exception, metric: str) -> dict:
    status = "unavailable" if isinstance(exc, OSError) else "indeterminate"
    health.record_observation("PSA local statistics", status)
    return failure_result(
        "PSA local statistics",
        LFS if metric == EMPLOYMENT else REPORT,
        f"Could not read the published {metric} series ({type(exc).__name__}).",
        data_status=status,
        **{metric: None},
    )


def _num(value):
    return None if value == "*" else float(value)


def published(code: str, metric: str) -> list[dict]:
    """Return fresh copies of bundled PSA rows in ascending survey year."""
    common = dict(
        metric=metric,
        psgc_code=code,
        unit="percent",
        source="Philippine Statistics Authority",
        license="PSA, CC BY 4.0 unless otherwise indicated",
        data_retrieved_at=now(),
        snapshot_date="2026-12-30",
        data_status="success",
    )
    if metric == EMPLOYMENT:
        return [
            dict(
                common,
                year=int(r["year"]),
                value=float(r["estimate"]),
                denominator="labor force aged 15+",
                geography=r["geography"],
                method="Annual Labor Force Survey",
                release="preliminary" if r["year"] == "2025" else "final",
                source_table="PSA annual provincial LFS",
                source_url=r["source_url"],
            )
            for r in _index("employment.csv").get(code, [])
        ]
    rows = []
    for r in _index("poverty_2025.csv").get(code, []):
        if r["denominator"] != ("families" if metric == FAMILY else "people"):
            continue
        value = _num(r["estimate"])
        rows.append(
            dict(
                common,
                year=int(r["year"]),
                geography=r["geography"],
                value=value,
                denominator=r["denominator"],
                method="Full-year official poverty statistics",
                cv_pct=_num(r["cv"]),
                interval_level_pct=95,
                lower=_num(r["lower"]),
                upper=_num(r["upper"]),
                qualifier="below 0.05%" if value is None else None,
                source_table="Table 1a" if metric == FAMILY else "Table 2a",
                source_page=int(r["page"]),
                source_url=REPORT + "#page=" + r["page"],
            )
        )
    return rows


def city_code(label: str) -> str | None:
    """Use complete city labels only. A province may have the same base name."""

    def variants(name):
        original = name.casefold().strip()
        name = original.split(" (")[0].strip()
        return {
            original,
            name,
            name.removeprefix("city of ") + " city",
            "city of " + name.removesuffix(" city"),
        }

    for code, rows in _index("poverty_2025.csv").items():
        name = rows[0]["geography"]
        if (
            name.startswith("City of ") or name.endswith(" City")
        ) and label.strip().casefold() in variants(name):
            return code
    return None


def family_result(code: str, year: int = 2025) -> dict:
    try:
        row = next((r for r in published(code, FAMILY) if r["year"] == year), None)
    except SNAPSHOT_ERRORS as exc:
        return snapshot_failure(exc, FAMILY)
    if not row:
        return failure_result(
            "PSA",
            REPORT,
            "PSA does not list a family estimate here for that year.",
            data_status="empty",
            region=code,
            reference_year=year,
            poverty_incidence_pct=None,
        )
    health.record_observation("PSA local statistics", "success", year, row["data_retrieved_at"])
    return {
        **row,
        "region": row["geography"],
        "reference_year": year,
        FAMILY: row["value"],
        "subsistence_incidence_pct": None,
        "caveats": [row["qualifier"]] if row["qualifier"] else [],
    }


def _validate_areas(data):
    areas = data["areas"]
    if not isinstance(areas, dict) or not areas or data.get("years") != [2018, 2021, 2023]:
        raise ValueError("Unexpected SAE release")
    for code, area in areas.items():
        if (
            not re.fullmatch(r"\d{10}", code)
            or not isinstance(area.get("name"), str)
            or not area["est"]
        ):
            raise ValueError("Invalid geographic record")
        if code == "1380600000" and area.get("from") == "districts":
            continue  # Derived aggregate. Manila uses the direct published survey row.
        for year, values in area["est"].items():
            if (
                year not in {"2018", "2021", "2023"}
                or not isinstance(values, list)
                or len(values) != 4
            ):
                raise ValueError("Invalid series")
            if not all(type(x) in (int, float) and math.isfinite(x) for x in values):
                raise ValueError("Invalid estimate")
            point, cv, low, high = values
            if not (0 <= point <= 100 and cv >= 0 and low <= point <= high):
                raise ValueError("Invalid range")
    return areas


async def _small_area(resolved):
    async with _gate:
        if SAE not in _saes:
            response = await fetch_with_retry(CLIENT, "GET", SAE)
            response.raise_for_status()
            _saes[SAE] = _validate_areas(response.json()), now()
        areas, when = _saes[SAE]
    code = resolved["psgc_10digit_code"]
    item = areas.get(code)
    if not item:
        return []

    def label(s):
        return re.sub(
            r"[^a-z0-9]",
            "",
            s.casefold().split(" (")[0].removeprefix("city of ").removesuffix(" city"),
        )

    if label(item["name"]) != label(resolved["name"]):
        raise ValueError("SAE place disagrees with PSGC")
    return [
        dict(
            metric=PEOPLE,
            psgc_code=code,
            geography=item["name"],
            year=int(year),
            value=v[0],
            cv_pct=v[1],
            lower=v[2],
            upper=v[3],
            interval_level_pct=90,
            denominator="people",
            unit="percent",
            method="Small area estimate",
            source="PSA via BetterGov PlaceCheck",
            source_url=SAE,
            source_table="https://psa.gov.ph/statistics/poverty-sae/stat-tables",
            data_retrieved_at=when,
            data_status="success",
        )
        for year, v in sorted(item["est"].items())
    ]


async def observations(resolved: dict, metrics, year=None):
    result = []
    blocks = {}
    caveats = []
    for metric in metrics:
        try:
            series = published(resolved["psgc_10digit_code"], metric)
        except SNAPSHOT_ERRORS as exc:
            failure = snapshot_failure(exc, metric)
            blocks[metric] = failure["data_status"]
            caveats.extend(failure["caveats"])
            continue
        if metric == PEOPLE and not series and resolved["level"] in {"city", "municipality"}:
            try:
                series = await _small_area(resolved)
            except (ValueError, KeyError, TypeError, AttributeError, httpx.HTTPError) as exc:
                blocks[metric] = (
                    "unavailable" if isinstance(exc, httpx.HTTPError) else "indeterminate"
                )
                caveats.append(f"Small area poverty lookup failed ({type(exc).__name__}).")
                health.record_observation("PSA small area poverty", blocks[metric])
                continue
            health.record_observation(
                "PSA small area poverty",
                "success" if series else "empty",
                series[-1]["year"] if series else None,
            )
        else:
            eligible = [row for row in series if year is None or row["year"] == year]
            if eligible:
                latest = eligible[-1]
                health.record_observation(
                    "PSA local statistics", "success", latest["year"], latest["data_retrieved_at"]
                )
            else:
                health.record_observation("PSA local statistics", "empty")
        if year is not None:
            series = [row for row in series if row["year"] == year]
        blocks[metric] = "success" if series else "empty"
        if not series:
            caveats.append(
                f"{metric} falls outside the coverage of this release for the selected place or year."
            )
        result.extend(series)
    return dict(observations=result, blocks=blocks, caveats=caveats)


@mcp.tool(
    title="Local poverty and employment over time",
    tags={"psa", "labor", "poverty"},
    annotations=READ,
)
async def get_local_indicators(
    location: str, year: int | None = None, metrics: list[str] | None = None
) -> dict:
    """Return annual observations for a PSGC place or Philippines. Omit year for history.

    Choose poverty_incidence_pct (families), population_poverty_pct (people), or
    local_employment_rate_pct (selected annual labor markets). Direct survey rows retain
    the publication's boundaries. Municipal small area estimates carry 90% intervals.
    A missing series means this edition cannot answer. It never borrows a parent value.
    """
    if metrics is not None and (
        not metrics or len(set(metrics)) != len(metrics) or not set(metrics) <= set(METRICS)
    ):
        return failure_result(
            "PSA", REPORT, f"Select unique metrics from {METRICS}.", validation_error=True
        )
    resolved = (
        {"name": "Philippines", "psgc_10digit_code": "PH", "level": "country", "matched": True}
        if location.strip().casefold() == "philippines"
        else await resolve_ph_location(location)
    )
    if not resolved.get("matched"):
        return failure_result(
            "PSGC",
            resolved.get("source_url", "https://psa.gov.ph/classification/psgc"),
            "Choose an exact place or PSGC code.",
            data_status="unavailable" if resolved.get("upstream_error") else "invalid_request",
            resolved=resolved,
            observations=[],
        )
    data = await observations(resolved, metrics or METRICS, year)
    failed = next(
        (s for s in data["blocks"].values() if s in ("unavailable", "indeterminate")), None
    )
    if not data["observations"]:
        return failure_result(
            "PSA and PlaceCheck",
            REPORT,
            data["caveats"],
            data_status=failed or "empty",
            resolved=resolved,
            observations=[],
            blocks=data["blocks"],
        )
    return {
        **data,
        "resolved": resolved,
        "source": "PSA and PlaceCheck",
        "source_url": REPORT,
        "data_status": "success",
        "partial": any(s != "success" for s in data["blocks"].values()),
        "upstream_error": bool(failed),
        "data_retrieved_at": now(),
        "disclaimer": DISCLAIMER,
    }
