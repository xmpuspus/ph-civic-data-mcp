"""Offline tests for the v0.7.0 PSA defect fixes.

Covers, with no live HTTP:
- _pick_latest_table must not silently serve a backcast era table when the
  current-era candidate fails on a transient fetch error.
- get_inflation_stats must surface that same failure as an envelope, never a
  figure quietly read from the wrong era table.
"""

from __future__ import annotations

import httpx
import pytest

from ph_civic_data_mcp.sources import psa as psa_module
from ph_civic_data_mcp.utils.cache import CACHES

# Two CPI "year-on-year changes by commodity group" era tables, the shape PSA
# actually publishes: near-identical titles, one current, one backcasted.
CPI_ERA_ENTRIES = [
    {
        "id": "current.px",
        "type": "t",
        "text": "Year-on-Year Changes by Commodity Group, All Items, 2018=100",
    },
    {
        "id": "backcast.px",
        "type": "t",
        "text": "Year-on-Year Changes by Commodity Group, All Items, 2012=100, Backcasted",
    },
]

BACKCAST_META = {
    "title": "Year-on-Year Changes by Commodity Group, 2012=100, Backcasted",
    "variables": [
        {
            "code": "Year",
            "text": "Year",
            "time": True,
            "values": ["0"],
            "valueTexts": ["1994"],
        }
    ],
}


def _resp(method: str, url: str, payload: object) -> httpx.Response:
    return httpx.Response(200, json=payload, request=httpx.Request(method, url))


def _clear_state() -> None:
    CACHES["psa_browse"].clear()
    CACHES["psa_prices"].clear()
    psa_module._DISCOVERY_CACHE.clear()


def _install_cpi_catalog(monkeypatch):
    """Route the CPI subpath at CPI_ERA_ENTRIES; current.px always fails."""

    async def _fake(client, method, url, **kwargs):
        if url.endswith("/DB/2M/PI/CPI/2018NEW/"):
            return _resp(method, url, CPI_ERA_ENTRIES)
        if url.endswith("current.px"):
            # Every retry inside the real fetch_with_retry has already been
            # exhausted by the time this fake stands in for it.
            raise httpx.ConnectError("openstat down")
        if url.endswith("backcast.px"):
            return _resp(method, url, BACKCAST_META)
        return httpx.Response(404, text="not found", request=httpx.Request(method, url))

    monkeypatch.setattr(psa_module, "fetch_with_retry", _fake)


@pytest.mark.asyncio
async def test_pick_latest_table_raises_when_the_current_era_candidate_fails(monkeypatch):
    """A transient failure on the newer candidate must not hand back the older one."""
    _clear_state()
    _install_cpi_catalog(monkeypatch)

    with pytest.raises(psa_module.PSAUpstreamError):
        await psa_module._pick_latest_table(
            "2M/PI/CPI/2018NEW",
            ["year-on-year changes", "by commodity group"],
            ["core"],
        )
    assert len(psa_module._DISCOVERY_CACHE) == 0, "a failed pick must never be cached as latest"


@pytest.mark.asyncio
async def test_inflation_returns_a_failure_envelope_not_a_stale_backcast_figure(monkeypatch):
    """get_inflation_stats must not silently publish the backcasted 1994 table."""
    _clear_state()
    _install_cpi_catalog(monkeypatch)

    result = await psa_module.get_inflation_stats()

    assert result["upstream_error"] is True
    assert result["headline_inflation_pct"] is None
    assert result["reference_period"] is None
    assert any("ConnectError" in c for c in result["caveats"]), result["caveats"]
    assert "1994" not in " ".join(result["caveats"])
    assert len(CACHES["psa_prices"]) == 0


# One current CPI table, two published years: 2025 (real data) and 2026 (the
# case under test). No backcast candidate, so this exercises the query-year
# loop inside get_inflation_stats, not the table-discovery step above.
CPI_QUERY_ENTRIES = [
    {
        "id": "current.px",
        "type": "t",
        "text": "Year-on-Year Changes by Commodity Group, All Items, 2018=100",
    },
]

CPI_QUERY_META = {
    "title": "Year-on-Year Changes by Commodity Group, All Items, 2018=100",
    "variables": [
        {
            "code": "Geolocation",
            "text": "Geolocation",
            "values": ["0"],
            "valueTexts": ["PHILIPPINES"],
        },
        {
            "code": "Commodity Description",
            "text": "Commodity Description",
            "values": ["0"],
            "valueTexts": ["All Items"],
        },
        {"code": "Year", "text": "Year", "values": ["0", "1"], "valueTexts": ["2025", "2026"]},
        {"code": "Period", "text": "Period", "values": ["0"], "valueTexts": ["Jan"]},
    ],
}

