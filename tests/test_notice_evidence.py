"""Public notice records retain their source and the limits of the listing window."""

from datetime import date, datetime, timezone
from unittest.mock import AsyncMock

import httpx
import pytest

from ph_civic_data_mcp.models.procurement import ProcurementRecord
from ph_civic_data_mcp.sources import infra, philgeps
from ph_civic_data_mcp.utils.cache import CACHES

RETRIEVED = datetime(2026, 12, 30, 3, 0, tzinfo=timezone.utc)
NOTICE_URL = "https://philgeps.gov.ph/Indexes/viewLiveTenderDetails/9082"

LISTING = """
<table>
  <tr><th>Ref</th><th>Title</th><th>Mode</th><th>Class</th>
      <th>Agency</th><th>Published</th><th>Closes</th></tr>
  <tr><td><a href="/Indexes/viewLiveTenderDetails/9082">9082</a></td>
      <td>Rehabilitation of road drainage</td><td>Public Bidding</td><td>Civil Works</td>
      <td>DPWH - Region VII</td><td>14/12/2026</td><td>21/12/2026</td></tr>
  <tr><td><a href="/Indexes/viewLiveTenderDetails/1234">9083</a></td>
      <td>School supplies</td><td>Shopping</td><td>Goods</td>
      <td>DepEd - Region VIII</td><td>20/12/2026</td><td>27/12/2026</td></tr>
  <tr><td>9084</td><td>Consulting for road works</td><td>Public Bidding</td>
      <td>Consulting Services</td><td>DPWH - Region VII</td><td></td><td></td></tr>
</table>
"""


@pytest.fixture
def listing(monkeypatch):
    for cache in ("philgeps_data", "infra_projects"):
        CACHES[cache].clear()
    fetch = AsyncMock(
        return_value=httpx.Response(
            200, text=LISTING, request=httpx.Request("GET", philgeps.PHILGEPS_INDEX_URL)
        )
    )
    monkeypatch.setattr(philgeps, "_now", lambda: RETRIEVED)
    monkeypatch.setattr(philgeps, "fetch_with_retry", fetch)
    yield fetch
    for cache in ("philgeps_data", "infra_projects"):
        CACHES[cache].clear()


async def test_procurement_search_preserves_source_fields_and_window(listing):
    steady = await philgeps.search_procurement("civil works", date_from="2026-12-14")
    assert [record["reference_number"] for record in steady] == ["9082"]
    notice = steady[0]
    assert notice["classification"] == "Civil Works"
    assert notice["date_published"] == "2026-12-14"
    assert notice["closing_date"] == "2026-12-21"
    assert notice["award_date"] is None and notice["approved_budget"] is None
    assert notice["source_url"] == NOTICE_URL
    assert notice["data_retrieved_at"] == RETRIEVED.isoformat()
    assert notice["coverage"] == {
        "scope": "first page of the PhilGEPS open-opportunities listing",
        "notices_examined": 3,
        "first_publication_date": "2026-12-14",
        "last_publication_date": "2026-12-20",
        "undated_notices": 1,
        "complete_historical_coverage": False,
        "region_scope": "procuring agency",
    }
    goods = await philgeps.search_procurement("Goods")
    assert goods[0]["source_url"] == philgeps.PHILGEPS_INDEX_URL
    summary = await philgeps.get_procurement_summary(year=2026, agency="DPWH")
    assert summary["total_count"] == 1
    assert summary["coverage"] == notice["coverage"]
    assert summary["source_url"] == philgeps.PHILGEPS_INDEX_URL
    assert summary["total_value_php"] is None
    listing.assert_awaited_once()


