"""Offline checks for the geography actually measured by PSA."""

from unittest.mock import AsyncMock

import pytest
from fastmcp import Client

from ph_civic_data_mcp._mcp import mcp
from ph_civic_data_mcp.sources import autostitch, compare

POVERTY = "poverty_incidence_pct"


def profile(name, code, level="province"):
    return {
        "resolved": {"matched": True, "name": name, "level": level, "psgc_code": code},
        "blocks": {"resolve": "success", "population": "success", "poverty": "success"},
        "demographics": {
            "population": 0,
            "population_year": 2024,
            "population_reference_date": "2024-07-01",
            "population_census": "2024 census",
            "population_source_table": "https://example.test/census",
            "poverty_source_table": "https://example.test/full-year",
            "population_geography": name,
            "population_geography_level": level,
            "population_psgc_code": code,
            "poverty_incidence_pct": 0.0,
            "poverty_reference_year": 2023,
            "poverty_area": name,
        },
    }


async def test_shared_province_through_mcp(monkeypatch):
    async def resolve(location):
        return profile(location, {"A": "01", "B": "02"}[location], "city")["resolved"]

    async def poverty(region=None):
        return dict(
            region=region or "Philippines",
            reference_year=2023,
            poverty_incidence_pct=0.0,
            source_table="https://example.test/full-year",
        )

    monkeypatch.setattr(autostitch, "resolve_ph_location", resolve)
    monkeypatch.setattr(
        autostitch,
        "get_location_hierarchy",
        AsyncMock(return_value={"chain": [{"level": "province", "name": "Shared Province"}]}),
    )
    monkeypatch.setattr(autostitch, "get_poverty_stats", poverty)
    for name in (
        "get_population_stats",
        "get_labor_stats",
        "assess_area_risk",
        "get_weather_forecast",
        "get_inflation_stats",
        "search_infra_projects",
    ):
        monkeypatch.setattr(autostitch, name, AsyncMock(return_value={}))

    async with Client(mcp) as client:
        result = await client.call_tool(
            "compare_areas", {"locations": ["A", "B"], "metrics": [POVERTY], "format": "csv"}
        )
    out = result.structured_content
    assert out["data_status"] == "success"
    assert out["comparable"] is False
    assert out["export"] == (
        "location,resolved_name,psgc_code,level,poverty_incidence_pct\r\n"
        "A,A,01,city,0.0\r\nB,B,02,city,0.0\r\n"
    )
    receipt = out["comparison_receipt"][POVERTY]
    assert [o["row_psgc_code"] for o in receipt] == ["01", "02"]
    for obs in receipt:
        assert obs["source_table"] == "https://example.test/full-year"
        assert obs["observation_geography"] == "Shared Province"
        assert obs["reference_period"] == 2023
        assert not obs["missing"]
    assert any("shared" in c for c in out["caveats"])


@pytest.mark.parametrize(
    "metric,year", [("population", "population_year"), (POVERTY, "poverty_reference_year")]
)
async def test_all_unknown(monkeypatch, metric, year):
    profiles = [profile("A", "01"), profile("B", "02")]
    for p in profiles:
        p["demographics"][year] = None
    monkeypatch.setattr(compare, "get_area_profile", AsyncMock(side_effect=profiles))
    out = await compare.compare_areas(["A", "B"], [metric])
    assert out["data_status"] == "success"
    assert out["comparable"] is False
    assert any("unknown" in c for c in out["caveats"])


@pytest.mark.parametrize(
    "changes,expected",
    [
        ({}, True),
        ({"population": None}, False),
        ({"population_reference_date": None}, False),
        ({"population_reference_date": "2024-07-02"}, False),
        ({"population_reference_date": "2020-07-01"}, False),
        ({"population_geography": None}, False),
        ({"population_geography": " a "}, False),
        ({"population_psgc_code": "01"}, False),
        ({"population_geography_level": "region"}, False),
        ({"population_census": "other census"}, False),
        ({"poverty_area": None}, False),
        ({"poverty_area": "A"}, False),
        ({"poverty_incidence_pct": None}, False),
        ({"poverty_reference_year": 2021}, False),
        ({"poverty_source_table": "https://example.test/other"}, False),
    ],
)
async def test_province_observations(monkeypatch, changes, expected):
    a, b = profile("A", "01"), profile("B", "02")
    b["demographics"].update(changes)
    monkeypatch.setattr(compare, "get_area_profile", AsyncMock(side_effect=[a, b]))
    out = await compare.compare_areas(["A", "B"], ["population", POVERTY])
    assert out["comparable"] is expected
    assert out["data_status"] == "success"
    receipt = out["comparison_receipt"]
    pop = receipt["population"][0]
    assert pop["observation_geography"] == "A"
    assert pop["observation_psgc_code"] == "01"
    assert pop["reference_date"] == "2024-07-01"
    assert pop["census"] == "2024 census"
    assert receipt[POVERTY][0]["denominator"] == "families"
    for metric in ("population", POVERTY):
        assert not receipt[metric][0]["missing"]
        assert receipt[metric][1]["missing"] == (out["rows"][1][metric] is None)