CPI_2025_JAN_DATA = {
    "columns": [
        {"code": "Geolocation", "type": "d"},
        {"code": "Commodity Description", "type": "d"},
        {"code": "Year", "type": "d"},
        {"code": "Period", "type": "d"},
        {"code": "CPI", "type": "c"},
    ],
    "data": [{"key": ["0", "0", "0", "0"], "values": ["3.5"]}],
}


def _install_cpi_query(monkeypatch, on_2026):
    """Route discovery to CPI_QUERY_META, then hand the year-walk POST to
    `on_2026` for year code "1" (2026) and a real January payload for "0"
    (2025)."""

    async def _fake(client, method, url, **kwargs):
        if method == "GET":
            if url.endswith("/DB/2M/PI/CPI/2018NEW/"):
                return _resp(method, url, CPI_QUERY_ENTRIES)
            if url.endswith("current.px"):
                return _resp(method, url, CPI_QUERY_META)
            return httpx.Response(404, text="not found", request=httpx.Request(method, url))
        body = kwargs.get("json") or {}
        year_sel = next(
            (q["selection"]["values"][0] for q in body.get("query", []) if q["code"] == "Year"),
            None,
        )
        if year_sel == "1":
            return on_2026(method, url)
        if year_sel == "0":
            return _resp(method, url, CPI_2025_JAN_DATA)
        return httpx.Response(404, text="not found", request=httpx.Request(method, url))

    monkeypatch.setattr(psa_module, "fetch_with_retry", _fake)


@pytest.mark.asyncio
async def test_inflation_query_failure_on_newest_year_does_not_serve_older_year(monkeypatch):
    """A POST failure on 2026 must not silently publish the 2025 figure as latest."""
    _clear_state()

    def _fail_2026(method, url):
        raise httpx.ConnectError("openstat down")

    _install_cpi_query(monkeypatch, _fail_2026)

    result = await psa_module.get_inflation_stats()

    assert result["upstream_error"] is True
    assert result["headline_inflation_pct"] is None
    assert result["reference_period"] is None
    assert any("ConnectError" in c for c in result["caveats"]), result["caveats"]
    assert len(CACHES["psa_prices"]) == 0


@pytest.mark.asyncio
async def test_inflation_malformed_payload_on_newest_year_does_not_serve_older_year(monkeypatch):
    """A 200 body with no `data` list is malformed, not a genuine empty year."""
    _clear_state()

    def _malformed_2026(method, url):
        return _resp(method, url, {})

    _install_cpi_query(monkeypatch, _malformed_2026)

    result = await psa_module.get_inflation_stats()

    assert result["upstream_error"] is True
    assert result["headline_inflation_pct"] is None
    assert result["reference_period"] is None
    assert all("3.5" not in c for c in result["caveats"]), result["caveats"]
    assert len(CACHES["psa_prices"]) == 0


@pytest.mark.asyncio
async def test_inflation_genuine_empty_year_still_falls_back_to_older_year(monkeypatch):
    """A real, rowless 2026 response is a legitimate fallback to 2025, unlike a POST failure."""
    _clear_state()

    def _empty_2026(method, url):
        return _resp(method, url, {"columns": [], "data": []})

    _install_cpi_query(monkeypatch, _empty_2026)

    result = await psa_module.get_inflation_stats()

    assert not result.get("upstream_error")
    assert result["headline_inflation_pct"] == pytest.approx(3.5)
    assert result["reference_period"] == "2025 Jan"


@pytest.mark.asyncio
async def test_poverty_unknown_region_keeps_the_headline_key_and_is_invalid_request(monkeypatch):
    """The region-not-found path omitted `poverty_incidence_pct`, so a caller
    that indexed it got a KeyError. It also set no data_status."""
    meta = {
        "variables": [
            {
                "code": "Geolocation",
                "text": "Geolocation",
                "values": ["0"],
                "valueTexts": ["Philippines"],
            },
            {"code": "Incidence", "text": "Incidence", "values": ["1"], "valueTexts": ["x"]},
        ]
    }

    async def _fake_discover():
        return "https://example.test/poverty.px", meta

    async def _fake_subsistence():
        # Any discoverable table works. The region check runs before any query.
        return "https://example.test/subsistence.px", meta

    monkeypatch.setattr(psa_module, "_discover_poverty_table", _fake_discover)
    monkeypatch.setattr(psa_module, "_discover_subsistence_table", _fake_subsistence)

    result = await psa_module.get_poverty_stats(region="Wakanda")

    assert result["validation_error"] is True
    assert result["upstream_error"] is False
    assert result["data_status"] == "invalid_request"
    assert result["poverty_incidence_pct"] is None
    assert any("Wakanda" in c for c in result["caveats"])


