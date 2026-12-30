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

## Checks for a data update

1. Check the new publication, license, source notes and geographic exclusions.
2. Compare each new key with the PSGC index. Keep historical labels and the reference period.
3. Check the estimate, interval bounds and suppressed cells against the source tables.
4. Run `uv run pytest tests/test_local_observations.py tests/test_allocations.py tests/test_contracts.py`.
5. Build a wheel. Check the installed client, the CSV export and the source links before publication.
