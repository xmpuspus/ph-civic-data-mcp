"""The latest open notices on the PhilGEPS public listing."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import date as date_cls
from datetime import datetime, timezone
from urllib.parse import urlsplit

from bs4 import BeautifulSoup
from dateutil import parser as date_parser

from ph_civic_data_mcp._mcp import mcp
from ph_civic_data_mcp.models.procurement import ProcurementRecord
from ph_civic_data_mcp.utils.cache import CACHES, cache_key
from ph_civic_data_mcp.utils.envelope import (
    DATA_STATUS_SUCCESS,
    DATA_STATUS_UNAVAILABLE,
    failure_envelope,
    failure_result,
)
from ph_civic_data_mcp.utils.geo import REGION_ALIASES, normalize_region
from ph_civic_data_mcp.utils.http import CLIENT, fetch_with_retry, log_stderr

PHILGEPS_INDEX_URL = "https://www.philgeps.gov.ph/Indexes/index"
PHILGEPS_LICENSE = "Public — PhilGEPS open notice listing"

# The Indexes page scrape never fills ProcurementRecord.region (see
# _fetch_notices below), but the agency string often names one, for example
# "DPWH - Region III" or "DepEd NCR". _infer_region reads this populated
# field instead of the always-empty one, so region breakdowns get a real
# signal on the notices that carry it. Matches numbered regions (I to XIII,
# with the IV-A / IV-B split) and the named regions (NCR, CAR, BARMM,
# CARAGA, MIMAROPA, CALABARZON, SOCCSKSARGEN).
_REGION_NUMERAL_RE = re.compile(r"\bREGION\s+([IVX]{1,5}(?:-[AB])?)\b", re.IGNORECASE)
_REGION_NAME_RE = re.compile(
    r"\b(NCR|CAR|NIR|BARMM|CARAGA|MIMAROPA|CALABARZON|SOCCSKSARGEN)\b", re.IGNORECASE
)


def _matches_region(region: str, *fields: str) -> bool:
    # The census index displays "Region VII (Central Visayas)". The portal
    # may give either part. Never match Region VII inside Region VIII.
    region = region.strip().casefold()
    names = re.fullmatch(r"(.+?) \(([^)]+)\)", region)
    aliases = names.groups() if names else (region,)
    # Compare region identities, not a mixture of abbreviations and printed labels.
    # A structured region outranks the office name. An agency numeral outranks free text.
    wanted = normalize_region(aliases[0])
    structured = fields[0].strip().casefold() if fields else ""
    if structured in REGION_ALIASES:
        return normalize_region(structured) == wanted
    explicit = _REGION_NUMERAL_RE.search(structured or (fields[1] if len(fields) > 1 else ""))
    if explicit:
        return normalize_region("region " + explicit.group(1)) == wanted
    aliases = tuple(set(aliases) | {k for k, value in REGION_ALIASES.items() if value == wanted})
    if wanted == "Region XIII":
        aliases = ("region xiii", "caraga")
    if "caraga" in aliases and len(fields) > 1:
        if fields[0].strip():
            return fields[0].strip().casefold() == "caraga"
        agency = fields[1].casefold()
        if re.search(r"\b(?:regional office\s+caraga|caraga region)\b", agency) or re.fullmatch(
            r"(?:dpwh|department of public works and highways)\s*[-–]\s*caraga", agency.strip()
        ):
            return True
        aliases = ("region xiii",)
    return any(
        re.search(r"(?<!\w)" + re.escape(alias) + r"(?!\w)", field.casefold())
        for alias in aliases
        for field in fields
    )


def _infer_region(agency: str | None, region: str | None = None) -> str | None:
    """Best-effort region label from a structured field or agency text.

    Returns `region` when the caller already has one. Otherwise it searches
    `agency` for a region token and returns that. Returns None when neither
    source names a region, so a caller can tell "no signal" from "NCR".
    """
    if region:
        return region
    text = agency or ""
    numeral = _REGION_NUMERAL_RE.search(text)
    if numeral:
        return f"Region {numeral.group(1).upper()}"
    name = _REGION_NAME_RE.search(text)
    if name and name.group(1).lower() == "caraga" and not _matches_region("caraga", "", text):
        return None
    return name.group(1).upper() if name else None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_phil_date(text: str) -> date_cls | None:
    if not text:
        return None
    try:
        return date_parser.parse(text, fuzzy=True, dayfirst=True).date()
    except (ValueError, OverflowError):
        return None


def _request_date(text: str) -> date_cls | None:
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
        return None
    try:
        return date_cls.fromisoformat(text)
    except ValueError:
        return None


def _tender_url(ref: str, href: str) -> str | None:
    if not re.fullmatch(r"[0-9]{1,16}", ref):
        return None
    try:
        parsed = urlsplit(href)
    except ValueError:
        return None
    path = f"/Indexes/viewLiveTenderDetails/{ref}"
    if parsed.path.rstrip("/") != path:
        return None
    if parsed.netloc not in {"", "philgeps.gov.ph", "www.philgeps.gov.ph"}:
        return None
    if parsed.scheme not in {"", "https"}:
        return None
    return f"https://philgeps.gov.ph{path}"


def _listing_coverage(records: list[ProcurementRecord]) -> dict:
    times = [r.date_published for r in records if r.date_published is not None]
    return {
        "scope": "first page of the PhilGEPS open-opportunities listing",
        "notices_examined": len(records),
        "first_publication_date": min(times).isoformat() if times else None,
        "last_publication_date": max(times).isoformat() if times else None,
        "undated_notices": len(records) - len(times),
        "complete_historical_coverage": False,
        "region_scope": "procuring agency",
    }


async def _fetch_notices() -> list[ProcurementRecord]:
    key = cache_key({"endpoint": "notices_v1"})
    cache = CACHES["philgeps_data"]
    if key in cache:
        return cache[key]

    # Fetch and parse failures raise — callers turn them into a failure
    # envelope. Never cache an error as "no notices" for the 6h success TTL.
    response = await fetch_with_retry(CLIENT, "GET", PHILGEPS_INDEX_URL)
    response.raise_for_status()

    soup = BeautifulSoup(response.text, "lxml")
    tables = soup.find_all("table")
    if not tables:
        raise RuntimeError("PhilGEPS Indexes page has no table (HTML drift?)")

    rows = tables[0].find_all("tr")
    retrieved_at = _now()
    records: list[ProcurementRecord] = []
    for row in rows[1:]:
        cells = [c.get_text(" ", strip=True) for c in row.find_all(["td", "th"])]
        if len(cells) < 7:
            continue
        ref, title, mode, classification, agency, pub_date, close_date = cells[:7]
        link = row.find("a", href=True)
        url = _tender_url(ref, str(link["href"])) if link is not None else None
        records.append(
            ProcurementRecord(
                reference_number=ref or None,
                title=title or "(untitled)",
                agency=agency or "(unknown)",
                region=None,
                mode_of_procurement=mode or None,
                classification=classification or None,
                approved_budget=None,
                currency="PHP",
                status="Open" if close_date else None,
                date_published=_parse_phil_date(pub_date),
                closing_date=_parse_phil_date(close_date),
                award_date=None,
                source_url=url or PHILGEPS_INDEX_URL,
                fetched_at=retrieved_at,
            )
        )

    if not records:
        raise RuntimeError("PhilGEPS Indexes page parsed but yielded no notices (HTML drift?)")

    cache[key] = records
    return records


@mcp.tool(
    title="Search PhilGEPS procurement notices",
    tags={"accountability", "philgeps", "philippines", "procurement"},
    annotations={
        "title": "Search PhilGEPS procurement notices",
        "readOnlyHint": True,
        "idempotentHint": True,
        "openWorldHint": True,
        "destructiveHint": False,
    },
)
async def search_procurement(
    keyword: str,
    agency: str | None = None,
    region: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    limit: int = 20,
) -> list[dict] | dict:
    """Search PH government procurement from PhilGEPS open data.

    Searches one page of current bid notices (about 100). Use
    query_procurement_archive for dated bulk procurement records. Region
    matches procuring agency text when the listing lacks a region field.
    Examples:

      search_procurement(keyword="flood")
      search_procurement(keyword="", agency="DPWH", limit=10)

    On failure: returns {results: [], upstream_error: true, data_status:
    "unavailable", caveats: [...]} instead of a bare list, so an outage is
    never read as "no matching notices". A date_from or date_to that does
    not parse returns {results: [], validation_error: true, data_status:
    "invalid_request"} before any fetch, naming the bad value.

    Args:
        keyword: Search term matched against title + agency + classification.
        agency: Partial match on procuring entity name.
        region: PH procuring agency region filter (whole tokens).
        date_from / date_to: YYYY-MM-DD bounds on publish date. Drops an
            undated record when either bound is set.
        limit: Max results (default 20, max 100).

    Returns a list of matching notices on success.
    """
    limit = max(1, min(int(limit), 100))

    from_date = _request_date(date_from) if date_from else None
    if date_from and from_date is None:
        return failure_result(
            "PhilGEPS",
            PHILGEPS_INDEX_URL,
            f"date_from {date_from!r} is not a valid date; use YYYY-MM-DD.",
            license=PHILGEPS_LICENSE,
            validation_error=True,
            results=[],
        )
    to_date = _request_date(date_to) if date_to else None
    if date_to and to_date is None:
        return failure_result(
            "PhilGEPS",
            PHILGEPS_INDEX_URL,
            f"date_to {date_to!r} is not a valid date; use YYYY-MM-DD.",
            license=PHILGEPS_LICENSE,
            validation_error=True,
            results=[],
        )

    if from_date and to_date and from_date > to_date:
        return failure_result(
            "PhilGEPS",
            PHILGEPS_INDEX_URL,
            "date_from must be on or before date_to.",
            license=PHILGEPS_LICENSE,
            validation_error=True,
            results=[],
        )

    try:
        records = await _fetch_notices()
    except Exception as exc:
        log_stderr(f"search_procurement error: {exc}")
        return failure_envelope(
            "PhilGEPS",
            PHILGEPS_INDEX_URL,
            f"PhilGEPS notice listing unavailable ({type(exc).__name__}: {exc}).",
            license=PHILGEPS_LICENSE,
        )

    retrieved_at = _now()
    kw_lc = keyword.lower().strip() if keyword else ""
    agency_lc = agency.lower().strip() if agency else None
    region_lc = region.lower().strip() if region else None

    results: list[dict] = []
    coverage = _listing_coverage(records)
    undated_dropped = 0
    for record in records:
        haystack = " ".join(
            (
                record.title,
                record.agency,
                record.mode_of_procurement or "",
                record.classification or "",
            )
        ).lower()
        if kw_lc and kw_lc not in haystack:
            continue
        if agency_lc and agency_lc not in record.agency.lower():
            continue
        if region_lc:
            record_region = (record.region or "").lower()
            if not _matches_region(region_lc, record_region, record.agency):
                continue
        if (from_date or to_date) and record.date_published is None:
            undated_dropped += 1
            continue
        if from_date and record.date_published < from_date:
            continue
        if to_date and record.date_published > to_date:
            continue

        results.append(
            {
                **record.model_dump(mode="json"),
                "source_url": record.source_url or PHILGEPS_INDEX_URL,
                "data_retrieved_at": (record.fetched_at or retrieved_at).isoformat(),
                "coverage": coverage,
            }
        )
        if len(results) >= limit:
            break

    if (from_date or to_date) and undated_dropped:
        log_stderr(
            f"search_procurement: date filter dropped {undated_dropped} "
            "record(s) with no publish date."
        )

    return results


@mcp.tool(
    title="Summarize PhilGEPS procurement",
    tags={"accountability", "philgeps", "philippines", "procurement"},
    annotations={
        "title": "Summarize PhilGEPS procurement",
        "readOnlyHint": True,
        "idempotentHint": True,
        "openWorldHint": True,
        "destructiveHint": False,
    },
)
async def get_procurement_summary(
    agency: str | None = None,
    region: str | None = None,
    year: int | None = None,
) -> dict:
    """Aggregate procurement statistics over the latest notices cached from PhilGEPS.

    This tool aggregates the same latest ~100-notice window
    search_procurement reads (6h cache). rules_evaluated names which
    breakdowns ran, by_mode and by_region. rules_not_computable explains
    why total_value_php stays null: PhilGEPS open notices do not publish
    approved budget amounts. Examples:

      get_procurement_summary()
      get_procurement_summary(agency="DPWH", year=2025)

    On failure: data_status "unavailable", upstream_error true, totals zero
    and by_mode/by_region/top_agencies empty, with the real PhilGEPS error
    in caveats. A year that is not a plain integer returns validation_error:
    true and data_status "invalid_request" before any fetch, naming the
    bad value.

    Args:
        agency: Partial agency match filter.
        region: PH region filter.
        year: Filter publish date to this year. Drops an undated record
            and notes the dropped count in caveats.

    Returns:
        Totals, breakdown by procurement mode, top agencies, reference period.
    """
    if year is not None:
        try:
            year = int(year)
        except (TypeError, ValueError):
            return failure_result(
                "PhilGEPS",
                PHILGEPS_INDEX_URL,
                f"year {year!r} is not a valid year; use a 4-digit integer, e.g. 2025.",
                license=PHILGEPS_LICENSE,
                validation_error=True,
                total_count=0,
                total_value_php=None,
                by_mode={},
                by_region={},
                top_agencies=[],
                reference_period={"from": None, "to": None},
                note=(
                    "Summary computed over latest ~100 PhilGEPS bid notices (6h cache). "
                    "Approved budget totals are not published in the open listing."
                ),
                rules_evaluated=[],
                rules_not_computable=[
                    {
                        "rule": "by_mode",
                        "reason": "year did not parse; no notices were aggregated.",
                    },
                    {
                        "rule": "by_region",
                        "reason": "year did not parse; no notices were aggregated.",
                    },
                    {
                        "rule": "total_value_php",
                        "reason": "PhilGEPS open notices do not publish approved budget amounts.",
                    },
                ],
            )

    retrieved_at = _now()
    try:
        records = await _fetch_notices()
    except Exception as exc:
        log_stderr(f"procurement_summary error: {exc}")
        return failure_result(
            "PhilGEPS",
            PHILGEPS_INDEX_URL,
            f"PhilGEPS notice listing unavailable ({type(exc).__name__}: {exc}); "
            "totals below are zero because of the outage, not zero activity.",
            license=PHILGEPS_LICENSE,
            data_status=DATA_STATUS_UNAVAILABLE,
            total_count=0,
            total_value_php=None,
            by_mode={},
            by_region={},
            top_agencies=[],
            reference_period={"from": None, "to": None},
            note=(
                "Summary computed over latest ~100 PhilGEPS bid notices (6h cache). "
                "Approved budget totals are not published in the open listing."
            ),
            rules_evaluated=[],
            rules_not_computable=[
                {
                    "rule": "by_mode",
                    "reason": "PhilGEPS notice listing unavailable; no notices to aggregate.",
                },
                {
                    "rule": "by_region",
                    "reason": "PhilGEPS notice listing unavailable; no notices to aggregate.",
                },
                {
                    "rule": "total_value_php",
                    "reason": "PhilGEPS open notices do not publish approved budget amounts.",
                },
            ],
        )

    agency_lc = agency.lower().strip() if agency else None
    region_lc = region.lower().strip() if region else None

    filtered: list[ProcurementRecord] = []
    undated_dropped = 0
    for r in records:
        if agency_lc and agency_lc not in r.agency.lower():
            continue
        if region_lc and not _matches_region(region_lc, r.region or "", r.agency):
            continue
        if year and r.date_published is None:
            undated_dropped += 1
            continue
        if year and r.date_published.year != year:
            continue
        filtered.append(r)

    mode_counts: Counter[str] = Counter()
    region_counts: Counter[str] = Counter()
    agency_totals: defaultdict[str, int] = defaultdict(int)
    for r in filtered:
        mode_counts[r.mode_of_procurement or "Unknown"] += 1
        region_label = _infer_region(r.agency, r.region)
        region_counts[region_label or "unspecified"] += 1
        agency_totals[r.agency] += 1

    publish_dates = [r.date_published for r in filtered if r.date_published]
    reference_from = min(publish_dates).isoformat() if publish_dates else None
    reference_to = max(publish_dates).isoformat() if publish_dates else None

    return {
        "total_count": len(filtered),
        "total_value_php": None,
        "by_mode": dict(mode_counts),
        "by_region": dict(region_counts),
        "top_agencies": [
            {"agency": a, "count": c}
            for a, c in sorted(agency_totals.items(), key=lambda kv: -kv[1])[:10]
        ],
        "reference_period": {"from": reference_from, "to": reference_to},
        "coverage": _listing_coverage(records),
        "source_url": PHILGEPS_INDEX_URL,
        "note": (
            "Summary computed over latest ~100 PhilGEPS bid notices (6h cache). "
            "Approved budget totals are not published in the open listing."
        ),
        "rules_evaluated": ["by_mode", "by_region"],
        "rules_not_computable": [
            {
                "rule": "total_value_php",
                "reason": "PhilGEPS open notices do not publish approved budget amounts.",
            }
        ],
        "caveats": (
            [
                f"{undated_dropped} record(s) excluded from the year={year} filter "
                "because they have no publish date."
            ]
            if year and undated_dropped
            else []
        ),
        "upstream_error": False,
        "data_status": DATA_STATUS_SUCCESS,
        "source": "PhilGEPS",
        "data_retrieved_at": retrieved_at.isoformat(),
    }
