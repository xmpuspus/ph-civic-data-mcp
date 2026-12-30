"""Offline MCP discovery and publication metadata checks for the 1.0 release."""

import ast
import json
import re
import runpy
from pathlib import Path

from fastmcp import Client

from ph_civic_data_mcp.server import mcp
from ph_civic_data_mcp.utils import health

ROOT = Path(__file__).resolve().parents[1]
NEW_TOOLS = {
    "get_local_indicators",
    "get_nta_allocation",
    "get_lgu_finances",
    "get_procurement_award",
    "query_procurement_archive",
    "get_dpwh_project",
}


async def test_release_is_discoverable_through_mcp():
    async with Client(mcp) as client:
        assert client.server_info.name == "ph-civic-data-mcp"
        assert client.server_info.version == "1.0.0"
        tools = {tool.name: tool for tool in await client.list_tools()}
        assert len(tools) == 47
        assert NEW_TOOLS <= tools.keys()
        assert {"sections", "language"} <= tools["get_area_profile"].input_schema[
            "properties"
        ].keys()
        instructions = client.instructions
        assert NEW_TOOLS <= {word for word in instructions.replace(",", " ").split()}
        assert '"csv_long"' in instructions and "Cebuano (ceb)" in instructions
        assert "poverty (see reference year)" in instructions
        assert "bid ceilings" in instructions and "payment or completion" in instructions


async def test_freshness_distinguishes_fetch_health_from_validated_observations(monkeypatch):
    monkeypatch.setattr(health, "_REGISTRY", {})
    monkeypatch.setattr(health, "_OBSERVATIONS", {})
    health.record_success("example.test", latency_ms=4.5)
    health.record_observation("PSA local statistics", "success", 2025)
    health.record_observation("PSA local statistics", "indeterminate")

    async with Client(mcp) as client:
        result = (await client.call_tool("get_data_freshness", {})).structured_content
        resource = await client.read_resource("data://ph-civic/source-catalog")

    assert result["source_health"]["example.test"]["success_count"] == 1
    observation = result["observation_health"]["PSA local statistics"]
    assert observation["last_status"] == "indeterminate"
    assert observation["reference_period"] == 2025 and observation["last_usable_at"]
    assert "HTTP transport" in result["note"]
    assert "validated profile and local data reads" in result["note"]
    assert json.loads(resource[0].text) == result["sources"]
    psgc = result["psgc_release"]
    assert psgc["psgc_edition"] == "2026-Q3"
    assert psgc["psgc_as_of"] == "30 September 2026"
    assert psgc["source_url"].startswith("https://psa.gov.ph/")
    sources = {entry["source"]: entry for entry in result["sources"]}
    assert sources["PSGC"]["cache_ttl_seconds"] == 0
    assert "2022 to 2027" in sources["DBM COMPASS"]["freshness"]
    assert "locally installed" in sources["PhilGEPS archives and awards"]["freshness"]
    assert "fiscal years vary" in sources["COA financial statements"]["freshness"]
    assert sources["DPWH projects"]["source_url"] == "https://transparency.dpwh.gov.ph/"


async def test_client_prompts_direct_people_to_the_right_public_records():
    async with Client(mcp) as client:
        prompts = {prompt.name: prompt for prompt in await client.list_prompts()}
        assert "sampled infrastructure notices" in prompts["infra_accountability_scan"].description
        brief = await client.get_prompt(
            "area_briefing", {"location": "Tacloban", "language": "fil"}
        )
        audit = await client.get_prompt("infra_accountability_scan", {"area": "Samar"})

    briefing = brief.messages[0].content.text
    assert "location='Tacloban'" in briefing and "language='fil'" in briefing
    assert "If ambiguous" in briefing and "denominator, interval and source_url" in briefing
    assert "Do not infer safety, project payments or a per-capita rate" in briefing
    procurement = audit.messages[0].content.text
    assert "search_infra_projects for a province" in procurement
    assert "summarize_infra_spending for a region" in procurement
    assert procurement.index("query_procurement_archive") < procurement.index(
        "get_procurement_award"
    )
    assert procurement.index("get_procurement_award") < procurement.index("get_dpwh_project")
    assert "bid ceilings" in procurement and "unknown without a payment record" in procurement


async def test_client_read_updates_local_health_and_rejects_unknown_language(monkeypatch):
    monkeypatch.setattr(health, "_OBSERVATIONS", {})
    async with Client(mcp) as client:
        reply = await client.get_prompt("area_briefing", {"location": "Tacloban", "language": "fr"})
        text = reply.messages[0].content.text
        assert "get_area_profile" not in text and "Cebuano (ceb)" in text
        await client.call_tool(
            "get_local_indicators",
            {"location": "Tacloban", "year": 2023, "metrics": ["poverty_incidence_pct"]},
        )
        result = (await client.call_tool("get_data_freshness", {})).structured_content
    read = result["observation_health"]["PSA local statistics"]
    assert read["last_status"] == "success" and read["reference_period"] == 2023


def test_readme_source_matrix_matches_the_server_catalog():
    render = runpy.run_path(str(ROOT / "scripts" / "render_source_matrix.py"))["render"]
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    published = readme.split("<!-- source-matrix:start -->", 1)[1]
    published = published.split("<!-- source-matrix:end -->", 1)[0].strip()
    assert render() == published
    rows = dict(line.removeprefix("| ").split(" | ", 1) for line in published.splitlines()[2:])
    assert " | See source | " in rows["PSGC"]
    assert "bid ceilings" in rows["PhilGEPS notices / infra"]
    assert "optional sections" in rows["Area profile (auto-stitch)"]


async def test_reference_matches_mcp_discovery():
    reference = (ROOT / "docs" / "tool-reference.md").read_text(encoding="utf-8")
    sections = re.split(r"^### ([a-z_]+)$", reference, flags=re.MULTILINE)
    headings = sections[1::2]
    assert len(headings) == len(set(headings)), "Duplicate tool heading"

    async with Client(mcp) as client:
        tools = {tool.name: tool.input_schema for tool in await client.list_tools()}
        prompts = await client.list_prompts()
        resources = await client.list_resources()

    assert set(headings) == tools.keys()
    for name, section in zip(headings, sections[2::2], strict=True):
        signature = re.search(r"```python\n(.*?)\n```", section, re.DOTALL)
        assert signature, f"Missing signature for {name}"
        function = ast.parse(f"def {signature[1]}:\n    pass").body[0]
        assert function.name == name
        assert not function.args.posonlyargs and not function.args.kwonlyargs, name
        assert not function.args.vararg and not function.args.kwarg, name
        arguments = [arg.arg for arg in function.args.args]
        schema = tools[name]
        assert arguments == list(schema["properties"]), name
        required = len(arguments) - len(function.args.defaults)
        assert set(arguments[:required]) == set(schema.get("required", [])), name
        for arg, value in zip(arguments[required:], function.args.defaults, strict=True):
            assert ast.literal_eval(value) == schema["properties"][arg]["default"], (name, arg)

    prompt_table = reference.split("## Prompts\n")[1].split("## Resources\n")[0]
    resource_table = reference.split("## Resources\n")[1].split("## Response contract\n")[0]
    assert set(re.findall(r"^\| `([^`]+)`", prompt_table, re.MULTILINE)) == {
        prompt.name for prompt in prompts
    }
    assert set(re.findall(r"^\| `([^`]+)`", resource_table, re.MULTILINE)) == {
        str(resource.uri) for resource in resources
    }
