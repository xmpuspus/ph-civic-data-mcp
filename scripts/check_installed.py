"""Exercise the installed console script over MCP stdio from outside the source tree."""

import argparse
import asyncio
import csv
import io
import os
import sys
import time
from pathlib import Path

from fastmcp import Client
from fastmcp.client.transports import StdioTransport


async def main(live: bool, archive: bool):
    command = Path(sys.executable).with_name("ph-civic-data-mcp")
    env = {
        key: os.environ[key]
        for key in ("PH_CIVIC_PROCUREMENT_ARCHIVE", "XDG_DATA_HOME")
        if key in os.environ
    }
    async with Client(StdioTransport(command=str(command), args=[], env=env), timeout=90) as client:
        tools = await client.list_tools()
        assert len(tools) == 47
        assert len(await client.list_prompts()) == 3
        assert len(await client.list_resources()) == 2

        async def call(name, **params):
            start = time.monotonic()
            result = await client.call_tool(name, params)
            data = result.structured_content
            print(
                name,
                round(time.monotonic() - start, 3),
                data.get("data_status", "returned"),
                flush=True,
            )
            return data

        info = await call("get_data_freshness")
        assert info["server_version"] == "1.0.0" and info["tool_count"] == 47
        assert info["psgc_release"]["psgc_edition"] == "2026-Q3"
        place = await call("resolve_ph_location", query="Barangay 1, Caloocan City")
        assert place["psgc_10digit_code"] == "1380100001"
        unclear = await call("resolve_ph_location", query="San Juan")
        assert not unclear["matched"] and unclear["alternatives"]
        report = await call(
            "get_area_profile",
            location="Tacloban",
            sections=["poverty", "local_labor"],
            language="fil",
        )
        assert report["demographics"]["poverty_incidence_pct"] == 3.5
        assert report["economy"]["local_employment_rate_pct"] == 95.2
        print(report["briefing"]["lines"])
        rows = await call(
            "compare_areas",
            locations=["Tacloban", "Cebu City"],
            metrics=["poverty_incidence_pct", "local_employment_rate_pct"],
            format="csv_long",
        )
        assert rows["comparable"] and len(list(csv.DictReader(io.StringIO(rows["export"])))) == 4
        history = await call("get_local_indicators", location="Tacloban", year=2023)
        assert history["observations"][0]["value"] == 10.6
        if archive:
            award = await call(
                "query_procurement_archive",
                year=2025,
                quarter=1,
                source_system="mPhilGEPS",
                stage="award",
                bid_reference="3843",
            )
            assert award["data_status"] == "success" and award["results"]
            assert any(str(r["award_reference"]) == "1669" for r in award["results"])
        if live:
            for _ in range(2):
                pop = await call(
                    "compare_areas", locations=["Tacloban", "Bacolod City"], metrics=["population"]
                )
                assert [r["population"] for r in pop["rows"]] == [259353, 624787], pop["caveats"]
                assert pop["comparable"], pop["caveats"]
            annual = await call("get_lgu_finances", location="Tacloban", year=2025)
            assert annual["reports"][0]["revenue_php"] == 2266384000
            nta = await call("get_nta_allocation", location="Tacloban", fiscal_year=2026)
            assert nta["allocation_php"] == 1572654192
            small = await call("get_local_indicators", location="Siayan", year=2023)
            assert small["observations"][0]["value"] == 67.83
            for name, params in [
                ("get_procurement_award", {"award_reference": "78869"}),
                ("get_dpwh_project", {"contract_id": "25DQ0003"}),
            ]:
                result = await call(name, **params)
                assert result["data_status"] == "success", result.get("caveats")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--archive", action="store_true")
    args = parser.parse_args()
    asyncio.run(main(args.live, args.archive))
