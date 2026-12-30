# PH Civic Data MCP

Read the [maintainer guide](docs/maintainers.md) before changing this server.
It covers registration, source parsing, caches, response contracts and test commands.
The [tool reference](docs/tool-reference.md) describes the 47 tools, three prompts and two resources in version 1.0.0.

## Public contracts

- Import the shared `mcp` from `ph_civic_data_mcp._mcp` in source modules. Keep registration safe to repeat.
- Keep the successful response shape, including list results. Preserve source, retrieval time, reference period and geography.
- Use the shared failure helpers. Never cache a provider error or turn a missing observation into zero.
- Follow the [geography](docs/psgc.md) and [data](docs/local-data.md) guides when updating bundled observations.
- Read the matching tests first. Keep live checks separate from offline checks.

## Version surfaces

Use [the release checklist](docs/releasing.md) for version pins, the desktop extension, package checks and publication order.
Check [distribution status](docs/SUBMISSIONS.md) separately for each channel.
The [documentation index](docs/README.md) distinguishes current examples from earlier recordings and design notes.
