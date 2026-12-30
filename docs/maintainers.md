# Development guide for ph-civic-data-mcp

Version 1.0.0 serves 47 read-only tools, three prompts and two resources over stdio.
The [source catalog](../README.md#sources-and-freshness) has 26 entries. Some entries combine sources.
The project supports Python 3.11 through 3.14. Check [pyproject.toml](../pyproject.toml) and [uv.lock](../uv.lock) for dependency constraints and versions.

## Run the server checks

Read the matching tests before editing a provider. Run these commands from the repository root.

```bash
uv sync --locked --extra dev
uv run pytest -m "not live"
uv run ruff check .
uv run ruff format --check .
uv run python -I scripts/check_installed.py
```

Use `uv run pytest -m live -rs` for a separate check against current providers.
Report skipped checks and their reasons. If a known page stops parsing, compare the response with the fixture.
Keep the original assertion until you understand the source change.

## Register a tool once

[The shared MCP instance](../src/ph_civic_data_mcp/_mcp.py) owns the server instructions.
Each provider imports `mcp` from `ph_civic_data_mcp._mcp`.
Importing `server` from a provider can interrupt registration.
[server.py](../src/ph_civic_data_mcp/server.py) registers the freshness tool, prompts and resources.

1. Put provider code in `sources/`, records in `models/` and shared helpers in `utils/`.
2. Add the source module to `_register_tools()`. Keep the call before the main guard and safe to repeat.
3. Keep tool names stable. Give each tool a title, tags, annotations and a useful first paragraph.
4. Put the example and failure behavior before a standalone docstring section such as `Args:`.
5. Inspect the descriptions and schemas through a client. Update [the reference](tool-reference.md) and server instructions together.
6. Check prompts, resources, release manifests, README counts, workflows and the installed-package check.

[Registration tests](../tests/test_v060_registration.py) check import order and repeat registration.
The installed-client check starts the console script over stdio.
[Discovery tests](../tests/test_civic_discovery.py) compare documented tool arguments and defaults, prompt names and resource URIs with the MCP surface.
Run `uv run python scripts/render_source_matrix.py` after changing `SOURCE_CATALOG`.
Replace the table between the two `source-matrix` comments in the README and review the rendered rows.

## Preserve observations and failure states

- Keep successful list responses as lists. Preserve the public fields of object results.
- Use `failure_result` or `failure_envelope` from [envelope.py](../src/ph_civic_data_mcp/utils/envelope.py) for failures.
- Follow the [five status values](tool-reference.md#response-contract). Keep suppressed values, missing observations and published zeros distinct.
- Keep `source`, `data_retrieved_at`, the measured geography and the reference period with each observation.
- Use async `httpx`. Cache only valid responses and confirmed negative results in memory. Share concurrent fetches for the same key.
- Keep the optional archive importer separate. It writes SQLite indexes. The MCP tool reads those files.
- Preserve the accountability disclaimer. Check what each rule measures before describing a pattern.

Test caller errors, timeouts, unreadable payloads, partial responses and genuine empty results separately.
A successful HTTP read can still produce unusable data. The freshness tool reports transport and observation checks separately.

## Check the provider before changing a parser

**PSA OpenSTAT.** Browse for the current subject and dataset. Inspect dimensions and choose explicit item codes for each one.
The query tool caps the query at 1,000 cells. Check the type of `values` before indexing.

Read the period from dimension labels. An update timestamp can describe the server clock.
Keep the rate limiter and test concurrent cold reads.

**Geography and statistics.** Consult the [PSGC refresh procedure](psgc.md) and [survey notes](local-data.md).
Keep ambiguous matches unresolved until the caller supplies a parent or code.
Test long and short codes, transfers, repeated names and unknown places.

**PHIVOLCS and PAGASA.** Extract bulletin links from the official listing.
Keep `verify=False` confined to the dedicated PHIVOLCS client and host.
Test incomplete listings, expiry, area matches and explicit empty states.
A missing warning or incomplete feed cannot prove safety.

**Procurement.** Count lots and awards separately. Keep bid ceilings, reported awards, physical progress and payments distinct.
Check the [quarterly import example](local-data.md#trace-an-award-to-a-project) before changing the archive schema.

Use the [release procedure](releasing.md) to check a built distribution or prepare a new version.
