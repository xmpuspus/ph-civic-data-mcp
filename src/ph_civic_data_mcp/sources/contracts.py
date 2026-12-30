"""Individual PhilGEPS awards and DPWH project records."""

from __future__ import annotations

import asyncio
import json
import re
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

import httpx
from bs4 import BeautifulSoup, Tag
from cachetools import TTLCache

from ph_civic_data_mcp._mcp import mcp
from ph_civic_data_mcp.sources.procurement_archive import query_procurement_archive
from ph_civic_data_mcp.utils import health
from ph_civic_data_mcp.utils.envelope import (
    DATA_STATUS_EMPTY,
    DATA_STATUS_INDETERMINATE,
    DATA_STATUS_INVALID_REQUEST,
    DATA_STATUS_SUCCESS,
    failure_result,
)
from ph_civic_data_mcp.utils.http import USER_AGENT

__all__ = ["get_procurement_award", "get_dpwh_project", "query_procurement_archive"]

AWARD_BOARD = "https://philgeps.gov.ph/Indexes/getAwardNotices"
AWARD_DETAIL = "https://philgeps.gov.ph/Indexes/viewAwardNotice"
DPWH_PUBLIC = "https://transparency.dpwh.gov.ph/"
DPWH_APIS = (
    "https://api.transparency.dpwh.gov.ph/projects",
    "https://api.dpwh.bettergov.ph/projects",
)
READ_ONLY_ANNOTATIONS = {
    "readOnlyHint": True,
    "idempotentHint": True,
    "openWorldHint": True,
    "destructiveHint": False,
}
_DETAIL_CACHE: TTLCache = TTLCache(maxsize=96, ttl=3600)
_MISSING_TEXT = {"", "-", "n/a", "null", "none", "nan"}


class UnreadableRecord(ValueError):
    """A public response could not substantiate the requested record."""


def _money(value: object) -> float | None:
    if value is None:
        return None
    raw = re.sub(r"^(?:PHP|₱)\s*", "", str(value).strip(), flags=re.IGNORECASE)
    raw = raw.replace(",", "")
    try:
        amount = Decimal(raw)
    except InvalidOperation:
        return None
    if not amount.is_finite() or amount <= 0 or amount >= Decimal("1e15"):
        return None
    return float(amount)


