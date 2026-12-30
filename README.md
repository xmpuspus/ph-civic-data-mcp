# ph-civic-data-mcp

<!-- mcp-name: io.github.xmpuspus/ph-civic-data-mcp -->

Find a Philippine place, compare its statistics and follow the figures back to their sources.
Version **1.0.0** gives you 47 read-only tools, three prompts and two resources over stdio.

[Walkthroughs](https://github.com/xmpuspus/ph-civic-data-mcp/blob/main/docs/README.md) · [Tool reference](https://github.com/xmpuspus/ph-civic-data-mcp/blob/main/docs/tool-reference.md) · [Release files](https://github.com/xmpuspus/ph-civic-data-mcp/releases/tag/v1.0.0)

[![PyPI](https://img.shields.io/pypi/v/ph-civic-data-mcp.svg)](https://pypi.org/project/ph-civic-data-mcp/)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13%20%7C%203.14-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

Try “What share of Tacloban families lived below the poverty line in 2025?”
The answer is **3.5% of families**. The rate for people is **6.2%**.
The [PSA report](https://psa.gov.ph/sites/default/files/phdsd/2025%20Full%20Year%20Official%20Poverty%20Statistics%20Report.pdf#page=27)
lists Tacloban separately from Leyte.

The server uses public records. Statistical indicators need independent review.
Specific allegations need separate evidence and corroboration.

## Install

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and make sure your MCP client can find `uvx`.
For Claude Desktop, open the [1.0.0 desktop extension](https://github.com/xmpuspus/ph-civic-data-mcp/releases/download/v1.0.0/ph-civic-data-mcp-1.0.0.mcpb)
or use the configuration below. The extension also runs the pinned PyPI package with `uvx`.
Use one setup per client.

**Claude Desktop and Cursor** use the same entry in `claude_desktop_config.json` and `.cursor/mcp.json`, respectively.

```json
{
  "mcpServers": {
    "ph-civic-data": {
      "command": "uvx",
      "args": ["ph-civic-data-mcp==1.0.0"]
    }
  }
}
```

**Claude Code**

```bash
claude mcp add ph-civic-data -- uvx ph-civic-data-mcp==1.0.0
```

**Codex**

```bash
codex mcp add ph-civic-data -- uvx ph-civic-data-mcp==1.0.0
```

**VS Code** reads `.vscode/mcp.json`.

```json
{
  "servers": {
    "ph-civic-data": {
      "type": "stdio",
      "command": "uvx",
      "args": ["ph-civic-data-mcp==1.0.0"]
    }
  }
}
```

**Docker** builds from the checkout. Run these commands from the repository root.

```bash
docker build -t ph-civic-data-mcp .
docker run --rm -i ph-civic-data-mcp
```

For a client configuration, use `docker` as the command and `["run", "--rm", "-i", "ph-civic-data-mcp"]` as the arguments.
For historical procurement, use the [archive arguments](#historical-procurement-needs-a-local-import) instead.
The container runs as a non-root user. Its health check imports the server module.
Starting the server in a terminal leaves it waiting for MCP messages on standard input.

On Apple Silicon with Docker engine 25.0.2, the native image can exit with code 132 at startup.
If that happens, add `--platform linux/amd64` after both `docker build` and `docker run`.
Use the same option when mounting an archive.

**Check the connection.** Restart the client and ask it to call `get_data_freshness()`.
For the pinned release, look for `server_version` of `1.0.0`, `tool_count` of 47
and `psgc_release.psgc_edition` of `2026-Q3`. If the client cannot find `uvx`,
set the command to its full path.

## What can I ask?

Start with `get_area_profile` for a place or `compare_areas` for two to five places.
Give a parent name or a PSGC code if a name has several matches.
The [geography index](https://github.com/xmpuspus/ph-civic-data-mcp/blob/main/docs/psgc.md) includes barangays and the Negros Island Region.

### Get a place at a glance

- "Give me a profile of Tacloban." `get_area_profile`
- "What is the PSGC code for QC?" `resolve_ph_location`
- "How many people live in Zamboanga City?" `get_population_stats`
- "What is the poverty rate in Eastern Visayas?" `get_poverty_stats`
- "Which warnings currently cover Albay?" `assess_area_risk`
- "List the cities in Cebu province." `list_admin_units`
- "Show the full admin hierarchy above this barangay." `get_location_hierarchy`

### Compare two or more places

- "Compare Cebu City and Davao City on population and poverty." `compare_areas`
- "Compare the annual employment rates for Tacloban and Cagayan de Oro." Use `local_employment_rate_pct`.
- "Export a five-city comparison with the source of each figure." Use `format="csv_long"`.

Check `comparability` for each metric. The monthly employment rate covers the country.
Regional inflation describes a region. Use the published location and period in each row.

### Check hazards near a place

- "Which recent earthquakes were within 50 km of Legazpi?" `get_latest_earthquakes(center_lat=13.14, center_lon=123.74, radius_km=50)`
- "Read the full PHIVOLCS bulletin for that quake." `get_earthquake_bulletin`
- "What is Mayon's current alert level?" `get_volcano_status`
- "Is a typhoon active in the Philippine area right now?" `get_active_typhoons`
- "Cross-check that quake against the USGS global feed." `get_usgs_earthquakes_ph`
- "What river discharge does the model forecast near Cagayan de Oro this week?" `get_flood_forecast`
- "Which storm tracks passed near this point in 2025?" `get_historical_typhoons_ph`

### Follow contracts and local accounts

- Search the current sample of bid notices with `search_procurement` or `search_infra_projects`.
- Count sampled notices with `summarize_infra_spending`. For a budget, check the award or quarterly export.
- Read an award with `get_procurement_award("78869")`.
- Look up a contract with `get_dpwh_project("25DQ0003")`. Check the date of the progress report.
- Read local financial statements with `get_lgu_finances("Tacloban", year=2025)`.
- Check the national tax allotment with `get_nta_allocation("Tacloban", fiscal_year=2026)`.

A budget ceiling, an award and an allotment each answer a different question.
Only a payment record can confirm a payment.

### Query the PSA statistical catalog

- "Find PSA tables that mention fertility." `search_psa_catalog`
- "Walk me through the poverty subject on OpenSTAT." `browse_psa_catalog`
- "What dimensions does this poverty table have?" `describe_psa_dataset`
- "Pull poverty incidence by island group for 2023." `query_psa_dataset`
- "What is the current inflation rate?" `get_inflation_stats`
- "What is the national unemployment rate?" `get_labor_stats`
- "Pull PSA health indicators for the latest year." `get_health_indicators`
- "What PSIC code covers rice farming?" `search_psic_codes`

`query_psa_dataset` needs an explicit value code for every dimension, refuses
`"all"` and `"*"`, and caps a query at 1000 cells. PSA answers a full-cube
request with an HTTP 403, so `describe_psa_dataset` first is the only way in.

### Check weather and environment

- "What is the 5-day forecast for Iloilo?" `get_weather_forecast`
- "Any weather alerts active in Bicol?" `get_weather_alerts`
- "How much solar radiation does Palawan get?" `get_solar_and_climate`
- "What is today's air quality in Manila?" `get_air_quality`
- "How did vegetation near Davao City change in 2025?" `get_vegetation_index`
- "List the latest PAGASA weather advisories." `list_pagasa_advisory_files`
- "What is the Philippine GDP per capita trend?" `get_world_bank_indicator`

### Read the 2025 election results

- "Walk the election tree down to precincts in Adams, Ilocos Norte." `browse_election_results`
- "Show me the vote tally for precinct 28010001." `get_election_return`

The archive froze on 2025-05-16, so these two read a fixed public record.
The tools retrieve and never interpret.

### Track new laws and find open datasets

- "What did the Official Gazette publish this week?" `get_official_gazette_feed`
- "Find Philippine flood datasets on HDX." `search_hdx_datasets`

Every HDX dataset carries its own license. Read `license_id` before reuse.

### Start from a prompt instead of a tool

Three MCP prompts pre-write the multi-step work, so a client can offer them
as slash commands or starting points.

- `area_briefing(location, language="en")` composes a full place briefing.
- `infra_accountability_scan(area)` walks the procurement review path.
- `psa_data_explorer(topic)` drives the search, describe, query loop.

One tool answers questions about the server itself. `get_data_freshness`
reports the running version, the tool count, every source with its cache
window and license, HTTP results and cache settings. The `observation_health` field covers validated profile and local data reads in this process.

Two MCP resources carry context a client can read without a tool call.

- `data://ph-civic/source-catalog` is the source, freshness, and license table.
- `data://ph-civic/civic-framing` is the language rule for accountability output.

Full signatures, arguments, and limits for all 47 tools:
**[docs/tool-reference.md](https://github.com/xmpuspus/ph-civic-data-mcp/blob/main/docs/tool-reference.md)**.

## A city comparison with sources

These examples use Python notation for MCP tool names and arguments. The client calls the server.
The [walkthrough](https://github.com/xmpuspus/ph-civic-data-mcp/blob/main/docs/README.md) shows the JSON arguments and how to read the export.

```python
get_local_indicators("Tacloban", metrics=["poverty_incidence_pct"])
get_area_profile("Tacloban", sections=["poverty", "people", "local_labor"], language="fil")
compare_areas(["Tacloban", "Cebu City"], ["poverty_incidence_pct", "local_employment_rate_pct"], "csv_long")
```

| Tacloban measure | 2023 | 2025 | Source |
|---|---:|---:|---|
| Families below the poverty line | 10.6% | 3.5% | [PSA Table 1a](https://psa.gov.ph/sites/default/files/phdsd/2025%20Full%20Year%20Official%20Poverty%20Statistics%20Report.pdf#page=27) |
| People below the poverty line | 15.5% | 6.2% | [PSA Table 2a](https://psa.gov.ph/sites/default/files/phdsd/2025%20Full%20Year%20Official%20Poverty%20Statistics%20Report.pdf#page=35) |
| Employment among labor force participants | Outside this extract | 95.2% preliminary | [PSA Region VIII Table 5](https://rsso08.psa.gov.ph/system/files/attachment-dir/SR-202605-0800-23%20Annual%202025%20LFS.pdf#page=9) |

The national rate for families was 6.4% in 2025. Tacloban was 2.9 percentage points below that figure.
The 95% confidence interval for the city estimate runs from 2.5% to 4.5%.
Use `en`, `fil` or `ceb` for a short briefing. The field names stay the same.

## Historical procurement needs a local import

Run the importer once on the machine that runs the server.

```bash
uvx --from ph-civic-data-mcp==1.0.0 ph-civic-procurement-cache --year 2025
```

The eight quarterly files produced a local index of about 550 MB in December 2026.
Set `PH_CIVIC_PROCUREMENT_ARCHIVE` to use the same custom folder in the importer and server.
The package excludes the archive.

For Docker, import on the host first.
Mount the index directory read-only and set the path inside the container.
Make sure the non-root container user can read the files.

The example uses Python 3 to get the absolute host path for Docker.
Choose a directory without commas or double quotes. Docker parses `--mount` as comma-separated fields.
For a custom directory, set `PH_CIVIC_PROCUREMENT_ARCHIVE` to the full path before import.
Use `"$HOME/civic-archive"` in the shell so it expands the home directory.

```bash
archive=${PH_CIVIC_PROCUREMENT_ARCHIVE:-${XDG_DATA_HOME:-$HOME/.local/share}/ph-civic-data-mcp/procurement}
archive=$(python3 -c 'import pathlib, sys; print(pathlib.Path(sys.argv[1]).expanduser().resolve())' "$archive")
docker run --rm -i --mount "type=bind,src=$archive,dst=/archive,readonly" \
  -e PH_CIVIC_PROCUREMENT_ARCHIVE=/archive ph-civic-data-mcp
```

An MCP client starts its own container. Set its command to `docker` and replace its entire `args` array with this one.
Replace `/absolute/path/to/index` with the host directory printed by `echo "$archive"` in the same shell.
For the Apple Silicon workaround, insert `"--platform", "linux/amd64",` after `"run",`.
Restart the client after saving the configuration.

```json
[
  "run", "--rm", "-i",
  "--mount", "type=bind,src=/absolute/path/to/index,dst=/archive,readonly",
  "-e", "PH_CIVIC_PROCUREMENT_ARCHIVE=/archive",
  "ph-civic-data-mcp"
]
```

See the [import and award walkthrough](https://github.com/xmpuspus/ph-civic-data-mcp/blob/main/docs/local-data.md#trace-an-award-to-a-project) for a single-quarter example.

```python
query_procurement_archive(year=2025, quarter=1, source_system="mPhilGEPS",
                          bid_reference="3843", stage="award")
```

The first quarter export includes a July award. Use `event_year` to filter dates separately.

The 2025 files contained 1,563,914 source rows. The importer indexed 1,554,166.
It excluded 9,243 rows without usable references and 505 with the wrong number of columns.
The legacy fourth quarter file lacked dated awards. Keep totals separate by source and check coverage before use.

## How to read gaps

List tools return a list on success. A failed request can return an object with `results` and `caveats`.
Check the status of each requested block before interpreting a missing value.

| `data_status` | Meaning |
|---|---|
| `success` | The request produced a usable result. Individual sections can still have gaps. |
| `empty` | The source did not return a row for this request. |
| `unavailable` | The source failed to respond, or sent an unreadable body. |
| `indeterminate` | The source answered, but the server cannot trust the result. |
| `invalid_request` | The caller sent a bad argument. Fix the argument named in `caveats`. |

When `partial` is true, individual observations can still be useful. Check `blocks`, `caveats` and each metric's own source.

## Sources and freshness

The catalog has 26 entries, including tools that combine several sources.
A cache lifetime limits reuse of a response. Check the observation period for the age of the figure.
The discovery test compares this table with the output of `scripts/render_source_matrix.py`.

This table describes the checkout. The published 1.0.0 package still reports older cache settings in `get_data_freshness`.
DPWH detail responses can stay in memory for one hour. The server builds each profile on request from its sections.

<!-- source-matrix:start -->
| Source | What it gives | Freshness | Cache TTL | License |
|---|---|---|---|---|
| PSGC | Place codes and names, region down to barangay | Bundled 2026 Q3 classification as of 30 September 2026 | See source | PSA via PSGC API, CC BY 4.0 unless indicated |
| PSA local statistics | Family and population poverty and annual employment | Bundled 2025 poverty report and selected 2024 and 2025 annual LFS data | See source | PSA, CC BY 4.0 unless indicated |
| PSA small area poverty | Estimated poverty among people with 90% intervals | Municipal estimates for 2018, 2021 and 2023 when covered | 24 h | PSA via BetterGov PlaceCheck, see provider terms |
| DBM COMPASS | National Tax Allotments by fiscal year | Fiscal years 2022 to 2027 in the FY 2027 workbook | 24 h | DBM public data, see COMPASS terms |
| COA financial statements | Reported LGU revenue, expenses, assets and liabilities | Available LGU fiscal years vary by statement | 24 h | COA via BetterGov Audits, see provider terms |
| PhilGEPS archives and awards | Historical procurement rows and award references | Award details cached for 1 h, locally installed exports by quarter | See source | PhilGEPS public data, see source terms |
| DPWH projects | Contract details and reported progress | The project response omits the date of the progress observation | 1 h | DPWH and BetterGov, see source terms |
| PHIVOLCS earthquakes | Earthquake events and full bulletins | 5-minute table refresh; bulletins published per event | 5 min | Public, PHIVOLCS public bulletin pages |
| PHIVOLCS volcanoes | Alert level and bulletin per monitored volcano | Daily bulletins per active volcano | 30 min | Public, PHIVOLCS public bulletin pages |
| PAGASA forecast | 10-day weather forecast, with an Open-Meteo fallback | Issued twice daily; Open-Meteo updates hourly | 1 h | Open-Meteo CC-BY 4.0 / PAGASA terms |
| PAGASA typhoons | Active typhoon bulletins and weather alerts | Cyclone bulletins cached for 10 min. Weather alerts recheck the homepage. | 10 min | Public, PAGASA bulletin pages |
| PhilGEPS notices / infra | Sampled notices and infrastructure counts. The open listing omits bid ceilings. | Latest ~100 bid notices, refreshed every 6h | 6 h | Public, PhilGEPS open notice listing |
| PSA OpenSTAT | Population, poverty, CPI, labor, health, and the full statistical catalog | Per-table vintage. Population: 2024 Census of Population (reference date 2024-07-01), with 2010, 2015 and 2020 by year. Family poverty incidence: see reference_year in the full-year result. CPI/inflation: latest published month (lagged). Labor Force Survey: monthly, annual summary preferred within the latest available year. Health (1D): per-indicator. | 24 h | PSA Open Data terms |
| Area profile (auto-stitch) | Place profile with optional sections and sourced figures | Built per request. Each section uses its own source period and cache. | See source | See each source, including COA via BetterGov for financial statements |
| NASA POWER | Daily solar irradiance and climate at any point | Daily, ~3-day latency | 24 h | Public domain (NASA) |
| Open-Meteo air quality | PM2.5, PM10, NO2, SO2, O3, CO, and AQI | Hourly | 15 min | Open-Meteo CC-BY 4.0 |
| Open-Meteo flood forecast | Daily GloFAS river discharge forecast for the nearest river cell | Daily GloFAS model run | 1 h | Open-Meteo CC-BY 4.0 |
| NASA MODIS NDVI | NDVI and EVI vegetation indices at any point | Historical 16-day composites. Terra observations ended on 1 December 2026. | 24 h | Public domain (NASA / ORNL) |
| USGS FDSN | Independent earthquake feed for comparison with PHIVOLCS | Real-time global feed | 10 min | Public domain (USGS) |
| NOAA IBTrACS | Historical tropical cyclone tracks through the Philippine AOR | Annual update | 24 h | Public domain (NOAA) |
| World Bank Open Data | Philippine macroeconomic indicators | Annual; lag varies by indicator | 24 h | World Bank Open Data CC-BY 4.0 |
| HDX | Humanitarian dataset search, with a per-dataset license | Per-dataset metadata_modified. Repeat searches can use cached results. | 6 h | HDX (Humanitarian Data Exchange) CKAN API, per-dataset license |
| Official Gazette RSS | Proclamations, memorandum circulars, and other government issuances | Publisher-provided dates in the RSS feed; update cadence is not guaranteed | 20 min | Public, Official Gazette government record, RA 8293 section 176 default |
| PAGASA public files | Raw advisory, bulletin, and storm surge PDF file listing | weather_advisory updates about every 6 hours; bulletin only while a cyclone is active; stormsurge has not published since 2019-12-02 | 15 min | PAGASA public files (pubfiles.pagasa.dost.gov.ph), government record |
| PSIC | Industrial classification code lookup, by code prefix or description | PSIC revisions change on the order of years | 24 h | PSA Philippine Standard Industrial Classification (PSIC), CC BY 4.0 |
| COMELEC 2025 election results | Precinct-level vote tallies, region down to barangay | Archive frozen 2025-05-16 10:00:09 AM | 24 h | Public, COMELEC 2025 election results archive |

<!-- source-matrix:end -->

Terra stopped collecting new observations on December 1, 2026. The historical
MOD13Q1 NDVI and EVI archive remains available. Some products from observations
from before the cutoff may still be delivered afterward.
See the [NASA Earthdata notice](https://www.earthdata.nasa.gov/data/alerts-outages/new-terra-observations-cease-december-1-2026)
and the [LP DAAC announcement](https://forum.earthdata.nasa.gov/viewtopic.php?t=8363).

`PAGASA_API_TOKEN` is optional. The forecast tool uses Open-Meteo when the token is absent.
Give latitude and longitude for a point outside the coordinate index.

The warning tool reads the PAGASA homepage on each call. If the homepage has warning panels, every panel must explicitly report an empty state to skip the fallback feed. The cyclone listing has its own ten-minute cache. A missing or ambiguous warning match
leaves coverage uncertain. Read the [warning limits](https://github.com/xmpuspus/ph-civic-data-mcp/blob/main/docs/tool-reference.md#get_weather_alerts).

For emergency decisions, check the official [PAGASA](https://bagong.pagasa.dost.gov.ph/) and [PHIVOLCS](https://www.phivolcs.dost.gov.ph/) bulletins.

The 2024 census is the default. The poverty extract covers 2021, 2023 and 2025 where published.
Local employment coverage varies by area. Municipal poverty estimates refer to people and include 90% confidence intervals.
The [data notes](https://github.com/xmpuspus/ph-civic-data-mcp/blob/main/docs/local-data.md) explain the scope and attribution.

## Development

```bash
git clone https://github.com/xmpuspus/ph-civic-data-mcp
cd ph-civic-data-mcp
uv sync --locked --extra dev
uv run pytest -m "not live"
uv run ruff check .
uv run ruff format --check .
uv run python -I scripts/check_installed.py
uv build
uvx twine check dist/*.whl dist/*.tar.gz
```

The offline suite covers Python 3.11 through 3.14 in CI. Use `uv run pytest -m live` for network checks.
Keep skipped sources separate from successful observations.
The project needs `fastmcp>=4.2.12,<5.0.0`. See the [maintainer guide](https://github.com/xmpuspus/ph-civic-data-mcp/blob/main/docs/maintainers.md)
for registration, data updates and the [release procedure](https://github.com/xmpuspus/ph-civic-data-mcp/blob/main/docs/releasing.md).

## More

- **[docs/tool-reference.md](https://github.com/xmpuspus/ph-civic-data-mcp/blob/main/docs/tool-reference.md)** for all 47 tools
- **[CHANGELOG.md](https://github.com/xmpuspus/ph-civic-data-mcp/blob/main/CHANGELOG.md)** for release history
- **[docs/SUBMISSIONS.md](https://github.com/xmpuspus/ph-civic-data-mcp/blob/main/docs/SUBMISSIONS.md)** for directory listings
- **[docs/fastmcp-4-evaluation.md](https://github.com/xmpuspus/ph-civic-data-mcp/blob/main/docs/fastmcp-4-evaluation.md)** for the original migration review
- Issues and pull requests: [github.com/xmpuspus/ph-civic-data-mcp](https://github.com/xmpuspus/ph-civic-data-mcp)

MIT licensed. Built by Xavier Puspus. Not affiliated with PSA, PHIVOLCS,
PAGASA, PhilGEPS, DPWH, NASA, NOAA, or the World Bank.