@pytest.mark.asyncio
async def test_poverty_no_matching_incidence_measure_is_indeterminate_not_a_guess(monkeypatch):
    """Falling back to measure_values[0] once published a standard error, or a
    population rate, as poverty_incidence_pct. No match must not guess."""
    monkeypatch.setitem(CACHES, "psa_poverty", {})
    meta = {
        "variables": [
            {
                "code": "Geolocation",
                "text": "Geolocation",
                "values": ["0"],
                "valueTexts": ["Philippines"],
            },
            {
                "code": "Incidence",
                "text": "Incidence",
                "values": ["0", "1"],
                "valueTexts": ["Standard Error", "Poverty Incidence among Population"],
            },
            {"code": "Year", "text": "Year", "values": ["0"], "valueTexts": ["2023"]},
        ]
    }

    async def _fake_discover():
        return "https://example.test/poverty.px", meta

    async def _fake_subsistence():
        return "https://example.test/subsistence.px", meta

    monkeypatch.setattr(psa_module, "_discover_poverty_table", _fake_discover)
    monkeypatch.setattr(psa_module, "_discover_subsistence_table", _fake_subsistence)

    result = await psa_module.get_poverty_stats()

    assert result["data_status"] == "indeterminate"
    assert result["upstream_error"] is True
    assert result["poverty_incidence_pct"] is None
    joined = " ".join(result["caveats"])
    assert "Standard Error" in joined
    assert "Poverty Incidence among Population" in joined


@pytest.mark.asyncio
async def test_subsistence_no_matching_incidence_measure_is_withheld_not_a_guess(monkeypatch):
    """Falling back to sub_mv[0] once published an unrelated measure, such as
    a food threshold amount, as subsistence_incidence_pct. No match must not
    guess, and the headline poverty figure must still publish."""
    monkeypatch.setitem(CACHES, "psa_poverty", {})
    poverty_meta = {
        "variables": [
            {
                "code": "Geolocation",
                "text": "Geolocation",
                "values": ["0"],
                "valueTexts": ["Philippines"],
            },
            {
                "code": "Incidence",
                "text": "Incidence",
                "values": ["0"],
                "valueTexts": ["Poverty Incidence among Families"],
            },
            {"code": "Year", "text": "Year", "values": ["0"], "valueTexts": ["2023"]},
        ]
    }
    subsistence_meta = {
        "variables": [
            {
                "code": "Geolocation",
                "text": "Geolocation",
                "values": ["0"],
                "valueTexts": ["Philippines"],
            },
            {
                "code": "Incidence",
                "text": "Incidence",
                "values": ["0", "1"],
                "valueTexts": [
                    "Annual Per Capita Food Threshold",
                    "Subsistence Incidence among Population",
                ],
            },
            {"code": "Year", "text": "Year", "values": ["0"], "valueTexts": ["2023"]},
        ]
    }

    async def _fake_discover():
        return "https://example.test/poverty.px", poverty_meta

    async def _fake_subsistence():
        return "https://example.test/subsistence.px", subsistence_meta

    async def _post(url, query):
        return {
            "columns": [{"code": "x", "type": "c"}],
            "data": [{"key": ["0"], "values": ["18.1"]}],
        }

    monkeypatch.setattr(psa_module, "_discover_poverty_table", _fake_discover)
    monkeypatch.setattr(psa_module, "_discover_subsistence_table", _fake_subsistence)
    monkeypatch.setattr(psa_module, "_post_json_or_raise", _post)

    result = await psa_module.get_poverty_stats()

    assert result["poverty_incidence_pct"] == pytest.approx(18.1)
    assert result["subsistence_incidence_pct"] is None
    joined = " ".join(result["caveats"])
    assert "Annual Per Capita Food Threshold" in joined
    assert "Subsistence Incidence among Population" in joined


HEALTH_META = {
    "title": "Maternal Mortality Ratio",
    "variables": [
        {"code": "Geolocation", "text": "Geolocation", "values": ["0"], "valueTexts": ["PH"]},
        {"code": "Year", "text": "Year", "values": ["0", "1"], "valueTexts": ["2022", "2023"]},
    ],
}


@pytest.mark.asyncio
async def test_health_malformed_body_on_newest_year_is_an_error_not_an_older_year(monkeypatch):
    """`{}` for the newest year must not fall back to the older year's value."""
    calls: list[str] = []

    async def _post(url, query):
        year = next(q["selection"]["values"][0] for q in query["query"] if q["code"] == "Year")
        calls.append(year)
        if year == "1":
            return {}
        return {
            "columns": [{"code": "MMR", "type": "c"}],
            "data": [{"key": ["0", "0"], "values": ["78"]}],
        }

    monkeypatch.setattr(psa_module, "_post_json_or_raise", _post)
    value, year_text, error = await psa_module._latest_health_value("https://x/mmr.px", HEALTH_META)
    assert value is None and year_text is None
    assert error and "malformed" in error
    assert calls == ["1"], "must stop at the malformed newest year, never query the older one"


