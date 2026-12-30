from __future__ import annotations

from datetime import datetime, timezone

import pytest

from ph_civic_data_mcp.sources import pagasa
from ph_civic_data_mcp.sources import pagasa_warnings as cap
from ph_civic_data_mcp.utils.cache import CACHES

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)


def _xml(
    identifier="warning",
    *,
    sent="2026-12-15T11:00:00+00:00",
    expires="2026-12-15T15:00:00+00:00",
    kind="Alert",
    status="Actual",
    references="",
):
    return f"""
    <alert xmlns="urn:oasis:names:tc:emergency:cap:1.2">
      <identifier>{identifier}</identifier><sender>pagasa</sender>
      <sent>{sent}</sent><status>{status}</status>
      <msgType>{kind}</msgType><scope>Public</scope><references>{references}</references>
      <info>
        <language>en-PH</language><event>Heavy Rainfall Warning</event>
        <headline>Heavy Rainfall Warning for the National Capital Region</headline>
        <severity>Severe</severity><expires>{expires}</expires>
        <area><areaDesc>National Capital Region</areaDesc>
        <geocode><valueName>PSGC</valueName><value>1300000000</value></geocode></area>
      </info>
    </alert>
    """.encode()


def _rss(*names):
    links = "".join(f"<item><link>{name}</link></item>" for name in names)
    return f"<rss><channel>{links}</channel></rss>".encode()


@pytest.mark.asyncio
async def test_only_current_official_warnings_survive_updates_and_cancellations(monkeypatch):
    base = cap.CAP_FEED_URL
    documents = {
        base: _rss("obsolete.xml", "current.xml", "test.xml", "expired.xml", "cancel.xml"),
        base + "obsolete.xml": _xml("old"),
        base + "current.xml": _xml("valid", kind="Update"),
        base + "test.xml": _xml("test", status="Test"),
        base + "expired.xml": _xml("expired", expires="2026-12-15T11:30:00+00:00"),
        base + "cancel.xml": _xml(
            "cancel", kind="Cancel", references="pagasa,old,2026-12-15T11:00:00+00:00"
        ),
    }

    async def download(url):
        return documents[url]

    monkeypatch.setattr(cap, "_download", download)
    rows, complete = await cap.fetch_cap_alerts(NOW)
    assert complete
    assert [row["identifier"] for row in rows] == ["valid"]
    assert rows[0]["psgc_codes"] == ["1300000000"]
    assert rows[0]["source_url"] == base + "current.xml"
    assert rows[0]["issued_at"] == "2026-12-15T11:00:00+00:00"
    assert rows[0]["expires_at"] == "2026-12-15T15:00:00+00:00"


@pytest.mark.asyncio
async def test_missing_feed_document_cannot_hide_a_cancellation(monkeypatch):
    async def download(url):
        if url == cap.CAP_FEED_URL:
            return _rss("current.xml", "unreadable.xml")
        if url.endswith("current.xml"):
            return _xml()
        return b"<html>Service interrupted</html>"

    monkeypatch.setattr(cap, "_download", download)
    assert await cap.fetch_cap_alerts(NOW) == ([], False)


@pytest.mark.asyncio
async def test_public_alert_tool_checks_current_warnings_by_area_code(monkeypatch):
    cache = CACHES["pagasa_alerts"]
    cache.clear()
    monkeypatch.setattr(pagasa, "_now", lambda: NOW)

    class Homepage:
        text = "<html><body><nav>No Active Warnings</nav></body></html>"

        def raise_for_status(self):
            pass

    async def homepage(*args, **kwargs):
        return Homepage()

    async def download(url):
        if url == cap.CAP_FEED_URL:
            return _rss("ncr.xml", "batanes.xml")
        if url.endswith("ncr.xml"):
            return _xml("ncr", expires="2026-12-15T14:00:00+00:00").replace(
                b"National Capital Region", b"Entire Metro Manila"
            )
        return (
            _xml("batanes")
            .replace(b"1300000000", b"0200900000")
            .replace(b"</info>", b"<effective>2026-12-15T12:01:00+00:00</effective></info>")
        )

    monkeypatch.setattr(pagasa, "fetch_with_retry", homepage)
    monkeypatch.setattr(cap, "_download", download)
    assert (await pagasa.get_weather_alerts(region="NCR"))[0]["event"] == "Heavy Rainfall Warning"
    assert await pagasa.get_weather_alerts(region="Batanes") == []
    assert await pagasa.get_weather_alerts(region="1300000000")
    monkeypatch.setattr(pagasa, "_now", lambda: NOW.replace(minute=2))
    assert [r["identifier"] for r in await pagasa.get_weather_alerts(region="NCR")] == ["ncr"]
    assert await pagasa.get_weather_alerts(region="Batanes")
    cache.clear()


@pytest.mark.parametrize(
    "effective",
    ["", "<effective>2026-12-15T11:30:00+00:00</effective>"],
)
async def test_effective_warning_precedes_event_onset_and_keeps_area_codes(monkeypatch, effective):
    body = _xml().decode()
    body = body.replace(
        "</info>",
        f"<area><areaDesc>City of Manila</areaDesc></area>{effective}"
        "<onset>2026-12-15T13:00:00+00:00</onset></info>",
    )

    async def download(url):
        assert url == cap.CAP_FEED_URL
        return body.encode()

    monkeypatch.setattr(cap, "_download", download)
    rows, complete = await cap.fetch_cap_alerts(NOW)
    assert complete
    assert len(rows) == 1
    assert rows[0]["effective_at"] == (
        "2026-12-15T11:30:00+00:00" if effective else rows[0]["issued_at"]
    )
    assert rows[0]["onset_at"] == "2026-12-15T13:00:00+00:00"
    assert rows[0]["affected_areas"] == [
        {"area_description": "National Capital Region", "psgc_codes": ["1300000000"]},
        {"area_description": "City of Manila", "psgc_codes": []},
    ]
