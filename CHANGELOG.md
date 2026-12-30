# Changelog

All notable changes to `ph-civic-data-mcp` are recorded here. Format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Documentation and source metadata

- Pin the client examples to 1.0.0 and add Docker startup and connection checks.
- Show how to trace one award from a quarterly export to a DPWH project.
- Clarify warning coverage, missing observations and the limits of procurement totals.
- Report the one-hour DPWH cache and per-call profile assembly in the source catalog.
- Check documented arguments, defaults, prompts and resource URIs against MCP discovery during offline tests.

## [1.0.0] - 2026-12-30

### Local accounts, allotments and public contracts

- Resolve names and both code lengths with the 2026 Q3 PSGC. Use parent names to narrow the choices.
- Read family and population poverty separately, with published uncertainty.
- Compare local employment rates in areas that have annual survey data.
- Read COA accounts, DBM tax allotments, PhilGEPS awards and DPWH contract progress.
- Import available quarterly archives with `ph-civic-procurement-cache --year 2025`.
- Select profile sections and a short English, Filipino or Cebuano briefing.
- Export comparisons with `format="csv_long"`. Check the measurement status separately from HTTP health.

### Migration from 0.8

- Treat unresolved places and missing warning coverage as unknown.
- The earthquake risk field is null. Use the activity record and its time and distance limits.
- Sampled procurement matches cannot show annual spending. The per-capita field stays null.
- A missing poverty cell and a forecast without coordinates now carry the empty status.
- Check block states, alternatives and comparability for each metric before you show a value.

### Changes from the 0.8.1 development branch

### Added

- Economic comparison receipts name each observation's source, geography,
  reference period, and missing-data status. Shared national employment
  data and regional inflation are not presented as city-level comparisons.

### Fixed

- MODIS vegetation queries split long date ranges into bounded requests,
  preserve successful partial results, and do not cache incomplete ranges.
  The documentation separates Terra's observation cutoff from publication
  of archived products.
- Flood forecasts with no usable discharge values are indeterminate rather
  than normal empty results.
- Area profiles report the geography of the inflation observation.
- Freshness metadata distinguishes check time and configured cache TTLs
  from observation time and actual entry ages.

### Changed

- FastMCP's minimum is now 4.2.7, and httpx2 is declared explicitly.
- Release workflows include stronger package-provenance and installed
  dependency-closure checks.

### Known limitations

- The December 21 scheduled live check failed on IBTrACS, COMELEC, and the
  Official Gazette. Offline CI and package builds pass independently; this
  does not establish availability of those upstream sources.

## [0.8.0] - 2026-09-04

`v0.8.0` adds six sources and seven tools, which takes the surface from 34
to 41 tools across 19 public sources. Eleven candidates went through the
admission gate (machine-readable, legal, bounded, testable offline,
operationally supportable). Six passed, four are deferred, one is rejected,
and the ledgers with live probes and fixtures record every verdict. The
server now runs on FastMCP 4. No existing tool name changed, and every
existing response shape is unchanged.

### Added

- `get_flood_forecast(location, forecast_days, past_days)`: daily river
  discharge forecast from the Open-Meteo Flood API (GloFAS model) for a
  resolved place, up to 30 days ahead and 30 days back, CC BY 4.0.
- `search_hdx_datasets(query, rows)`: keyword search over the Philippine
  datasets on the Humanitarian Data Exchange (HDX) CKAN API, with each
  dataset's own `license_id`, resources, and last-modified date passed
  through.
- `get_official_gazette_feed(page)`: the Official Gazette's own RSS feed of
  proclamations, memorandum circulars, and other issuances, ten items per
  page. The tool sends only a GET to `/feed/`, because every other path and
  every HEAD request on that host returns a Cloudflare block.
- `list_pagasa_advisory_files(kind, limit)`: PAGASA public advisory,
  bulletin, and storm surge PDF files from the live pubfiles directory
  listing, newest first, with a warning when the newest file is older than
  a year.
- `search_psic_codes(query, limit)`: a PSIC industrial classification code
  by code prefix or by a whole-word match on the description, from the PSA
  classification page, CC BY 4.0.
- `browse_election_results(code)`: the COMELEC 2025 election results tree
  from region down to precinct.
- `get_election_return(precinct_code)`: one precinct's official vote tally,
  with every national and local contest and each candidate's vote count and
  share. The archive froze on 2025-05-16, so it is a fixed public record,
  not a live feed.

### Changed

- FastMCP moves from 3.4.7 to 4.0.2 on MCP SDK 2.1.1, with the pydantic
  floor at 2.12. The tests that read tool annotations use the SDK 2
  snake_case names.
- Six new `SOURCE_CATALOG` rows, so `get_data_freshness` and the README
  source matrix list 19 sources.

### Fixed

Each of these came from an independent review of one new source before its
merge, and each carries a regression test.

- Flood: a body with dates but no discharge list is `indeterminate`, not a
  cached success of nulls. A NaN or infinite discharge reads as null.
- HDX: empty results beside a missing or non-integer `count` are
  `indeterminate`. The cache-check-then-fetch is single-flight per key.
- Gazette: a 200 body that does not parse as RSS is `indeterminate`, not an
  outage. The fetch is single-flight per page.
- PAGASA files: a parser defect after a 200 body is `indeterminate`, not an
  outage. Only PDF links under the PAGASA folder come back, and skipped rows
  are counted in `caveats`. The stale-folder warning comes from the newest
  file's age, not a hard-coded date. The fetch is single-flight per kind.
- PSIC: a table with fewer than 1000 rows or a missing section letter is
  `indeterminate`, never a cached "no match".