def _date(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        pass
    for pattern in ("%d-%b-%Y", "%m/%d/%Y"):
        try:
            return datetime.strptime(value, pattern).date().isoformat()
        except ValueError:
            continue
    return None


def _text(value: object) -> str | None:
    if isinstance(value, str):
        value = " ".join(value.split())
        if value.casefold() not in _MISSING_TEXT:
            return value[:1800]
    return None


def _record(source: str, url: str, **fields: object) -> dict:
    return {
        "data_status": DATA_STATUS_SUCCESS,
        "data_retrieved_at": datetime.now(timezone.utc).isoformat(),
        "upstream_error": False,
        "validation_error": False,
        "source": source,
        "source_url": url,
        **fields,
    }


async def _get_detail(url: str, accept: str) -> bytes | None:
    """Limit response bytes and elapsed time. Interpret 404 separately."""
    host = urlsplit(url).hostname or ""
    loop = asyncio.get_running_loop()
    started = loop.time()
    try:
        async with asyncio.timeout(8):
            async with httpx.AsyncClient(
                timeout=6, headers={"User-Agent": USER_AGENT, "Accept": accept}
            ) as client:
                async with client.stream("GET", url) as response:
                    if response.status_code == 404:
                        return None
                    response.raise_for_status()
                    if response.status_code != 200:
                        raise UnreadableRecord(f"Unexpected HTTP {response.status_code}.")
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > 768 * 1024:
                            raise UnreadableRecord("Detail response exceeds 768 KiB.")
    except (httpx.HTTPError, TimeoutError, UnreadableRecord) as exc:
        health.record_failure(host, type(exc).__name__)
        raise
    health.record_success(host, round((loop.time() - started) * 1000))
    return bytes(body)


def _label_values(soup: BeautifulSoup) -> dict[str, str | None]:
    labels = {}
    for label in soup.select("label"):
        key, _, inline_value = label.get_text(" ", strip=True).partition(":")
        key = key.strip().casefold()
        if not key:
            continue
        pieces = [inline_value]
        for sibling in label.next_siblings:
            if isinstance(sibling, Tag):
                if sibling.name == "label" or sibling.find("label") is not None:
                    break
                pieces.append(sibling.get_text(" ", strip=True))
            else:
                pieces.append(str(sibling))
        labels.setdefault(key, _text(" ".join(pieces)))
    return labels


def _award_page(body: bytes, requested: str) -> dict:
    soup = BeautifulSoup(body, "lxml")
    fields = _label_values(soup)
    award_reference = fields.get("award notice number")
    bid_reference = fields.get("notice reference number")
    if (
        award_reference != requested
        or not bid_reference
        or not re.fullmatch(r"[0-9]+", bid_reference)
    ):
        raise UnreadableRecord("The award page did not confirm the requested award and bid IDs.")
    awardee = None
    for label in soup.select("label"):
        if label.get_text(" ", strip=True).strip(": ").casefold() == "awardee":
            supplier = label.find_next_sibling()
            # PhilGEPS distinguishes the supplier value from contact labels by class.
            if (
                supplier is not None
                and supplier.name == "label"
                and "tamoha_twelvepx" in supplier.get("class", [])
            ):
                text = supplier.get_text(" ", strip=True)
                if ":" not in text and "@" not in text:
                    awardee = _text(text)
            break
    title = soup.select_one(".wrapped-long-string")
    agency = soup.select_one("center.verdhana_bold_twelvepx")
    return {
        "award_reference": award_reference,
        "bid_reference": bid_reference,
        "title": _text(title.get_text(" ", strip=True)) if title else None,
        "buyer": _text(agency.get_text(" ", strip=True)) if agency else None,
        "project_location": fields.get("delivery/project location"),
        "corporate_awardee": awardee,
        "award_status": fields.get("status"),
        "contract_id": fields.get("contract no."),
        "approved_budget_for_contract_php": _money(fields.get("approved budget for the contract")),
        "reported_award_contract_amount_php": _money(fields.get("contract amount")),
        "award_date": _date(fields.get("award date")),
        "award_publication_date": _date(fields.get("published date")),
        "source_updated_date": _date(fields.get("date last updated")),
        "notice_to_proceed_date": _date(fields.get("proceed date")),
        "contract_effectivity_date": _date(fields.get("contract effectivity date")),
        "contract_end_date": _date(fields.get("contract end date")),
        "currency": "PHP",
    }


@mcp.tool(
    title="Look up an official PhilGEPS award",
    tags={"philgeps", "procurement", "award", "philippines"},
    annotations={**READ_ONLY_ANNOTATIONS, "title": "Look up an official PhilGEPS award"},
)
async def get_procurement_award(award_reference: str) -> dict:
    """Read an mPhilGEPS award by award number, for example 78869.

    Returns the bid number, award date, reported contract amount, and project
    location when published. The approved budget and award amount are separate.
    The award does not establish a vendor payment.
    """
    if not re.fullmatch(r"[0-9]{1,16}", award_reference.strip()):
        return failure_result(
            "PhilGEPS",
            AWARD_BOARD,
            "Use a numeric mPhilGEPS award reference.",
            data_status=DATA_STATUS_INVALID_REQUEST,
        )
    award_reference = award_reference.strip()
    url = f"{AWARD_DETAIL}/{award_reference}"
    if url in _DETAIL_CACHE:
        return _DETAIL_CACHE[url]
    try:
        body = await _get_detail(url, "text/html")
        if body is None:
            return failure_result(
                "PhilGEPS",
                url,
                "The public detail endpoint returned HTTP 404 for this award.",
                data_status=DATA_STATUS_EMPTY,
            )
        award = _award_page(body, award_reference)
    except (httpx.HTTPError, TimeoutError) as exc:
        return failure_result("PhilGEPS", url, f"Award detail unavailable ({type(exc).__name__}).")
    except UnreadableRecord as exc:
        return failure_result("PhilGEPS", url, str(exc), data_status=DATA_STATUS_INDETERMINATE)
    result = _record(
        "PhilGEPS",
        url,
        source_system="mPhilGEPS",
        **award,
        caveats=["The published contract amount does not establish a vendor payment."],
    )
    _DETAIL_CACHE[url] = result
    return result


def _number(value: object, low: float, high: float) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return None
    return number if low <= number <= high else None


def _object(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _documents(values: object) -> dict[str, str]:
    links = {}
    for key in ("advertisement", "contractAgreement", "noticeOfAward", "noticeToProceed"):
        value = _object(values).get(key)
        if isinstance(value, str):
            try:
                url = urlsplit(value)
            except ValueError:
                continue
            if (
                url.scheme == "https"
                and not url.username
                and not url.password
                and (
                    url.hostname in {"dcs.infrawatch.ph", "dpwh.gov.ph"}
                    or (url.hostname and url.hostname.endswith(".dpwh.gov.ph"))
                )
            ):
                links[key] = value
    return links


def _project_record(payload: object, requested: str, url: str) -> dict:
    data = _object(_object(payload).get("data"))
    if data.get("contractId") != requested or not _text(data.get("description")):
        raise UnreadableRecord("DPWH response did not confirm the requested contract ID.")
    location = _object(data.get("location"))
    geo = _object(location.get("coordinates"))
    procurement = _object(data.get("procurement"))
    approx_lat = _number(geo.get("latitude"), -90, 90)
    approx_lng = _number(geo.get("longitude"), -180, 180)
    if approx_lat is None or approx_lng is None:
        approx_lat, approx_lng = None, None
    raw_components = data.get("components")
    components = raw_components if isinstance(raw_components, list) else []
    caveats = [
        "The source does not publish an observation date for the reported progress.",
        "Project budget and award amounts do not establish actual payment.",
    ]
    if url.startswith(DPWH_APIS[1]):
        caveats.append(
            "The community proxy returned this DPWH record. Its cache age is unspecified."
        )
    return _record(
        "DPWH Transparency Portal",
        url,
        official_project_url=f"{DPWH_PUBLIC}?project={requested}",
        via="BetterGov.ph proxy" if url.startswith(DPWH_APIS[1]) else "DPWH API",
        contract_id=requested,
        title=_text(data.get("description")),
        category=_text(data.get("category")),
        implementing_region=_text(location.get("region")),
        implementing_office_label=_text(location.get("province")),
        project_province_labels=sorted(
            {
                province
                for component in components[:100]
                if (province := _text(_object(component).get("province")))
            }
        ),
        contractor=_text(data.get("contractor")),
        reported_project_status=_text(data.get("status")),
        reported_physical_progress_pct=_number(data.get("progress"), 0, 100),
        progress_observed_at=None,
        reported_project_budget_php=_money(data.get("budget")),
        approved_budget_for_contract_php=_money(procurement.get("abc")),
        reported_award_amount_php=_money(procurement.get("awardAmount")),
        actual_payment_php=None,
        funding_source=_text(data.get("sourceOfFunds")),
        infrastructure_year=str(data.get("infraYear"))
        if str(data.get("infraYear")).isdigit()
        else None,
        bid_advertisement_date=_date(procurement.get("advertisementDate")),
        award_date=_date(procurement.get("dateOfAward")),
        start_date=_date(data.get("startDate")),
        contract_effectivity_date=_date(data.get("contractEffectivityDate")),
        reported_completion_date=_date(data.get("completionDate")),
        latitude=approx_lat,
        longitude=approx_lng,
        coordinates_verified=(geo.get("verified") is True) if approx_lat is not None else None,
        documents=_documents(data.get("links")),
        currency="PHP",
        caveats=caveats,
    )


@mcp.tool(
    title="Get a DPWH infrastructure contract",
    tags={"dpwh", "infrastructure", "contract", "philippines"},
    annotations={**READ_ONLY_ANNOTATIONS, "title": "Get a DPWH infrastructure contract"},
)
async def get_dpwh_project(contract_id: str) -> dict:
    """Find an exact DPWH contract, for example 25DQ0003.

    Returns reported progress, dates, approved budget and award amount when
    present. Uses the BetterGov.ph public proxy when the DPWH origin fails.
    Unknown progress age and missing payment evidence stay explicit.
    """
    key = contract_id.strip().upper()
    if not re.fullmatch(r"[0-9]{2}[A-Z0-9]{4,12}", key):
        return failure_result(
            "DPWH Transparency Portal",
            DPWH_PUBLIC,
            "Use a DPWH contract ID such as 25DQ0003.",
            data_status=DATA_STATUS_INVALID_REQUEST,
        )
    if key in _DETAIL_CACHE:
        return _DETAIL_CACHE[key]
    caveats = []
    statuses = []
    for base in DPWH_APIS:
        url = f"{base}/{key}"
        try:
            body = await _get_detail(url, "application/json")
            if body is None:
                statuses.append(DATA_STATUS_EMPTY)
                caveats.append(f"{base} returned HTTP 404.")
                continue
            result = _project_record(json.loads(body), key, url)
        except (httpx.HTTPError, TimeoutError) as exc:
            statuses.append("unavailable")
            caveats.append(f"{base} could not be read ({type(exc).__name__}).")
            continue
        except (ValueError, TypeError) as exc:
            statuses.append(DATA_STATUS_INDETERMINATE)
            caveats.append(f"{base} did not return a usable project ({type(exc).__name__}).")
            continue
        _DETAIL_CACHE[key] = result
        return result
    status = DATA_STATUS_EMPTY if all(s == DATA_STATUS_EMPTY for s in statuses) else None
    if DATA_STATUS_INDETERMINATE in statuses:
        status = DATA_STATUS_INDETERMINATE
    return failure_result("DPWH Transparency Portal", DPWH_PUBLIC, caveats, data_status=status)
