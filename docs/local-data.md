# How the server links figures to places

The [PSGC guide](psgc.md) describes the 2026 Q3 codes. The server uses each code to find a row.
The row keeps its published geographic scope. A current code does not change a historical boundary.

## Poverty among families differs from poverty among people

The Philippine Statistics Authority (PSA) publishes the [2025 full year report](https://psa.gov.ph/sites/default/files/phdsd/2025%20Full%20Year%20Official%20Poverty%20Statistics%20Report.pdf).
The package links the numeric cells from Tables 1a and 2a to PSGC codes.
It keeps the original area labels, year, estimate, coefficient of variation and 95% interval.
The page number refers to the PDF page.

The extract has 818 observations for 137 areas, including the country.
It omits the former combined Maguindanao row. The two new provinces start in 2023.
A star means below 0.05%. The server keeps the estimate null and reports a qualifier.
A missing interval bound stays null.

For smaller places the server reads [PlaceCheck](https://placecheck.bettergov.ph/data/poverty/sae.json).
It checks the name and code before it returns a [PSA small area estimate](https://psa.gov.ph/statistics/poverty-sae/stat-tables).
These estimates refer to people. They use 90% intervals and can cover 2018, 2021 and 2023.
The server uses direct survey data for Manila.

## Annual employment covers selected labor markets

The denominator is the labor force aged 15 and older.
The extract has 65 observations. Each row in `data/employment.csv` links to its source.
The 2024 figures are final. The 2025 figures are preliminary.
Sources include the [PSA annual release](https://psa.gov.ph/content/2025-annual-provincial-labor-market-statistics-preliminary-results)
and regional tables for [Eastern Visayas](https://rsso08.psa.gov.ph/system/files/attachment-dir/SR-202605-0800-23%20Annual%202025%20LFS.pdf#page=9)
and [Northern Mindanao](https://rsso10.psa.gov.ph/system/files/attachment-dir/LFS_StatisticalTables_R10.pdf#page=4).
A missing series means this extract does not cover the area or year.

PSA publishes its material under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) unless it specifies other terms.
This package selects, transcribes and joins figures to PSGC codes. PSA did not produce the joins.

## Accounts, allotments and contracts measure different things

[BetterGov Audits](https://audits.bettergov.ph/docs) publishes figures from COA financial reports in pesos.
The PDF unit describes the original document. Do not multiply the API values again.

Each row gives the source filename, page and data URL. Compare the same fiscal year and accounting basis.
The service can omit local governments or years. The server checks both the directory and the returned PSGC.

[DBM COMPASS](https://compass.gov.ph/api-docs) lists allotments for fiscal years 2022 through 2027 in the FY 2027 workbook.
Older columns use the place labels in that workbook. An allotment does not show when a local government received cash.
The server does not supply BLGF statements of receipts and expenditures.

The archive importer reads the official PhilGEPS exports into local SQLite files.
Quarter refers to the export. Check the award date separately.
Keep lots separate and use the source system together with the reference.
A shared amount or title does not prove that two systems describe the same contract.

## Trace an award to a project

A 2024 export can contain a 2025 award. Start with one [PhilGEPS export](https://philgeps.gov.ph/CmsHomePages/open-data).
Run the importer on the machine that hosts the server.

```bash
uvx --from ph-civic-data-mcp==1.0.0 ph-civic-procurement-cache --year 2024 --quarter 3 --system legacy
```

The importer and server read `PH_CIVIC_PROCUREMENT_ARCHIVE` first.
Otherwise they use `$XDG_DATA_HOME/ph-civic-data-mcp/procurement`, with `~/.local/share` as the default data home.
If you use `--output`, set the server's environment variable to the same directory.

For downloads, the importer reuses a valid index when its source URL still matches the catalog entry.
Use `--refresh` to fetch it again. A changed URL or an unusable index can trigger a rebuild.
With `--directory`, the importer rebuilds from the matching local CSVs.
Keep local imports in a separate output directory if you want to preserve them across downloads.

Use these calls in your MCP client. The importer calls the two systems `legacy` and `modern`.
The query uses their published names, `PhilGEPS 1.5` and `mPhilGEPS`.

```python
query_procurement_archive(
    year=2024, quarter=3, stage="award", source_system="PhilGEPS 1.5",
    award_reference="5450437", event_year=2025,
)
get_dpwh_project("25DQ0003")
```

On 30 December 2026, [the export](https://drive.google.com/uc?export=download&id=13LI2GC9VWNXi1zow93xNYzekuU3FyLua)
linked bid `11294981` to award `5450437` for the Bacoor River project.
The award date was 24 March 2025. The buyer's city was Carmona.
Use the contract ID in the title to check the [DPWH record via BetterGov](https://api.dpwh.bettergov.ph/projects/25DQ0003).

| Field | What the records showed |
|---|---|
| Approved budget | PHP 66,380,404.59 |
| Award | PHP 65,712,491.78 in both sources |
| Archive subtotal | The status `Updated` excludes this amount. Read `source_contract_amount_php` and `amount_excluded_reason`. |
| Progress | DPWH reported 87.5% but omitted the observation date. |
| Payment | Neither record confirms a payment. |

For the [2025 example](../README.md#historical-procurement-needs-a-local-import), bid `3843` in the first modern export leads to award `1669` in July.
The fourth legacy export lacks dated awards. Treat an `indeterminate` result as a gap in coverage.
Keep the export year, event year, source system and lot in any comparison.

## Checks for a data update

1. Check the new publication, license, source notes and geographic exclusions.
2. Compare each new key with the PSGC index. Keep historical labels and the reference period.
3. Check the estimate, interval bounds and suppressed cells against the source tables.
4. Run `uv run pytest tests/test_local_observations.py tests/test_allocations.py tests/test_contracts.py`.
5. Build a wheel. Check the installed client, the CSV export and the source links before publication.