- COMELEC: a 403 is an unknown code only when the body carries the
  archive's `AccessDenied` marker, and any other 403 is an outage. A
  malformed `local` section, a wrong-typed `candidates` value, or a tree
  page whose rows all fail to parse is `indeterminate`, never a crash or a
  cached empty. Both tools are single-flight per key.
- A final two-pass review of the whole diff found eight more, all closed:
  the COMELEC browse path now checks the same `AccessDenied` marker as the
  return path, a wrong-typed `candidates` wrapper is `indeterminate`, an
  empty browse code is `invalid_request`, a `river_discharge` list shorter
  than the date list is `indeterminate`, an RSS item with no title and no
  link is skipped and counted, a wrong-typed HDX `count` beside results is
  disclosed and not cached, and the README names FastMCP 4.0.2. Two last
  passes on the merged head added three: a wrong-typed `limit` in
  `list_pagasa_advisory_files` is `invalid_request`, not a TypeError, the
  flood tool single-flights a cold cache miss like every sibling, and a
  COMELEC contest row that is not an object is `indeterminate`, never a
  cached empty ballot. A third pass added two: the PAGASA PDF allowlist
  decodes a URL before it tests for traversal, and an HDX resource URL
  comes back only when its scheme is http or https.

## [0.7.0] - 2026-09-04

`v0.7.0` adds two tools, `compare_areas` and `search_psa_catalog`, and raises
the tool count from 32 to 34. It closes nine items in `docs/latent-bugs.md`
(6, 9, 10, 11, 12, 13, 15, 18, 19) and 78 more defects that six Codex
review passes found. Seven more findings from the last pass are recorded as
items 23 to 29 in the same file for v0.7.1. Most of them let an upstream failure cache as a normal answer.
`get_area_profile` now reports a resolved place's own population and
poverty, with full provenance, plus a national reference for comparison. The
release pipeline gains trusted publishing, pinned Actions and Docker images,
and offline fixtures for six sources that had none. No existing tool name
changed, and every new field is additive.

### Added

- **`search_psa_catalog(keyword, limit)`** searches all 2,900 PSA OpenSTAT
  dataset titles and paths by keyword. An agent no longer needs to browse
  the catalog level by level to find a table.
- **`compare_areas(locations, metrics, format)`** lines up 2 to 5 places
  into one row per place. When the rows carry different data vintages it
  keeps the values, sets `comparable: false`, and names both years in a
  caveat. `format="csv"` adds a CSV export.
