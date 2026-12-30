# Distribution record for version 1.0.0

Checked on 30 December 2026. Each channel publishes separately.

| Destination | Published state | How to check |
|---|---|---|
| [PyPI](https://pypi.org/project/ph-civic-data-mcp/1.0.0/) | 1.0.0 | Compare the wheel and source archive digests with the [version metadata](https://pypi.org/pypi/ph-civic-data-mcp/1.0.0/json). |
| [GitHub release](https://github.com/xmpuspus/ph-civic-data-mcp/releases/tag/v1.0.0) | v1.0.0 at [79005de](https://github.com/xmpuspus/ph-civic-data-mcp/commit/79005de42a2946fbf4e4f1850ee3493b9654e3d7) | Six attached files cover the wheel, source archive, desktop bundle, two checksum files and SPDX inventory. |
| [MCP Registry](https://registry.modelcontextprotocol.io/v0.1/servers/io.github.xmpuspus%2Fph-civic-data-mcp/versions) | [1.0.0](https://registry.modelcontextprotocol.io/v0.1/servers/io.github.xmpuspus%2Fph-civic-data-mcp/versions/1.0.0) (active) | Compare the server version and PyPI package pin with the [Registry manifest](../server.json). Both are `1.0.0`. |

Use the [direct install instructions](../README.md#install) for 1.0.0. PyPI and the desktop bundle keep the README from the release commit.
See [the release procedure](releasing.md) for checks, publication order and recovery.

## Directory listing

**PH Civic Data** runs over stdio with `uvx ph-civic-data-mcp==1.0.0`.
The PyPI name is `ph-civic-data-mcp`. The Registry name is `io.github.xmpuspus/ph-civic-data-mcp`.
The [repository](https://github.com/xmpuspus/ph-civic-data-mcp) uses the [MIT license](../LICENSE).
Check each data source for its own terms.

47 read-only MCP tools for Philippine public data. Compare places, trace statistics to their sources, and check local finances, contracts, weather, hazards and elections.

The server includes three prompts, two resources and 26 source catalog entries.
Users can export comparisons with source links, periods, units and denominators.
The optional `PAGASA_API_TOKEN` enables the PAGASA forecast service. The default forecast uses Open-Meteo.
[Historical procurement searches](local-data.md#trace-an-award-to-a-project) need a local import.

## Directory observations from August and September 2026

These observations predate 1.0.0. Check each page again before claiming a current listing or submitting an update.

| Directory | Last recorded observation |
|---|---|
| [Glama](https://glama.ai/mcp/servers/xmpuspus/ph-civic-data-mcp) | Showed 0.6.0 and 32 tools on 4 September. |
| [PulseMCP](https://www.pulsemcp.com/servers/xmpuspus-ph-civic-data) | Indexed the project without a visible version on 4 September. |
| [punkpeye](https://github.com/punkpeye/awesome-mcp-servers/pull/6824) | The pull request was open on 4 September. |
| [TensorBlock](https://github.com/TensorBlock/awesome-mcp-servers/pull/1597) | Listed the server in its science and research section on 4 September. |
| [LobeHub](https://lobehub.com/mcp/xmpuspus-ph-civic-data-mcp) | Showed 0.1.2 on 6 August. |
| [Vibehackers](https://vibehackers.io/mcp/ph-civic-data-mcp) | Showed an older tool count on 6 August. |
| [Smithery](https://smithery.ai), [MCP.so](https://mcp.so/submit), [mcpservers.org](https://mcpservers.org/submit) | The September inventory did not find entries. |

The earlier review recorded two closed submissions, `brandonhimpfen/awesome-civic-tech` PR 7 and `brandonhimpfen/awesome-open-governance` PR 4.
At that time `wong2/awesome-mcp-servers` directed submissions through mcpservers.org.
