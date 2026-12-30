"""Regression coverage for provider provenance and malformed observations."""

from datetime import datetime, timezone
from unittest.mock import AsyncMock

import httpx
import pytest

from ph_civic_data_mcp.sources import ibtracs, phivolcs
from ph_civic_data_mcp.utils.cache import CACHES

RETRIEVED = datetime(2026, 12, 30, 3, 30, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def clear_provider_caches():
    keys = ("ibtracs_tracks", "phivolcs_earthquakes", "phivolcs_bulletins")
    for key in keys:
        CACHES[key].clear()
    yield
    for key in keys:
        CACHES[key].clear()


def _row(*cells):
    return "<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>"


async def test_phivolcs_event_retains_bulletin_link_and_observation_time(monkeypatch):
    listing = phivolcs.PHIVOLCS_EQ_LIST_URL
    path = "2026_December/fixture.html"
    stamp = "28 December 2026 - 10:00 AM"
    rows = [
        _row("Date - Time", "Latitude", "Longitude", "Depth", "Magnitude", "Location"),
        _row(f'<a href="{path}">{stamp}</a>', "14.6", "121", "10", "4.5", "Near Manila"),
        _row(stamp, "99", "121", "10", "4.5", "Invalid latitude"),
        _row(stamp, "14.6", "121", "-10", "4.5", "Invalid depth"),
        _row(stamp, "14.6", "121", "10", "inf", "Invalid magnitude"),
        _row("not a date", "14.6", "121", "10", "4.5", "Invalid time"),
    ]
    listing_fetch = AsyncMock(
        return_value=httpx.Response(
            200,
            text="<table>" + "".join(rows) + "</table>",
            request=httpx.Request("GET", listing),
        )
    )
    monkeypatch.setattr(phivolcs, "fetch_with_retry", listing_fetch)
    monkeypatch.setattr(phivolcs, "_now", lambda: RETRIEVED)

    result = await phivolcs.get_latest_earthquakes()
    assert len(result) == 1
    event = result[0]
    event_time = datetime.fromisoformat(event["datetime_pst"])
    assert event_time.isoformat() == "2026-12-28T10:00:00+08:00"
    assert datetime.fromisoformat(event["data_retrieved_at"]) == RETRIEVED
    assert event["source_url"] == event["bulletin_url"] == listing + path
    assert event["feed_rows_incomplete"] is True
    assert not CACHES["phivolcs_earthquakes"]


async def test_phivolcs_bulletin_reports_supported_magnitude_and_publisher(monkeypatch):
    url = phivolcs.PHIVOLCS_EQ_LIST_URL + "2026_December/fixture.html"
    body = (
        "<p>Magnitude: Mw 4.5</p><p>Depth: 012 km</p><p>Location: Near Manila</p>"
        "<p>Date / Time: 28 December 2026 - 10:00 AM</p>"
    )
    fetch = AsyncMock(
        return_value=httpx.Response(200, text=body, request=httpx.Request("GET", url))
    )
    monkeypatch.setattr(phivolcs, "_fetch_phivolcs", fetch)
    monkeypatch.setattr(phivolcs, "_now", lambda: RETRIEVED)

    result = await phivolcs.get_earthquake_bulletin(url)
    assert result["magnitude"] == pytest.approx(4.5)
    assert result["depth_km"] == 12
    assert result["datetime_pst"] == "2026-12-28T10:00:00+08:00"
    assert result["source"] == "PHIVOLCS"
    assert result["source_url"] == url
    assert datetime.fromisoformat(result["data_retrieved_at"]) == RETRIEVED


async def test_phivolcs_archived_bulletin_preserves_empty_state(monkeypatch):
    url = phivolcs.PHIVOLCS_EQ_LIST_URL + "2026_December/archived.html"
    fetch = AsyncMock(return_value=httpx.Response(404, request=httpx.Request("GET", url)))
    monkeypatch.setattr(phivolcs, "_fetch_phivolcs", fetch)

    result = await phivolcs.get_earthquake_bulletin(url)
    assert result["data_status"] == "empty"
    assert result["upstream_error"] is False
    assert result["source_url"] == url
    assert await phivolcs.get_earthquake_bulletin(url) == result
    fetch.assert_awaited_once_with(url)


CSV_HEADER = (
    "sid,name,season,basin,iso_time,latitude,longitude,"
    "wmo_wind,wmo_pres,usa_wind,usa_pres,tokyo_wind,tokyo_pres"
)
CSV_UNITS = ",,,,,degrees_north,degrees_east,kt,mb,kt,mb,kt,mb"


async def test_ibtracs_historical_queries_keep_source_and_closest_sample_times(monkeypatch):
    body = "\n".join(
        [
            CSV_HEADER,
            CSV_UNITS,
            "A,STORMA,2024,WP,2024-03-01T12:00:00Z,12,122,inf,NAN,70,965,,",
            "A,STORMA,2024,WP,2024-03-01 06:00:00,11,121,65,970,,,,",
            "A,STORMA,2024.5,WP,2024-03-01T00:00:00Z,11,121,99,900,,,,",
            "A,STORMA,2024,WP,broken,11,121,99,900,,,,",
            "A,STORMA,2024,WP,2024-03-01T00:00:00Z,91,121,99,900,,,,",
            "B,STORMB,2025,WP,2025-01-01T06:00:00Z,12,122,60,980,,,,",
        ]
    )
    observed = []

    def handle(request):
        observed.append(request.url)
        return httpx.Response(200, text=body)

    monkeypatch.setattr(ibtracs, "_now", lambda: RETRIEVED)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        monkeypatch.setattr(ibtracs, "CLIENT", client)
        records = await ibtracs.get_historical_typhoons_ph(
            start_year=2024, center_lat=12, center_lon=122, radius_km=150
        )

    assert len(observed) == 1
    assert ibtracs.ERDDAP_SINCE1980_URL == str(observed[0]).split("?", 1)[0]
    historical_query = observed[0].query.decode()
    assert "season%3E=2024" in historical_query or "season>=2024" in historical_query
    assert "season%3C=2026" in historical_query or "season<=2026" in historical_query
    assert [item["sid"] for item in records] == ["B", "A"]
    for record in records:
        assert datetime.fromisoformat(record["data_retrieved_at"]) == RETRIEVED
        assert httpx.URL(record["source_url"]) == observed[0]
        assert record["selection"] == "nearby recorded track point"
    storm = records[1]
    assert storm["season"] == 2024
    assert storm["track_points"] == 2
    assert storm["max_wind_kt"] == 70
    assert storm["min_pressure_mb"] == 965
    assert datetime.fromisoformat(storm["start_time_utc"]).hour == 6
    assert datetime.fromisoformat(storm["closest_sample_time_utc"]).hour == 12
    assert storm["closest_sample_km"] == pytest.approx(0)


@pytest.mark.parametrize(
    ("column", "description"), [("wmo_wind", "wind"), ("wmo_pres", "pressure")]
)
async def test_ibtracs_requires_a_reported_measurement_column(monkeypatch, column, description):
    columns = [
        "sid",
        "name",
        "season",
        "basin",
        "iso_time",
        "latitude",
        "longitude",
        "wmo_wind",
        "wmo_pres",
    ]
    columns.remove(column)
    body = ",".join(columns) + "\n,,,,,,,\n"
    transport = httpx.MockTransport(lambda _: httpx.Response(200, text=body))
    async with httpx.AsyncClient(transport=transport) as client:
        monkeypatch.setattr(ibtracs, "CLIENT", client)
        result = await ibtracs.get_historical_typhoons_ph(year=2024)
    assert result["upstream_error"] is True
    assert f"no {description} column" in result["caveats"][0]
    assert not CACHES["ibtracs_tracks"]
