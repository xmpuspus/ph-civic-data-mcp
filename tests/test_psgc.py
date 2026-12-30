"""Test geographic search and hierarchy against the packaged PSA release."""

from __future__ import annotations

import pytest

from ph_civic_data_mcp.sources import psgc


@pytest.mark.parametrize(
    ("query", "code", "padded", "level"),
    [
        ("Bacolod City", "064501000", "1830200000", "city"),
        ("Negros Island Region", "1800000000", "1800000000", "region"),
        ("NIR", "1800000000", "1800000000", "region"),
        ("Barangay 1, Caloocan City", "137501001", "1380100001", "barangay"),
        ("Barangay 1 Caloocan City", "137501001", "1380100001", "barangay"),
        ("Caloocan City, Philippines", "137501000", "1380100000", "city"),
        ("Brgy. 1, Tondo, City of Manila", "133901001", "1380601001", "barangay"),
        ("Tacloban", "083747000", "0831600000", "city"),
        ("QC", "137404000", "1381300000", "city"),
        ("Adams", "012801000", "0102801000", "municipality"),
        ("Pampanga", "035400000", "0305400000", "province"),
        ("137501001", "137501001", "1380100001", "barangay"),
        ("1380100001", "137501001", "1380100001", "barangay"),
        ("137501001, Caloocan City", "137501001", "1380100001", "barangay"),
    ],
)
async def test_place_resolution(query, code, padded, level):
    result = await psgc.resolve_ph_location(query)

    assert result["matched"], result
    assert result["level"] == level
    assert result["psgc_code"] == code
    assert result["psgc_10digit_code"] == padded
    assert result["psgc_edition"] == "2026-Q3"
    assert result["source"] == "PSGC"
    assert result["source_url"].startswith("https://psa.gov.ph/")
    assert result["data_retrieved_at"]


async def test_bacolod_administrative_region_and_geographic_province_are_distinct():
    bacolod = await psgc.resolve_ph_location("Bacolod City, Negros Occidental")
    assert bacolod["region_name"] == "Negros Island Region"
    assert bacolod["parent_psgc_10digit_code"] == "1800000000"
    assert bacolod["geographic_province_code"] == "1804500000"
    assert bacolod["geographic_province_name"] == "Negros Occidental"
    assert bacolod["psgc_as_of"] == "30 September 2026"
    assert not (await psgc.resolve_ph_location("Bacolod City, Western Visayas"))["matched"]


@pytest.mark.parametrize("query", ["Bacolod", "Cebu", "San Juan", "Barangay 1"])
async def test_ambiguous_names_require_clarification(query):
    result = await psgc.resolve_ph_location(query)
    assert result["matched"] is False
    assert result["ambiguous"] is True
    assert result["alternative_count"] >= 2
    assert len(result["alternatives"]) >= 2
    assert len({a["psgc_10digit_code"] for a in result["alternatives"]}) == len(
        result["alternatives"]
    )
    assert all(a["hierarchy"] for a in result["alternatives"] if a["level"] != "region")
    assert result["upstream_error"] is False


async def test_a_qualifier_can_resolve_a_repeated_name_or_reject_the_wrong_parent():
    resolved = await psgc.resolve_ph_location("Municipality of San Juan, La Union")
    assert resolved["matched"] is True
    assert resolved["name"] == "San Juan"
    assert resolved["level"] == "municipality"
    assert resolved["geographic_province_name"] == "La Union"

    wrong_parent = await psgc.resolve_ph_location("Barangay 1, Definitely Missing Municipality")
    assert not wrong_parent["matched"]
    assert not wrong_parent["ambiguous"]
    assert wrong_parent["data_status"] == "empty"


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("137501001", ["1300000000", "1380100000", "1380100001"]),
        ("1380100001", ["1300000000", "1380100000", "1380100001"]),
        ("1380601001", ["1300000000", "1380600000", "1380601000", "1380601001"]),
        ("1830200000", ["1800000000", "1830200000"]),
        ("083747000", ["0800000000", "0831600000"]),
        ("1999907008", ["1900000000", "1999900000", "1999907000", "1999907008"]),
        ("12801000", ["0100000000", "0102800000", "0102801000"]),
    ],
)
async def test_hierarchy_reaches_the_actual_parent_at_every_level(query, expected):
    result = await psgc.get_location_hierarchy(query)
    assert result["data_status"] == "success"
    assert result["psgc_code"] == query
    assert [node["psgc_10digit_code"] for node in result["chain"]] == expected
    assert all(node["psgc_edition"] == result["psgc_edition"] for node in result["chain"])


@pytest.mark.parametrize("query", ["../../temporary", "", "12/34", "０１２３"])
async def test_invalid_codes_are_rejected_before_loading_the_dataset(monkeypatch, query):
    def disabled():
        pytest.fail("Invalid code opened the dataset")

    monkeypatch.setattr(psgc, "_load_index", disabled)
    assert await psgc.lookup_psgc_code(query) is None
    result = await psgc.get_location_hierarchy(query)
    assert result["data_status"] == "invalid_request"
    assert result["chain"] == []


async def test_missing_code_is_distinct_from_an_unreadable_snapshot(monkeypatch, tmp_path):
    missing = await psgc.get_location_hierarchy("999999999")
    assert missing["data_status"] == "empty"
    assert missing["upstream_error"] is False
    assert missing["chain"] == []

    path = tmp_path / "psgc.json.xz"
    path.write_text("not a PSGC snapshot")
    with monkeypatch.context() as patch:
        patch.setattr(psgc, "_SNAPSHOT", path)
        psgc._load_index.cache_clear()
        bad = await psgc.get_location_hierarchy("137501001")
        assert bad["data_status"] == "unavailable"
        assert bad["upstream_error"] is True
        assert bad["chain"] == []
        assert psgc._load_index.cache_info().currsize == 0
    assert (await psgc.get_location_hierarchy("137501001"))["data_status"] == "success"


async def test_regions_and_browse_pagination_use_the_installed_edition():
    regions = await psgc.list_admin_units()
    assert len(regions) == 18
    assert "1800000000" in {x["psgc_10digit_code"] for x in regions}
    by_region = await psgc.list_admin_units("1800000000")
    assert {x["name"] for x in by_region} == {"Negros Occidental", "Negros Oriental", "Siquijor"}

    province_cities = await psgc.list_admin_units("1804500000")
    assert "1830200000" not in {x["psgc_10digit_code"] for x in province_cities}
    regional_cities = await psgc.list_admin_units("1800000000", "city")
    assert "1830200000" in {x["psgc_10digit_code"] for x in regional_cities}

    first_page = await psgc.list_admin_units("1380600000", limit=500)
    last_page = await psgc.list_admin_units("133900000", limit=500, offset=500)
    assert len(first_page) == 500
    assert len(last_page) == 397
    assert {p["psgc_10digit_code"] for p in first_page}.isdisjoint(
        p["psgc_10digit_code"] for p in last_page
    )


def test_update_reports_only_changed_records(capsys):
    import runpy
    from pathlib import Path

    updater = runpy.run_path(
        str(Path(__file__).resolve().parents[1] / "scripts" / "update_psgc.py")
    )
    updater["report_changes"]([("1", "A"), ("2", "B")], [["1", "A"], ["2", "Changed"]])
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "0 added, 0 removed, 1 changed"
    assert len(out) == 2 and out[1].startswith("2 ")
