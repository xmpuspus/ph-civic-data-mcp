"""Cross-source assess_area_risk tests."""

from __future__ import annotations

import pytest

from ph_civic_data_mcp.sources.cross_source import assess_area_risk

# Fans out to live PHIVOLCS + PAGASA with no offline fallback — live-marked so a
# transient upstream outage cannot red the offline CI gate (`pytest -x`).
pytestmark = pytest.mark.live


@pytest.mark.asyncio
async def test_assess_area_risk_returns_structured_output() -> None:
    result = await assess_area_risk("Manila")
    assert result["location"] == "Manila"
    assert result["earthquake_risk_level"] is None
    assert result["assessment_datetime"]
    if result["recent_earthquakes_30d"] is not None:
        assert result["earthquake_activity"]["has_full_30_day_window"]
    assert "caveats" in result
    assert result["source"] == "PHIVOLCS + PAGASA"


@pytest.mark.asyncio
async def test_assess_area_risk_unknown_location() -> None:
    result = await assess_area_risk("Wakanda")
    assert result["location"] == "Wakanda"
    assert result["earthquake_risk_level"] is None
    assert result["typhoon_signal_active"] is None
