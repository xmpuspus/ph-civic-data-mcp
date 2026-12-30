"""National Tax Allotment from the DBM COMPASS public workbook."""

from __future__ import annotations

import asyncio
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

import httpx
from cachetools import TTLCache

from ph_civic_data_mcp._mcp import mcp
from ph_civic_data_mcp.sources.psgc import lookup_psgc_code, resolve_ph_location
from ph_civic_data_mcp.utils.envelope import (
    DATA_STATUS_EMPTY,
    DATA_STATUS_INDETERMINATE,
    DATA_STATUS_INVALID_REQUEST,
    failure_result,
)
from ph_civic_data_mcp.utils.http import CLIENT

SOURCE = "Department of Budget and Management, COMPASS"
EXPORT_FISCAL_YEAR = 2027
EXPORT_URL = f"https://api.compass.gov.ph/api/v1/public/nta/export?fy={EXPORT_FISCAL_YEAR}"
PORTAL_URL = "https://compass.gov.ph/nta"
LIMITATION = (
    "National Tax Allotment shares as published in the COMPASS workbook. "
    "The workbook groups all fiscal years under its own geographic labels. "
    "It does not establish cash receipts, local expenditure or a historical PSGC boundary."
)
LICENSE = "Public DBM COMPASS export, cite the Department of Budget and Management"
_FISCAL_YEAR = re.compile(r"FY (20[0-9]{2})")
_CELL = re.compile(r"([A-Z]+)[1-9][0-9]*")
_SOURCE_CODE = re.compile(r"[0-9]{10}")
_AMOUNT = re.compile(r"[0-9]{1,16}")
_XML = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_MEMBER = re.compile(r"(?:/?xl/)?worksheets/sheet[0-9]+\.xml")
_MAX_DOWNLOAD = 32 * 1024 * 1024
_MAX_INFLATED = 64 * 1024 * 1024
_MAX_ROWS = 50_000
_SHEETS = {
    "region": ("Regions", ("Region",)),
    "province": ("Provinces", ("Region", "Province")),
    "city": ("Cities", ("Region", "Province", "City")),
    "municipality": ("Municipalities", ("Region", "Province", "Municipality")),
    "barangay": (
        "Barangays",
        ("10-digit PSGC", "Region", "Province", "Cities/Municipalities", "Barangay"),
    ),
}


class WorkbookError(ValueError):
    """COMPASS did not return a supported allocation workbook."""


@dataclass(frozen=True, slots=True)
class Allocation:
    sheet: str
    row: int
    geography: tuple[str, ...]
    amounts: tuple[int | None, ...]


@dataclass(frozen=True, slots=True)
class Workbook:
    years: tuple[int, ...]
    rows_by_level: dict[str, dict[str, list[Allocation]]]
    row_counts: dict[str, int]
    retrieved_at: str


_CACHE = TTLCache(maxsize=1, ttl=86400)
_LOCK = asyncio.Lock()


def _label(value: str) -> str:
    text = unicodedata.normalize("NFKD", value.casefold())
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"\s*\(capital\)\s*$", "", text)
    text = re.sub(r"^(?:city|municipality|province) of | (?:city|municipality|province)$", "", text)
    return " ".join(re.findall(r"[a-z0-9]+", text))


def _region(value: str) -> str:
    label = _label(value)
    if label in {"ncr", "metro manila"} or label.startswith("national capital region"):
        return "ncr"
    if label in {"barmm", "bangsamoro"} or label.startswith("bangsamoro autonomous region"):
        return "barmm"
    if label == "nir" or label.startswith("negros island region"):
        return "nir"
    if label.startswith("mimaropa") or label.startswith("region iv b"):
        return "mimaropa"
    code = re.match(r"^(region [ivx]+(?: a)?)(?: |$)", label)
    return code[1] if code else label


def _cell_values(row: ET.Element) -> dict[str, str]:
    values = {}
    for cell in row.findall(f"{_XML}c"):
        address = _CELL.fullmatch(cell.attrib.get("r", ""))
        if (
            not address
            or address[1] in values
            or cell.attrib.get("t") not in {None, "n", "str", "inlineStr"}
        ):
            raise WorkbookError("Unrecognized cell format")
        if cell.attrib.get("t") == "inlineStr":
            text = "".join(n.text or "" for n in cell.iterfind(f".//{_XML}t"))
        else:
            text = cell.findtext(f"{_XML}v", "")
        values[address[1]] = text.strip()
    return values


def _sheet_rows(archive: ZipFile, member: str):
    with archive.open(member) as source:
        for _, node in ET.iterparse(source, events=("end",)):
            if node.tag != f"{_XML}row":
                continue
            yield int(node.attrib["r"]), _cell_values(node)
            node.clear()


