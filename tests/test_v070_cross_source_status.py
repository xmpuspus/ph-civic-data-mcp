"""Offline tests for assess_area_risk's top-level failure status (v0.7.0).

Codex cross-model finding: `_unwrap_list` turns a failed child envelope into
an empty list, so a downed PHIVOLCS or PAGASA sub-call used to read as a
clean "Low" risk answer, with no data_status or upstream_error at the top
level to say otherwise. The fix adds blocks, data_status, and upstream_error,
and nulls earthquake_risk_level when the earthquake or volcano data failed.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest

from ph_civic_data_mcp.sources import cross_source as cs

DOWN_CAVEAT = "down"
NOW = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _resolve_manila(monkeypatch):
    monkeypatch.setattr(cs, "_now", lambda: NOW)
    monkeypatch.setattr(
        cs,
        "resolve_ph_location",
        AsyncMock(
            return_value={
                "matched": True,
                "psgc_code": "1380600000",
                "name": "City of Manila",
                "level": "city",
            }
        ),
    )
    monkeypatch.setattr(cs, "get_location_hierarchy", AsyncMock(return_value={"chain": []}))


def _feed():
    return [
        {
            "datetime_pst": "2026-11-01T01:00:00+08:00",
            "latitude": 7.9,
            "longitude": 122.0,
            "magnitude": 3.2,
            "location": "Mindanao",
            "bulletin_url": None,
        },
        {
            "datetime_pst": "2026-12-15 19:55:00",
            "latitude": 14.6,
            "longitude": 121.0,
            "magnitude": 2.2,
            "location": "Near Manila",
            "bulletin_url": "https://earthquake.phivolcs.dost.gov.ph/",
        },
    ]


async def _quake_failure():
    raise RuntimeError(DOWN_CAVEAT)


def _down(**_):
    async def _call(*args, **kwargs):
        return {"results": [], "upstream_error": True, "caveats": [DOWN_CAVEAT]}

    return _call


def _empty(**_):
    async def _call(*args, **kwargs):
        return []

    return _call


@pytest.mark.asyncio
async def test_all_four_children_down_gives_unavailable_and_null_risk(monkeypatch):
    monkeypatch.setattr(cs, "_fetch_earthquake_list", _quake_failure)
    monkeypatch.setattr(cs, "get_active_typhoons", _down())
    monkeypatch.setattr(cs, "get_weather_alerts", _down())
    monkeypatch.setattr(cs, "get_volcano_status", _down())

    result = await cs.assess_area_risk("Manila")

    assert result["data_status"] == "unavailable"
    assert result["upstream_error"] is True
    assert result["earthquake_risk_level"] is None
    assert result["blocks"] == {
        "earthquakes": "unavailable",
        "typhoons": "unavailable",
        "alerts": "unavailable",
        "volcanoes": "unavailable",
    }
    assert len(result["caveats"]) == 4
    assert any("PHIVOLCS earthquake query failed" in c for c in result["caveats"])
    assert any(DOWN_CAVEAT in c for c in result["caveats"])


@pytest.mark.asyncio
async def test_one_degraded_volcano_entry_gives_indeterminate_not_success(monkeypatch):
    """get_volcano_status returns a list on success, but one entry inside it
    can still carry upstream_error true when only its own bulletin fetch
    failed. That entry must not read as a clean volcano block.
    """
    monkeypatch.setattr(cs, "_fetch_earthquake_list", AsyncMock(return_value=_feed()))
    monkeypatch.setattr(cs, "get_active_typhoons", _empty())
    monkeypatch.setattr(cs, "get_weather_alerts", _empty())

    async def _degraded_volcano(*args, **kwargs):
        return [
            {
                "name": "Mayon",
                "alert_level": None,
                "upstream_error": True,
                "caveats": ["PHIVOLCS down"],
            }
        ]

    monkeypatch.setattr(cs, "get_volcano_status", _degraded_volcano)

    result = await cs.assess_area_risk("Manila")

    assert result["data_status"] == "indeterminate"
    assert result["upstream_error"] is True
    assert result["blocks"]["volcanoes"] == "indeterminate"
    assert "PHIVOLCS down" in result["caveats"]


@pytest.mark.asyncio
async def test_a_none_child_is_a_failure_not_a_clean_empty_list(monkeypatch):
    """Codex cross-model finding: a child returning None (a wrong type, not a
    list or a dict) fell through `result or []` as a clean empty list, so a
    broken PHIVOLCS call read as a "Low" risk with no caveat."""

    async def _none(*args, **kwargs):
        return None

    monkeypatch.setattr(cs, "_fetch_earthquake_list", _none)
    monkeypatch.setattr(cs, "get_active_typhoons", _empty())
    monkeypatch.setattr(cs, "get_weather_alerts", _empty())
    monkeypatch.setattr(cs, "get_volcano_status", _empty())

    result = await cs.assess_area_risk("Manila")

    assert result["data_status"] in ("indeterminate", "unavailable")
    assert result["upstream_error"] is True
    assert result["earthquake_risk_level"] is None
    assert result["blocks"]["earthquakes"] == "unavailable"
    assert any("PHIVOLCS earthquake query" in c for c in result["caveats"])


@pytest.mark.asyncio
async def test_typhoon_outage_preserves_the_observed_earthquake_activity(monkeypatch):
    monkeypatch.setattr(cs, "_fetch_earthquake_list", AsyncMock(return_value=_feed()))
    monkeypatch.setattr(cs, "get_active_typhoons", _down())
    monkeypatch.setattr(cs, "get_weather_alerts", _empty())
    monkeypatch.setattr(cs, "get_volcano_status", _empty())

    result = await cs.assess_area_risk("Manila")

    assert result["data_status"] == "indeterminate"
    assert result["upstream_error"] is True
    assert result["earthquake_risk_level"] is None
    assert result["recent_earthquakes_30d"] == 1
    assert result["earthquake_activity"]["event_sample"][0]["datetime_pst"].endswith("+08:00")
    assert result["typhoon_signal_active"] is None
    assert result["blocks"] == {
        "earthquakes": "success",
        "typhoons": "unavailable",
        "alerts": "success",
        "volcanoes": "success",
    }
    assert any(DOWN_CAVEAT in caveat for caveat in result["caveats"])


@pytest.mark.asyncio
async def test_unresolved_location_never_queries_hazards(monkeypatch):
    monkeypatch.setattr(cs, "resolve_ph_location", AsyncMock(return_value={"matched": False}))
    cyclone = AsyncMock(return_value=[])
    monkeypatch.setattr(cs, "get_active_typhoons", cyclone)
    result = await cs.assess_area_risk("Wakanda")
    assert result["data_status"] == "empty"
    assert result["earthquake_risk_level"] is None
    assert result["typhoon_signal_active"] is None
    cyclone.assert_not_awaited()


@pytest.mark.asyncio
async def test_partial_feed_keeps_usable_events_without_claiming_thirty_days(monkeypatch):
    monkeypatch.setattr(cs, "_fetch_earthquake_list", AsyncMock(return_value=_feed()[1:]))
    monkeypatch.setattr(cs, "get_active_typhoons", _empty())
    monkeypatch.setattr(cs, "get_weather_alerts", _empty())
    monkeypatch.setattr(cs, "get_volcano_status", _empty())
    result = await cs.assess_area_risk("Manila", center_lat=14.6, center_lon=121.0, radius_km=5)
    assert result["recent_earthquakes_30d"] is None
    assert result["max_magnitude_30d"] is None
    assert result["earthquake_activity"]["has_full_30_day_window"] is False
    assert result["earthquake_activity"]["observed_event_count"] == 1
    assert result["earthquake_activity"]["event_sample"][0]["distance_km"] == 0


@pytest.mark.parametrize("age_days", [2, 60])
async def test_stale_feed_does_not_establish_thirty_day_totals(monkeypatch, age_days):
    row = {**_feed()[1], "datetime_pst": (NOW - timedelta(days=age_days)).isoformat()}
    monkeypatch.setattr(cs, "_fetch_earthquake_list", AsyncMock(return_value=[row]))
    monkeypatch.setattr(cs, "get_active_typhoons", _empty())
    monkeypatch.setattr(cs, "get_weather_alerts", _empty())
    monkeypatch.setattr(cs, "get_volcano_status", _empty())
    result = await cs.assess_area_risk("Manila", center_lat=14.6, center_lon=121.0)
    assert result["blocks"]["earthquakes"] == "indeterminate"
    assert result["recent_earthquakes_30d"] is None
    assert result["max_magnitude_30d"] is None
    assert result["earthquake_activity"]["has_full_30_day_window"] is False
    assert result["earthquake_activity"]["observed_event_count"] == int(age_days < 30)
    assert result["earthquake_activity"]["latest_event_in_feed"] == row["datetime_pst"]
    assert any("more than one day old" in caveat for caveat in result["caveats"])


@pytest.mark.parametrize(
    ("manila_codes", "expected"),
    [([], True), (["1380600000"], True), (["0200900000"], False)],
)
async def test_cap_matches_geocodes_and_names_within_each_area(
    monkeypatch,
    manila_codes,
    expected,
):
    alert = {
        "event": "Rainfall Warning",
        "issued_at": "2026-12-15T17:00:00+08:00",
        "expires_at": "2026-12-15T21:00:00+08:00",
        "areas": ["Batanes", "Manila City"],
        "psgc_codes": ["0200900000", *manila_codes],
        "affected_areas": [
            {"area_description": "Batanes", "psgc_codes": ["0200900000"]},
            {"area_description": "Manila City", "psgc_codes": manila_codes},
        ],
    }
    monkeypatch.setattr(cs, "_fetch_earthquake_list", AsyncMock(return_value=_feed()))
    monkeypatch.setattr(cs, "get_active_typhoons", _empty())
    monkeypatch.setattr(cs, "get_weather_alerts", AsyncMock(return_value=[alert]))
    monkeypatch.setattr(cs, "get_volcano_status", _empty())
    result = await cs.assess_area_risk("Manila")
    assert result["blocks"]["alerts"] == "success"
    assert result["active_alerts"] == ([alert] if expected else [])


async def test_partial_cyclone_feed_keeps_a_verified_local_signal(monkeypatch):
    cyclone = {
        "local_name": "Teststorm",
        "bulletin_datetime": "2026-12-15T17:00:00+08:00",
        "valid_until": "2026-12-15T21:00:00+08:00",
        "bulletin_url": "https://bagong.pagasa.dost.gov.ph/",
        "signal_numbers": {"Manila City": 1},
    }
    monkeypatch.setattr(cs, "_fetch_earthquake_list", AsyncMock(return_value=_feed()))
    monkeypatch.setattr(cs, "get_weather_alerts", _empty())
    monkeypatch.setattr(cs, "get_volcano_status", _empty())
    monkeypatch.setattr(
        cs,
        "get_active_typhoons",
        AsyncMock(
            return_value={
                "results": [cyclone],
                "data_status": "indeterminate",
                "caveats": ["One current cyclone bulletin was unreadable."],
            }
        ),
    )
    result = await cs.assess_area_risk("Manila")
    assert result["blocks"]["typhoons"] == result["data_status"] == "indeterminate"
    assert result["typhoon_signal_active"] is True
    assert result["active_typhoon_name"] == "Teststorm"
    assert any("bulletin was unreadable" in caveat for caveat in result["caveats"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "area,expires,expected",
    [
        ("Batanes", "2026-12-15T21:00:00+08:00", None),
        ("Manila City", "2026-12-15T21:00:00+08:00", True),
        ("Manila City", "2026-12-15T19:00:00+08:00", None),
        ("southern part of Manila City", "2026-12-15T21:00:00+08:00", None),
    ],
)
async def test_wind_signal_must_match_the_place_and_time(monkeypatch, area, expires, expected):
    monkeypatch.setattr(cs, "_fetch_earthquake_list", AsyncMock(return_value=_feed()))
    monkeypatch.setattr(cs, "get_weather_alerts", _empty())
    monkeypatch.setattr(cs, "get_volcano_status", _empty())
    monkeypatch.setattr(
        cs,
        "get_active_typhoons",
        AsyncMock(
            return_value=[
                {
                    "local_name": "Teststorm",
                    "bulletin_datetime": "2026-12-15T17:00:00+08:00",
                    "valid_until": expires,
                    "bulletin_url": "https://bagong.pagasa.dost.gov.ph/",
                    "signal_numbers": {area: 1},
                }
            ]
        ),
    )
    result = await cs.assess_area_risk("Manila")
    assert result["typhoon_signal_active"] is expected
    if expected:
        assert result["local_wind_signals"][0]["signal_number"] == 1
        assert result["active_typhoon_name"] == "Teststorm"
    else:
        assert result["active_typhoon_name"] is None


@pytest.mark.parametrize(
    "event", ["Tropical Cyclone Wind Signal No. 1", "Tropical Cyclone Wind  Signal No. 1", "TCWS1"]
)
async def test_unresolved_cap_signal_prevents_a_false_all_clear(monkeypatch, event):
    monkeypatch.setattr(cs, "_fetch_earthquake_list", AsyncMock(return_value=_feed()))
    monkeypatch.setattr(cs, "get_active_typhoons", _empty())
    monkeypatch.setattr(cs, "get_volcano_status", _empty())
    monkeypatch.setattr(
        cs,
        "get_weather_alerts",
        AsyncMock(
            return_value=[
                {
                    "issued_at": "2026-12-15T17:00:00+08:00",
                    "expires_at": "2026-12-15T21:00:00+08:00",
                    "event": event,
                    "areas": ["Caraga"],
                }
            ]
        ),
    )
    monkeypatch.setattr(
        cs,
        "resolve_ph_location",
        AsyncMock(
            return_value={
                "matched": True,
                "name": "Region XIII (Caraga)",
                "level": "region",
                "psgc_code": "1600000000",
            }
        ),
    )
    result = await cs.assess_area_risk("Caraga")
    assert result["typhoon_signal_active"] is None
    assert any("local scope" in c for c in result["caveats"])
    monkeypatch.setattr(cs, "get_weather_alerts", _empty())
    assert (await cs.assess_area_risk("Caraga"))["typhoon_signal_active"] is False
