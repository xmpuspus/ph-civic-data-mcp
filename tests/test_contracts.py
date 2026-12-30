"""Offline procurement detail, export reconciliation and release coverage checks."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import httpx
import pytest

from ph_civic_data_mcp.sources import contracts
from ph_civic_data_mcp.sources import procurement_archive as archive

SOURCE = "https://drive.google.com/uc?export=download&id=TEST_SOURCE_ABCDE"


@pytest.fixture(autouse=True)
def clear_detail_cache():
    contracts._DETAIL_CACHE.clear()
    yield
    contracts._DETAIL_CACHE.clear()


async def test_official_award_matches_ids_and_excludes_contact_fields(monkeypatch):
    async def detail(url, accept):
        assert url == f"{contracts.AWARD_DETAIL}/78869"
        assert accept == "text/html"
        return b"""
        <div><label>Award Notice Number : 78869</label></div>
        <div><label>Notice Reference Number:</label>179392
        <label>Approved Budget for the Contract:</label><br><div>PHP 709,522.14</div>
        <label>Delivery/Project Location:</label>Quezon</div>
        <div><label>Awardee:</label><label class="tamoha_twelvepx">Fixtures Company</label>
        <label>Address:</label>Contact Address</div>
        <div><label>Contract Amount:</label>PHP 703,884.82
        <label>Award Date:</label>29-Dec-2026
        <label>Published Date:</label>30-Dec-2026
        <label>Proceed Date:</label>
        <label>Awardee Contact Person:</label>Contact Details</div>
        """

    monkeypatch.setattr(contracts, "_get_detail", detail)
    result = await contracts.get_procurement_award("78869")
    assert result["data_status"] == "success"
    assert result["award_date"] == "2026-12-29"
    assert result["award_publication_date"] == "2026-12-30"
    assert result["notice_to_proceed_date"] is None
    assert result["bid_reference"] == "179392"
    assert result["project_location"] == "Quezon"
    assert result["approved_budget_for_contract_php"] == pytest.approx(709_522.14, abs=0.001)
    assert result["reported_award_contract_amount_php"] == pytest.approx(703_884.82, abs=0.001)
    assert "Contact Details" not in str(result)
    assert "Contact Address" not in str(result)
    assert result["corporate_awardee"] == "Fixtures Company"


async def test_unrelated_or_blocked_award_never_caches(monkeypatch):
    async def detail(url, accept):
        return b"<label>Award Notice Number: 1</label>"

    monkeypatch.setattr(contracts, "_get_detail", detail)
    assert (await contracts.get_procurement_award("26"))["data_status"] == "indeterminate"
    assert not contracts._DETAIL_CACHE


async def test_dpwh_fallback_protects_unknown_implementation_fields(monkeypatch):
    expected = "25DQ0003"
    calls = []

    async def detail(url, accept):
        calls.append(url)
        if url.startswith(contracts.DPWH_APIS[0]):
            request = httpx.Request("GET", url)
            raise httpx.HTTPStatusError("blocked", request=request, response=httpx.Response(403))
        return json.dumps(
            {
                "data": {
                    "contractId": expected,
                    "description": "Construction of Revetment",
                    "status": "On-Going",
                    "budget": 65712491.78,
                    "amountPaid": 0,
                    "progress": 87.5,
                    "location": {
                        "region": "Region IV-A",
                        "province": "Cavite 3rd DEO",
                        "coordinates": {"latitude": 14.4, "longitude": 120.9, "verified": False},
                    },
                    "components": [{"province": "CAVITE"}],
                    "procurement": {
                        "abc": "66380404.59",
                        "awardAmount": "65712491.78",
                        "dateOfAward": "2025-03-24",
                    },
                    "links": {
                        "advertisement": "https://dcs.infrawatch.ph/sample.pdf",
                        "contractAgreement": "https://example.com/spoofed.pdf",
                    },
                }
            }
        ).encode()

    monkeypatch.setattr(contracts, "_get_detail", detail)
    result = await contracts.get_dpwh_project(expected)
    assert result["data_status"] == "success"
    assert result["via"] == "BetterGov.ph proxy"
    assert result["reported_physical_progress_pct"] == pytest.approx(87.5)
    assert result["progress_observed_at"] is None
    assert result["actual_payment_php"] is None
    assert result["coordinates_verified"] is False
    assert result["award_date"] == "2025-03-24"
    assert result["approved_budget_for_contract_php"] == pytest.approx(
        66_380_404.59, rel=0, abs=0.001
    )
    assert result["reported_award_amount_php"] == pytest.approx(65_712_491.78, rel=0, abs=0.001)
    assert result["project_province_labels"] == ["CAVITE"]
    assert list(result["documents"]) == ["advertisement"]
    await contracts.get_dpwh_project(expected)
    assert len(calls) == 2


async def test_empty_archive_explicitly_identifies_missing_files(monkeypatch, tmp_path):
    monkeypatch.setenv("PH_CIVIC_PROCUREMENT_ARCHIVE", str(tmp_path))
    result = await archive.query_procurement_archive(2025)
    assert result["data_status"] == "unavailable"
    assert result["results"] == []
    assert len(result["missing_partitions"]) == 8
    assert result["install_command"] == "ph-civic-procurement-cache --year 2025"


def _build_partition(
    root: Path,
    system: str,
    quarter: int,
    rows: list[dict],
    *,
    delimiter: str = ",",
    has_buyer_region: bool = True,
) -> Path:
    label = archive._source_path(system, 2025, quarter)
    path = root / f"{label}.csv"
    fields = [field for field in archive.COLUMNS if field != "buyer_region" or has_buyer_region]
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file, delimiter=delimiter)
        writer.writerow([archive.COLUMNS[key][0] for key in fields] + ["Item Name", "Item Name"])
        for row in rows:
            writer.writerow([row.get(key, "NULL") for key in fields] + ["Lot", "Lot"])
    output = root / f"{label}.sqlite3"
    archive._import(path, output, SOURCE, system, 2025, quarter, downloaded=True)
    return output


def _record(**values) -> dict:
    return {
        "bid": "101",
        "award": "273",
        "title": "Flood control",
        "buyer": "DPWH",
        "buyer_region": "NCR",
        "delivery_location": "Cavite and Laguna",
        "tender_amount": "120000000.00",
        "award_amount": "90000000.00",
        "tender_date": "2025-01-02",
        "award_date": "2025-07-03",
        "tender_status": "Closed",
        "award_status": "Posted/Published",
        **values,
    }


@pytest.mark.asyncio
async def test_partitions_count_references_once_and_omit_unpublished_amounts(monkeypatch, tmp_path):
    monkeypatch.setenv("PH_CIVIC_PROCUREMENT_ARCHIVE", str(tmp_path))
    same_id = [
        _record(item_code="1", tender_date="03/01/2025"),
        _record(item_code="2", tender_date="03/01/2025"),
    ]
    _build_partition(tmp_path, "PhilGEPS 1.5", 1, same_id, delimiter="\t")
    _build_partition(
        tmp_path,
        "mPhilGEPS",
        1,
        [
            _record(buyer="Another DPWH office", award_amount="140000.25"),
            _record(bid="102", award="NULL", award_amount="0.00"),
            _record(bid="103", award="274", award_amount="27.00", award_status="Cancelled"),
        ],
    )
    result = await archive.query_procurement_archive(2025, 1, stage="award", event_year=2025)
    assert result["data_status"] == "success"
    assert len(result["results"]) == 3
    assert (
        result["totals_by_source"]["PhilGEPS 1.5"]["observed_amount_subtotal_php"] == "90000000.00"
    )
    assert result["totals_by_source"]["mPhilGEPS"]["observed_amount_subtotal_php"] == "140000.25"
    assert result["totals_by_source"]["mPhilGEPS"]["amounts_withheld"] == 1
    assert result["loaded_partitions"][0]["delimiter"] == "tab"
    assert result["loaded_partitions"][0]["tender_date_min"] == "2025-01-03"
    assert result["loaded_partitions"][0]["award_date_max"] == "2025-07-03"
    tender = await archive.query_procurement_archive(2025, 1, award_reference="273")
    assert len(tender["results"]) == 2
    assert (
        tender["totals_by_source"]["PhilGEPS 1.5"]["observed_amount_subtotal_php"] == "120000000.00"
    )
    assert tender["results"][0]["award_references"] == ["273"]


async def test_tender_keeps_requested_award_when_source_rows_are_truncated(monkeypatch, tmp_path):
    monkeypatch.setenv("PH_CIVIC_PROCUREMENT_ARCHIVE", str(tmp_path))
    _build_partition(
        tmp_path,
        "mPhilGEPS",
        1,
        [
            *[_record(award="NULL", item_code=str(i)) for i in range(1, 7)],
            _record(award="273", item_code="7"),
        ],
    )

    result = await archive.query_procurement_archive(
        2025, 1, award_reference="273", source_system="mPhilGEPS"
    )

    assert result["data_status"] == "success"
    tender = result["results"][0]
    assert tender["bid_reference"] == "101"
    assert tender["award_references"] == ["273"]
    assert tender["source_records_truncated"] is True
    assert len(tender["source_records"]) == 6
    assert any(
        row["award_reference"] == "273" and row["source_item_code"] == "7"
        for row in tender["source_records"]
    )


@pytest.mark.parametrize(
    ("system", "status"),
    [("PhilGEPS 1.5", "Updated"), ("mPhilGEPS", "Updated/NTP Issued")],
)
async def test_updated_award_reports_source_amount_outside_subtotal(
    monkeypatch, tmp_path, system, status
):
    monkeypatch.setenv("PH_CIVIC_PROCUREMENT_ARCHIVE", str(tmp_path))
    _build_partition(
        tmp_path,
        system,
        1,
        [
            _record(
                bid="11294981", award="5450437", award_status=status, award_amount="65712491.78"
            ),
            _record(bid="102", award="274", award_amount="70.00"),
        ],
    )

    result = await archive.query_procurement_archive(2025, 1, stage="award", source_system=system)

    assert result["data_status"] == "success"
    updated = next(row for row in result["results"] if row["award_reference"] == "5450437")
    assert updated["award_status"] == status
    assert updated["source_contract_amount_php"] == "65712491.78"
    assert updated["reported_award_contract_amount_php"] is None
    assert updated["amount_included_in_subtotal"] is False
    assert updated["amount_excluded_reason"] == "The source status is outside the subtotal rules."
    totals = result["totals_by_source"][system]
    assert totals["amounts_included"] == 1
    assert totals["amounts_withheld"] == 1
    assert totals["observed_amount_subtotal_php"] == "70.00"


async def test_partial_partition_media_and_real_geography_limits(monkeypatch, tmp_path):
    monkeypatch.setenv("PH_CIVIC_PROCUREMENT_ARCHIVE", str(tmp_path))
    _build_partition(
        tmp_path,
        "mPhilGEPS",
        4,
        [
            _record(tender_date="07-Oct-2025"),
        ],
        has_buyer_region=False,
    )
    result = await archive.query_procurement_archive(2025, 4)
    assert result["data_status"] == "indeterminate"
    assert result["results"][0]["tender_date"] == "2025-10-07"
    assert result["results"][0]["buyer_region"] is None
    assert result["results"][0]["delivery_location"] == "Cavite and Laguna"
    scoped = await archive.query_procurement_archive(
        2025, 4, buyer_region="NCR", source_system="mPhilGEPS"
    )
    assert scoped["data_status"] == "indeterminate"
    assert "structured buyer region" in scoped["coverage_issues"][0]["reason"]


async def test_conflicting_amounts_withhold_amount_and_keep_source_rows(monkeypatch, tmp_path):
    monkeypatch.setenv("PH_CIVIC_PROCUREMENT_ARCHIVE", str(tmp_path))
    _build_partition(
        tmp_path,
        "mPhilGEPS",
        1,
        [
            _record(award_amount="100.00"),
            _record(award_amount="120.00"),
        ],
    )
    result = await archive.query_procurement_archive(
        2025, 1, stage="award", source_system="mPhilGEPS"
    )
    found = result["results"][0]
    assert found["amount_conflict"] is True
    assert found["reported_award_contract_amount_php"] is None
    assert found["source_contract_amount_php"] is None
    assert len(found["source_records"]) == 2
    assert result["totals_by_source"]["mPhilGEPS"]["observed_amount_subtotal_php"] is None


def test_catalog_keeps_quarter_and_system_identity():
    html = f"""
        <div id="content-2025">
            <div class="dataset-card"><h3>PhilGEPS 1.5</h3>
                <a href="{SOURCE}">Quarter 1</a>
            </div>
            <div class="dataset-card"><h3>mPhilGEPS</h3>
                <a href="{SOURCE.replace("ABCDE", "FGHIJ")}">Quarter 2</a>
                <a href="https://example.com/uc?id=NOT_GOOGLE">Quarter 3</a>
            </div>
        </div>
    """
    found = archive._parse_catalog(html, 2025)
    assert found == {
        ("PhilGEPS 1.5", 1): SOURCE,
        ("mPhilGEPS", 2): SOURCE.replace("ABCDE", "FGHIJ"),
    }


@pytest.mark.parametrize("orphan_date", ["NULL", "2025-02-01"])
async def test_partitions_with_only_tenders_do_not_establish_award_coverage(
    monkeypatch, tmp_path, orphan_date
):
    monkeypatch.setenv("PH_CIVIC_PROCUREMENT_ARCHIVE", str(tmp_path))
    _build_partition(
        tmp_path,
        "PhilGEPS 1.5",
        4,
        [_record(award="NULL", award_date=orphan_date, award_amount="0.00", award_status="NULL")],
        delimiter="\t",
    )
    award = await archive.query_procurement_archive(
        2025, 4, stage="award", source_system="PhilGEPS 1.5"
    )
    assert award["all_requested_partitions_indexed"] is True
    assert award["data_status"] == "indeterminate"
    assert award["results"] == []
    assert "no dated awards" in award["coverage_issues"][0]["reason"]
    tender = await archive.query_procurement_archive(2025, 4, source_system="PhilGEPS 1.5")
    assert tender["data_status"] == "success"


def test_out_of_range_project_measurement_is_unknown():
    assert contracts._number(10**400, 0, 100) is None


def test_local_import_does_not_depend_on_catalog(monkeypatch, tmp_path):
    import sqlite3
    import sys
    from contextlib import closing

    _build_partition(tmp_path, "mPhilGEPS", 1, [_record()])
    output = tmp_path / "imported"

    def offline(*args, **kwargs):
        raise AssertionError("Local imports must not call the catalog")

    monkeypatch.setattr(httpx.Client, "get", offline)
    monkeypatch.setattr(httpx, "Client", offline)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "ph-civic-procurement-cache",
            "--year",
            "2025",
            "--quarter",
            "1",
            "--system",
            "modern",
            "--directory",
            str(tmp_path),
            "--output",
            str(output),
        ],
    )
    assert archive.main() == 0
    with closing(sqlite3.connect(":memory:", uri=True)) as db:
        installed, missing = archive._attach(db, output, 2025, (1,), ("mPhilGEPS",))
        assert not missing and installed[0][1]["locally_supplied"]
