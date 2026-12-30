"""Fiscal-year financial statements, matched by PSGC before and after retrieval."""

import asyncio
import math
import re
from weakref import WeakValueDictionary

import httpx
from cachetools import TTLCache

from ph_civic_data_mcp._mcp import mcp
from ph_civic_data_mcp.sources.local_statistics import DISCLAIMER, READ, now
from ph_civic_data_mcp.sources.psgc import resolve_ph_location
from ph_civic_data_mcp.utils import health
from ph_civic_data_mcp.utils.envelope import failure_result
from ph_civic_data_mcp.utils.http import CLIENT, fetch_with_retry

URL = "https://audits.bettergov.ph/api/v1/lgus"
SOURCE = "COA Annual Financial Reports via BetterGov Audits"
FIELDS = ("assets", "liabilities", "equity", "revenue", "expenses", "surplus", "subsidies")
_CACHE = TTLCache(maxsize=128, ttl=86400)
_LOCKS: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()


async def _json(url, **params):
    response = await fetch_with_retry(CLIENT, "GET", url, params=params)
    response.raise_for_status()
    return response.json()


def _parse(data, code, url, level):
    profile = data["profile"]
    if profile["psgc"] != code or profile["type"] != level:
        raise ValueError("LGU identity mismatch")
    reports = []
    seen = set()
    timeline = data["timeline_financials"]
    if not isinstance(timeline, list):
        raise ValueError("Missing statement timeline")
    for row in timeline:
        year = row["fy"]
        if type(year) is not int or year in seen:
            raise ValueError("Invalid or duplicate fiscal year")
        seen.add(year)
        if row.get("submitted") == 0:
            continue
        if row.get("submitted") != 1 or row.get("lguType") not in {
            "city",
            "municipality",
            "province",
        }:
            raise ValueError("Invalid submission status or LGU type")
        if row["lguType"] != level:
            continue  # A municipality can become a city during the reported years.
        standard = row.get("std")
        if standard is not None and (not isinstance(standard, str) or not standard.strip()):
            raise ValueError("Invalid accounting standard")
        if row.get("revInclTransfers") not in (None, 0, 1):
            raise ValueError("Invalid revenue transfer indicator")
        if not isinstance(row["sourceFile"], str) or type(row["sourcePage"]) is not int:
            raise ValueError("Invalid financial statement source")
        amounts = {}
        for field in FIELDS:
            value = row.get(field)
            if value is not None and (type(value) not in (int, float) or not math.isfinite(value)):
                raise ValueError("Malformed peso amount")
            amounts[field + "_php"] = value
        if all(v is None for v in amounts.values()):
            continue
        reports.append(
            {
                **amounts,
                "year": year,
                "standard": standard,
                "revenue_includes_transfers": row.get("revInclTransfers"),
                "source_table": row["sourceFile"],
                "source_page": row["sourcePage"],
                "unit": "PHP",
                "source": SOURCE,
                "source_url": url + "?year=" + str(year),
                "psgc_code": code,
                "geography": profile["name"],
                "level": level,
            }
        )
    return sorted(reports, key=lambda r: r["year"])


async def accounts(resolved, year=None):
    code = resolved.get("psgc_10digit_code")
    level = resolved.get("level")
    if not code or level not in ("province", "municipality", "city"):
        return failure_result(
            SOURCE,
            URL,
            "Choose one province, city or municipality.",
            validation_error=True,
            reports=[],
        )
    try:
        async with _LOCKS.setdefault(code, asyncio.Lock()):
            if code not in _CACHE:
                name = re.sub(r"^city of | city$", "", resolved["name"].split(" (")[0], flags=re.I)
                listing = await _json(URL, q=name)
                candidates = listing["data"]
                if not isinstance(candidates, list):
                    raise ValueError("Missing directory")
                slugs = [r["slug"] for r in candidates if r["psgc_code"] == code]
                if not slugs and listing["meta"]["total"] == len(candidates):
                    return failure_result(
                        SOURCE,
                        URL,
                        "Directory search did not match this PSGC.",
                        data_status="empty",
                        reports=[],
                    )
                if len(slugs) != 1 or not re.fullmatch(r"[a-z0-9-]+", slugs[0]):
                    raise ValueError("Incomplete directory or ambiguous match")
                url = URL + "/" + slugs[0]
                payload = await _json(url)
                reports = _parse(payload["data"], code, url, level)
                if not reports:
                    return failure_result(
                        SOURCE,
                        url,
                        "The provider lists no submitted statements for this LGU type.",
                        data_status="empty",
                        reports=[],
                    )
                _CACHE[code] = reports, now(), url
            reports, when, url = _CACHE[code]
    except (httpx.HTTPError, KeyError, ValueError, TypeError, AttributeError, OverflowError) as exc:
        status = "unavailable" if isinstance(exc, httpx.HTTPError) else "indeterminate"
        health.record_observation(SOURCE, status)
        return failure_result(
            SOURCE,
            URL,
            f"Could not verify the financial statement ({type(exc).__name__}).",
            data_status=status,
            reports=[],
        )
    health.record_observation(SOURCE, "success", reports[-1]["year"], when)
    years = [r["year"] for r in reports]
    selected = [
        dict(r, data_retrieved_at=when) for r in reports if year is None or r["year"] == year
    ]
    if not selected:
        return failure_result(
            SOURCE,
            url,
            "The requested fiscal year is absent from the returned statements.",
            data_status="empty",
            reports=[],
            available_years=years,
        )
    return dict(
        source=SOURCE,
        source_url=url,
        data_status="success",
        reported_currency="PHP",
        available_years=years,
        reports=selected,
        data_retrieved_at=when,
        caveats=[
            "BetterGov normalizes monetary fields to pesos. Its source unit describes the original PDF.",
            "Compare the same fiscal year, accounting standard and transfer treatment. "
            "These accounts cannot establish payments on a particular contract.",
        ],
        disclaimer=DISCLAIMER,
    )


@mcp.tool(
    title="LGU financial statements by fiscal year", tags={"finance", "coa"}, annotations=READ
)
async def get_lgu_finances(location: str, year: int | None = None) -> dict:
    """Get COA annual accounts via BetterGov by LGU and optional year. Omit year for available history.

    Returns nominal pesos, the source PDF filename and page, and the provider data URL. Revenue may include transfers in some
    reporting years. Subsidies do not identify a specific national tax allotment.
    """
    resolved = await resolve_ph_location(location)
    if not resolved.get("matched"):
        return failure_result(
            "PSGC",
            resolved.get("source_url", "https://psa.gov.ph/classification/psgc"),
            "Choose an exact LGU.",
            resolved=resolved,
            reports=[],
            data_status="unavailable" if resolved.get("upstream_error") else "invalid_request",
        )
    return {**await accounts(resolved, year), "resolved": resolved}
