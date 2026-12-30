"""Regression cases for incorrect geography, denominator, coverage and publication states."""

import asyncio
import csv
import io
from unittest.mock import AsyncMock

import pytest

from ph_civic_data_mcp.sources import autostitch, compare, finance, psa
from ph_civic_data_mcp.sources import local_statistics as stats
from ph_civic_data_mcp.sources.psgc import resolve_ph_location
from ph_civic_data_mcp.utils import health


async def test_all_published_rows_have_a_valid_join_and_interval():
    index = stats._index("poverty_2025.csv")
    assert len(index) == 137
    assert sum(map(len, index.values())) == 818
    for code, rows in index.items():
        if code != "PH":
            match = await resolve_ph_location(code)
            assert match["matched"] and match["psgc_10digit_code"] == code, rows[0]
        for metric in (stats.PEOPLE, stats.FAMILY):
            series = stats.published(code, metric)
            assert series[-1]["year"] == 2025
            for row in series:
                if row["value"] is None:
                    assert row["qualifier"] == "below 0.05%"
                else:
                    assert 0 <= row["value"] <= 100
                    assert (row["lower"] or 0) <= row["value"] <= row["upper"]
    for code in stats._index("employment.csv"):
        for row in stats.published(code, stats.EMPLOYMENT):
            assert 0 < row["value"] <= 100 and row["source_url"].startswith("https://")


async def test_annual_survey_and_direct_city_code():
    opon = await psa.get_poverty_stats("City of Lapu-Lapu (Opon)")
    assert opon[stats.FAMILY] == pytest.approx(2.6)
    assert (await psa.get_poverty_stats("City of Tacloban"))[stats.FAMILY] == 3.5
    rows = (await stats.get_local_indicators("Tacloban", 2023))["observations"]
    assert [(r["denominator"], r["value"]) for r in rows] == [("families", 10.6), ("people", 15.5)]
    assert (await stats.get_local_indicators("Caloocan City", 2015))["data_status"] == "empty"
    assert (await stats.get_local_indicators("San Juan"))["data_status"] == "invalid_request"
    assert (await stats.get_local_indicators("Tacloban", metrics=["bogus"]))["validation_error"]


@pytest.mark.parametrize(
    "language,word", [("en", "Families"), ("fil", "pamilyang"), ("ceb", "pamilyang")]
)
async def test_city_gap_uses_family_denominator(monkeypatch, language, word):
    monkeypatch.setattr(
        autostitch,
        "get_population_stats",
        AsyncMock(return_value={"population": 100, "year": 2024}),
    )
    profile = await autostitch.get_area_profile(
        "Tacloban", ["poverty", "people", "local_labor", "national_reference"], language
    )
    assert profile["national_reference"]["poverty_gap_pct_points"] == -2.9
    assert profile["demographics"]["poverty_area"] == "City of Tacloban"
    assert profile["economy"][stats.EMPLOYMENT] == 95.2
    assert profile["economy"]["employment_rate_pct"] is None
    assert word in profile["briefing"]["lines"][0]
    assert "https://psa.gov.ph" in profile["briefing"]["lines"][0]
    assert profile["observations"][stats.FAMILY]["interval_level_pct"] == 95


async def test_unsupported_and_censored_are_distinct():
    r = await autostitch.get_area_profile("Barangay 1, Caloocan City", ["poverty"])
    assert r["blocks"]["poverty"] == "empty"
    assert r["resolved"]["level"] == "barangay" and "Barangay" in r["resolved"]["name"]
    assert r["demographics"][stats.FAMILY] is None
    r = await stats.get_local_indicators("Pateros", 2025, [stats.FAMILY])
    row = r["observations"][0]
    assert row["value"] is None and row["qualifier"] == "below 0.05%"


