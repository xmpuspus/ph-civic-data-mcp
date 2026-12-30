# Tool reference

This reference covers all 47 read-only tools in `ph-civic-data-mcp` 1.0.0.
Use the source and retrieval fields to trace results. See the
[response contract](#response-contract) for missing, partial and unavailable
data. See [worked examples](README.md) for complete MCP argument objects.

- [PSA OpenSTAT catalog](#psa-openstat-catalog)
- [PSA curated statistics](#psa-curated-statistics)
- [PSA classification (PSIC)](#psa-classification-psic)
- [Local statistics and public finance](#local-statistics-and-public-finance)
- [Locations (PSGC)](#locations-psgc)
- [Hazards](#hazards)
- [Weather](#weather)
- [Procurement and infrastructure](#procurement-and-infrastructure)
- [Elections (COMELEC 2025)](#elections-comelec-2025)
- [Composites](#composites)
- [Science and open data](#science-and-open-data)
- [Government record](#government-record)
- [Server](#server)
- [Prompts](#prompts)
- [Resources](#resources)
- [Response contract](#response-contract)

## PSA OpenSTAT catalog

Browse the catalog for the current subjects and datasets. Search by keyword to find candidate paths.
Describe each table before selecting its dimension codes.

### browse_psa_catalog

Lists one level of the catalog. Omit the path to read the subjects.

```python
browse_psa_catalog(path: str | None = None) -> dict
```

Returns: `path`, `parent_path`, `entries` (each with `id`, `title`, `type`
of `folder` or `dataset`, and a `path` to pass back), `folder_count`,
`dataset_count`, `caveats`. Pass a dataset entry's path to
`describe_psa_dataset` next.

On failure: an OpenSTAT outage returns `upstream_error: true`, with the real
error in `caveats`.

### describe_psa_dataset

Reads a dataset's dimensions and value codes before you query it.

```python
describe_psa_dataset(dataset_path: str) -> dict
```

Returns: `dataset_path`, `title`, `dimensions` (each with `code`, `label`,
`values`, `is_time_like`), `total_cells`, `max_cells_per_query`,
`time_dimensions`.

On failure: a malformed `dataset_path` returns `validation_error: true`. An
OpenSTAT outage returns `upstream_error: true`.

### query_psa_dataset

Runs one bounded query against a dataset and returns normalized rows.

```python
query_psa_dataset(
    dataset_path: str,
    selections: dict[str, list[str]],
    max_rows: int = 500,
) -> dict
```

Returns: `dataset_path`, `title`, `rows` (dimension codes, `labels`, and a
numeric or null value per row), `row_count`, `requested_cells`, `truncated`,
`reference_period`, `disclaimer`.

On failure: a missing dimension, `"all"`, `"*"`, or over 1000 cells returns
`validation_error: true` before the data POST. The server may first fetch metadata to check your choices.

### search_psa_catalog

Finds a dataset by keyword, without browsing level by level. New in 0.7.0.

```python
search_psa_catalog(keyword: str, limit: int = 20) -> dict
```

Returns: `keyword`, `matches` (each with `path` and `title`), `match_count`,
`total_available`, `limit` (1 to 100, default 20, capped at 100).

On failure: an empty keyword returns `validation_error: true`. An outage
during the catalog walk returns `upstream_error: true`.

Folder depth varies by subject. `1F/FY` reaches tables in two levels.
`2A/PPA/2025` needs three. Keep browsing until entries come back as
`"type": "dataset"`.

### Limits on `query_psa_dataset`

| Limit | Value | Why |
|---|---|---|
| Explicit selection per dimension | Required | PXWeb expands an unnamed dimension to every one of its values. |
| `"all"` and `"*"` | Rejected | PSA answers a full-cube request with an HTTP 403 from its WAF. |
| Cells per query | 1000 | The server counts cells before the data POST. |
| `max_rows` | 1 to 5000, default 500 | Clamped, never an error. |
| Path shape | Relative only | A scheme, host, query string, fragment, `..`, or odd character is rejected before any request. |

A rejected argument returns `validation_error: true` and says what to fix. An
OpenSTAT outage returns `upstream_error: true`. The two never overlap.

PSA writes a missing cell as `..`. Those arrive as `null`, never `0`.

`search_psa_catalog` builds one flattened index of the whole catalog on its
first call after a cold start. That walk can take a few minutes. The index
then caches for 24 hours, so a later search answers from memory.

### OpenSTAT example from 6 August 2026

This snapshot shows how to read the response. Catalog counts and dimension codes can change.

```
browse_psa_catalog()                      -> 27 subjects, including {"id": "1F", "title": "Poverty"}
browse_psa_catalog("1F")                  -> {"id": "FY", "title": "Full Year Poverty Statistics"}
browse_psa_catalog("1F/FY")               -> 27 datasets
describe_psa_dataset("1F/FY/0241F3DF013.px")
  -> dimensions: Major Island Group (6), Among Families/Population (2), Year (3)
  -> total_cells: 36
query_psa_dataset("1F/FY/0241F3DF013.px", {
    "Major Island Group": ["0", "2", "5"],
    "Among Families/Population": ["0"],
    "Year": ["2"],
})
  -> 3 rows, reference_period "2023"
  -> PHILIPPINES 10.9, NCR 1.1, Mindanao 17.6
search_psa_catalog("fertility")           -> matches naming the dataset path and title
```

The `psa_data_explorer` prompt drives the browse-describe-query
sequence.

## PSA curated statistics

### get_population_stats

Census population for a place. Defaults to the 2024 Census.

```python
get_population_stats(
    region: str | None = None,
    year: int | None = None,
    psgc_code: str | None = None,
) -> dict
```

Returns: `population`, `year`, `census`, `reference_date`, `geography`,
`geography_level`, `psgc_code`, `region`, `parent_region`,
`available_vintages`, `data_status`. `region` reads a PSA label such as
"NCR" or "City of Manila". `psgc_code` reaches a barangay, on the 2024
tables only, and does not combine with `region`.

On failure: an outage sets `upstream_error: true` and `data_status:
"unavailable"`. A bad `region` or `year` sets `validation_error: true` and
`data_status: "invalid_request"`. A code no census table carries sets
`data_status: "empty"`.

### get_poverty_stats

Full-year income poverty and subsistence incidence among families, in percent.
Check the measured geography and `reference_year`.

```python
get_poverty_stats(region: str | None = None) -> dict
```

Returns `poverty_incidence_pct`, `subsistence_incidence_pct`, `region`,
`reference_year`, and `source_table` when available. Omit `region`
to request the national figure. Exact city labels such as
`"City of Tacloban"` can use the bundled direct PSA family estimates.
City releases can return a null subsistence estimate. A missing incidence
measure can return `empty` or `indeterminate`. Check `caveats`.

Use [get_local_indicators](#get_local_indicators) for a named year's local
estimate, poverty among people, intervals, or a time series.

### get_inflation_stats

Headline year-on-year CPI inflation, latest published month.

```python
get_inflation_stats(area: str | None = None) -> dict
```

Returns: `headline_inflation_pct`, `area`, `reference_period`. `area` reads
a PSA region label or "Philippines". PSA publishes with a lag, so this is
the latest available month, not necessarily the current one.

On failure: an outage sets `upstream_error: true`. The server never caches
a failure.

### get_labor_stats

The [PSA Labor Force Survey rates table](https://openstat.psa.gov.ph/PXWeb/pxweb/en/DB/DB__1B__LFS/?tablelist=true)
updates monthly. Within the newest year with data, the tool prefers an
annual summary when available. Otherwise it uses the latest available month.
Check `reference_period` before comparing figures.

```python
get_labor_stats(region: str | None = None) -> dict
```

Returns: labor-force participation, employment, unemployment, and
underemployment rates, plus `reference_period`. The series is national
only. A `region` argument adds a warning. A missing or ambiguous indicator
label or code leaves that rate null with a warning. Unpublished cells stay
null and published zeros stay zero.

On failure: an outage sets `upstream_error: true`. The server never caches
a failure.

### get_health_indicators

National health indicators from the PSA Health subject.

```python
get_health_indicators(indicator: str | None = None) -> dict
```

Returns the headline set when you omit the indicator (maternal mortality
ratio, total fertility rate). `indicator` fuzzy-matches any table under the
Health subject, browse-discovered, never hardcoded.

On failure: an outage sets `upstream_error: true`. The server never caches
a failure.

Table paths come from the browse API, never a hardcoded value. Poverty
discovery walks the catalog by title, because PSA moved that subtree from
`DB/1E/FY` to `DB/1F/FY` and the old path now returns 404.

Read the vintage from each response's reference field. The OpenSTAT `updated`
timestamp is server wall clock, not data vintage.

## PSA classification (PSIC)

### search_psic_codes

Finds a PSIC code by description keyword or by code prefix.

```python
search_psic_codes(query: str, limit: int = 20) -> dict
```

Returns: `query`, `matches` (each with `code`, `level`, `description`),
`match_count`, `total_codes`, `truncated`, `data_status`. `limit` is 1 to
100. A query of only digits matches a code prefix. Any other query matches
a whole word in the description, case-insensitive.

On failure: an empty, over-long, or non-printable `query`, or a `limit`
outside 1-100, returns `validation_error: true`. A Cloudflare challenge in
place of the table returns `data_status: "unavailable"`. A missing or empty
PSIC table returns `data_status: "indeterminate"`.

PSA publishes the full 1362-row table on one public page. The
first call fetches and caches it for 24 hours, so a later query answers
from memory.

## Local statistics and public finance

### get_local_indicators

Read annual local poverty and labor estimates for a PSGC place or the
Philippines.

```python
get_local_indicators(
    location: str, year: int | None = None, metrics: list[str] | None = None
) -> dict
```

Choose `poverty_incidence_pct` for families, `population_poverty_pct`
for people, or `local_employment_rate_pct` for published annual labor
markets. Omit `year` for the available history. Read each observation's
own geography, method, period, source and uncertainty.
A successful result can carry `partial: true` and `upstream_error: true` if another requested series failed.
See the [data notes](local-data.md) before comparing places.

Direct PSA poverty estimates and municipal small-area estimates use
different methods.
A censored value can carry a qualifier such as `below 0.05%` with a
null exact number. Annual labor coverage is limited to supplied PSA
release rows. Uncovered places and years do not borrow a parent value.

### get_lgu_finances

Read published COA accounts through BetterGov for a province, city, or
municipality with a matched PSGC identifier.

```python
get_lgu_finances(location: str, year: int | None = None) -> dict
```

Omit `year` for available reports. Nominal peso amounts include
published assets, liabilities, revenue and expenses where supplied.
Report evidence includes the fiscal year, accounting standard, transfer
treatment, and source filename and page. `source_url` links to the
provider's record. A missing statement or fiscal year can return
`empty`. Compare common fiscal years, accounting standards, LGU
levels and transfer definitions.

### get_nta_allocation

Read published DBM National Tax Allotment shares for a local government.

```python
get_nta_allocation(location: str, fiscal_year: int | None = None) -> dict
```

The DBM COMPASS FY 2027 workbook covers fiscal years 2022 to 2027.
Omit `fiscal_year` to read its latest column. The tool supports regions,
provinces, cities, municipalities and barangays when a published row matches.

Report `allocation_php` with `source_geography`, `fiscal_year`, `source_sheet`,
`source_row`, `source_column`, and the source link. A published NTA share is
an allocation. COA accounts record receipts and expenses separately.

## Locations (PSGC)

### resolve_ph_location

Resolves names and codes against the installed Philippine Standard
Geographic Code publication.

```python
resolve_ph_location(query: str) -> dict
```

Try `"Barangay 1, Caloocan City"`, `"Bacolod City"`,
`"Negros Island Region"` or `"0831600000"`. The resolver accepts
nicknames such as QC and CDO. Use a qualified name or a code when several
places share a name. A qualified search must match the specific place
and its named parents.

Check `matched`, `ambiguous`, `alternatives`, and `alternative_count`.
An ambiguous result has `matched: false` and lists candidate codes and
parents. An unmatched place also returns `matched: false`. An unreadable publication
returns `unavailable`.

A match gives the current `psgc_10digit_code` and PSGC edition. The legacy
`psgc_code` field uses the unique nine-digit correspondence code when
available. It falls back to the current code otherwise. Keep codes as
strings. Administrative parent fields and geographic province fields
can differ for highly urbanized cities. Use point coordinates for map
or site questions.

### list_admin_units

Browse the installed PSGC publication.

```python
list_admin_units(
    parent_code: str | None = None,
    level: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[dict] | dict
```

Omit the filters to list regions. Pass only a parent code to list its
usual child units. Supply a level to browse descendants farther down
the hierarchy. Available levels include regions, provinces, cities,
municipalities, special areas, sub-municipalities, and barangays.

Responses include both code fields and the edition. Use `limit` (up to
500) and `offset` to page. A malformed code or unsupported level returns
`invalid_request`. An unreadable publication returns `unavailable`.

### get_location_hierarchy

Read a PSGC record's administrative chain.

```python
get_location_hierarchy(psgc_code: str) -> dict
```

Pass the current code or a unique correspondence code. `chain` runs
from the region to the selected record, with paired codes, names and
levels. A highly urbanized city's geographic province can be separate
from its administrative chain. Consult `geographic_province_code`
before interpreting physical location.

A malformed code returns `invalid_request`. A code outside the installed
edition returns `empty`. An unreadable publication returns `unavailable`.

## Hazards

### get_latest_earthquakes

Read recent events from the PHIVOLCS listing.

```python
get_latest_earthquakes(
    min_magnitude: float = 1.0,
    limit: int = 20,
    region: str | None = None,
    center_lat: float | None = None,
    center_lon: float | None = None,
    radius_km: float | None = None,
) -> list[dict] | dict
```

Give all three distance arguments to filter by epicenter distance from a
point. Each match then includes `distance_km`. `region` is a substring
filter on the event's reported location. `limit` caps at 100.

Event times include the Philippine offset where the listing omits it.
A record can carry `feed_rows_incomplete` when the parser could use
only part of the listing. If filters remove every usable row from an incomplete feed,
the tool reports `indeterminate`. Check event times before drawing conclusions about a period.

A fetch or parse failure returns an error envelope. An invalid radius or
incomplete coordinate set returns `invalid_request`.

### get_earthquake_bulletin

Read a PHIVOLCS bulletin using the link from an earthquake record.

```python
get_earthquake_bulletin(bulletin_url: str) -> dict
```

Returns the event's `magnitude`, depth, location, local time and any parsed
intensity reports, along with the bulletin URL. An unreadable bulletin
returns `indeterminate`. A missing archive page can return `empty`.

Skip records with a null `bulletin_url`. Use the HTTPS link from the listing.
The tool checks the PHIVOLCS host and HTTPS URL and rejects invalid destinations with `invalid_request`.
It does not compare the path with a saved list of bulletins.
A transport failure returns `unavailable`.

### get_volcano_status

Read PHIVOLCS volcano alert levels from published bulletins.

```python
get_volcano_status(volcano_name: str | None = None) -> list[dict] | dict
```

Returns recent bulletin records nationally or for the named volcano, such
as Mayon, Taal, Kanlaon or Bulusan. An unreadable detail page leaves its
level null and adds a row-level error. An unavailable bulletin listing
returns an error envelope. Follow each record's official bulletin link
for its scope and dates.

### get_usgs_earthquakes_ph

Philippine-bbox earthquakes from the USGS global network.

```python
get_usgs_earthquakes_ph(
    start_date: str | None = None,
    end_date: str | None = None,
    min_magnitude: float = 4.0,
    limit: int = 50,
    center_lat: float | None = None,
    center_lon: float | None = None,
    radius_km: float | None = None,
) -> list[dict] | dict
```

Returns: a list of events inside the PH bounding box, with international
Mww/Mwc size ratings and depth. The same `center_lat`/`center_lon`/
`radius_km` distance filter as `get_latest_earthquakes` adds `distance_km`
per event.

On failure: giving only some of the three distance arguments returns
`validation_error: true`. An outage returns `upstream_error: true`.

### get_historical_typhoons_ph

Read NOAA IBTrACS records for Western Pacific tropical cyclones.

```python
get_historical_typhoons_ph(
    year: int | None = None,
    limit: int = 30,
    start_year: int | None = None,
    end_year: int | None = None,
    center_lat: float | None = None,
    center_lon: float | None = None,
    radius_km: float | None = None,
) -> list[dict] | dict
```

Without a season filter, the tool reads the last-three-years feed.
Use `year` or `start_year` with an optional `end_year`, from 1980
through the current season. The tool uses PAGASA's published PAR boundary.
It reports storm intensity, pressure, track period and whether a recorded
point fell inside that boundary.

Pass all three point arguments to find tracks with a recorded sample
within the radius, up to 1,000 km. Nearby mode includes samples outside
the PAR. Check `passed_within_par`, `closest_sample_km` and
`closest_sample_time_utc` separately. Sample distances alone cannot
measure local impacts or interpolate the closest pass between readings.

### get_flood_forecast

Daily river discharge forecast for a Philippine place, from Open-Meteo's
GloFAS flood model.

```python
get_flood_forecast(location: str, forecast_days: int = 7, past_days: int = 0) -> dict
```

Returns: `location`, `latitude`, `longitude`, `days` (a list of `date`,
`river_discharge_m3s`, `river_discharge_max_m3s`, `river_discharge_min_m3s`),
`units`, `forecast_days`, `past_days`, `note` (the reading is a model value
for the nearest river cell, not a gauge). `forecast_days` runs 1 to 30.
`past_days` runs 0 to 30.

On failure: an unresolved `location`, or a `forecast_days` or `past_days`
outside its range, returns `data_status: "invalid_request"`. A PSGC outage
during location lookup, or an Open-Meteo fetch failure, returns
`data_status: "unavailable"`. A response that lacks readable daily dates
returns `data_status: "indeterminate"` and is never cached.

`get_earthquake_bulletin` only accepts a PHIVOLCS host. PHIVOLCS serves a
broken certificate chain, so it is the one source behind a dedicated client
with verification off. That exception never reaches another host.

## Weather

### get_weather_forecast

Read up to ten days of forecast data for a Philippine place or point.

```python
get_weather_forecast(
    location: str,
    days: int = 3,
    latitude: float | None = None,
    longitude: float | None = None,
) -> dict
```

The server can use the optional PAGASA TenDay token for named places.
Open-Meteo is the fallback and the source for explicit coordinates.
Give both coordinates together. Read `data_source`, `source_url`
and `days`. The `forecast_issued` field stays null when the source
response omits the issue time. Retrieval time is separate.

Some places need caller-supplied coordinates. If the tool cannot find a
point, it returns `empty` and a coordinate suggestion. A source response
that lacks usable observations returns `indeterminate`.

### get_active_typhoons

Read the current PAGASA cyclone bulletin page.

```python
get_active_typhoons() -> list[dict] | dict
```

A parsed bulletin has its actual issue time, `valid_until`,
`bulletin_url`, and any usable named wind signals. An explicit PAGASA
no-cyclone marker can produce an empty list. Expired or unrecognized
bulletins produce `indeterminate`. For current warning decisions,
use the original PAGASA bulletin. The cyclone tool can reuse a response for ten minutes.

### get_weather_alerts

Read public PAGASA weather warnings and advisories.

```python
get_weather_alerts(region: str | None = None) -> list[dict] | dict
```

The server reads the PAGASA homepage on every call.
The tool looks for an explicit empty marker in each active warning panel.
If it finds panels and all have the marker, it returns an empty list.
This check only looks for the marker. It cannot detect conflicting text inside the same panel.

If any panel lacks the marker, the tool checks the Common Alerting Protocol (CAP) feed.
It also checks CAP if the homepage lacks panels or the request fails.
It excludes expired or cancelled alerts.
If the tool cannot confirm the warning state, it returns an error envelope.

A published PSGC geocode takes precedence over a text match. With text alone, a shared name can mislead.
Use `Ilocos Region` for the region. An uncoded Caraga label can also refer to the municipality.

The tool recognizes `Region IV-B` as MIMAROPA. Other spellings can escape the filter.
An empty filtered list only describes matches in that response.
Check the [official bulletin](https://bagong.pagasa.dost.gov.ph/) and affected areas before acting.

### list_pagasa_advisory_files

Lists PAGASA public advisory, bulletin, or storm surge PDF files, newest first.

```python
list_pagasa_advisory_files(kind: str = "weather_advisory", limit: int = 20) -> dict
```

Reads the nginx directory listing at
`pubfiles.pagasa.dost.gov.ph/tamss/weather/<kind>/` and returns each PDF's
name, URL, last-modified time, and size. `kind` is `weather_advisory`,
`bulletin`, or `stormsurge`. Returns file URLs only, never PDF bytes.

Returns: `kind`, `folder_url`, `files` (name, url, last_modified,
size_bytes), `file_count` (before the `limit` cut), `latest_name`,
`latest_url`, `latest_modified`. The `stormsurge` kind always adds a warning
to `caveats` that the folder has not published since 2019-12-02.

On failure: an unknown `kind`, or a `limit` outside 1 to 100, returns
`validation_error: true`. A 404 or a page with zero files returns
`data_status: "indeterminate"`. An unreachable host returns
`data_status: "unavailable"`.

## Procurement and infrastructure

### search_procurement

Keyword search within the current PhilGEPS public notice listing.

```python
search_procurement(
    keyword: str,
    agency: str | None = None,
    region: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    limit: int = 20,
) -> list[dict] | dict
```

Returns a list of matches from the first page of the public notice listing.
Each record can carry window coverage and a notice URL. Region filtering
uses the procuring entity. Use the archive tool for dated export files.

On failure: an outage returns `{results: [], upstream_error: true,
caveats}`, never cached.

### get_procurement_summary

Summarize the current public notice sample.

```python
get_procurement_summary(
    agency: str | None = None,
    region: str | None = None,
    year: int | None = None,
) -> dict
```

Read `total_count`, `by_mode`, `by_region`, `top_agencies` and `reference_period` for the sample.
The region comes from the notice first, then the agency text. `total_value_php` stays null.
Check `rules_evaluated` and `rules_not_computable`.

An outage sets `upstream_error: true` and leaves the breakdowns empty.
The zero in `total_count` then serves as a placeholder. It cannot confirm that the agency published zero notices.

### search_infra_projects

Search the infrastructure subset of the first public notice page.

```python
search_infra_projects(
    keyword: str | None = None,
    region: str | None = None,
    province: str | None = None,
    year: int | None = None,
    min_cost_php: float | None = None,
    status: str | None = None,
    limit: int = 25,
) -> list[dict] | dict
```

Returns: a list, each with `project_id`, `title`, `agency`, `cost_php`
(null for the current open listing), `progress_pct`, `status`,
`lat`/`lng`. `limit` caps at 100.

A minimum cost filter excludes notices with unknown budgets.

On failure: an outage returns `upstream_error: true`.

### get_infra_project

Read the available record for one infrastructure notice in the current sample.

```python
get_infra_project(project_id: str) -> dict
```

Returns: full project fields (`cost_php`, `progress_pct`,
`funding_source`, `contractor`, coordinates, documents) where the upstream
listing exposes them, null otherwise.

On failure, the tool rejects a blank `project_id` before querying the
listing. An outage returns `upstream_error: true`.

### summarize_infra_spending

Aggregate the sampled infrastructure notices by category, region or agency.
The legacy tool name refers to the original source interface.

```python
summarize_infra_spending(
    region: str | None = None,
    year: int | None = None,
    funding_source: str | None = None,
) -> dict
```

Returns: `total_count`, `total_value_php`, `by_category`, `by_region`,
`top_agencies`, `rules_evaluated`, `rules_not_computable`, `sample_size`,
`sufficient_for_per_capita`, `coverage_caveat`. The current listing omits bid ceilings.
The parser leaves each budget null, so `approved_budget_count` is zero and `total_value_php` is null.
Use [award details](#get_procurement_award) or [archive records](#query_procurement_archive) for amounts where available.

The sample cannot support a per-capita rate or a full-year expenditure figure.
The tool ignores `funding_source` and leaves `by_funding_source` empty.
An outage sets `upstream_error: true`. Check `rules_not_computable` before using a breakdown.

### flag_infra_anomalies

Flags PhilGEPS infra notices for further review, never as accusations.

```python
flag_infra_anomalies(
    region: str | None = None,
    province: str | None = None,
    min_cost_php: float = 50_000_000,
) -> dict
```

Returns: flagged items, each with the rule that fired
(`high_cost_no_published_progress`, `hazard_overlap`,
`duplicate_titles_same_agency`) and the evidence. `high_cost_no_published_progress`
needs a bid ceiling at or above `min_cost_php` and missing progress.
The current listing supplies neither field, so these notices cannot trigger the budget rule.

The `hazard_overlap` rule searches notice titles for place-name text from earthquake or wind-signal data.
It can match part of a longer word. For example, `Samar` also matches `Samaritan`.
A text match cannot confirm exposure at the project site. Check the location and the original bulletin separately.

The response carries one disclaimer for all flagged items. Use these leads to check the records.
A pattern can have a legitimate explanation. The sample covers the first page of notices.
Missing location text can lower filtered counts. Check `upstream_error` and warnings for source failures.

### get_procurement_award

Read a first-party modern PhilGEPS award record.

```python
get_procurement_award(award_reference: str) -> dict
```

Use the numeric award reference from the public board, such as `"78869"`.
The record can include the related bid reference, approved budget,
reported contract amount, award date, contractor or supplier, and
project location where PhilGEPS publishes those fields. The award amount
does not prove payment. An HTTP 404 returns `empty`. Unreadable
details or a mismatched record return `indeterminate`. The detail cache lasts one hour.

### query_procurement_archive

Query locally indexed official PhilGEPS export files.

```python
query_procurement_archive(
    year: int,
    quarter: int | None = None,
    keyword: str | None = None,
    bid_reference: str | None = None,
    award_reference: str | None = None,
    buyer_region: str | None = None,
    stage: str = "tender",
    limit: int = 20,
    event_year: int | None = None,
    project_location: str | None = None,
    source_system: str | None = None,
) -> dict
```

Install the needed [official exports](https://philgeps.gov.ph/CmsHomePages/open-data)
with `ph-civic-procurement-cache --year 2025`. The command reads published
files and builds local SQLite indexes. Configure their location with
`PH_CIVIC_PROCUREMENT_ARCHIVE`.

The tool lists missing partitions. It gives an install command only when it cannot load any requested partition.
Set `limit` from 1 to 100. See the [worked import](local-data.md#trace-an-award-to-a-project).

A partial result can carry usable rows with `indeterminate` status.

`year` and `quarter` select export files. `event_year` filters
tender publication or award dates separately. Choose `stage="tender"`
or `stage="award"` and inspect totals by source system. Sources are
`"PhilGEPS 1.5"` and `"mPhilGEPS"`.

Buyer region and delivery location
refer to different fields. Delivery location uses the source text.
Monetary subtotals use decimal PHP strings. Cross-system overlap and
unpublished or conflicting amounts limit what these figures can support.

For an unambiguous award marked `Updated` or `Updated/NTP Issued`,
`source_contract_amount_php` keeps the reported amount. The tool excludes
it from the subtotal and returns `amount_excluded_reason`.

Legacy award `5450437` appears in the third quarter of 2024. Its award
date falls in March 2025. Look up DPWH contract `25DQ0003` separately.

### get_dpwh_project

Read one project by its DPWH contract ID.

```python
get_dpwh_project(contract_id: str) -> dict
```

Try `"25DQ0003"`. Returns reported progress and status, contract dates,
budget, award amount, location and any supplied documents. Check `via`
for the source used. The BetterGov proxy can supply a fallback. The detail cache lasts one hour.

Check the coordinate verification flag and source warnings before using
the location. Unpublished dates and vendor payments stay null.

## Elections (COMELEC 2025)

The archive froze on 2025-05-16 at 10:00:09 AM. It is a fixed public
record, not a live feed.

### browse_election_results

Walks the region, province, city, barangay, and precinct tree.

```python
browse_election_results(code: str = "0") -> dict
```

Returns: `code`, `level`, `children` (each with `code`, `name`,
`category_code`, `master_code`), `child_count`, `truncated`,
`data_frozen_at`.

On failure: a code that is not `"0"`, a region code, or 7 digits returns
`validation_error: true`. An outage returns `upstream_error: true`.

### get_election_return

Reads one precinct's official vote tally.

```python
get_election_return(precinct_code: str) -> dict
```

Returns: `information` (machine ID, location, voting center, voter
counts), `total_er_received`, `national_contests` and `local_contests`
(each with `contest_code`, `contest_name`, `statistics`, `candidates`).

On failure: a `precinct_code` that is not 8 digits, or an unknown one,
returns `validation_error: true`. A malformed body returns `data_status:
"indeterminate"`. An outage returns `upstream_error: true`.

## Composites

### get_area_profile

Get a sourced briefing and civic observations for one resolved place.

```python
get_area_profile(
    location: str,
    sections: list[str] | None = None,
    language: str = "en",
    latitude: float | None = None,
    longitude: float | None = None,
) -> dict
```

Give a qualified place or a PSGC code. If several places match, use
`resolved.alternatives` to ask the user which one they mean. Choose sections to limit provider calls.

Choose from `population`, `poverty`
(families), `people` (poverty among people), `local_labor`, `inflation`,
`labor` (national), `finance`, `hazard`, `weather`, `infra`, and
`national_reference`. Omit `sections` for all applicable blocks.
`language` accepts English (`en`), Filipino (`fil`) and Cebuano
(`ceb`). Supply both point coordinates for location-specific weather
or seismic activity when the place lacks a known reference point.

Read `observations` for the measured geography, reference period,
denominator, available uncertainty and source. Read `blocks` and
`caveats` for missing or skipped sections and upstream errors.
Useful sub-results can stay available when a sibling fails.

Legacy fields `demographics`, `economy`, `procurement`, `hazard`,
`weather`, `correlations` and `national_reference` stay available.
The per-100,000 procurement rate stays null. A sample from the rolling
listing cannot support that rate. Regional CPI and national labor can
supply context for a local profile. Compare population share or a family
poverty gap only when the local and national figures use compatible
geography, periods and definitions.

### assess_area_risk

Report nearby earthquake observations, scoped warnings and national
volcano bulletin context.

```python
assess_area_risk(
    location: str,
    radius_km: float = 100.0,
    center_lat: float | None = None,
    center_lon: float | None = None,
) -> dict
```

Resolve the place by PSGC. Use both coordinates to supply an exact
earthquake search point. Otherwise the tool uses a known place point
when available. `earthquake_activity` describes the source window,
event count, radius, largest reported `magnitude` and sampled events. The legacy
30-day count and maximum stay null if the listing starts within that
window, has unreadable rows or lacks an event in the last 24 hours.

The last event is a proxy for freshness. The feed does not publish
a completeness timestamp. The legacy `earthquake_risk_level` stays null. Use the
`site_hazard_assessment_url` for site exposure.

Local wind signals need a confirmed publication, effective time and
area match. A null signal means the tool could not confirm the local
state.

The tool sets `typhoon_signal_active` to false only when both calls succeed and the cyclone list is empty.
The returned warnings must also lack any tropical cyclone wind signal (TCWS).
A TCWS for another province can leave the local value null.

The cyclone list can come from the ten-minute cache. The homepage can give an empty warning result without a CAP request.
A false value describes those responses. Check the official bulletin before making a safety decision.

Volcano alerts keep national scope. Read
`blocks` and `caveats` before interpreting a partial result.

### compare_areas

Compare two to five places side by side.

```python
compare_areas(
    locations: list[str],
    metrics: list[str] | None = None,
    format: str = "json",
) -> dict
```

Default columns stay compatible with earlier releases.

- `population`, `population_year`, `poverty_incidence_pct`, `poverty_year`
- `headline_inflation_pct`, `employment_rate_pct`, `infra_notice_count`,
  `earthquake_risk_level`

Request new metrics explicitly using `population_poverty_pct`,
`local_employment_rate_pct`, `revenue_php`, `expenses_php`,
`assets_php`, or `liabilities_php`. The tool requests only the profile
sections those metrics need.

`rows` preserves the original place-by-metric view. `comparison_receipt`
carries demographic and economic evidence. For each metric, read
`comparability` and `observation_rows` for the measured area, source,
period, method, flags and reasons. A single `comparable` flag does not
explain which metrics support comparisons. Legacy risk, national labor,
and sampled notices cannot support local rankings. Years describe the
reference period.

Use `format="csv"` for the original wide table or
`format="csv_long"` for one observation per row with provenance and a
comparability decision. Unknown values stay blank. Invalid arguments
return `invalid_request`. Unresolved places still receive a row.

## Science and open data

### get_solar_and_climate

Reads NASA POWER daily irradiance, temperature, precipitation, wind.

```python
get_solar_and_climate(
    latitude: float,
    longitude: float,
    start_date: str | None = None,
    end_date: str | None = None,
) -> dict
```

Returns: daily shortwave irradiance, 2m temperature, precipitation, 2m wind
speed for any coordinate. `start_date` defaults to 14 days ago.

On failure: an outage returns `upstream_error: true`.

### get_air_quality

Reads real-time air quality for one of about 80 major PH cities.

```python
get_air_quality(location: str) -> dict
```

Returns: PM2.5, PM10, CO, NO2, SO2, O3, European AQI, US AQI with a
category. Timestamps are now genuine UTC, requested from Open-Meteo as UTC.

On failure, the tool reports when it cannot find a forecast point.
An outage returns `upstream_error: true`.

### get_vegetation_index

Reads NASA MODIS NDVI and EVI time series for any coordinate.

```python
get_vegetation_index(
    latitude: float,
    longitude: float,
    start_date: str | None = None,
    end_date: str | None = None,
) -> dict
```

The historical MOD13Q1 product uses 250 m pixels and 16-day composites.
[NASA ended new Terra observations on 1 December 2026](https://www.earthdata.nasa.gov/data/alerts-outages/new-terra-observations-cease-december-1-2026).
Check each sample date and both bands. One band can be missing.

On failure: an outage returns `upstream_error: true`.

### get_world_bank_indicator

Reads a Philippine macro indicator by code or alias.

```python
get_world_bank_indicator(indicator: str, per_page: int = 20) -> dict
```

Returns: the latest `per_page` observations for the indicator, most recent
first. Accepts a World Bank code (`NY.GDP.MKTP.CD`) or an alias (`gdp`,
`poverty_ratio`, `inflation`).

A numeric row needs the requested `indicator.id` and either `countryiso3code`
(PHL) or `country.id` (PH or PHL). Missing identity or conflicting country
or series information makes the whole page `indeterminate`. The tool skips null rows.
It does not cache pages with a conflicting identity. An invalid code format returns `validation_error: true`
before any upstream call.

### search_hdx_datasets

Finds Philippine datasets on the Humanitarian Data Exchange (HDX) by
keyword. Each dataset carries its own license, so read `license_id` before
reuse. The search cache lasts six hours.

```python
search_hdx_datasets(query: str, rows: int = 10) -> dict
```

Returns: `query`, `total_count`, `datasets` (each with `name`, `title`,
`organization`, `license_id`, `license_title`, `license_url`,
`last_modified`, `num_resources`, `hdx_url`, and up to 20 `resources` with
`name`, `format`, `url`, `size`, `last_modified`), `rows` (1 to 50, default
10). Results sort by `metadata_modified` descending. An unmatched query
returns `data_status: "empty"` with an empty list.

On failure: an empty query, a query over 200 characters, or `rows` outside
1 to 50 returns `validation_error: true`. A body whose `success` field is
not true, or whose `results` is not a list, returns
`data_status: "indeterminate"`. An outage returns `upstream_error: true`.

## Government record

### get_official_gazette_feed

Reads the Official Gazette's own RSS feed of laws and issuances.

```python
get_official_gazette_feed(page: int = 1) -> dict
```

Returns: `page`, `items` (title, link, pub_date, creator, categories, guid,
description), `item_count`, `feed_title`, and `feed_link`, ten issuances per
page, newest first. `page` runs from 1 to 50.

On failure: a `page` outside 1 to 50 returns `validation_error: true`. This
host returns a Cloudflare block page on every other path, and on a HEAD
request even on `/feed/`, so this tool sends only a GET to `/feed/` or
`/feed/?paged=<page>`. A block page returns `upstream_error: true`, never an
empty item list.

## Server

### get_data_freshness

Read the server version, source catalog, and health from this process.

```python
get_data_freshness() -> dict
```

Check `server_version`, `transport`, and `tool_count` for the
running server. `psgc_release` describes the installed geographic
edition. `sources` lists source URLs, expected updates, cache TTLs and
license notes.

`source_health` reports HTTP transport results seen by this process.
`observation_health` covers validated profile and local data reads in this process.
It records the last usable periods and failures. Both start empty in a fresh process.

`asof` is the time of this call.
The legacy `cache_age` field reports per-cache sizes and configured
TTLs. Check individual responses for observation and retrieval dates.

The server does not use the configured `area_profile` cache. It builds a profile for each request.
This tool does not query upstream services.

## Prompts

| Prompt | Arg | Sequence it drives |
|---|---|---|
| `area_briefing` | `location`, optional `language` | Resolve the place and explain each fact with its geography, period, scope and source |
| `infra_accountability_scan` | `area` | Start with the sample, then check archive coverage, official award details and known DPWH contracts |
| `psa_data_explorer` | `topic` | Browse, describe, and query the OpenSTAT catalog with explicit codes |

## Resources

| URI | Contents |
|---|---|
| `data://ph-civic/source-catalog` | Every upstream source with URL, freshness, cache TTL, and license |
| `data://ph-civic/civic-framing` | The framing and disclaimer that applies to every accountability result |

## Response contract

List tools return a list on success. An empty list describes the source
and filters for that call. An error envelope can also carry
`results: []`. Read its status before interpreting the result.

| `data_status` | Meaning |
|---|---|
| `success` | The tool returned usable data. Read row and block coverage. |
| `empty` | The source answered and the requested fact or record is absent from its coverage. |
| `unavailable` | The tool could not get the required source or installed data. |
| `indeterminate` | The tool could only establish part of the result or could not verify the source response. |
| `invalid_request` | The request needs a different argument. |

Composites can include valid `observations`, archive `results`, or
hazard sub-blocks beside a warning about partial data. Preserve the
usable rows and qualify the scope. Older tools may use `upstream_error`
or `validation_error` without a status. Check `caveats` as well.

Use `source_url` and the table, rows, and page fields when available.
`data_retrieved_at` describes retrieval or assembly. Cached responses can keep an earlier time.
Use the reference period for when the estimate applies. Warning validity,
published update time and cache settings describe different conditions.
Keep unknown and censored values separate from a published zero.
