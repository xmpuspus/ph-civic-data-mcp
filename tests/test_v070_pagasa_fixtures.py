"""Offline fixtures for the PAGASA TenDay API path (_pagasa_api_forecast) and
the get_active_typhoons bulletin parser.

tests/test_v031_fixes.py and tests/test_v050_fixes.py already mock
get_weather_alerts and get_active_typhoons offline; tests/test_pagasa.py is
`live`-marked. The TenDay/get_weather_forecast path itself had no offline
coverage before v0.7.0.

Covers: a real 0mm rainfall reading surviving as 0 (not falling through to
'precip'), a bare list of non-dict items not crashing the parser, a real
success, an upstream failure with fallback, a schema-drift 'days' field, and
an unrecognized bulletin page that must not be read as "no active typhoons".
"""

from __future__ import annotations

import os
from datetime import datetime, timezone

import httpx
import pytest

from ph_civic_data_mcp.sources import pagasa as pagasa_module
from ph_civic_data_mcp.utils.cache import CACHES


def _json_response(method: str, url: str, payload: object) -> httpx.Response:
    return httpx.Response(200, json=payload, request=httpx.Request(method, url))


TOKEN = "test-token"


@pytest.fixture(autouse=True)
def _clear_state(monkeypatch):
    monkeypatch.setenv("PAGASA_API_TOKEN", TOKEN)
    for key in ("pagasa_forecast", "pagasa_typhoons", "pagasa_alerts"):
        CACHES[key].clear()
    yield
    for key in ("pagasa_forecast", "pagasa_typhoons", "pagasa_alerts"):
        CACHES[key].clear()


@pytest.mark.asyncio
async def test_a_real_zero_rainfall_reading_survives_as_zero(monkeypatch):
    """`rainfall or precip` treated a real 0mm day as missing and fell to precip."""
    payload = {
        "days": [
            {"date": "2026-08-13", "rainfall": 0, "precip": 12.5, "min_temp": 24, "max_temp": 31}
        ]
    }

    async def _fake(client, method, url, **kwargs):
        return _json_response(method, url, payload)

    monkeypatch.setattr(pagasa_module, "fetch_with_retry", _fake)

    result = await pagasa_module._pagasa_api_forecast("Manila", 1, TOKEN)
    assert result is not None
    assert result["days"][0]["rainfall_mm"] == 0, "a real 0mm reading must not become 12.5"


@pytest.mark.asyncio
async def test_a_real_zero_temperature_reading_survives_as_zero(monkeypatch):
    """Same falsy-zero bug as rainfall: `min_temp or tmin` dropped a real 0."""
    payload = {
        "days": [
            {
                "date": "2026-08-13",
                "rainfall": 1.0,
                "min_temp": 0,
                "tmin": 7,
                "max_temp": 0,
                "tmax": 15,
            }
        ]
    }

    async def _fake(client, method, url, **kwargs):
        return _json_response(method, url, payload)

    monkeypatch.setattr(pagasa_module, "fetch_with_retry", _fake)

    result = await pagasa_module._pagasa_api_forecast("Mount Pulag", 1, TOKEN)
    assert result is not None
    day = result["days"][0]
    assert day["temp_min_c"] == 0, "a real 0 degree low must not become 7"
    assert day["temp_max_c"] == 0, "a real 0 degree high must not become 15"


@pytest.mark.asyncio
async def test_a_missing_rainfall_key_falls_back_to_precip(monkeypatch):
    payload = {"days": [{"date": "2026-08-13", "precip": 9.0, "min_temp": 24, "max_temp": 31}]}

    async def _fake(client, method, url, **kwargs):
        return _json_response(method, url, payload)

    monkeypatch.setattr(pagasa_module, "fetch_with_retry", _fake)

    result = await pagasa_module._pagasa_api_forecast("Manila", 1, TOKEN)
    assert result["days"][0]["rainfall_mm"] == pytest.approx(9.0)