async def test_population_only_calls_just_one_provider_per_distinct_location(monkeypatch):
    forbidden = AsyncMock(side_effect=AssertionError("unrequested provider"))
    for name in (
        "get_poverty_stats",
        "get_weather_forecast",
        "get_labor_stats",
        "search_infra_projects",
        "get_inflation_stats",
        "assess_area_risk",
        "accounts",
    ):
        monkeypatch.setattr(autostitch, name, forbidden)
    census = AsyncMock(return_value={"year": 2024, "population": 10})
    monkeypatch.setattr(autostitch, "get_population_stats", census)
    result = await compare.compare_areas(
        ["Tacloban", "Cebu City", "Davao City", "Bacolod City", "Iloilo City"], ["population"]
    )
    assert [r["population"] for r in result["rows"]] == [10] * 5
    assert census.await_count == 5
    forbidden.assert_not_awaited()


async def test_export_matches_the_requested_survey_rows():
    out = await compare.compare_areas(
        ["Tacloban", "Cebu City"], [stats.FAMILY, stats.EMPLOYMENT], "csv_long"
    )
    assert out["comparable"], out["caveats"]
    rows = list(csv.DictReader(io.StringIO(out["export"])))
    assert len(rows) == 4
    assert rows[0]["psgc_code"] == rows[0]["requested_psgc"] == "0831600000"
    assert rows[0]["value"] == "3.5" and rows[0]["denominator"] == "families"
    assert rows[0]["source_page"] == "27" and rows[0]["interval_level_pct"] == "95"
    assert rows[2]["value"] == "95.2" and rows[2]["release"] == "preliminary"
    assert rows[2]["reference_period"] == "2025"
    mixed = await compare.compare_areas(
        ["Tacloban", "Bacolod City"], [stats.FAMILY, stats.EMPLOYMENT]
    )
    assert mixed["comparability"][stats.FAMILY]["comparable"]
    assert not mixed["comparability"][stats.EMPLOYMENT]["comparable"]


async def test_zero_sample_and_ambiguity(monkeypatch):
    search = AsyncMock(return_value=[])
    monkeypatch.setattr(autostitch, "search_infra_projects", search)
    profile = await autostitch.get_area_profile("Tacloban", ["infra"])
    assert profile["correlations"]["infra_notice_count"] == 0
    assert profile["correlations"]["infra_notices_per_100k_population"] is None
    ambiguous = await autostitch.get_area_profile("San Juan")
    assert ambiguous["resolved"]["alternatives"] and not ambiguous["resolved"]["matched"]
    assert ambiguous["blocks"]["hazard"] == "skipped"
    search.assert_awaited_once()


class Response:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


async def test_small_area_rejects_malformed_response_and_recovers(monkeypatch):
    monkeypatch.setattr(stats, "_saes", {})
    data = {
        "years": [2018, 2021, 2023],
        "areas": {"0907215000": {"name": "Siayan", "est": {"2023": [67.83, 4.26, 63.08, 72.58]}}},
    }
    fetch = AsyncMock(side_effect=[Response("<html>Maintenance</html>"), Response(data)])
    monkeypatch.setattr(stats, "fetch_with_retry", fetch)
    r = await stats.get_local_indicators("Siayan")
    assert r["data_status"] == "indeterminate" and not stats._saes
    r = await stats.get_local_indicators("Siayan")
    assert r["blocks"][stats.FAMILY] == "empty" and r["partial"]
    (row,) = r["observations"]
    assert row["value"] == 67.83 and row["interval_level_pct"] == 90
    assert row["denominator"] == "people" and row["upper"] == 72.58
    assert health.observations()["PSA small area poverty"]["reference_period"] == 2023


