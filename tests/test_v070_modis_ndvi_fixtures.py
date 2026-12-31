"""Offline fixtures for MODIS NDVI/EVI. No live coverage existed before v0.7.0;
tests/test_v020_sources.py hits ORNL for real and is `live`-marked.

Covers: a real success, a legitimate empty subset (pixel over water), an
upstream failure on both bands (never cached), a partial failure on one band
(never cached), and a schema-drift body (non-object response).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from itertools import pairwise

import httpx
import pytest

from ph_civic_data_mcp.sources import modis_ndvi as modis_module
from ph_civic_data_mcp.utils.cache import CACHES


def _json_response(method: str, url: str, payload: object) -> httpx.Response:
    return httpx.Response(200, json=payload, request=httpx.Request(method, url))


NDVI_SUBSET = {
    "subset": [
        {
            "calendar_date": "2026-08-13",
            "band": "250m_16_days_NDVI",
            "data": [5200],
        }
    ]
}

EVI_SUBSET = {
    "subset": [
        {
            "calendar_date": "2026-08-13",
            "band": "250m_16_days_EVI",
            "data": [3100],
        }
    ]
}

EMPTY_SUBSET = {"subset": []}


@pytest.fixture(autouse=True)
def _clear_cache():
    CACHES["modis_ndvi"].clear()
    yield
    CACHES["modis_ndvi"].clear()


@pytest.mark.asyncio
async def test_a_success_response_reads_both_bands_and_caches(monkeypatch):
    async def _fake(client, method, url, **kwargs):
        band = kwargs.get("params", {}).get("band", "")
        payload = NDVI_SUBSET if "NDVI" in band else EVI_SUBSET
        return _json_response(method, url, payload)

    monkeypatch.setattr(modis_module, "fetch_with_retry", _fake)

    result = await modis_module.get_vegetation_index(15.58, 121.0, "2026-08-01", "2026-08-15")
    assert not result.get("upstream_error")
    assert len(result["samples"]) == 1
    assert result["samples"][0]["ndvi"] == pytest.approx(0.52)
    assert result["samples"][0]["evi"] == pytest.approx(0.31)
    assert len(CACHES["modis_ndvi"]) == 1


@pytest.mark.asyncio
async def test_an_empty_subset_is_a_real_answer_and_still_caches(monkeypatch):
    """A pixel over water returns a real 200 with no composites. Cache it."""

    async def _fake(client, method, url, **kwargs):
        return _json_response(method, url, EMPTY_SUBSET)

    monkeypatch.setattr(modis_module, "fetch_with_retry", _fake)

    result = await modis_module.get_vegetation_index(10.0, 125.0, "2026-08-01", "2026-08-15")
    assert not result.get("upstream_error")
    assert result["samples"] == []
    assert "caveats" in result
    assert len(CACHES["modis_ndvi"]) == 1


@pytest.mark.asyncio
async def test_both_bands_failing_raises_and_is_never_cached(monkeypatch):
    async def _boom(client, method, url, **kwargs):
        raise httpx.ConnectError("ornl down")

    monkeypatch.setattr(modis_module, "fetch_with_retry", _boom)

    result = await modis_module.get_vegetation_index(15.58, 121.0, "2026-08-01", "2026-08-15")
    assert result["upstream_error"] is True
    assert any("ConnectError" in c for c in result["caveats"]), result["caveats"]
    assert len(CACHES["modis_ndvi"]) == 0


@pytest.mark.asyncio
async def test_one_band_failing_is_a_partial_answer_and_is_never_cached(monkeypatch):
    async def _fake(client, method, url, **kwargs):
        band = kwargs.get("params", {}).get("band", "")
        if "EVI" in band:
            raise httpx.ReadTimeout("evi slow")
        return _json_response(method, url, NDVI_SUBSET)

    monkeypatch.setattr(modis_module, "fetch_with_retry", _fake)

    result = await modis_module.get_vegetation_index(15.58, 121.0, "2026-08-01", "2026-08-15")
    assert result["upstream_error"] is True
    assert len(result["samples"]) == 1, "the band that did come back is still reported"
    assert any("ReadTimeout" in c for c in result["caveats"]), result["caveats"]
    assert len(CACHES["modis_ndvi"]) == 0


@pytest.mark.asyncio
async def test_a_schema_drift_body_raises_instead_of_crashing(monkeypatch):
    """ORNL sends a bare list instead of the documented object body."""

    async def _drifted(client, method, url, **kwargs):
        return _json_response(method, url, ["not", "an", "object"])

    monkeypatch.setattr(modis_module, "fetch_with_retry", _drifted)

    result = await modis_module.get_vegetation_index(15.58, 121.0, "2026-08-01", "2026-08-15")
    assert result["upstream_error"] is True
    assert len(CACHES["modis_ndvi"]) == 0


@pytest.mark.asyncio
async def test_a_body_with_no_subset_list_raises_instead_of_reading_as_empty(monkeypatch):
    """An object body without a list 'subset' field must raise, not become []."""

    async def _degraded(client, method, url, **kwargs):
        return _json_response(method, url, {"error": "temporarily unavailable"})

    monkeypatch.setattr(modis_module, "fetch_with_retry", _degraded)

    result = await modis_module.get_vegetation_index(15.58, 121.0, "2026-08-01", "2026-08-15")
    assert result["upstream_error"] is True
    assert len(CACHES["modis_ndvi"]) == 0


@pytest.mark.asyncio
async def test_out_of_range_coordinates_are_rejected_before_any_fetch(monkeypatch):
    """Codex cross-model finding: (999, 999) reached ORNL, and the empty
    subset that came back read as a plausible 'pixel may be over water'
    answer."""

    def _unexpected(client, method, url, **kwargs):
        raise AssertionError("fetch_with_retry must not be called for out-of-range coordinates")

    monkeypatch.setattr(modis_module, "fetch_with_retry", _unexpected)

    result = await modis_module.get_vegetation_index(999.0, 999.0, "2026-08-01", "2026-08-15")
    assert result["validation_error"] is True
    assert result["data_status"] == "invalid_request"
    assert len(CACHES["modis_ndvi"]) == 0


@pytest.mark.asyncio
async def test_a_span_over_the_cap_is_rejected_before_any_fetch(monkeypatch):
    """Codex cross-model finding: the date range had no cap, so a 45-year
    span went to both band queries at once, one request each."""

    def _unexpected(client, method, url, **kwargs):
        raise AssertionError("fetch_with_retry must not be called for an over-cap span")

    monkeypatch.setattr(modis_module, "fetch_with_retry", _unexpected)

    result = await modis_module.get_vegetation_index(15.58, 121.0, "2024-01-01", "2025-02-05")
    assert result["validation_error"] is True
    assert result["data_status"] == "invalid_request"
    assert len(CACHES["modis_ndvi"]) == 0


@pytest.mark.asyncio
async def test_an_unparseable_date_is_rejected_before_any_fetch(monkeypatch):
    """Codex cross-model finding: a start_date or end_date that failed to
    parse fell back to the default window and cached a normal-looking
    result for dates nobody asked for."""

    def _unexpected(client, method, url, **kwargs):
        raise AssertionError("fetch_with_retry must not be called for a bad date")

    monkeypatch.setattr(modis_module, "fetch_with_retry", _unexpected)

    result = await modis_module.get_vegetation_index(15.58, 121.0, "bad-date", "2026-08-15")
    assert result["validation_error"] is True
    assert result["data_status"] == "invalid_request"
    assert len(CACHES["modis_ndvi"]) == 0


@pytest.mark.asyncio
async def test_both_bands_all_non_numeric_values_is_upstream_error_never_cached(monkeypatch):
    """Codex cross-model finding: rows with only non-numeric strings in
    'data' were discarded silently and read as a real empty answer."""

    bad_ndvi = {
        "subset": [
            {"calendar_date": "2026-08-13", "band": "250m_16_days_NDVI", "data": ["bad-number"]}
        ]
    }
    bad_evi = {
        "subset": [
            {"calendar_date": "2026-08-13", "band": "250m_16_days_EVI", "data": ["bad-number"]}
        ]
    }

    async def _fake(client, method, url, **kwargs):
        band = kwargs.get("params", {}).get("band", "")
        payload = bad_ndvi if "NDVI" in band else bad_evi
        return _json_response(method, url, payload)

    monkeypatch.setattr(modis_module, "fetch_with_retry", _fake)

    result = await modis_module.get_vegetation_index(15.58, 121.0, "2026-08-01", "2026-08-15")
    assert result["upstream_error"] is True
    assert len(CACHES["modis_ndvi"]) == 0


@pytest.fixture
def capped_ornl(monkeypatch):
    # ORNL labels MOD13Q1 by day-of-year 001, 017, ..., 353 in each year.
    calendar = [
        date(year, 1, 1) + timedelta(days=offset)
        for year in (2023, 2024, 2025)
        for offset in range(0, 353, 16)
    ]
    calls = []
    failures = set()

    async def fetch(client, method, url, *, params, headers):
        start, end = (
            datetime.strptime(params[key], "A%Y%j").date() for key in ("startDate", "endDate")
        )
        band = params["band"]
        dates = [d for d in calendar if start <= d <= end]
        calls.append((band, start, end))
        if len(dates) > 10:
            return httpx.Response(400, request=httpx.Request(method, url))
        if (band, start) in failures:
            raise httpx.ReadTimeout("fixture timeout")
        rows = [
            {"calendar_date": d.isoformat(), "band": band, "data": [5000]} for d in reversed(dates)
        ]
        return _json_response(method, url, {"subset": rows + rows[:1]})

    monkeypatch.setattr(modis_module, "fetch_with_retry", fetch)
    return calendar, calls, failures


@pytest.mark.parametrize(
    "start,end,dates,windows",
    [
        ("2024-01-01", "2024-06-08", 10, 1),
        ("2024-01-01", "2024-06-09", 11, 2),
        ("2023-12-19", "2024-05-24", 11, 2),
        ("2024-01-01", "2025-01-01", 24, 3),
        ("2024-12-31", "2025-03-31", 6, 1),
        ("2024-01-02", "2024-01-16", 0, 1),
    ],
)
async def test_capped_subset_returns_all_dates(capped_ornl, start, end, dates, windows):
    calendar, calls, _ = capped_ornl
    result = await modis_module.get_vegetation_index(15, 121, start, end)
    expected = [d.isoformat() for d in calendar if start <= d.isoformat() <= end]
    assert len(expected) == dates
    assert not result.get("upstream_error")
    assert [s["composite_date"] for s in result["samples"]] == expected
    assert all(s["ndvi"] == s["evi"] == 0.5 for s in result["samples"])
    assert len(CACHES["modis_ndvi"]) == 1
    for band in ("250m_16_days_NDVI", "250m_16_days_EVI"):
        ranges = [(a, b) for name, a, b in calls if name == band]
        assert len(ranges) == windows
        assert ranges[0][0].isoformat() == start and ranges[-1][1].isoformat() == end
        assert all(left[1] + timedelta(days=1) == right[0] for left, right in pairwise(ranges))


async def test_failed_middle_subset_preserves_successful_windows(capped_ornl):
    calendar, calls, failures = capped_ornl
    args = (15, 121, "2024-01-01", "2024-12-31")
    failures.add(("250m_16_days_EVI", date(2024, 6, 9)))
    result = await modis_module.get_vegetation_index(*args)
    assert result["data_status"] == "unavailable" and result["upstream_error"]
    assert any("EVI" in c and "2024-06-09" in c for c in result["caveats"])
    assert len(calls) == 6 and not CACHES["modis_ndvi"]
    dates = [d.isoformat() for d in calendar if d.year == 2024]
    assert [s["composite_date"] for s in result["samples"]] == dates
    assert all(s["ndvi"] == 0.5 for s in result["samples"])
    assert [s["evi"] for s in result["samples"]] == [0.5] * 10 + [None] * 10 + [0.5] * 3
    failures.clear()
    retry = await modis_module.get_vegetation_index(*args)
    assert len(calls) == 12 and not retry.get("upstream_error")
    assert len(CACHES["modis_ndvi"]) == 1


@pytest.mark.parametrize(
    "start,end,status",
    [
        ("2026-12-02", "2026-12-02", "empty"),
        ("2027-01-31", "2027-01-01", "empty"),
        ("2028-01-03", "2027-01-01", "invalid_request"),
    ],
)
async def test_terra_after_acquisition_skips_ornl(monkeypatch, start, end, status):
    calls = []

    async def unexpected(*args, **kwargs):
        calls.append(kwargs)
        raise httpx.ReadTimeout("unexpected request")

    monkeypatch.setattr(modis_module, "fetch_with_retry", unexpected)
    result = await modis_module.get_vegetation_index(7.07, 125.61, start, end)
    assert not calls
    assert result["data_status"] == status and not result["upstream_error"]
    assert result["validation_error"] == (status == "invalid_request")
    assert result["samples"] == []
    assert (result["latitude"], result["longitude"]) == (7.07, 125.61)
    assert result["product"] == "MOD13Q1" and result["source"] == "NASA MODIS via ORNL DAAC"
    assert result["band"] == "NDVI+EVI (250m, 16-day composite)" and result["data_retrieved_at"]
    if status == "empty":
        assert "December 1, 2026" in result["caveats"][0]
        assert "water" not in result["caveats"][0]


@pytest.mark.parametrize("mode", ["success", "partial", "failure", "empty"])
async def test_terra_mixed_window_preserves_archive(monkeypatch, mode):
    ends = []

    async def fetch(client, method, url, *, params, headers):
        ends.append(params["endDate"])
        band = params["band"]
        if mode == "failure" or (mode == "partial" and "EVI" in band):
            raise httpx.ReadTimeout("fixture timeout")
        rows = [
            {"calendar_date": day, "band": band, "data": [value]}
            for day, value in [("2026-11-01", 0), ("2026-11-17", 2500)]
        ]
        return _json_response(method, url, {"subset": [] if mode == "empty" else rows})

    monkeypatch.setattr(modis_module, "fetch_with_retry", fetch)
    args = (7.07, 125.61, "2027-01-31", "2026-11-01")
    result = await modis_module.get_vegetation_index(*args)
    assert ends == ["A2026335", "A2026335"]
    assert any("December 1, 2026" in c for c in result["caveats"])
    if mode in ("failure", "partial"):
        assert result["data_status"] == "unavailable" and result["upstream_error"]
        assert any("fixture timeout" in c for c in result["caveats"])
        assert not CACHES["modis_ndvi"]
    else:
        assert not result.get("upstream_error")
        assert await modis_module.get_vegetation_index(*args) == result
        assert len(ends) == 2
        historical = await modis_module.get_vegetation_index(
            7.07, 125.61, "2026-11-01", "2026-12-01"
        )
        assert len(ends) == 4
        assert historical["samples"] == result["samples"]
        assert not any("Terra" in c for c in historical.get("caveats", []))
    if mode in ("failure", "empty"):
        assert result["samples"] == []
    else:
        assert [s["ndvi"] for s in result["samples"]] == [0.0, 0.25]
        expected = [None, None] if mode == "partial" else [0.0, 0.25]
        assert [s["evi"] for s in result["samples"]] == expected


async def test_terra_last_acquisition_day_still_queries_archive(capped_ornl):
    _, calls, _ = capped_ornl
    result = await modis_module.get_vegetation_index(7.07, 125.61, "2026-12-01", "2026-12-01")
    assert len(calls) == 2
    assert all(start == end == date(2026, 12, 1) for _, start, end in calls)
    assert "water" in result["caveats"][0]