def _parse_sheet(archive: ZipFile, member: str, level: str, title: str, expected: tuple[str, ...]):
    rows = _sheet_rows(archive, member)
    _, header = next(rows, (0, {}))
    identity = list(header)[: len(expected)]
    if tuple(header[col] for col in identity) != expected:
        raise WorkbookError(f"Unexpected columns for {title}")
    periods = [
        (col, int(m[1])) for col, value in header.items() if (m := _FISCAL_YEAR.fullmatch(value))
    ]
    years = tuple(year for _, year in periods)
    if not years or tuple(sorted(set(years))) != years or EXPORT_FISCAL_YEAR != years[-1]:
        raise WorkbookError(f"Fiscal years changed for {title}")

    grouped = defaultdict(list)
    count = 0
    for line, cells in rows:
        count += 1
        if count > _MAX_ROWS:
            raise WorkbookError(f"Too many rows in {title}")
        geography = tuple(cells.get(col, "") for col in identity)
        if not geography[-1] or not geography[0]:
            raise WorkbookError(f"Missing area in {title} row {line}")
        key = geography[0] if level == "barangay" else _label(geography[-1])
        if level == "barangay" and not _SOURCE_CODE.fullmatch(key):
            raise WorkbookError(f"Malformed PSGC in {title} row {line}")
        source_amounts = [cells.get(col, "") for col, _ in periods]
        if any(cell and not _AMOUNT.fullmatch(cell) for cell in source_amounts):
            raise WorkbookError(f"Malformed share in {title} row {line}")
        amounts = tuple(int(cell) if cell else None for cell in source_amounts)
        grouped[key].append(Allocation(title, line, geography, amounts))
    if not count:
        raise WorkbookError(f"No allocation rows in {title}")
    return years, dict(grouped), count


def _workbook_members(archive: ZipFile) -> dict[str, str]:
    if sum(info.file_size for info in archive.infolist()) > _MAX_INFLATED:
        raise WorkbookError("Uncompressed COMPASS workbook exceeds the size limit")
    prefix = "{http://schemas.openxmlformats.org/package/2006/relationships}"
    links = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
    members = {
        link.attrib["Id"]: link.attrib["Target"] for link in links.iter(f"{prefix}Relationship")
    }
    root = ET.fromstring(archive.read("xl/workbook.xml"))
    result = {}
    for sheet in root.iter(f"{_XML}sheet"):
        target = members[sheet.attrib[f"{_REL}id"]]
        if not _MEMBER.fullmatch(target):
            raise WorkbookError("Unexpected location for a COMPASS worksheet")
        filename = target.lstrip("/")
        result[sheet.attrib["name"]] = filename if filename.startswith("xl/") else f"xl/{filename}"
    return result


def _parse_workbook(raw: bytes, retrieved_at: str) -> Workbook:
    if len(raw) > _MAX_DOWNLOAD:
        raise WorkbookError("COMPASS workbook exceeds the download size limit")
    try:
        with ZipFile(BytesIO(raw)) as archive:
            refs = _workbook_members(archive)
            grouped = {}
            counts = {}
            years = None
            for level, (title, columns) in _SHEETS.items():
                periods, grouped[level], counts[level] = _parse_sheet(
                    archive, refs[title], level, title, columns
                )
                if years is not None and years != periods:
                    raise WorkbookError("Fiscal years differ across COMPASS worksheets")
                years = periods
    except (BadZipFile, ET.ParseError, KeyError, RuntimeError, ValueError) as exc:
        raise WorkbookError(f"Cannot parse the COMPASS workbook ({exc})") from exc
    return Workbook(years, grouped, counts, retrieved_at)


async def _get_workbook() -> Workbook:
    async with _LOCK:
        if EXPORT_URL in _CACHE:
            return _CACHE[EXPORT_URL]
        body = bytearray()
        async with asyncio.timeout(45):
            async with CLIENT.stream("GET", EXPORT_URL, follow_redirects=False) as response:
                response.raise_for_status()
                async for chunk in response.aiter_bytes():
                    if len(body) + len(chunk) > _MAX_DOWNLOAD:
                        raise WorkbookError("COMPASS workbook exceeds the download size limit")
                    body.extend(chunk)
        workbook = await asyncio.to_thread(
            _parse_workbook, bytes(body), datetime.now(timezone.utc).isoformat()
        )
        _CACHE[EXPORT_URL] = workbook
        return workbook