@pytest.mark.asyncio
async def test_health_empty_in_every_year_is_an_error_not_a_cached_null(monkeypatch):
    """latent-bugs 19: a 1D table always has rows, so all-empty is drift."""

    async def _post(url, query):
        return {"columns": [], "data": []}

    monkeypatch.setattr(psa_module, "_post_json_or_raise", _post)
    value, year_text, error = await psa_module._latest_health_value("https://x/mmr.px", HEALTH_META)
    assert value is None
    assert error and "no data rows" in error


def _install_health_catalog(monkeypatch, entries, fetch_calls):
    """Route _browse to `entries` and count each metadata fetch in `fetch_calls`."""

    async def _fake_browse(path):
        return entries

    async def _fake_get_json(url):
        fetch_calls.append(url)
        return {"title": url, "variables": []}

    async def _fake_latest(table_url, meta):
        return 1.0, "2023", None

    monkeypatch.setattr(psa_module, "_browse", _fake_browse)
    monkeypatch.setattr(psa_module, "_get_json_or_raise", _fake_get_json)
    monkeypatch.setattr(psa_module, "_latest_health_value", _fake_latest)


@pytest.mark.asyncio
async def test_health_whitespace_indicator_behaves_like_the_default_set(monkeypatch):
    """ " " is truthy, so it once skipped the curated default set. The
    substring check then matched it against every table, since "" is a
    substring of anything. A blank indicator must behave like None."""
    entries = [
        {"id": "mmr.px", "type": "t", "text": "Maternal Mortality Ratio"},
        {"id": "tfr.px", "type": "t", "text": "Total Fertility Rate"},
        {"id": "other.px", "type": "t", "text": "Some Other Health Table"},
    ]

    default_calls: list[str] = []
    _install_health_catalog(monkeypatch, entries, default_calls)
    CACHES["psa_health"].clear()
    default_result = await psa_module.get_health_indicators()

    blank_calls: list[str] = []
    _install_health_catalog(monkeypatch, entries, blank_calls)
    CACHES["psa_health"].clear()
    blank_result = await psa_module.get_health_indicators(" ")

    assert len(blank_calls) == len(default_calls) == 2
    assert len(blank_result["indicators"]) == len(default_result["indicators"])


@pytest.mark.asyncio
async def test_health_broad_indicator_caps_metadata_fetches_at_ten(monkeypatch):
    """With no bound, a broad keyword fanned out one metadata fetch per
    matched table, against PSA's 10-per-10-second rate limit."""
    entries = [{"id": f"table{i}.px", "type": "t", "text": f"Health Table {i}"} for i in range(25)]
    fetch_calls: list[str] = []
    _install_health_catalog(monkeypatch, entries, fetch_calls)
    CACHES["psa_health"].clear()

    result = await psa_module.get_health_indicators("Health Table")

    assert len(fetch_calls) <= 10
    assert len(result["indicators"]) <= 10
    assert any("10" in c for c in result["caveats"])


# ---------------------------------------------------------------------------
# FIX 1: a plain success dict must carry data_status, not just an absent key.
# ---------------------------------------------------------------------------

LABOR_META = {
    "variables": [
        {"code": "Sex", "text": "Sex", "values": ["0"], "valueTexts": ["Both Sexes"]},
        {
            "code": "Rates",
            "text": "Rates",
            "values": ["0", "1", "2", "3"],
            "valueTexts": [
                "Labor Force Participation Rate",
                "Employment Rate",
                "Unemployment Rate",
                "Underemployment Rate",
            ],
        },
        {"code": "Year", "text": "Year", "values": ["0"], "valueTexts": ["2026"]},
        {"code": "Month", "text": "Month", "values": ["0"], "valueTexts": ["January"]},
    ],
}

LABOR_QUERY_DATA = {
    "columns": [
        {"code": "Year", "type": "d"},
        {"code": "Month", "type": "d"},
        {"code": "Rates", "type": "d"},
        {"code": "Sex", "type": "d"},
        {"code": "Rate", "type": "c"},
    ],
    "data": [
        {"key": ["0", "0", "0", "0"], "values": ["65.0"]},
        {"key": ["0", "0", "1", "0"], "values": ["94.0"]},
        {"key": ["0", "0", "2", "0"], "values": ["6.0"]},
        {"key": ["0", "0", "3", "0"], "values": ["12.0"]},
    ],
}

POVERTY_SUCCESS_META = {
    "variables": [
        {
            "code": "Geolocation",
            "text": "Geolocation",
            "values": ["0"],
            "valueTexts": ["Philippines"],
        },
        {
            "code": "Incidence",
            "text": "Incidence",
            "values": ["0"],
            "valueTexts": ["Poverty Incidence among Families"],
        },
        {"code": "Year", "text": "Year", "values": ["0"], "valueTexts": ["2023"]},
    ],
}