async def test_coa_identity_and_fiscal_year(monkeypatch):
    monkeypatch.setattr(finance, "_CACHE", {})
    directory = {"data": [{"slug": "city-tacloban-leyte", "psgc_code": "0831600000"}]}
    data = {
        "profile": {"name": "Tacloban", "type": "city", "psgc": "0831600000"},
        "timeline_financials": [
            {
                "fy": 2025,
                "submitted": 1,
                "lguType": "city",
                "revenue": 2266384000,
                "sourceFile": "2025_Volume_I.pdf",
                "sourcePage": 210,
                "std": "IPSAS",
                "unit": "thousand_pesos",
            }
        ],
    }
    bad = dict(data, profile=dict(data["profile"], psgc="123"))
    fetch = AsyncMock(side_effect=[directory, {"data": bad}, directory, {"data": data}])
    monkeypatch.setattr(finance, "_json", fetch)
    r = await finance.get_lgu_finances("Tacloban")
    assert r["data_status"] == "indeterminate" and not finance._CACHE
    r = await finance.get_lgu_finances("Tacloban")
    assert r["reports"][0]["revenue_php"] == 2266384000
    assert r["reports"][0]["expenses_php"] is None
    assert (await finance.get_lgu_finances("Tacloban", 2019))["data_status"] == "empty"
    assert fetch.await_count == 4
    with pytest.raises(ValueError, match="timeline"):
        finance._parse(dict(data, timeline_financials={}), "0831600000", "fixture", "city")


@pytest.mark.parametrize(
    "override",
    [{"lguType": None}, {"std": []}, {"revInclTransfers": {}}, {"sourcePage": []}],
)
async def test_finance_rejects_invalid_metadata_before_caching(monkeypatch, override):
    monkeypatch.setattr(finance, "_CACHE", {})
    directory = {"data": [{"slug": "tacloban", "psgc_code": "0831600000"}]}
    row = dict(fy=2025, submitted=1, lguType="city", revenue=100, sourceFile="a.pdf", sourcePage=1)
    payload = {
        "profile": {"type": "city", "name": "Tacloban", "psgc": "0831600000"},
        "timeline_financials": [{**row, **override}],
    }
    monkeypatch.setattr(finance, "_json", AsyncMock(side_effect=[directory, {"data": payload}]))
    result = await finance.get_lgu_finances("Tacloban", 2025)
    assert result["data_status"] == "indeterminate" and not finance._CACHE


async def test_concurrent_finance_reads_share_one_verified_statement(monkeypatch):
    monkeypatch.setattr(finance, "_CACHE", {})
    calls = []

    async def fetch(url, **kwargs):
        calls.append(url)
        await asyncio.sleep(0)
        if url == finance.URL:
            return {"data": [{"slug": "tacloban", "psgc_code": "0831600000"}]}
        return {
            "data": {
                "profile": {"type": "city", "name": "Tacloban", "psgc": "0831600000"},
                "timeline_financials": [
                    dict(
                        fy=2025,
                        submitted=1,
                        lguType="city",
                        revenue=100,
                        sourceFile="a.pdf",
                        sourcePage=1,
                    )
                ],
            }
        }

    monkeypatch.setattr(finance, "_json", fetch)
    one, two = await asyncio.gather(
        finance.get_lgu_finances("Tacloban", 2025), finance.get_lgu_finances("0831600000")
    )
    assert one["reports"][0]["revenue_php"] == 100 and one["reports"] == two["reports"]
    assert calls == [finance.URL, finance.URL + "/tacloban"]


async def test_unreadable_poverty_file_preserves_labor_and_recovers(tmp_path, monkeypatch):
    original = stats.DATA
    (tmp_path / "employment.csv").write_bytes((original / "employment.csv").read_bytes())
    monkeypatch.setattr(stats, "DATA", tmp_path)
    stats._index.cache_clear()
    try:
        result = await autostitch.get_area_profile("Tacloban", ["local_labor", "poverty"])
        assert result["blocks"]["poverty"] == "unavailable"
        assert result["economy"][stats.EMPLOYMENT] == 95.2
        assert (await psa.get_poverty_stats("City of Tacloban"))["data_status"] == "unavailable"
        partial = await stats.get_local_indicators("Tacloban", year=2025)
        assert partial["blocks"][stats.FAMILY] == "unavailable" and partial["partial"]
        path = tmp_path / "poverty_2025.csv"
        path.write_bytes(b"unusable")
        assert (await stats.get_local_indicators("Tacloban", metrics=[stats.FAMILY]))[
            "data_status"
        ] == "indeterminate"
        path.write_bytes((original / path.name).read_bytes())
        assert (await psa.get_poverty_stats("City of Tacloban"))[stats.FAMILY] == 3.5
    finally:
        stats._index.cache_clear()