@pytest.mark.asyncio
async def test_a_bare_list_of_non_dict_items_does_not_crash(monkeypatch):
    """Schema drift: PAGASA sends a list of strings instead of the documented object."""

    async def _fake(client, method, url, **kwargs):
        return _json_response(method, url, ["error", "come back later", None])

    monkeypatch.setattr(pagasa_module, "fetch_with_retry", _fake)

    result = await pagasa_module._pagasa_api_forecast("Manila", 3, TOKEN)
    assert result is None, "an unparseable body must fall back, never crash"


@pytest.mark.asyncio
async def test_a_days_list_of_non_dict_entries_does_not_crash(monkeypatch):
    """Schema drift one level down: 'days' itself holds non-dict rows."""
    payload = {"days": ["not-a-day", None, {"date": "2026-08-13", "rainfall": 4}]}

    async def _fake(client, method, url, **kwargs):
        return _json_response(method, url, payload)

    monkeypatch.setattr(pagasa_module, "fetch_with_retry", _fake)

    result = await pagasa_module._pagasa_api_forecast("Manila", 3, TOKEN)
    assert result is not None
    assert len(result["days"]) == 1
    assert result["days"][0]["rainfall_mm"] == pytest.approx(4.0)


@pytest.mark.asyncio
async def test_a_real_success_response_is_cached_by_get_weather_forecast(monkeypatch):
    payload = {
        "municipality": "Manila",
        "days": [
            {"date": "2026-08-13", "rainfall": 2.0, "min_temp": 24, "max_temp": 31},
            {"date": "2026-08-14", "rainfall": 0, "min_temp": 23, "max_temp": 30},
        ],
    }
    calls = {"n": 0}

    async def _fake(client, method, url, **kwargs):
        calls["n"] += 1
        return _json_response(method, url, payload)

    monkeypatch.setattr(pagasa_module, "fetch_with_retry", _fake)

    first = await pagasa_module.get_weather_forecast("Manila", days=2)
    assert first["data_source"] == "pagasa_api"
    assert len(first["days"]) == 2
    assert first["days"][1]["rainfall_mm"] == 0

    before = calls["n"]
    again = await pagasa_module.get_weather_forecast("Manila", days=2)
    assert again == first
    assert calls["n"] == before, "second call must be served from cache"


@pytest.mark.asyncio
async def test_a_tenday_outage_falls_back_to_open_meteo(monkeypatch):
    async def _fake(client, method, url, **kwargs):
        if "tenday" in url:
            raise httpx.ConnectError("tenday down")
        return _json_response(
            method,
            url,
            {
                "daily": {
                    "time": ["2026-08-13"],
                    "temperature_2m_max": [31.0],
                    "temperature_2m_min": [24.0],
                    "precipitation_sum": [0.0],
                    "windspeed_10m_max": [10.0],
                    "winddirection_10m_dominant": [90.0],
                    "weathercode": [1],
                }
            },
        )

    monkeypatch.setattr(pagasa_module, "fetch_with_retry", _fake)

    result = await pagasa_module.get_weather_forecast("Manila", days=1)
    assert result["data_source"] == "open_meteo"
    assert not result.get("upstream_error")
    assert len(result["days"]) == 1


def _html_response(method: str, url: str, text: str) -> httpx.Response:
    return httpx.Response(200, text=text, request=httpx.Request(method, url))


@pytest.mark.asyncio
async def test_an_unrecognized_bulletin_page_is_indeterminate_not_cached_empty(monkeypatch):
    """Neither the 'no active cyclone' marker nor a cyclone name matches, so
    this must not be read as, and cached as, 'no active typhoons'."""
    CACHES["pagasa_typhoons"].clear()

    async def _fake(client, method, url, **kwargs):
        return _html_response(
            method, url, "<html><body>Typhoon bulletin format changed</body></html>"
        )

    monkeypatch.setattr(pagasa_module, "fetch_with_retry", _fake)

    result = await pagasa_module.get_active_typhoons()
    assert isinstance(result, dict)
    assert result["upstream_error"] is True
    assert result["data_status"] == "indeterminate"
    assert any("not recognized" in c for c in result["caveats"]), result["caveats"]
    assert len(CACHES["pagasa_typhoons"]) == 0