async def test_infrastructure_search_preserves_tender_evidence_without_amounts(listing):
    notices = await infra.search_infra_projects(region="Region VII (Central Visayas)", year=2026)
    assert [row["project_id"] for row in notices] == ["9082"]
    notice = notices[0]
    assert notice["source_url"] == NOTICE_URL
    assert notice["data_retrieved_at"] == RETRIEVED.isoformat()
    assert notice["coverage"]["complete_historical_coverage"] is False
    assert notice["coverage"]["province_scope"] == "text match against title and procuring agency"
    for unavailable in ("cost_php", "cost_type", "progress_pct", "contractor", "award_date"):
        assert notice[unavailable] is None
    detail = await infra.get_infra_project(notice["project_id"])
    assert detail["matched"] and detail["source_url"] == NOTICE_URL
    listing.assert_awaited_once()


async def test_budget_subtotal_counts_only_reported_bids_from_matching_region(monkeypatch):
    common = {
        "title": "Rehabilitation of road drainage",
        "agency": "DPWH - Region VII",
        "date_published": date(2026, 12, 14),
        "fetched_at": RETRIEVED,
    }
    records = [
        ProcurementRecord(**common, reference_number="1", approved_budget=1200),
        ProcurementRecord(**common, reference_number="2"),
        ProcurementRecord(
            **common, reference_number="3", region="Region VIII", approved_budget=900
        ),
        ProcurementRecord(**{**common, "date_published": None}, reference_number="4"),
    ]
    monkeypatch.setattr(infra, "_load_infra_records", AsyncMock(return_value=records))

    region = "Region VII (Central Visayas)"
    results = await infra.search_infra_projects(region=region, year=2026, min_cost_php=1)
    assert [row["project_id"] for row in results] == ["1"]
    assert results[0]["cost_type"] == "approved bid budget"

    summary = await infra.summarize_infra_spending(region=region, year=2026)
    assert summary["total_count"] == 2 and summary["sample_size"] == 2
    assert summary["coverage"]["notices_examined"] == 4
    assert summary["coverage"]["undated_notices"] == 1
    assert summary["approved_budget_count"] == 1
    assert summary["total_value_php"] == pytest.approx(1200)
    assert summary["amount_type"] == "observed approved bid budget subtotal"
    assert summary["actual_spending_php"] is None
    assert summary["sufficient_for_per_capita"] is False


async def test_region_numerals_match_whole_tokens_in_search_and_summary(listing):
    rows = await philgeps.search_procurement("", region="Region VII")
    assert [r["reference_number"] for r in rows] == ["9082", "9084"]
    assert (await philgeps.get_procurement_summary(region="Region VII"))["total_count"] == 2
    assert philgeps._infer_region("Municipal Government - Caraga") is None
    assert philgeps._infer_region("DPWH - CARAGA") == "CARAGA"


def test_region_number_takes_precedence_over_name_and_title():
    for number in ["I", "IV-A", "VI", "VII", "VIII", "XI", "XIII"]:
        agency = f"Municipality of Caraga Region {number}"
        for requested in ["region xiii (caraga)", "caraga", "region xiii"]:
            assert philgeps._matches_region(requested, "", agency, "Caraga") == (number == "XIII")
            assert not philgeps._matches_region(requested, "Region XI", agency)


def test_every_numbered_regional_alias_uses_the_same_agency_boundary():
    from ph_civic_data_mcp.utils.geo import REGION_ALIASES

    for alias, canonical in REGION_ALIASES.items():
        if not canonical.startswith("Region ") and canonical != "MIMAROPA":
            continue
        number = canonical if canonical != "MIMAROPA" else "Region IV-B"
        agency = f"DPWH - {number} ({alias})"
        for query in (alias, number):
            assert philgeps._matches_region(query, "", agency)
            assert philgeps._matches_region(query, number, "DPWH")
            assert philgeps._matches_region(query, alias, "DPWH")
            conflict = "Region XI" if canonical != "Region XI" else "Region XIII"
            assert not philgeps._matches_region(query, conflict, agency)
            assert not philgeps._matches_region(query, "", f"DPWH - {conflict} ({alias})")