async def test_distinct_provinces_do_not_measure_cities(monkeypatch):
    a, b = profile("A", "01", "city"), profile("B", "02", "city")
    a["demographics"]["poverty_area"] = "North"
    b["demographics"]["poverty_area"] = "South"
    monkeypatch.setattr(compare, "get_area_profile", AsyncMock(side_effect=[a, b, a, b]))
    assert (await compare.compare_areas(["A", "B"], ["population"]))["comparable"]
    out = await compare.compare_areas(["A", "B"], [POVERTY])
    assert not out["comparable"]
    assert list(out["comparison_receipt"]) == [POVERTY]


@pytest.mark.parametrize("failed", [False, True])
async def test_block_or_profile_failure(monkeypatch, failed):
    a, b = profile("A", "01"), profile("B", "02")
    b["blocks"]["population"] = "unavailable"
    monkeypatch.setattr(
        compare,
        "get_area_profile",
        AsyncMock(side_effect=[a, RuntimeError("offline") if failed else b]),
    )
    out = await compare.compare_areas(["A", "B"], ["population"])
    assert out["data_status"] == "indeterminate"
    assert not out["comparable"]
    obs = out["comparison_receipt"]["population"][1]
    assert obs["block_status"] == "unavailable"
    assert obs["missing"] is failed


@pytest.mark.parametrize("key", ["poverty_source_table", "poverty_area"])
async def test_both_missing_provenance(monkeypatch, key):
    profiles = [profile("A", "01"), profile("B", "02")]
    for p in profiles:
        p["demographics"][key] = None
    monkeypatch.setattr(compare, "get_area_profile", AsyncMock(side_effect=profiles))
    out = await compare.compare_areas(["A", "B"], [POVERTY])
    assert not out["comparable"]
    assert out["data_status"] == "success"


@pytest.mark.parametrize("metric", ["population", POVERTY])
async def test_abbreviated_profiles_cannot_establish_comparability(monkeypatch, metric):
    profiles = [profile("A", "01"), profile("B", "02")]
    for p in profiles:
        p["demographics"] = {
            "population": 100,
            "population_year": 2024,
            "poverty_incidence_pct": 0.0,
            "poverty_reference_year": 2023,
        }
    monkeypatch.setattr(compare, "get_area_profile", AsyncMock(side_effect=profiles))
    out = await compare.compare_areas(["A", "B"], [metric])
    assert out["data_status"] == "success"
    assert out["comparable"] is False
    for obs in out["comparison_receipt"][metric]:
        assert obs["source_table"] is None
        assert obs["observation_geography"] is None


async def test_year_columns_describe_metadata_only(monkeypatch):
    profiles = [profile("A", "01", "city"), profile("B", "02", "city")]
    for p in profiles:
        p["demographics"]["poverty_area"] = "Shared Province"
    monkeypatch.setattr(compare, "get_area_profile", AsyncMock(side_effect=profiles))
    out = await compare.compare_areas(["A", "B"], ["population_year", "poverty_year"])
    assert out["comparison_receipt"] == {}
    assert out["rows"][0]["poverty_year"] == 2023
    assert POVERTY not in out["rows"][0]
    assert any("metadata" in c for c in out["caveats"])


@pytest.mark.parametrize(
    "level,observed",
    [
        ("city", "highly_urbanized_city"),
        ("municipality", "municipality"),
        ("municipality", "city_or_municipality"),
    ],
)
async def test_census_levels_with_widened_codes(monkeypatch, level, observed):
    profiles = [profile("Alpha", "012340100", level), profile("Beta", "012340200", level)]
    for p, code in zip(profiles, ["0102301000", "0102302000"]):
        d = p["demographics"]
        d["population_geography_level"] = observed
        d["population_psgc_code"] = code
        if level == "city":
            d["population_geography"] = "City of " + p["resolved"]["name"]
            p["resolved"]["name"] += " City"
    monkeypatch.setattr(compare, "get_area_profile", AsyncMock(side_effect=profiles))
    out = await compare.compare_areas(["Alpha", "Beta"], ["population"])
    assert out["comparable"] is True
    obs = out["comparison_receipt"]["population"][0]
    assert obs["row_psgc_code"] == "012340100"
    assert obs["observation_psgc_code"] == "0102301000"
    assert obs["observation_level"] == observed


@pytest.mark.parametrize(
    "field,value",
    [
        ("population_source_table", " "),
        ("population_geography", 123),
        ("population_census", None),
        ("population_psgc_code", 1234567890),
        ("population_geography_level", "highly_urbanized_city"),
        ("population_reference_date", "2024-02-31"),
    ],
)
async def test_unusable_census_provenance(monkeypatch, field, value):
    profiles = [profile("Alpha", "01", "municipality"), profile("Beta", "02", "municipality")]
    for p in profiles:
        p["demographics"][field] = value
    monkeypatch.setattr(compare, "get_area_profile", AsyncMock(side_effect=profiles))
    out = await compare.compare_areas(["Alpha", "Beta"], ["population"])
    assert not out["comparable"]
    assert out["data_status"] == "success"