@pytest.mark.asyncio
async def test_the_explicit_no_active_marker_still_returns_and_caches_empty(monkeypatch):
    """The confirmed 'no active cyclone' state must keep returning a bare []."""
    CACHES["pagasa_typhoons"].clear()

    async def _fake(client, method, url, **kwargs):
        return _html_response(
            method,
            url,
            '<div class="tropical-cyclone-weather-bulletin-page"><div class="article-content">'
            '<div class="panel-body"><h3>No Active Tropical Cyclone within the Philippine Area '
            "of Responsibility</h3></div></div></div>",
        )

    monkeypatch.setattr(pagasa_module, "fetch_with_retry", _fake)

    result = await pagasa_module.get_active_typhoons()
    assert result == []
    assert len(CACHES["pagasa_typhoons"]) == 1


@pytest.mark.asyncio
async def test_open_meteo_empty_daily_time_is_indeterminate_not_cached(monkeypatch):
    """A 200 with daily.time: [] must not become a clean days: [] success.

    days is always 1-10, so an empty daily.time array is malformed upstream
    data, not a real zero-day forecast.
    """

    async def _fake(client, method, url, **kwargs):
        if "tenday" in url:
            raise httpx.ConnectError("tenday down")
        return _json_response(method, url, {"daily": {"time": []}})

    monkeypatch.setattr(pagasa_module, "fetch_with_retry", _fake)

    result = await pagasa_module.get_weather_forecast("Manila", days=1)
    assert result["upstream_error"] is True
    assert result["data_status"] == "indeterminate"
    assert len(CACHES["pagasa_forecast"]) == 0


@pytest.mark.asyncio
async def test_an_unrecognized_alerts_page_is_indeterminate_not_cached_empty(monkeypatch):
    """Neither the 'no active warnings' marker nor a recognized shape
    matches, so this must not be read as, and cached as, 'no active
    warnings'."""
    CACHES["pagasa_alerts"].clear()

    async def _fake(client, method, url, **kwargs):
        return _html_response(
            method,
            url,
            "<html><body><section>Heavy Rainfall Warning for NCR</section></body></html>",
        )

    monkeypatch.setattr(pagasa_module, "fetch_with_retry", _fake)

    async def _cap_unknown(now):
        return [], False

    monkeypatch.setattr(pagasa_module, "fetch_cap_alerts", _cap_unknown)
    result = await pagasa_module.get_weather_alerts()
    assert isinstance(result, dict)
    assert result["upstream_error"] is True
    assert result["data_status"] == "indeterminate"
    assert len(CACHES["pagasa_alerts"]) == 0


@pytest.mark.asyncio
async def test_the_explicit_no_active_warnings_marker_still_returns_and_caches_empty(monkeypatch):
    """The confirmed 'no active warnings' state must keep returning a bare []."""
    CACHES["pagasa_alerts"].clear()

    async def _fake(client, method, url, **kwargs):
        return _html_response(
            method,
            url,
            '<div class="active-alerts">'
            '<div class="no-active-warnings">No Active Warnings</div></div>',
        )

    monkeypatch.setattr(pagasa_module, "fetch_with_retry", _fake)

    result = await pagasa_module.get_weather_alerts()
    assert result == []
    assert len(CACHES["pagasa_alerts"]) == 1


@pytest.mark.asyncio
async def test_open_meteo_scalar_daily_time_is_indeterminate_not_cached(monkeypatch):
    """A 200 with daily.time as a bare string must not iterate character by
    character into a garbage days list. It must take the same malformed
    path as a missing or empty daily.time list."""

    async def _fake(client, method, url, **kwargs):
        if "tenday" in url:
            raise httpx.ConnectError("tenday down")
        return _json_response(method, url, {"daily": {"time": "2026-09-04"}})

    monkeypatch.setattr(pagasa_module, "fetch_with_retry", _fake)

    result = await pagasa_module.get_weather_forecast("Manila", days=1)
    assert result["upstream_error"] is True
    assert result["data_status"] == "indeterminate"
    assert len(CACHES["pagasa_forecast"]) == 0