def _select(workbook: Workbook, place: dict, region_label: str) -> list[Allocation]:
    level = place["level"]
    key = place["psgc_10digit_code"] if level == "barangay" else _label(place["name"])
    groups = workbook.rows_by_level[level]
    if level == "region":
        return [
            row
            for rows in groups.values()
            for row in rows
            if _region(row.geography[0]) == _region(place["name"])
        ]

    candidates = groups.get(key, ())
    if level == "barangay":
        return [row for row in candidates if _label(row.geography[-1]) == _label(place["name"])]
    candidates = [row for row in candidates if _region(row.geography[0]) == _region(region_label)]
    province = place.get("geographic_province_name")
    if level in {"city", "municipality"} and province:
        candidates = [row for row in candidates if _label(row.geography[1]) == _label(province)]
    return candidates


def _failure(caveat: str | list[str], status: str | None = None, **fields: object) -> dict:
    result = failure_result(
        SOURCE,
        EXPORT_URL,
        caveat,
        data_status=status,
        license=LICENSE,
        allocation_php=None,
        **fields,
    )
    if fields.get("data_retrieved_at"):
        result["data_retrieved_at"] = fields["data_retrieved_at"]
    return result


@mcp.tool(
    title="Get a National Tax Allotment share",
    tags={"finance", "government", "philippines"},
    annotations={
        "readOnlyHint": True,
        "idempotentHint": True,
        "openWorldHint": True,
        "destructiveHint": False,
    },
)
async def get_nta_allocation(location: str, fiscal_year: int | None = None) -> dict:
    """Read a DBM COMPASS National Tax Allotment share in Philippine pesos.

    Select a region, province, city, municipality or barangay by qualified
    name or PSGC code. Omit fiscal_year to use the latest column in the
    current workbook. FY 2022–2027 are present in the FY 2027 export.
    Share amounts are national transfer allocations. They do not report
    how much cash an LGU received or how much it spent.
    """
    if fiscal_year is not None and (
        type(fiscal_year) is not int or not 2000 <= fiscal_year <= 2100
    ):
        return _failure("Use a four-digit fiscal year.", DATA_STATUS_INVALID_REQUEST)
    place = await resolve_ph_location(location)
    if not place.get("matched"):
        return _failure(
            place.get("caveats") or ["Choose an unambiguous Philippine place."],
            place.get("data_status", DATA_STATUS_EMPTY),
            location=location,
            alternatives=place.get("alternatives", []),
        )
    if place["level"] not in _SHEETS:
        return _failure(
            "COMPASS does not report a separate allocation for this geographic level.",
            DATA_STATUS_EMPTY,
            geography=place,
        )
    try:
        workbook = await _get_workbook()
    except WorkbookError as exc:
        return _failure(str(exc), DATA_STATUS_INDETERMINATE, geography=place)
    except (httpx.HTTPError, TimeoutError) as exc:
        return _failure(f"COMPASS export unavailable ({exc}).", geography=place)

    year = fiscal_year if fiscal_year is not None else workbook.years[-1]
    base = {
        "geography": place,
        "fiscal_year": year,
        "reference_period": str(year),
        "available_years": list(workbook.years),
        "export_fiscal_year": EXPORT_FISCAL_YEAR,
        "data_retrieved_at": workbook.retrieved_at,
        "coverage_note": LIMITATION,
        "portal_url": PORTAL_URL,
    }
    if year not in workbook.years:
        return _failure(
            "COMPASS does not publish that fiscal year in this export.", DATA_STATUS_EMPTY, **base
        )
    region = await lookup_psgc_code(place["region_psgc_10digit_code"])
    candidates = _select(workbook, place, region["name"] if region else "")
    if len(candidates) != 1:
        return _failure(
            "COMPASS contains multiple matching rows for this place."
            if candidates
            else "The selected place has no matching row in this COMPASS export.",
            DATA_STATUS_INDETERMINATE if candidates else DATA_STATUS_EMPTY,
            **base,
        )
    match = candidates[0]
    value = match.amounts[workbook.years.index(year)]
    identity = _SHEETS[place["level"]][1]
    base.update(
        source_sheet=match.sheet,
        source_row=match.row,
        source_column=f"FY {year}",
        source_geography=dict(zip(identity, match.geography, strict=True)),
        sheet_row_count=workbook.row_counts[place["level"]],
    )
    if value is None:
        return _failure(
            "COMPASS leaves this fiscal year blank for this place.", DATA_STATUS_EMPTY, **base
        )
    return {
        **base,
        "allocation_php": value,
        "measure": "national_tax_allotment_share",
        "currency": "PHP",
        "source": SOURCE,
        "source_url": EXPORT_URL,
        "license": LICENSE,
        "data_status": "success",
        "upstream_error": False,
        "validation_error": False,
        "caveats": [],
    }