SUBSISTENCE_SUCCESS_META = {
    "variables": [
        {
            "code": "Geolocation",
            "text": "Geolocation",
            "values": ["0"],
            "valueTexts": ["Philippines"],
        },
        {
            "code": "Incidence",
            "text": "Incidence",
            "values": ["0"],
            "valueTexts": ["Subsistence Incidence among Families"],
        },
        {"code": "Year", "text": "Year", "values": ["0"], "valueTexts": ["2023"]},
    ],
}


@pytest.mark.asyncio
async def test_inflation_success_response_carries_data_status(monkeypatch):
    """A plain success once had no data_status; a caller that indexed it
    on a good response, not just a failure, got a KeyError."""
    _clear_state()

    CPI_2026_JAN_DATA = {
        "columns": [
            {"code": "Geolocation", "type": "d"},
            {"code": "Commodity Description", "type": "d"},
            {"code": "Year", "type": "d"},
            {"code": "Period", "type": "d"},
            {"code": "CPI", "type": "c"},
        ],
        "data": [{"key": ["0", "0", "1", "0"], "values": ["4.1"]}],
    }

    def _ok_2026(method, url):
        return _resp(method, url, CPI_2026_JAN_DATA)

    _install_cpi_query(monkeypatch, _ok_2026)

    result = await psa_module.get_inflation_stats()

    assert result["data_status"] == "success"
    assert result["upstream_error"] is False
    assert result["validation_error"] is False
    assert result["headline_inflation_pct"] == pytest.approx(4.1)


@pytest.mark.asyncio
async def test_labor_success_response_carries_data_status(monkeypatch):
    CACHES["psa_labor"].clear()

    async def _fake_pick(*args, **kwargs):
        return "https://example.test/lfs.px", LABOR_META

    async def _fake_post(url, query):
        return LABOR_QUERY_DATA

    monkeypatch.setattr(psa_module, "_pick_latest_table", _fake_pick)
    monkeypatch.setattr(psa_module, "_post_json_or_raise", _fake_post)

    result = await psa_module.get_labor_stats()

    assert result["data_status"] == "success"
    assert result["upstream_error"] is False
    assert result["validation_error"] is False
    assert result["labor_force_participation_rate_pct"] == pytest.approx(65.0)


@pytest.mark.asyncio
async def test_poverty_success_response_carries_data_status(monkeypatch):
    CACHES["psa_poverty"].clear()

    async def _fake_discover():
        return "https://example.test/poverty.px", POVERTY_SUCCESS_META

    async def _fake_subsistence():
        return "https://example.test/subsistence.px", SUBSISTENCE_SUCCESS_META

    async def _post(url, query):
        return {
            "columns": [{"code": "x", "type": "c"}],
            "data": [{"key": ["0"], "values": ["10.9"]}],
        }

    monkeypatch.setattr(psa_module, "_discover_poverty_table", _fake_discover)
    monkeypatch.setattr(psa_module, "_discover_subsistence_table", _fake_subsistence)
    monkeypatch.setattr(psa_module, "_post_json_or_raise", _post)

    result = await psa_module.get_poverty_stats()

    assert result["data_status"] == "success"
    assert result["upstream_error"] is False
    assert result["validation_error"] is False
    assert result["poverty_incidence_pct"] == pytest.approx(10.9)


# ---------------------------------------------------------------------------
# FIX 2: a poverty cell whose `values` is a string, not a list, is drift,
# never a published ".." gap.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_poverty_malformed_values_field_is_indeterminate_not_a_silent_gap(monkeypatch):
    CACHES["psa_poverty"].clear()
    CACHES["psa_browse"].clear()
    psa_module._DISCOVERY_CACHE.clear()

    async def _fake_discover():
        return "https://example.test/poverty.px", POVERTY_SUCCESS_META

    async def _fake_subsistence():
        raise psa_module.PSAUpstreamError("subsistence table 404")

    async def _post(url, query):
        return {"columns": [{"code": "x", "type": "c"}], "data": [{"key": ["0"], "values": "10.9"}]}

    monkeypatch.setattr(psa_module, "_discover_poverty_table", _fake_discover)
    monkeypatch.setattr(psa_module, "_discover_subsistence_table", _fake_subsistence)
    monkeypatch.setattr(psa_module, "_post_json_or_raise", _post)

    result = await psa_module.get_poverty_stats()

    assert result["data_status"] == "indeterminate"
    assert result["upstream_error"] is True
    assert result["poverty_incidence_pct"] is None
    assert len(CACHES["psa_poverty"]) == 0


