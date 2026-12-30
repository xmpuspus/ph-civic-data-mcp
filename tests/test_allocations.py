"""Test published NTA workbook shape, joins and missing values."""

from __future__ import annotations

from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import httpx
import pytest

from ph_civic_data_mcp.sources import allocations

_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_RELS = "http://schemas.openxmlformats.org/package/2006/relationships"
_ID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
_REGION = "Region VIII (Eastern Visayas)"
_RETRIEVED = "2026-12-30T02:56:42+00:00"
_TERRITORIES = {
    "Regions": [(_REGION,)],
    "Provinces": [(_REGION, "Leyte")],
    "Cities": [(_REGION, "Leyte", "City of Tacloban")],
    "Municipalities": [(_REGION, "Leyte", "Palo")],
    "Barangays": [("1380100001", "NCR", "Metro Manila", "City of Caloocan", "Barangay 1")],
}


def _fixture(*, bad_header=False, bad_amount=False, duplicate=False, blank=False):
    output = BytesIO()
    workbook = ET.Element("workbook", xmlns=_NS)
    links = ET.Element("Relationships", xmlns=_RELS)
    sheet_list = ET.SubElement(workbook, "sheets")
    with ZipFile(output, "w") as archive:
        for i, (title, fields) in enumerate(allocations._SHEETS.values(), 1):
            link = f"rId{i}"
            path = f"worksheets/sheet{i}.xml"
            ET.SubElement(sheet_list, "sheet", {"name": title, _ID: link})
            ET.SubElement(links, "Relationship", Id=link, Target=path)
            sheet = ET.Element("worksheet", xmlns=_NS)
            entries = ET.SubElement(sheet, "sheetData")
            year_labels = ("FY 2026", "FY 2027")
            if title == "Cities" and bad_header:
                year_labels = ("2026 Budget", "2027 Budget")
            amount = "no number" if bad_amount and title == "Cities" else "1020"
            headers = [fields + year_labels]
            records = [
                tuple(place) + (("" if blank and title == "Cities" else "1000"), amount)
                for place in _TERRITORIES[title]
            ]
            if duplicate and title == "Cities":
                records.extend(records[:])
            for row, values in enumerate(headers + records, 1):
                entry = ET.SubElement(entries, "row", r=str(row))
                for column, value in enumerate(values, 65):
                    cell = ET.SubElement(entry, "c", r=f"{chr(column)}{row}", t="str")
                    ET.SubElement(cell, "v").text = value
            archive.writestr("xl/" + path, ET.tostring(sheet))
        archive.writestr("xl/workbook.xml", ET.tostring(workbook))
        archive.writestr("xl/_rels/workbook.xml.rels", ET.tostring(links))
    return output.getvalue()


def _stub_download(monkeypatch, **fixture_flags):
    async def fixture_workbook():
        return allocations._parse_workbook(_fixture(**fixture_flags), _RETRIEVED)

    monkeypatch.setattr(allocations, "_get_workbook", fixture_workbook)


@pytest.mark.parametrize(
    ("location", "sheet"),
    [
        ("Eastern Visayas", "Regions"),
        ("Province of Leyte", "Provinces"),
        ("Tacloban City", "Cities"),
        ("Palo, Leyte", "Municipalities"),
        ("Barangay 1, Caloocan City", "Barangays"),
    ],
)
async def test_allocations_trace_each_figure_to_the_export(monkeypatch, location, sheet):
    _stub_download(monkeypatch)
    result = await allocations.get_nta_allocation(location, 2026)
    assert result["data_status"] == "success", result
    assert result["allocation_php"] == 1000
    assert result["fiscal_year"] == 2026
    assert result["measure"] == "national_tax_allotment_share"
    assert result["source_sheet"] == sheet
    assert result["source_column"] == "FY 2026"
    assert result["source_row"] == 2
    assert result["data_retrieved_at"] == _RETRIEVED
    assert result["geography"]["psgc_edition"] == "2026-Q3"


async def test_present_blank_remains_a_missing_observation(monkeypatch):
    _stub_download(monkeypatch, blank=True)
    result = await allocations.get_nta_allocation("Tacloban City", 2026)
    assert result["data_status"] == "empty"
    assert result["allocation_php"] is None
    assert result["source_row"] == 2
    assert result["data_retrieved_at"] == _RETRIEVED


async def test_the_default_period_uses_the_latest_published_column(monkeypatch):
    _stub_download(monkeypatch)
    result = await allocations.get_nta_allocation("Tacloban City")
    assert result["fiscal_year"] == 2027
    assert result["allocation_php"] == 1020


async def test_duplicates_do_not_turn_into_a_confident_choice(monkeypatch):
    _stub_download(monkeypatch, duplicate=True)
    result = await allocations.get_nta_allocation("Tacloban City", 2026)
    assert result["data_status"] == "indeterminate"
    assert result["allocation_php"] is None


async def test_country_context_does_not_expand_an_unresolved_place(monkeypatch):
    async def fail():
        pytest.fail("Ambiguous request reached the export")

    monkeypatch.setattr(allocations, "_get_workbook", fail)
    result = await allocations.get_nta_allocation("Barangay 1")
    assert result["data_status"] == "empty"
    assert result["alternatives"]
    assert result["allocation_php"] is None


@pytest.mark.parametrize("fixture_flags", [{"bad_header": True}, {"bad_amount": True}])
async def test_invalid_dataset_is_indeterminate(monkeypatch, fixture_flags):
    _stub_download(monkeypatch, **fixture_flags)
    result = await allocations.get_nta_allocation("Tacloban City", 2026)
    assert result["data_status"] == "indeterminate"
    assert result["upstream_error"] is True
    assert result["allocation_php"] is None


async def test_download_failure_does_not_cache_an_empty_allocation(monkeypatch):
    probes = []

    async def download(request):
        probes.append(request.url)
        if len(probes) == 1:
            return httpx.Response(503)
        return httpx.Response(200, content=_fixture())

    allocations._CACHE.clear()
    async with httpx.AsyncClient(transport=httpx.MockTransport(download)) as client:
        monkeypatch.setattr(allocations, "CLIENT", client)
        failed = await allocations.get_nta_allocation("Tacloban City", 2026)
        recovered = await allocations.get_nta_allocation("Tacloban City", 2026)
        cached = await allocations.get_nta_allocation("Tacloban City", 2027)
    allocations._CACHE.clear()
    assert failed["data_status"] == "unavailable"
    assert recovered["allocation_php"] == 1000
    assert cached["allocation_php"] == 1020
    assert len(probes) == 2


async def test_download_size_cap_handles_a_growing_stream(monkeypatch):
    monkeypatch.setattr(allocations, "_MAX_DOWNLOAD", 16)
    allocations._CACHE.clear()
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, content=_fixture())),
    ) as client:
        monkeypatch.setattr(allocations, "CLIENT", client)
        failed = await allocations.get_nta_allocation("Tacloban City")
    assert failed["data_status"] == "indeterminate"
    assert failed["allocation_php"] is None
    assert len(allocations._CACHE) == 0