@pytest.mark.asyncio
async def test_tenday_non_json_body_falls_back_to_open_meteo(monkeypatch):
    """A 200 whose body is not JSON must fall back like a fetch failure,
    never raise JSONDecodeError out of the tool."""

    async def _fake(client, method, url, **kwargs):
        if "tenday" in url:
            return httpx.Response(200, text="not-json", request=httpx.Request(method, url))
        return _json_response(
            method,
            url,
            {
                "daily": {
                    "time": ["2026-09-04"],
                    "temperature_2m_max": [31.0],
                    "temperature_2m_min": [24.0],
                    "precipitation_sum": [0.0],
                    "windspeed_10m_max": [10.0],
                    "winddirection_10m_dominant": [90.0],
                    "weathercode": [1],
                }
            },
        )

    monkeypatch.setattr(pagasa_module, "fetch_with_retry", _fake)

    result = await pagasa_module.get_weather_forecast("Manila", days=1)
    assert result["data_source"] == "open_meteo"
    assert not result.get("upstream_error")
    assert len(result["days"]) == 1


@pytest.mark.asyncio
async def test_both_sources_down_is_reported_and_not_cached(monkeypatch):
    os.environ.pop("PAGASA_API_TOKEN", None)

    async def _boom(client, method, url, **kwargs):
        raise httpx.ConnectError("everything is down")

    monkeypatch.setattr(pagasa_module, "fetch_with_retry", _boom)

    result = await pagasa_module.get_weather_forecast("Manila", days=1)
    assert result["upstream_error"] is True
    assert any("ConnectError" in c for c in result["caveats"]), result["caveats"]
    assert len(CACHES["pagasa_forecast"]) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("status_line, decided", [("", True), ("Final bulletin", False)])
async def test_current_cyclone_reads_true_local_time_and_evidence(
    monkeypatch, status_line, decided
):
    now = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(pagasa_module, "_now", lambda: now)
    html = """
    <div class="tropical-cyclone-weather-bulletin-page"><div class="article-content">
    <div class="panel-body">
    <h3>Tropical Cyclone Bulletin Nr. 4</h3><h4>Tropical Storm Sample</h4>
    <p>Issued at 7:00 PM 15 December 2026</p>
    <p>Valid for broadcast until 11:00 PM 15 December 2026</p>
    <p>Maximum sustained winds of 90 km/h</p><p>Inside the PAR</p>
    <p>TCWS No. 1: Batanes, Ilocos Norte</p>
    <p>No wind signal higher than Signal No. 1 is expected.</p>
    <a href="https://pubfiles.pagasa.dost.gov.ph/sample.pdf">Bulletin PDF</a>
    <p>{status}</p></div></div></div>
    """.format(status=status_line)

    async def _fake(client, method, url, **kwargs):
        return _html_response(method, url, html)

    monkeypatch.setattr(pagasa_module, "fetch_with_retry", _fake)
    result = await pagasa_module.get_active_typhoons()
    if decided:
        assert result[0]["bulletin_datetime"] == "2026-12-15T19:00:00+08:00"
        assert result[0]["valid_until"] == "2026-12-15T23:00:00+08:00"
        assert result[0]["signal_numbers"] == {"Batanes": 1, "Ilocos Norte": 1}
        assert result[0]["source_url"] == "https://pubfiles.pagasa.dost.gov.ph/sample.pdf"
        monkeypatch.setattr(pagasa_module, "_now", lambda: now.replace(hour=16))
        result = await pagasa_module.get_active_typhoons()
    assert result["data_status"] == "indeterminate"
    assert not CACHES["pagasa_typhoons"]


@pytest.mark.asyncio
async def test_non_date_open_meteo_rows_do_not_cache_a_zero_day_forecast(monkeypatch):
    monkeypatch.delenv("PAGASA_API_TOKEN")

    async def _fake(client, method, url, **kwargs):
        return _json_response(
            method, url, {"daily": {"time": [None], "temperature_2m_max": [33.0]}}
        )

    monkeypatch.setattr(pagasa_module, "fetch_with_retry", _fake)
    result = await pagasa_module.get_weather_forecast("Manila", days=1)
    assert result["data_status"] == "indeterminate"
    assert len(CACHES["pagasa_forecast"]) == 0