@pytest.mark.asyncio
async def test_inflation_unknown_area_is_a_caller_mistake_not_an_outage(monkeypatch):
    """Codex pass 7: an area that PSA's CPI dimension does not carry read as
    data_status unavailable. PSA answered, so it is invalid_request."""
    _clear_state()

    def _never(method, url):
        raise AssertionError("no year query must run for an unknown area")

    _install_cpi_query(monkeypatch, _never)

    result = await psa_module.get_inflation_stats(area="Wakanda")

    assert result["data_status"] == "invalid_request"
    assert result["validation_error"] is True
    assert result["upstream_error"] is False
    assert result["headline_inflation_pct"] is None
    assert len(CACHES["psa_prices"]) == 0


@pytest.fixture
def labor_table(monkeypatch):
    from copy import deepcopy

    meta = deepcopy(LABOR_META)
    payload = deepcopy(LABOR_QUERY_DATA)

    async def discover(*args):
        return "https://example.test/lfs.px", meta

    async def query(url, body):
        return payload

    monkeypatch.setitem(CACHES, "psa_labor", {})
    monkeypatch.setattr(psa_module, "_pick_latest_table", discover)
    monkeypatch.setattr(psa_module, "_post_json_or_raise", query)
    return meta["variables"][1], meta["variables"][3], payload


@pytest.mark.parametrize("first", [2, 3])
async def test_labor_reordered_rates_through_mcp(labor_table, first):
    from fastmcp import Client

    from ph_civic_data_mcp.server import mcp

    rates, _, _ = labor_table
    for key in ("values", "valueTexts"):
        rates[key].insert(0, rates[key].pop(first))
    async with Client(mcp) as client:
        result = await client.call_tool("get_labor_stats", {"region": "Cebu"})
    out = result.structured_content
    assert out["area"] == "Philippines"
    assert any("national" in c for c in out["caveats"])
    assert out["data_status"] == "success"
    assert out["labor_force_participation_rate_pct"] == 65.0
    assert out["employment_rate_pct"] == 94.0
    assert out["unemployment_rate_pct"] == 6.0
    assert out["underemployment_rate_pct"] == 12.0


@pytest.mark.parametrize("case", ["missing", "near_match", "duplicate", "shared_code"])
async def test_labor_unidentified_rate_is_null(labor_table, case):
    rates, _, _ = labor_table
    if case == "missing":
        for key in ("values", "valueTexts"):
            rates[key].pop(1)
    elif case == "near_match":
        rates["valueTexts"][1] = "Employment Rate Change"
    elif case == "duplicate":
        rates["values"].append("4")
        rates["valueTexts"].append(" EMPLOYMENT  RATE ")
    else:
        rates["values"][1] = "2"
    out = await psa_module.get_labor_stats()
    assert out["employment_rate_pct"] is None
    assert out["unemployment_rate_pct"] == (None if case == "shared_code" else 6.0)
    assert out["underemployment_rate_pct"] == 12.0
    assert any("Employment Rate" in c for c in out["caveats"])


@pytest.mark.parametrize("cell,expected", [("0", 0.0), ("..", None)])
async def test_labor_annual_cell_does_not_borrow_monthly_value(labor_table, cell, expected):
    rates, months, payload = labor_table
    rates["valueTexts"][1] = " EMPLOYMENT  RATE "
    months["values"].append("1")
    months["valueTexts"].append("Annual")
    payload["data"].extend(
        [
            {"key": ["0", "1", "1", "0"], "values": [cell]},
            {"key": ["0", "1", "2", "0"], "values": ["7.0"]},
        ]
    )
    out = await psa_module.get_labor_stats()
    assert out["reference_period"] == "2026 Annual"
    assert out["employment_rate_pct"] == expected
    assert out["unemployment_rate_pct"] == 7.0
    assert out["underemployment_rate_pct"] is None


async def test_labor_misaligned_labels_cannot_shift_codes(labor_table):
    rates, _, _ = labor_table
    rates["valueTexts"].pop(1)
    out = await psa_module.get_labor_stats()
    assert out["employment_rate_pct"] is None
    assert out["unemployment_rate_pct"] is None
    assert out["underemployment_rate_pct"] is None
    assert out["caveats"]


@pytest.fixture
def cpi_areas(monkeypatch):
    from copy import deepcopy

    meta = deepcopy(CPI_QUERY_META)
    geo = meta["variables"][0]
    selected = []

    async def discover(*args):
        return "https://example.test/cpi.px", meta

    async def post(url, query):
        item = next(q for q in query["query"] if q["code"] == "Geolocation")
        (code,) = item["selection"]["values"]
        selected.append(code)
        payload = deepcopy(CPI_2025_JAN_DATA)
        payload["data"] = [
            {"key": [code, "0", "1", "0"], "values": ["0" if code == "0" else "-1.5"]}
        ]
        return payload

    monkeypatch.setitem(CACHES, "psa_prices", {})
    monkeypatch.setattr(psa_module, "_pick_latest_table", discover)
    monkeypatch.setattr(psa_module, "_post_json_or_raise", post)

    def install(labels, codes=None):
        if codes is None:
            codes = [str(i) for i in range(len(labels))]
        geo.update(values=codes, valueTexts=labels)
        return selected

    return install