async def test_region_profile_does_not_filter_province_by_region_name(monkeypatch):
    search = AsyncMock(return_value=[{"agency": "DPWH - Region VII"}])
    monkeypatch.setattr(autostitch, "search_infra_projects", search)
    result = await autostitch.get_area_profile("Central Visayas", ["infra"])
    assert result["correlations"]["infra_notice_count"] == 1
    assert search.await_args.kwargs["province"] is None
    assert search.await_args.kwargs["region"] == "Region VII (Central Visayas)"


async def test_choices_and_scope_survive_composition():
    out = await compare.compare_areas(["San Juan", "Tacloban"], [stats.EMPLOYMENT])
    assert out["resolutions"][0]["alternatives"][0]["psgc_10digit_code"]
    r = await autostitch.get_area_profile("Pateros", ["poverty"], language="ceb")
    assert "<0.05%" in r["briefing"]["lines"][0]
    result = await compare.compare_areas(["Leyte Province", "Cebu Province"], [stats.FAMILY])
    assert any("w/o the City of Tacloban" in c for c in result["caveats"])


async def test_point_and_partial_weather(monkeypatch):
    forecast = AsyncMock(
        return_value={
            "days": [{"date": "2026-12-30", "temp_max_c": 31}],
            "source": "Open-Meteo",
            "source_url": "https://open-meteo.com",
        }
    )
    events = AsyncMock(
        return_value={
            "data_status": "indeterminate",
            "blocks": {"typhoon": "unavailable"},
            "recent_earthquakes_30d": 3,
            "caveats": ["warning feed unavailable"],
        }
    )
    monkeypatch.setattr(autostitch, "get_weather_forecast", forecast)
    monkeypatch.setattr(autostitch, "assess_area_risk", events)
    r = await autostitch.get_area_profile("Manila", ["hazard", "weather"], "fil", 14.6, 120.98)
    assert r["blocks"]["hazard"] == "indeterminate"
    assert r["hazard"]["recent_earthquakes_30d"] == 3
    assert r["hazard"]["blocks"]["typhoon"] == "unavailable"
    assert r["weather"]["source_url"] == "https://open-meteo.com"
    assert r["resolved"]["hierarchy"][-1]["level"] == "city"
    assert any("Taya ng panahon" in line and "31 °C" in line for line in r["briefing"]["lines"])
    assert forecast.await_args.kwargs["latitude"] == 14.6
    assert events.await_args.kwargs["center_lon"] == 120.98


async def test_weather_points_require_the_correct_city_identity():
    from ph_civic_data_mcp.sources.pagasa import _forecast_point
    from ph_civic_data_mcp.utils.geo import city_reference

    for name in ("Naga City, Cebu", "San Fernando City, La Union"):
        place = await resolve_ph_location(name)
        assert place["matched"]
        assert city_reference(place) is None
        assert await _forecast_point(name) is None
    assert await _forecast_point("Naga City") is None
    assert await _forecast_point("City of Naga, Camarines Sur") == pytest.approx(
        (13.6218, 123.1948)
    )
    assert await _forecast_point("San Fernando City, Pampanga") == pytest.approx((15.034, 120.685))


async def test_geography_validation_and_regional_aliases():
    from ph_civic_data_mcp.sources.cross_source import _warning_keys
    from ph_civic_data_mcp.sources.infra import _matches_region
    from ph_civic_data_mcp.sources.psgc import list_admin_units

    assert (await resolve_ph_location("Bicol"))["psgc_10digit_code"] == "0500000000"
    assert (await list_admin_units("bad"))["validation_error"]
    assert (await list_admin_units(level="nonsense"))["validation_error"]
    assert (await compare.compare_areas(["X" * 201, "Y" * 201], ["population"]))["validation_error"]
    label = "Region VII (Central Visayas)"
    for area in ("Region VII", "Central Visayas"):
        assert _warning_keys(label) & _warning_keys(area)
        assert _matches_region(label.casefold(), area)
    assert not _matches_region(label.casefold(), "Region VIII")
    for name, number in [("MIMAROPA", "IV-B"), ("NIR", "XVIII")]:
        area = await resolve_ph_location(name)
        assert _matches_region(area["name"], "", "DPWH - Region " + number)
        assert _matches_region("Region " + number, "", "DPWH - " + name)