- **`get_area_profile` provenance.** Demographics now carry
  `population_geography`, `population_geography_level`,
  `population_psgc_code`, `population_reference_date`, and `poverty_area`
  (the province a city's poverty figure describes). A new
  `national_reference` block reports the country's population and poverty,
  the place's population share, and its poverty gap in points.
- **Radius search on both earthquake tools.** `get_latest_earthquakes` and
  `get_usgs_earthquakes_ph` accept `center_lat`, `center_lon`, and
  `radius_km` together, and a matched event carries `distance_km`.
- **`get_data_freshness` health reporting.** It now returns `source_health`
  (per-host success count, failure count, and latency) and `cache_age` for
  every cache.
- **`data_status` on every tool.** Each response now names one of
  `success`, `empty`, `unavailable`, `indeterminate`, or `invalid_request`.
- **Procurement rule provenance.** `get_procurement_summary` and
  `summarize_infra_spending` carry `rules_evaluated` and
  `rules_not_computable`, naming which breakdowns ran and which could not.
- **Offline fixtures** for `ibtracs`, `usgs`, `modis_ndvi`, `nasa_power`,
  `open_meteo_aq`, and `pagasa`. None of the six had an offline test before
  this release.
- **A version-consistency test** checks that `__version__`,
  `manifest.json`, and both `server.json` version fields agree, so a
  missed manual bump fails CI instead of shipping quietly.
- **`publish.yml`** runs trusted publishing, build attestation, and an SBOM
  on a GitHub release. It cannot run until a PyPI maintainer registers the
  trusted publisher.
- **`.github/dependabot.yml`** tracks GitHub Actions and `uv` dependencies
  (`pyproject.toml` and `uv.lock`) weekly.
- **`docs/fastmcp-4-evaluation.md`** records the decision to stay on
  FastMCP 3.x for this release. Nine of ten breaking changes in 4.0 do not
  touch this project.

### Changed

- **`get_area_profile` demographics.** A resolved city or province now
  reports its own population and poverty instead of the containing
  region's total. Tacloban shows 259,353 instead of Region VIII's
  4,625,929. Cebu City shows 965,332 instead of the province's 6,640,875.
  Poverty falls back to the containing province when no city-level table
  exists.
- **`get_area_profile`** withholds `infra_notices_per_100k_population`
  when the PhilGEPS sample has fewer than 500 notices, and reports
  `infra_sample_size` and `infra_coverage_caveat` beside it.
  `summarize_infra_spending` exposes the same `sample_size` and
  `sufficient_for_per_capita` verdict.
- **A cold `get_area_profile` call** now takes about 15 seconds. It fans
  out more PSA discovery calls, including the new national population and
  poverty lookups, through the same 10-per-10-second rate limit.
- **`resolve_ph_location`** prefers the city form for Cebu, Bacolod, Davao,
  and Iloilo. A plain municipality now reports as municipality instead of
  city.
- **`fetch_with_retry`** retries 8 transient httpx exceptions, up from 3,
  each with jitter.
- **IBTrACS** streams the CSV response row by row instead of buffering the
  whole body first.
- **The hazard-overlap stoplist** gains 11 region names, pulled live from
  the 17 official PSGC regions.
- **This release retires `by_funding_source`.** PhilGEPS never publishes
  a funding-source field, so every notice reported "unknown".
- **`by_region`** now reads a region token out of the agency string, for
  example a `DPWH - Region III` token, instead of always reporting
  "unspecified".
- **The sdist** shrinks from 5.6 MB to 88 KB. Hatchling now ships only the
  package source, README, and LICENSE.
- **The Docker image** builds in two stages, runs as a non-root user, pins
  its base image and the `uv` binary by digest, and adds a healthcheck.
- **The weekly live-drift workflow** files one issue on a failure, or
  comments on the open one, instead of leaving the failure in the Actions
  tab only.

### Fixed

- **World Bank and MODIS** cached a degenerate 200 response as a real "no
  data" answer for the full TTL. Both now raise on a bad payload and cache
  only a genuine result.
- **Open-Meteo air quality** requested Manila local time from the upstream
  API but labelled every reading UTC, an 8-hour error. It now requests UTC
  directly.
- **PAGASA 0 mm rainfall and 0 degree readings** fell to a fallback key,
  because a falsy check treated a real zero the same as a missing value.
  Both readings now survive.
- **A list-shaped PAGASA payload crashed the whole tool**, because a
  `.get()` call ran before the isinstance guard meant to handle that shape.
- **`_pick_latest_table`** served an older backcast table after a
  transient failure on the current-era table, and cached it as "latest"
  for 24 hours. It now raises on a real fetch failure and only skips a
  candidate on a genuine 404.
- **The PSGC mirror sends `regionCode` but never `regionName`**, so
  `PSGCRecord.region_name` always read `None`. A cached region-code to
  name lookup now fills it.
- **N concurrent cold PSGC calls fired N duplicate fetches.**
  `_fetch_level` and `_fetch_one` now single-flight behind a per-key lock,
  so concurrent callers share one fetch.
- **The hazard-overlap stoplist comment wrongly claimed the filter
  excluded "surigao".** Tests already pinned province names like Surigao
  surviving the filter as real signal. The code was already right. This
  release corrects only the comment.

### Security

- **PSGC code shape validation closes a path-traversal gap.**
  `get_location_hierarchy`, `_fetch_one`, `_fetch_barangay_by_code`, and
  `lookup_psgc_code` only stripped a caller's code before it reached a
  URL. A malformed code (`..` segments, percent-encoding) now returns
  `validation_error` with no network call.
- Every GitHub Actions `uses:` line now pins a full commit SHA, with the
  tag kept as a comment.
- The Dockerfile pins its base image and the `uv` binary by digest
  instead of a mutable tag.
- The sdist excludes every non-package file (tests, `.claude/`, workflow
  files, demo GIFs), so only the package source, README, and LICENSE ship
  to PyPI.

## [0.6.1] - 2026-09-03

Trust hotfix. `get_population_stats` returned no figure for every input since
PSA moved its census folders, and `get_area_profile` hid that. No tool name
changed. Every new response field is additive.

### Fixed

- **Population discovery.** PSA moved the 2020 Census from `DB/1A/PO/` to
  `DB/1A/PO_2020/` and left one projection table under `PO/`, so the pinned
  path matched nothing. The failure dict omitted `upstream_error`, so an agent
  read it as a sparse answer. Discovery now reads the census folders by title
  under subject 1A, picks the latest census, and publishes a figure only after
  the table's title, geography dimension and Total Population measure pass a
  shape check. Live on 2026-09-03: Philippines 112,729,484 and NCR 14,001,751
  from the 2024 Census of Population, and 109,033,245 for 2020 by `year`.
- **`get_area_profile` hid a sibling failure.** It folded a raised exception
  into `caveats` but passed a returned `upstream_error` envelope through as
  data, so a profile showed `population: null` beside an empty `caveats` list.
  Every block now folds both shapes into `caveats`, and the profile carries
  `blocks` (one status per block) and a top-level `upstream_error`.
- **WOVODAT volcano bulletins fetched any host.** The volcano path resolved
  upstream hrefs with a bare `urljoin` and fetched them on the
  certificate-blind PHIVOLCS client with redirects on. Every PHIVOLCS fetch
  now passes an https host allowlist, the client never follows a redirect on
  its own, and every hop is re-checked. Adversarial tests cover other hosts,
  scheme-relative links, userinfo, http downgrade, suffix confusion, private
  and loopback addresses, odd ports and redirect loops.
- **CI ran every `uv run` without `--python`.** The environment was right,
  but nothing proved it. Each matrix leg now binds `UV_PYTHON` and asserts
  `sys.version` matches the leg before any test runs. Same for live-drift.
- **Live tests skipped on any `caveats` entry.** So the weekly live-drift run
  stayed green while the population tool returned nothing. The guards now
  skip on a positively found outage only. A new live contract asserts the
  national, regional, city and barangay figures with their vintage, level
  and source table.
- **Discovered table locations never expired.** A process that ran for weeks
  kept serving a table PSA moved. Discovery results now live in a 24-hour
  TTL cache.
- **`get_area_profile` also missed a PSGC resolver or hierarchy outage.**
  It checked `matched` but never `upstream_error` on `resolve_ph_location`
  and `get_location_hierarchy`, so an outage there read as "no such place".
  Both now fold into `blocks` and `caveats` the same way every sibling call
  does.
- **A rate-limited PSGC mirror read as an unknown code.** `lookup_psgc_code`
  raised only on a 5xx. A 429 or 403 now raises too, so
  `get_population_stats(psgc_code=...)` reports `upstream_error`, not
  `validation_error`, when a rate limit or a block hits the mirror.
- **`get_location_hierarchy` turned a lookup outage into "record not
  found".** `_fetch_barangay_by_code` and `_fetch_one` swallowed a transport
  failure into `None`, the same shape as an unknown code. Both now raise on
  a real failure and return `None` only for a clean miss.
- **A single volcano bulletin timeout read as a confirmed normal reading.**
  `_fetch_volcano_alert` returned `(None, None)` on any failure, so
  `get_volcano_status` published a null alert level with no warning. Each
  entry now carries `upstream_error` and a `caveats` entry when its own
  bulletin fetch failed.

### Added

- `get_population_stats(psgc_code=...)` reaches the 2024 Census down to
  barangay level through the PSGC-coded regional tables. Accepts a 9- or
  10-digit code from `resolve_ph_location`. `year` now selects a census
  (2010, 2015, 2020, 2024). A year with no census returns `validation_error`
  with `available_vintages`.
- Population responses carry `geography`, `geography_level`, `psgc_code`,
  `census`, `reference_date`, `parent_region`, `available_vintages` and
  `data_status`. `region` keeps naming a region. For a place below region
  level it now holds the containing region, and `geography` holds the place.
- `failure_result` in `utils/envelope.py`, the one builder every single-value
  tool uses for a failure, with `data_status` in `success`, `empty`,
  `unavailable`, `indeterminate`, `invalid_request`. `failure_envelope`
  delegates to it, so list envelopes gain `data_status` and
  `validation_error: false`.
- `resolve_ph_location` records carry `psgc_10digit_code`.
- `get_area_profile` demographics carry `population_year` and
  `population_census`.

### Changed

- FastMCP 3.4.6 to 3.4.7 (2026-08-10 security patch for OAuthProxy, a path
  this server never uses). Still `<4.0.0`.
- README, tool reference, server instructions and the source catalog now
  name the 2024 Census of Population instead of "2020 Census, no later count".

### Known limitations

- The 2024 barangay tables carry no geography values in their metadata, so a
  barangay is reachable by PSGC code only, never by name.
- Two official PSA tables disagree on the 2020 national total by 2,098
  (109,033,245 in the 2020 census table, 109,035,343 in the 2024 growth
  table). The server reports the census table and names it in `source_table`.
- The other single-value tools adopt `data_status` in 0.7.0.

## [0.6.0] - 2026-08-06

Opens the whole PSA OpenSTAT catalog, repairs two production defects, and
modernizes the toolchain. 29 -> 32 tools, 2 -> 3 prompts. No existing tool
name, parameter name, or successful response field changed.

### Fixed

- **PSA poverty discovery.** PSA moved Full-Year Poverty Statistics out of
  `DB/1E/FY`, which now returns 404. `get_poverty_stats` returned a
  discovery-failed `caveats` entry from early July, and five consecutive
  weekly live-drift runs failed on it. Discovery now walks the live catalog by
  title (root -> the Poverty subject -> the Full Year folder -> the table
  leaf), so a future renumber costs nothing. A live check on 2026-08-06
  returns 10.9 percent national poverty incidence for 2023 from
  `DB/1F/FY/0011F3DF010.px`.
- **A plain import registered 1 tool of 29.** Only `main()` called
  `_register_tools()`, so `fastmcp inspect`, `fastmcp dev inspector`, and any
  library import saw just `get_data_freshness`. The shared `FastMCP` instance
  moves to `_mcp.py` and `server.py` registers at import time. `inspect` now
  reports 32 tools, 3 prompts, 2 resources. `_register_tools()` stays public
  and idempotent, because release-smoke calls it on already published wheels.
- **`_browse` cached an OpenSTAT error as an empty list** for 24 hours, which
  contradicted the v0.5.0 no-error-cache contract. It now raises
  `PSAUpstreamError`, caches successes only, and treats an empty listing as a
  moved path. Every PSA tool catches it and returns `upstream_error` with the
  real error text.
- **`python -m build` never worked in a clean checkout.** `build` was not a
  dependency. The documented flow is now `uv build` plus `uvx twine check`,
  and CI runs both.
- **`ruff format --check` failed** on `docs/live_demo_v050.py`.
- **World Bank failures** now carry `upstream_error` and the real error text
  rather than a bare exception class name.

### Added

- **`browse_psa_catalog(path)`** walks the OpenSTAT hierarchy one level at a
  time. No argument lists the 27 subjects; an entry's `path` goes deeper.
- **`describe_psa_dataset(dataset_path)`** returns a `.px` dataset's
  dimensions, value codes, labels, time dimensions, and full-cube cell count.
- **`query_psa_dataset(dataset_path, selections, max_rows)`** runs one bounded
  query and returns normalized rows with codes, labels, and numeric or null
  values.
- **`psa_data_explorer` prompt** drives browse -> describe -> query and tells
  an agent to read the vintage from the table's own time dimension.
- **A token-bucket rate limiter** on every OpenSTAT request, holding the
  10-per-10-seconds cap PSA publishes. A bucket, not a sliding window: a cold
  `get_area_profile` makes about 11 OpenSTAT calls in one `asyncio.gather`, and
  a strict window stalled that whole fan-out for a full 10 seconds. The bucket
  keeps the same sustained rate and lets the burst through, so the same cold
  profile costs about 1 second. A 429 now backs off past the window and honors
  `Retry-After`.
- **MCP metadata on every tool:** a human-readable title, domain tags, and
  annotations. All 32 are read-only and idempotent; the 31 that call an
  upstream declare `openWorldHint`. The three new tools also declare output
  schemas and timeouts.
- **Server metadata:** `version` from `__version__` and `website_url`.
- **`docs/tool-reference.md`** holds the full 32-tool reference.

### Security

The three catalog tools take a generic path and a generic query, so they carry
explicit limits:

- The tool rebuilds every path under the configured OpenSTAT base. It rejects
  a scheme, a host, a query string, a fragment, `..`, an empty segment, a
  control character, and an unexpected character before any request.
- Every dimension needs an explicit list of value codes. PXWeb expands an
  unnamed dimension to all of its values, and PSA answers the resulting
  full-cube request with an HTTP 403 from its WAF.
- The tool refuses `"all"` and `"*"` for the same reason.
- The tool computes the cell product before the POST, and caps it at 1000.
- The tool clamps `max_rows` to 1..5000.
- A caller mistake returns `validation_error: true`, distinct from
  `upstream_error: true`. Neither is cached.

`get_world_bank_indicator` put its `indicator` argument straight into the URL
after the Philippines endpoint, so a crafted code walked out of it. Live proof
before the fix: `"../../../country/USA/indicator/SP.POP.TOTL"` returned United
States population, 341,784,857, under this tool's hardcoded "Philippines" and
"PHL" labels. The code now has to match a World Bank indicator shape, and a
rejected one never reaches the wire.

`get_population_stats` turned a cell it could not parse into a population of
zero and cached that for 24 hours. It now returns an envelope. `_to_float`
also rejects "nan" and "inf", which `float()` accepts and which would
JSON-encode as out-of-spec literals.

The `workflow_dispatch` input in release-smoke was interpolated into the shell
script body, where GitHub substitutes it before bash runs, so a crafted input
executed as a command. It now travels through the environment.

`pip-audit` reported 14 known vulnerabilities across 9 transitive packages on
the v0.5.0 lockfile. The lockfile now resolves clean: `click` 8.3.2 -> 8.4.2,
`cryptography` 46.0.7 -> 50.0.0, `idna` 3.11 -> 3.18, `pyjwt` 2.12.1 -> 2.13.0,
`python-multipart` 0.0.26 -> 0.0.32, `soupsieve` 2.8.3 -> 2.9.1, `certifi`
2026.2.25 -> 2026.7.22, `joserfc` 1.6.4 -> 1.7.4, `mcp` 1.27.0 -> 1.29.0, and
`pydantic-settings` 2.13.1 -> 2.14.2. No direct dependency floor moved, and the
suite passes on Python 3.11 through 3.14 after the bump.

### Changed

- FastMCP 3.2.4 -> 3.4.6, inside the existing `>=3.0.0,<4.0.0` pin. No other
  dependency floor moved.
- Python 3.13 and 3.14 gain classifiers and CI legs. The minimum stays 3.11.
- GitHub Actions pins move off Node20-era versions: `checkout` v4 -> v7,
  `setup-python` v5 -> v7, `setup-uv` v3 -> v9.
- CI runs four Python versions with `uv sync --locked`, adds a build job with
  `uv lock --check`, `uv build`, `twine check`, and a wheel-contents check,
  and asserts a bare import exposes 32 tools, 3 prompts, and 2 resources.
- release-smoke asserts the same on the published wheel, runs a real stdio
  round trip, and checks the catalog path guards.
- README is now a landing page. The tool table lives in
  `docs/tool-reference.md`, and per-version essays live here.
- `docs/SUBMISSIONS.md` rewritten against a live directory inventory; it
  described 12 tools.
- The `test_world_bank_raw_code` live test skips on an upstream outage rather
  than failing on one. It still asserts shape when data arrives.
- `docs/latent-bugs.md` records eight pre-existing fail-soft paths that two
  independent reviews of this branch surfaced. They predate v0.6.0 and are
  logged rather than bundled into a release.

## [0.5.0] — 2026-06-11

Reliability + agent-UX pass driven by a full 8-dimension product audit of the
shipped v0.4.0. Tool count stays at 29. One behavior change agents will
notice: list tools no longer return a bare `[]` when their upstream is down.

### Changed

- **Failure envelopes on list tools.** `get_latest_earthquakes`,
  `get_volcano_status`, `get_active_typhoons`, `get_weather_alerts`,
  `search_procurement`, `search_infra_projects`, `get_usgs_earthquakes_ph`,
  `get_historical_typhoons_ph`, and `list_admin_units` now return
  `{results: [], upstream_error: true, caveats: [...]}` on upstream failure
  instead of an empty list, so an outage can never be read as "no
  earthquakes / no typhoons / no notices". Success responses keep their
  original list shape. Aggregate tools (`get_procurement_summary`,
  `summarize_infra_spending`) gain `caveats` + `upstream_error` fields.
- **Errors are never cached.** Transient upstream failures previously
  poisoned TTL caches for the full success window (PhilGEPS: 6h of empty
  notices; PSGC: 24h of "no match", which also dropped the PSA blocks from
  `get_area_profile`; PSA `_err` envelopes: 24h of nulls). All error paths
  now bypass the caches.
- **`flag_infra_anomalies` rule renamed**: `high_cost_no_progress` →
  `high_cost_no_published_progress`, with an evidence string that states
  exactly what was checked. The PhilGEPS open listing publishes no progress
  data for any notice, so the old name implied a per-project check that
  never happened.
- `get_data_freshness` reports the real registered tool count (previously a
  `len(SOURCE_CATALOG) * 2` estimate); server instructions rewritten for
  v0.5.0 with tool-choice guidance and the failure-envelope contract.
- Per-volcano bulletin fetches in `get_volcano_status` run in parallel.
- Error caveats include the exception message, not just the class name.

### Added

- **PSGC nickname aliases** in `resolve_ph_location`: QC, Gensan, CDO,
  Zambo, BGC, Metro Manila, MM, CAR, CALABARZON, MIMAROPA, SOCCSKSARGEN,
  Caraga, Bicol, and more.
- **"X City" ↔ "City of X" bridging** in the resolver. PSGC names cities
  "City of Manila" while people write "Manila City"; the fuzzy scorer could
  not bridge that and "Manila City" actually resolved to Danao City (Cebu)
  at score 0.61 in v0.4.0 — despite the tool's own docstring recommending
  that exact query. Both forms now resolve at score 1.0.
- **`alternatives` field** on resolve results: ambiguous names ("San Juan")
  return runner-up candidates with PSGC codes, regions, and match scores.
- **`offset` parameter** on `list_admin_units` — page past the 500 cap
  (Manila has 897 barangays).
- **Volcano alerts in both composites**: `assess_area_risk` and
  `get_area_profile` include `volcano_alerts` (alert level >= 1, national
  scope, explicitly labeled).
- **MCP resources**: `data://ph-civic/source-catalog`,
  `data://ph-civic/civic-framing`.
- **MCP prompts**: `area_briefing(location)`,
  `infra_accountability_scan(area)`.
- **Weekly live-drift CI workflow** (`.github/workflows/live-drift.yml`)
  runs the `live`-marked suite against real upstreams every Monday so
  scraper rot surfaces in Actions, not user reports.
- Offline regression suite `tests/test_v050_fixes.py` (envelopes, negative-
  cache elimination, aliases, alternatives, pagination, allowlist, volcano
  stitch, real tool_count, resources/prompts).

### Fixed

- **SSRF-shaped gap**: `get_earthquake_bulletin` fetched any agent-supplied
  URL through the SSL-relaxed PHIVOLCS client with only a
  `startswith("http")` check. Now allowlisted to `*.phivolcs.dost.gov.ph`.
- Unguarded `date_parser.parse` in `flag_infra_anomalies`' hazard-input
  summary could crash the whole tool on one malformed upstream datetime.
- Seven live-hitting test modules ran inside the "no live HTTP" CI gate
  (`pytest -x` + transient outage = red CI). All are now `live`-marked.
- `manifest.json` and README said "25 tools" (actual: 29).
- README air-quality city count corrected (~70, was "~80").
- Dockerfile runs as a non-root user and is now documented in the README.
- Version is single-sourced from `__init__.py` (hatch dynamic version);
  the HTTP User-Agent derives from it instead of a hardcoded string.

### Removed

- Unused `openpyxl` dependency (a leftover from the original xlsx plan that
  PhilGEPS never shipped).

## [0.4.0] — 2026-05-18

Additive minor on the shipped public package. Expands the PSA OpenSTAT layer
into the live economy and adds the cross-source auto-stitch context tool. No
existing tool changed; the 25 v0.3.1 tools are retained. Tool count 25 -> 29.

### Added

- **PSA economy tools** (`sources/psa.py`), all via the existing
  browse-discovery convention (stable subject path fixed, `.px` leaf
  discovered by text predicate — never a hardcoded table id):
  - `get_inflation_stats(area)` — headline year-on-year CPI inflation
    (2018-based), national or by region. Among predicate-matching tables it
    selects the one whose time dimension reaches the most recent year, so the
    current series is returned instead of a backcasted era table. Reports the
    exact published reference period (PSA publishes monthly with a lag) and
    treats the literal `".."` missing-value sentinel as null.
  - `get_labor_stats(region)` — Labor Force Survey key rates (labor-force
    participation, employment, unemployment, underemployment). National only;
    a `region` argument is recorded as an explicit caveat.
  - `get_health_indicators(indicator)` — national health indicators
    (maternal mortality ratio, total fertility rate); full available set is
    browse-discovered.
- **Auto-stitch context layer** (`sources/autostitch.py::get_area_profile`):
  resolves a place to its PSGC code once, then composes demographics,
  economy, procurement, multi-hazard risk, and weather in a single agent turn
  via `asyncio.gather` (the proven `cross_source.py` pattern). Adds derived
  cross-source normalization (infra notices per 100k population). Each block
  carries its own reference period; failed upstreams are named in `caveats`
  and the rest of the profile still returns; ships the public-data disclaimer.
- **Models** (`models/psa.py`): `InflationStats`, `LaborStats`,
  `HealthIndicator` (internal validation; returned as `model_dump`).
- **Caches** (`utils/cache.py`): `psa_prices`, `psa_labor`, `psa_health` (24h),
  `psa_browse` (24h), `area_profile` (1h).
- **Tests**: `tests/test_psa_expansion.py` (8), `tests/test_autostitch.py` (4),
  live integration style mirroring `tests/test_phivolcs.py`.
- **SOURCE_CATALOG** rows for the PSA economy expansion and the area-profile
  composition; PSA freshness note rewritten as per-table vintage.
- **Demos** (real recordings): `docs/live_demo_v040.py` +
  `docs/demo_v040_sources.tape` -> `docs/demo_v040.gif` (per-source Rich tour
  over real MCP stdio); `docs/demo_v040_hero.tape` -> `docs/demo_v040_hero.gif`
  (one real `claude -p` turn comparing Eastern vs Central Visayas via two
  `get_area_profile` calls and correlating them into a flagged-for-review read).
  README gains a dedicated `## Changelog` section.

### Changed

- `server.py` registers the new `autostitch` module; `SOURCE_CATALOG` PSA row
  no longer claims a blanket vintage.
- `server.json` / `pyproject.toml` descriptions updated for v0.4.0 (server.json
  kept under the MCP Registry 100-character limit); version bumped to 0.4.0 in
  `__init__.py`, `pyproject.toml`, `server.json`, `manifest.json`, and the
  HTTP `User-Agent`.

### Fixed

- `tests/test_v030_live.py::test_live_data_freshness` asserted a hardcoded
  `server_version == "0.3.0"` and had been red since v0.3.1; repinned to the
  package `__version__` so it tracks releases.
- `get_inflation_stats` / `get_labor_stats` error envelopes now include their
  value keys as `null` so success and error responses share one shape.

### Notes

- PSA PXWeb verified live 2026-05-18 across all 23 subject databases: the API
  path is open and zero-key (the `/database` website is Cloudflare-walled);
  full-cube `filter:"all"` requests are WAF-403'd, so every query selects
  explicit item codes and stays well under the per-query cell cap; the
  response `updated` field is server generation time, not data recency.
- One pre-existing, out-of-scope test failure remains:
  `test_modis_ndvi_returns_composites` depends on NASA/ORNL MODIS
  availability and intermittently returns zero composites. It is unrelated to
  this change and fails identically on `main`.

## [0.3.1] — 2026-05-01

Correctness pass driven by the 2026-05-01 product audit. No new tools; two flagship
v0.3.0 tools were producing fabricated-feeling output and the PSGC -> coordinate
bridge silently failed for natural Manila phrasings.

### Fixed

- **`get_weather_alerts` no longer fabricates advisories** (`sources/pagasa.py`).
  The previous regex matched alert names ("Heavy Rainfall Warning",
  "Flood Advisory", "Gale Warning") wherever they appeared on the PAGASA
  homepage including the navigation menu, breadcrumbs, and footer. Until we
  have a structural way to isolate the active-warnings section, the tool now
  returns `[]` when the page is reachable but the state is ambiguous, and `[]`
  with the explicit "No Active Warnings" signal when the homepage says so. The
  conservative empty matches `assess_area_risk`'s embedding semantics. For
  real-time advisories, callers should hit `bagong.pagasa.dost.gov.ph`
  directly.
- **`flag_infra_anomalies` hazard_overlap stops firing on stoplist tokens**
  (`sources/cross_source.py`). The previous implementation extracted every
  alpha word >=4 chars from earthquake `location` strings into the hazard
  keyword set, so generic words like "city" and "surigao" matched any project
  title containing them. The new `_proper_noun_tokens` helper requires
  capitalisation in the source string and applies an explicit stoplist of
  geographic chrome (`city`, `region`, `province`, `eastern`, ...). The
  README's accountability demo no longer needs an apologetic caveat about
  matches on `['city']`.
- **`city_to_coords` handles "City of Manila" / "Sta. Mesa, Manila"**
  (`utils/geo.py`). PSGC returns names in the inverted form ("City of Manila",
  "Municipality of Tagaytay") but the previous resolver only stripped a
  trailing ` city` suffix. Now strips `city of ` and `municipality of `
  prefixes and walks comma-segments, so the v0.3.0 `resolve_ph_location` ->
  `get_weather_forecast` chain works for the most natural Manila inputs.
- **`search_infra_projects(province=...)` expands via region/agency hints**
  (`sources/infra.py`). The new `_PROVINCE_AGENCY_HINTS` map widens substring
  match so "Pampanga" also catches DPWH agency names like "DEPARTMENT OF
  PUBLIC WORKS AND HIGHWAYS - REGION III". Covers all 81 PH provinces plus
  NCR.
- **`get_volcano_status` not-found branch** now emits `source_url`, `license`,
  and `caveats` for envelope parity with the rest of v0.3.0
  (`sources/phivolcs.py`).
- **urllib3 `InsecureRequestWarning` suppressed** for the dedicated
  `PHIVOLCS_CLIENT` (`utils/http.py`). The verify-disabled scope is unchanged;
  only the per-request stderr warning is silenced so MCP clients that render
  server stderr don't surface a TLS warning every call.

### Changed

- **Server `instructions` block** now anchors civic-tech framing every turn:
  agents are explicitly instructed to use defensible language ("flagged for
  review", "warrants further investigation"), never accusations, and to cite
  `source_url` for every factual claim.
- **`get_data_freshness` doubles as health/version probe.** Docstring updated
  to document this; response now includes `server_name` and `transport`.
- **README hero** gains one-click install badges (Cursor / VS Code /
  Smithery / Claude Code) above the existing badge row.
- **`manifest.json`** added at repo root for Claude Desktop `.mcpb` packaging.
  Run `npx @anthropic-ai/mcpb pack` to produce a one-double-click installer.
- **GitHub Actions workflows** added: `ci.yml` (lint + tests on push/PR) and
  `release-smoke.yml` (fresh-venv install of the published wheel + tool
  registration + offline regression checks for the v0.3.1 fixes).

### Tests

- `tests/test_v031_fixes.py` — 13 new regression tests pinning each fix.

### Notes

- DPWH Transparency portal status was re-verified on 2026-05-01: still behind
  a Cloudflare bot challenge (`HTTP 403, "Just a moment..."`). PhilGEPS
  remains the source of record for infra-spending tools. The single
  integration point in `sources/infra.py` is unchanged and ready to swap in
  when DPWH lifts the block.

## [0.3.0] — 2026-04-27

### Added

- **PSGC backbone** (`sources/psgc.py`):
  - `resolve_ph_location(query)` — fuzzy free-text place name -> canonical PSGC record
    with comma-segment and abbreviation handling (Sta., Sto., Brgy.).
  - `list_admin_units(parent_code, level, limit)` — browse children of any PSGC node.
  - `get_location_hierarchy(psgc_code)` — full chain region -> province -> city/municipality.
- **Infra spending source** (`sources/infra.py`, backed by PhilGEPS open notice listing):
  - `search_infra_projects(keyword, region, province, year, min_cost_php, status, limit)`.
  - `get_infra_project(project_id)`.
  - `summarize_infra_spending(region, year, funding_source)` with category, region,
    agency, and reference-period aggregations and a "Statistical indicators..." disclaimer.
- **Cross-source anomaly flagger** (`sources/cross_source.py::flag_infra_anomalies`):
  - Heuristic indicators only. Three rules: `high_cost_no_progress`, `hazard_overlap`,
    `duplicate_titles_same_agency`. Cross-references PHIVOLCS earthquakes (>=M4.0
    in last 30d) and active PAGASA typhoon footprints.
  - Every flagged item ships with the rule fired, evidence, source_url, and the
    "Statistical indicators derived from public data. Patterns may have legitimate
    explanations." disclaimer.
- **Data freshness catalog** (`server.py::get_data_freshness`) — listing every upstream
  source, its source_url, freshness expectation, cache TTL, and license.
- **Pydantic models** for new domains: `models/location.py` (`PSGCRecord`, `PSGCHierarchy`,
  `PSGCHierarchyLevel`); `models/infra.py` (`InfraProject`, `InfraSpendingSummary`).
- **Caches**: `psgc_resolve` (24h, maxsize 200), `psgc_browse` (24h, 200),
  `infra_projects` (6h, 50).
- **Tests**: `tests/test_psgc.py`, `tests/test_infra.py`, `tests/test_v030_cross_source.py`
  using `httpx.MockTransport` for upstream isolation; `tests/test_v030_live.py` opt-in
  live smoke tests gated by `@pytest.mark.live`.
- **Live probe**: `docs/live_probe_v030.py` captures real JSON outputs for the README.
- **Demo**: `docs/live_demo_v030.py` and `docs/demo_accountability.tape` (Catppuccin
  Mocha, 1600x900, FontSize 18). Tape drives a real `claude -p --mcp-config` call that
  exercises `resolve_ph_location` + `search_infra_projects` + `flag_infra_anomalies`
  in a single agent turn.

### Changed

- **Geo resolver** (`utils/geo.py`) — added async `resolve_to_coords(query)` that
  consults the PSGC source first to canonicalise free-text input ("Sta. Mesa, Manila"
  -> "Manila"), then looks up `CITY_COORDS`. PSGC does not currently publish lat/lng,
  so `CITY_COORDS` remains the authoritative coordinate table; the new path provides
  a network-aware enhancement on top of the existing sync `city_to_coords` fallback.
- **PAGASA forecast tool** (`sources/pagasa.py::get_weather_forecast`) — uses the
  new async resolver primary path, falls back to the sync `city_to_coords` lookup,
  and now emits `source_url` and `license` fields when no coordinates are known.
- **Cross-source `assess_area_risk`** — now emits `source_url`, `license`, and the
  standard disclaimer string for parity with v0.3.0 conventions.
- **Server description** in `pyproject.toml` and `server.json` (kept under the MCP
  Registry's 100-character limit) updated to mention the v0.3.0 capabilities.
- **Tool count**: 17 -> 25 across all sources.

### Fixed

- `_classify_level` in PSGC now prefers the upstream API's `type` field over
  9-digit code structure when present, correctly identifying NCR cities (whose
  codes use the province-code slot) as cities rather than provinces.
- Linter cleanups across the tree: removed unused imports in `psa.py`, `philgeps.py`,
  `infra.py`, and the `tests/` directory; bumped `User-Agent` to `0.3.0`.

### Sources added

- [PSGC API mirror (psgc.gitlab.io)](https://psgc.gitlab.io/api/) — community mirror
  of the PSA Philippine Standard Geographic Code dataset. Public domain.

### Notes

- The DPWH Transparency portal (`transparency.dpwh.gov.ph`,
  `api.transparency.dpwh.gov.ph`) is currently behind a Cloudflare bot challenge
  that returns 403 to every non-browser client regardless of User-Agent. Direct
  integration is deferred; v0.3.0 sources its infra layer from the open PhilGEPS
  listing instead. `sources/infra.py` is the single integration point to swap in
  when DPWH lifts the block.

## [0.2.0] — 2026-04-19

### Added

- Six no-auth scientific and open-data sources: NASA POWER (solar irradiance +
  daily climate), Open-Meteo Air Quality (PM2.5/PM10/NO2/SO2/O3/CO + AQI),
  NASA MODIS via ORNL DAAC (NDVI/EVI vegetation indices), USGS FDSN (PH-bbox
  earthquakes from the global seismic network), NOAA IBTrACS (historical
  tropical cyclone tracks through the PAR), and World Bank Open Data
  (Philippine macro indicators).
- Tool count grew from 11 to 17.
- `docs/demo_correlation.tape` recording a real multi-source correlation turn.

### Changed

- AQICN dropped entirely (PH stations were dark, not useful) and replaced with
  Open-Meteo Air Quality.

## [0.1.x]

- Initial release line. Four Philippine government sources: PHIVOLCS, PAGASA,
  PhilGEPS, PSA. 11 tools.