@pytest.mark.parametrize(
    "area,labels,status",
    [
        (None, ["..National Capital Region (NCR)"], "unavailable"),
        (None, ["Areas Outside the Philippines"], "unavailable"),
        ("Philippines", ["Philippines excluding NCR"], "unavailable"),
        (None, ["Philippines", "PHILIPPINES"], "unavailable"),
        ("Davao", ["..Region XI (Davao Region)", "....Davao del Sur"], "invalid_request"),
        ("Davao", ["....Davao del Sur", "..Region XI (Davao Region)"], "invalid_request"),
        ("NCR", ["..NCR Second District"], "invalid_request"),
        ("Cebu", ["Cebu", "..CEBU"], "invalid_request"),
        ("Unknown", ["PHILIPPINES"], "invalid_request"),
    ],
)
async def test_inflation_unresolved_geography_through_mcp(cpi_areas, area, labels, status):
    from fastmcp import Client

    from ph_civic_data_mcp.server import mcp

    selected = cpi_areas(labels)
    async with Client(mcp) as client:
        result = await client.call_tool(
            "get_inflation_stats", {} if area is None else {"area": area}
        )
    out = result.structured_content
    assert out["data_status"] == status
    assert out["upstream_error"] is (status == "unavailable")
    assert out["validation_error"] is (status == "invalid_request")
    assert out["headline_inflation_pct"] is None
    assert out["reference_period"] is None
    assert out["caveats"]
    assert not selected
    assert not CACHES["psa_prices"]


@pytest.mark.parametrize(
    "area,index",
    [
        (None, 1),
        (" Philippines ", 1),
        ("NCR", 2),
        ("Metro Manila", 2),
        ("car", 3),
        ("BARMM", 4),
        ("Cebu", 5),
        ("Region I", 7),
        ("IV-B", 8),
        ("Region IV-A", 9),
        ("NCR Second District", 0),
    ],
)
async def test_inflation_selects_the_intended_code(cpi_areas, area, index):
    labels = [
        "....NCR Second District",
        "PHILIPPINES",
        "..National Capital Region (NCR)",
        "..Cordillera Administrative Region",
        "..Bangsamoro Autonomous Region in Muslim Mindanao",
        "....Cebu",
        "....Cebu City",
        "..Region I (Ilocos Region)",
        "..MIMAROPA Region",
        "..Region IV-A (CALABARZON)",
    ]
    selected = cpi_areas(labels)
    out = await psa_module.get_inflation_stats(area)
    assert out["data_status"] == "success"
    assert out["area"] == labels[index].strip(" .")
    assert out["headline_inflation_pct"] == (0.0 if index == 0 else -1.5)
    assert out["reference_period"] == "2026 Jan"
    assert await psa_module.get_inflation_stats(area) == out
    assert selected == [str(index)]


@pytest.mark.parametrize("codes", [["0"], ["0", "0"]])
async def test_inflation_malformed_geography_is_an_upstream_failure(cpi_areas, codes):
    selected = cpi_areas(["PHILIPPINES", "Cebu"], codes)
    out = await psa_module.get_inflation_stats("Cebu")
    assert out["data_status"] == "unavailable"
    assert out["upstream_error"] is True
    assert not selected
    assert not CACHES["psa_prices"]


async def test_inflation_national_zero_through_mcp(cpi_areas):
    from fastmcp import Client

    from ph_civic_data_mcp.server import mcp

    selected = cpi_areas(["PHILIPPINES", "..National Capital Region (NCR)"])
    async with Client(mcp) as client:
        result = await client.call_tool("get_inflation_stats", {})
    assert result.structured_content["headline_inflation_pct"] == 0.0
    assert result.structured_content["area"] == "PHILIPPINES"
    assert selected == ["0"]


@pytest.mark.parametrize("area", ["", "  "])
async def test_inflation_empty_area_is_invalid_before_discovery(monkeypatch, area):
    async def unexpected(*args):
        pytest.fail("blank input should not query PSA")

    monkeypatch.setattr(psa_module, "_pick_latest_table", unexpected)
    out = await psa_module.get_inflation_stats(area)
    assert out["data_status"] == "invalid_request"
    assert out["validation_error"] and not out["upstream_error"]