def test_award_missing_supplier_does_not_pick_up_contact():
    from ph_civic_data_mcp.sources.contracts import _award_page

    row = _award_page(
        b"""<label>Award Notice Number: 12</label>
        <label>Notice Reference Number: 99</label>
        <label>Awardee:</label><label>Awardee Contact Person: Fixture Contact</label>""",
        "12",
    )
    assert row["corporate_awardee"] is None
    assert "Fixture Contact" not in str(row)


async def test_confirmed_absence_and_national_reference_dependencies(monkeypatch):
    empty = await compare.compare_areas(["Pateros", "Silang"], [stats.EMPLOYMENT])
    assert empty["data_status"] == "empty" and not empty["upstream_error"]
    assert (await autostitch.get_area_profile("Pateros", ["local_labor"]))["data_status"] == "empty"
    assert (await resolve_ph_location("Caraga"))["level"] == "region"
    assert (await resolve_ph_location("Caraga, Davao Oriental"))["level"] == "municipality"
    monkeypatch.setattr(
        autostitch,
        "get_population_stats",
        AsyncMock(return_value={"year": 2024, "population": 100}),
    )
    profile = await autostitch.get_area_profile("Tacloban", ["national_reference"])
    assert profile["national_reference"]["poverty_gap_pct_points"] == pytest.approx(-2.9)


def test_text_only_warnings_require_unique_places():
    from ph_civic_data_mcp.sources.psgc import unique_area_label

    assert not unique_area_label("City of Naga", "city")
    assert unique_area_label("City of Manila", "city")


def test_briefing_preserves_search_limits():
    hazard = {
        "recent_earthquakes_30d": 2,
        "earthquake_activity": {
            "has_full_30_day_window": True,
            "requested_start": "2026-12-01",
            "requested_end": "2026-12-31",
            "radius_km": 100,
            "center_lat": 11.24,
            "center_lon": 125.0,
            "minimum_magnitude": 1.0,
            "source_url": "https://earthquake.phivolcs.dost.gov.ph/",
        },
    }
    for language in ("en", "fil", "ceb"):
        line = autostitch._brief("Tacloban", {}, language, {}, hazard)["lines"][0]
        assert "100 km" in line and "11.24" in line and "M ≥ 1.0" in line
        assert "2026-12-01" in line and "2026-12-31" in line


async def test_regional_alert_cannot_select_a_municipality_in_another_region():
    from datetime import datetime, timezone

    from ph_civic_data_mcp.sources.cross_source import _scope_alerts
    from ph_civic_data_mcp.sources.infra import _matches_region
    from ph_civic_data_mcp.sources.nasa_power import _sanitize
    from ph_civic_data_mcp.sources.open_meteo_aq import get_air_quality

    now = datetime(2026, 12, 10, tzinfo=timezone.utc)
    warning = {
        "issued_at": "2026-12-09T00:00:00Z",
        "expires_at": "2026-12-11T00:00:00Z",
        "areas": ["Region XIII (Caraga)"],
    }
    place = await resolve_ph_location("Caraga, Davao Oriental")
    assert not _scope_alerts([warning], [place], now)
    assert not _scope_alerts([{**warning, "areas": ["Caraga."]}], [place], now)
    barangay = await resolve_ph_location("0203129002")
    assert not _scope_alerts([{**warning, "areas": ["Cebu"]}], [barangay], now)
    assert _matches_region("region xiii (caraga)", "", "DPWH - CARAGA", "Project")
    assert not _matches_region(
        "region xiii (caraga)", "", "Municipal Government - Caraga", "Project in Davao Oriental"
    )
    region = await resolve_ph_location("Caraga, Philippines")
    assert region["level"] == "region"
    assert _scope_alerts([warning], [region], now)
    assert not _scope_alerts([{**warning, "areas": ["Caraga"]}], [region], now)
    assert not _matches_region("region xiii (caraga)", "Region XI", "Municipality of Caraga")
    assert (await get_air_quality("City of Naga, Cebu"))["validation_error"]
    assert _sanitize("31.0") == 31
    with pytest.raises(ValueError):
        _sanitize(float("nan"))