async def test_province_and_municipality_forecasts_require_provider_identity(monkeypatch):
    calls = []
    body = {"province": "Bataan", "days": [{"date": "2026-08-13", "rainfall": 3}]}

    async def fetch(client, method, url, **kwargs):
        calls.append(kwargs["params"])
        return _json_response(method, url, body)

    monkeypatch.setattr(pagasa_module, "fetch_with_retry", fetch)
    result = await pagasa_module.get_weather_forecast("Bataan")
    assert calls == [{"province": "Bataan"}]
    assert result["data_source"] == "pagasa_api" and len(result["days"]) == 1
    body.update(province="Laguna", municipality="Calamba")
    result = await pagasa_module.get_weather_forecast("Municipality of Calamba")
    assert result["days"] == [] and result["data_status"] == "indeterminate"
    assert calls[1:] == [{"municipality": "Municipality of Calamba"}]
    body.update(province="Misamis Occidental")
    result = await pagasa_module.get_weather_forecast("Municipality of Calamba")
    assert result["data_source"] == "pagasa_api" and len(result["days"]) == 1


async def test_weather_timestamp_point_and_missing_measurements(monkeypatch):
    async def point(client, method, url, **kwargs):
        return _json_response(
            method,
            url,
            {
                "daily": {
                    "time": ["2026-09-05", "2026-09-06"],
                    "temperature_2m_min": ["NaN", 29],
                    "precipitation_sum": [0, 9],
                    "windspeed_10m_max": "bad",
                }
            },
        )

    monkeypatch.setattr(pagasa_module, "fetch_with_retry", point)
    result = await pagasa_module.get_weather_forecast("Station", 1, latitude=12.4, longitude=121.9)
    assert len(result["days"]) == 1 and result["forecast_issued"] is None
    assert result["days"][0]["temp_min_c"] is None and result["days"][0]["wind_speed_kph"] is None
    assert result["source_url"].startswith("https://api.open-meteo.com")
    assert result["longitude"] == pytest.approx(121.9)

    async def token(client, method, url, **kwargs):
        return _json_response(
            method,
            url,
            [
                {
                    "municipality": "Manila",
                    "issued_at": "2026-09-05T01:00:00+08:00",
                    "days": [
                        {"date": "2026-09-05", "rainfall": "NaN"},
                        {"date": "2026-09-06", "rainfall": 0},
                    ],
                }
            ],
        )

    monkeypatch.setattr(pagasa_module, "fetch_with_retry", token)
    result = await pagasa_module.get_weather_forecast("Manila", 2)
    assert result["forecast_issued"] and len(result["days"]) == 1
    assert result["days"][0]["rainfall_mm"] == 0
    assert result["source_url"].startswith("https://tenday.pagasa.dost.gov.ph")


async def test_tenday_requires_agreement_of_all_supplied_identifiers(monkeypatch):
    place = await pagasa_module.exact_place("Municipality of Calamba")
    row = {"municipality": "Calamba", "province": "Misamis Occidental"}
    assert not await pagasa_module._tenday_matches(dict(row, city="Calamba"), place)
    for key, other in (("psgc_code", "psgc"), ("psgc", "psgc_code")):
        for value in ("0403405000", False, ""):
            codes = {key: place["psgc_10digit_code"], other: value}
            assert not await pagasa_module._tenday_matches({**row, **codes}, place)

    async def fetch(client, method, url, **kwargs):
        return _json_response(method, url, row)

    monkeypatch.setattr(pagasa_module, "fetch_with_retry", fetch)
    for field in ("rainfall", "tmin", "tmax", "wind_speed"):
        row["days"] = [{"date": "2026-12-03", field: True}]
        assert await pagasa_module._pagasa_api_forecast("Calamba", 1, TOKEN, place=place) is None