@pytest.mark.parametrize(
    "area,labels",
    [
        ("IV-A", ["....Laguna (CALABARZON)"]),
        ("Region IV-B", ["....Palawan (MIMAROPA)"]),
        ("CALABARZON", ["....Laguna, Region IV-A (CALABARZON)"]),
        ("Region XI", ["....Davao del Sur, Region XI"]),
        ("NCR", ["NCR", "..National Capital Region (NCR)"]),
        ("CAR", ["..Cordillera Administrative Region", "CAR"]),
        ("BARMM", ["BARMM", "..Bangsamoro Autonomous Region in Muslim Mindanao (BARMM)"]),
        ("IV-A", ["IV-A", "..Region IV-A (CALABARZON)"]),
        ("MIMAROPA Region", ["..Region IV-B (MIMAROPA)", "MIMAROPA Region"]),
        ("Region I", ["Region I", "..Region I (Ilocos Region)"]),
    ],
)
async def test_inflation_region_alias_requires_one_region(cpi_areas, area, labels):
    selected = cpi_areas(labels)
    out = await psa_module.get_inflation_stats(area)
    assert out["data_status"] == "invalid_request"
    assert out["headline_inflation_pct"] is None
    assert not selected


@pytest.mark.parametrize(
    "area,label",
    [
        ("Region NCR", "National Capital Region (NCR)"),
        ("NIR", "Negros Island Region (NIR)"),
        ("Region CAR", "Cordillera Administrative Region (CAR)"),
        ("Region BARMM", "Bangsamoro Autonomous Region in Muslim Mindanao (BARMM)"),
        ("Region IV-B", "MIMAROPA Region"),
        ("IV-A", "Region IV-A (CALABARZON)"),
        ("Region VIII", "Region VIII (Eastern Visayas)"),
    ],
)
async def test_inflation_region_alias_skips_subordinates(cpi_areas, area, label):
    selected = cpi_areas(["....District in " + label, ".." + label])
    out = await psa_module.get_inflation_stats(area)
    assert out["area"] == label
    assert selected == ["1"]


@pytest.fixture
def family_measures(monkeypatch):
    from copy import deepcopy
    from unittest.mock import AsyncMock

    tables = {}
    selections = []
    for kind, template in [
        ("poverty", POVERTY_SUCCESS_META),
        ("subsistence", SUBSISTENCE_SUCCESS_META),
    ]:
        meta = deepcopy(template)
        measure = meta["variables"][1]
        label = measure["valueTexts"][0]
        measure.update(
            values=["precision", "population", "family"],
            valueTexts=[
                f"Standard Error of {label}",
                f"{kind.title()} Incidence among Population (%)",
                label + " (%)",
            ],
        )
        tables[kind] = measure
        monkeypatch.setattr(
            psa_module,
            f"_discover_{kind}_table",
            AsyncMock(return_value=(f"https://example.test/{kind}.px", meta)),
        )

    async def post(url, query):
        item = next(q for q in query["query"] if q["code"] == "Incidence")
        (code,) = item["selection"]["values"]
        selections.append(code)
        value = {"precision": "1.2", "population": "20", "family": "0"}[code]
        return {"data": [{"values": [value]}]}

    monkeypatch.setattr(psa_module, "_post_json_or_raise", post)
    monkeypatch.setitem(CACHES, "psa_poverty", {})
    return tables, selections


async def test_family_measure_precision_first_through_mcp(family_measures):
    from fastmcp import Client

    from ph_civic_data_mcp.server import mcp

    _, selections = family_measures
    async with Client(mcp) as client:
        result = await client.call_tool("get_poverty_stats", {})
    out = result.structured_content
    assert out["poverty_incidence_pct"] == 0.0
    assert out["subsistence_incidence_pct"] == 0.0
    assert out["reference_year"] == 2023
    assert out["region"] == "Philippines"
    assert out["source_table"] == "https://example.test/poverty.px"
    assert out["data_status"] == "success"
    assert selections == ["family", "family"]


@pytest.mark.parametrize("kind", ["poverty", "subsistence"])
@pytest.mark.parametrize(
    "case", ["missing", "duplicate", "shared_code", "misaligned", "wrong_unit", "malformed_labels"]
)
async def test_family_measure_no_substitution(family_measures, kind, case):
    tables, selections = family_measures
    codes = tables[kind]["values"]
    labels = tables[kind]["valueTexts"]
    if case == "missing":
        labels[-1] = f"{kind.title()} Incidence among Households"
    elif case == "duplicate":
        labels[0] = f" {kind.upper()}  Incidence among Families "
    elif case == "shared_code":
        codes[1] = codes[-1]
    elif case == "misaligned":
        labels.pop(0)
    elif case == "malformed_labels":
        tables[kind]["valueTexts"] = 1
    else:
        labels[-1] = f"{kind.title()} Incidence among Families (in thousands)"
    out = await psa_module.get_poverty_stats()
    assert out["upstream_error"] is True
    assert out["caveats"]
    assert not CACHES["psa_poverty"]
    if kind == "poverty":
        assert out["data_status"] == "indeterminate"
        assert out["poverty_incidence_pct"] is None
        assert not selections
    else:
        assert out["data_status"] == "success"
        assert out["poverty_incidence_pct"] == 0.0
        assert out["subsistence_incidence_pct"] is None
        assert selections == ["family"]
