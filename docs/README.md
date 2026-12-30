# Philippine civic data walkthroughs

Use the [installation guide](../README.md#install) to connect an MCP client to version 1.0.0.
Start with `get_data_freshness` and an empty argument object `{}`. Look for 47 tools and the 2026 Q3 PSGC edition.
For arguments and return fields, see the [tool reference](tool-reference.md).

## Compare Tacloban and Cebu City

Ask the client to call `compare_areas` with the following arguments. These three measures use the local survey tables.

```json
{
  "locations": ["Tacloban", "Cebu City"],
  "metrics": ["poverty_incidence_pct", "population_poverty_pct", "local_employment_rate_pct"],
  "format": "csv_long"
}
```

The `export` field holds CSV text. Save it as UTF-8 and open PSGC fields as text to keep leading zeros.
The 1.0.0 tables give six rows for 2025. The two poverty rates use different denominators.

| 2025 measure | Tacloban | Cebu City |
|---|---:|---:|
| Families below the poverty line | 3.5% | 2.6% |
| People below the poverty line | 6.2% | 4.5% |
| Employment among labor force participants, preliminary | 95.2% | 95.5% |

For family poverty the 95% intervals are 2.5% to 4.5% and 1.6% to 3.6%, respectively.
Report the uncertainty alongside the point estimates. The `comparable` field checks scope and method.
It does not test statistical significance.

Follow each `source_url` and check `source_table`. Read `source_page` where available.
The employment rows leave that field blank.
The [data notes](local-data.md) explain the survey methods and coverage.

## Request a short Filipino briefing

Call `get_area_profile` with these arguments.

```json
{
  "location": "Tacloban",
  "sections": ["poverty"],
  "language": "fil"
}
```

Read `briefing.lines` with the observations and their source fields. Use `ceb` for Cebuano or `en` for English.
If a place has several matches, [resolve the name](psgc.md#resolve-a-name-before-joining-records) before comparing it with another area.

## Check a contract or a warning

- [Trace a Cavite award](local-data.md#trace-an-award-to-a-project) from the original export to the DPWH record.
- [Check warning coverage](tool-reference.md#get_weather_alerts) before reporting an empty list for a place.
- [Read a partial result](tool-reference.md#response-contract) before interpreting a missing rate or a null wind signal.

## Development and releases

- [Development and source updates](maintainers.md)
- [Release procedure](releasing.md) and [distribution record](SUBMISSIONS.md)
- [Changes by version](../CHANGELOG.md)

## Earlier releases

The GIFs, VHS tapes, demo and probe scripts and `record_all.sh` in this directory document earlier releases.
They use earlier data, labels and command lines. The recording script can overwrite those examples.
Use the walkthroughs above for 1.0.0.
The [original specification](archive/v0.1-build-spec.md), [defect register](latent-bugs.md) and
[FastMCP review](fastmcp-4-evaluation.md) preserve earlier engineering decisions.