@pytest.mark.parametrize("location", ["Calamba, Misamis Occidental", "1004204000"])
async def test_tenday_uses_resolved_name_and_checks_provider_identity(monkeypatch, location):
    body = {
        "municipality": "Calamba",
        "province": "Laguna",
        "days": [{"date": "2026-12-15", "rainfall": 3}],
    }

    async def fetch(client, method, url, **kwargs):
        assert url.startswith(pagasa_module.PAGASA_API_BASE)
        assert kwargs["params"] == {"municipality": "Calamba"}
        return _json_response(method, url, body)

    monkeypatch.setattr(pagasa_module, "fetch_with_retry", fetch)
    result = await pagasa_module.get_weather_forecast(location)
    assert result["data_status"] == "indeterminate"
    assert not CACHES["pagasa_forecast"]
    body["province"] = "Misamis Occidental"
    result = await pagasa_module.get_weather_forecast(location)
    assert result["data_source"] == "pagasa_api"
    assert result["location"] == location and len(result["days"]) == 1


async def test_tenday_transport_error_without_model_point_is_unavailable(monkeypatch):
    async def fetch(client, method, url, **kwargs):
        assert url.startswith(pagasa_module.PAGASA_API_BASE)
        raise httpx.ConnectError("fixture connection error")

    monkeypatch.setattr(pagasa_module, "fetch_with_retry", fetch)
    result = await pagasa_module.get_weather_forecast("Bataan")
    assert result["data_status"] == "unavailable"
    assert result["days"] == []
    assert "ConnectError" in result["caveats"][0]
    assert not CACHES["pagasa_forecast"]


@pytest.mark.parametrize("location", ["Parañaque", "1381000000", "Paranaque"])
async def test_forecast_point_matches_official_accented_name_and_code(monkeypatch, location):
    monkeypatch.delenv("PAGASA_API_TOKEN")

    async def fetch(client, method, url, **kwargs):
        assert url.startswith(pagasa_module.OPEN_METEO_BASE)
        assert kwargs["params"]["latitude"] == pytest.approx(14.4793)
        assert kwargs["params"]["longitude"] == pytest.approx(121.0198)
        return _json_response(
            method, url, {"daily": {"time": ["2026-12-15"], "precipitation_sum": [0]}}
        )

    monkeypatch.setattr(pagasa_module, "fetch_with_retry", fetch)
    result = await pagasa_module.get_weather_forecast(location)
    assert result["data_source"] == "open_meteo"
    assert result["location"] == location


@pytest.mark.parametrize("second_card", [False, True])
async def test_qualified_cyclone_area_and_partial_bulletin_coverage(monkeypatch, second_card):
    now = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(pagasa_module, "_now", lambda: now)
    cards = """
    <div class="panel-body">
    <h3>Tropical Cyclone Bulletin Nr. 4</h3><h4>Tropical Storm Sample</h4>
    <p>Issued at 7:00 PM 15 December 2026</p>
    <p>Valid until 11:00 PM 15 December 2026</p>
    <p>TCWS No. 1: <strong>Batanes,</strong> except Basco and Itbayat</p>
    <p>TCWS No. 2: Ilocos Norte</p></div>
    """
    if second_card:
        cards += """
        <div class="panel-body">
        <h3>Tropical Cyclone Bulletin Nr. 5</h3><h4>Tropical Storm Other</h4>
        <p>Issued at 7:00 PM 15 December 2026</p>
        <p>Valid until an unreadable date</p></div>
        """

    async def fetch(client, method, url, **kwargs):
        html = (
            '<div class="tropical-cyclone-weather-bulletin-page">'
            f'<div class="article-content">{cards}</div></div>'
        )
        return _html_response(method, url, html)

    monkeypatch.setattr(pagasa_module, "fetch_with_retry", fetch)
    result = await pagasa_module.get_active_typhoons()
    if second_card:
        assert result["data_status"] == "indeterminate"
        assert not CACHES["pagasa_typhoons"]
        result = result["results"]
    else:
        assert CACHES["pagasa_typhoons"]
    assert len(result) == 1
    assert result[0]["signal_numbers"] == {"Ilocos Norte": 2}