async def test_ambiguous_place_skips_token_forecast(monkeypatch):
    from ph_civic_data_mcp.sources import pagasa

    monkeypatch.setenv("PAGASA_API_TOKEN", "fixture")
    api = AsyncMock(side_effect=AssertionError("ambiguous place"))
    monkeypatch.setattr(pagasa, "_pagasa_api_forecast", api)
    from ph_civic_data_mcp.utils.geo import CITY_COORDS, resolve_to_coords

    for name in CITY_COORDS:
        if (await resolve_ph_location(name)).get("ambiguous"):
            assert await resolve_to_coords(name) is None, name
            result = await pagasa.get_weather_forecast(name)
            assert not result["days"], name
    assert await resolve_to_coords("Municipality of Calamba") is None
    assert await resolve_to_coords("Calamba City") == pytest.approx((14.2117, 121.1653))
    api.assert_not_awaited()


def test_national_only_briefing_and_blank_awardee():
    from ph_civic_data_mcp.sources.contracts import _award_page

    result = autostitch._brief("Barangay 1", {}, "en", {}, {}, {"poverty_incidence_pct": 6.4})
    assert "coverage notes" in result["lines"][0]
    row = _award_page(
        b"""<label>Award Notice Number: 12</label>
        <label>Notice Reference Number: 99</label>
        <label>Awardee:</label><label>Contact email fixture@example.com</label>""",
        "12",
    )
    assert row["corporate_awardee"] is None
    assert "fixture@example.com" not in str(row)


async def test_unsupported_geography_and_unreported_accounts_are_empty(monkeypatch):
    result = await compare.compare_areas(["1380100001", "1380100002"], ["revenue_php"])
    assert result["data_status"] == "empty"
    assert all(block["finance"] == "empty" for block in result["blocks"].values())
    monkeypatch.setattr(
        autostitch,
        "accounts",
        AsyncMock(
            return_value={
                "data_status": "success",
                "reports": [{"year": 2025, "standard": "fixture", "assets_php": 100}],
            }
        ),
    )
    result = await compare.compare_areas(["Tacloban", "Bacolod City"], ["revenue_php"])
    assert result["data_status"] == "empty" and not result["upstream_error"]


async def test_common_aliases_are_tied_to_current_psgc_codes():
    for query, code in {
        "GenSan": "1230800000",
        "CDO": "1030500000",
        "BGC": "1381500000",
        "Bangsamoro": "1900000000",
        "Region 18": "1800000000",
        "Region 4a": "0400000000",
        "Region 4b": "1700000000",
        "Region 8": "0800000000",
        "MM": "1300000000",
    }.items():
        resolved = await resolve_ph_location(query)
        assert resolved["psgc_10digit_code"] == code and resolved["match_score"] == 1


async def test_comparisons_reject_wrong_place_and_malformed_sections():
    assert (await autostitch.get_area_profile("Tacloban", ["incomes"]))["validation_error"]
    ambiguous = await autostitch.get_area_profile("Calamba", ["weather"])
    assert ambiguous["validation_error"] and any("alternative" in c for c in ambiguous["caveats"])
    result = await compare.compare_areas(["Manila", "Cebu City"], ["unpublished_metric"])
    assert "revenue_php" in str(result["caveats"])
    profile = {
        "resolved": {"psgc_10digit_code": "0831600000"},
        "demographics": {"poverty_psgc_code": "0803700000", "poverty_incidence_pct": 10.0},
    }
    assert compare._extract_metric(profile, "poverty_incidence_pct") is None
    assert not compare._census_matches(
        {"level": "city", "psgc_code": "083160000", "resolved_name": "Tacloban"},
        {
            "observation_level": "city",
            "observation_geography": "Tacloban",
            "observation_psgc_code": "0803700000",
            "row_psgc_10digit_code": "0831600000",
        },
    )
