# Philippine Standard Geographic Code edition

The package includes the PSA 2026-Q3 classification, as of 30 September 2026.
The local data file has 18 regions, 82 provinces, 149 cities, 1,493
municipalities, 42,010 barangays and 14 City of Manila sub-municipalities.
The two PSA special geographic area groupings appear with their own level.

The source is the [Philippine Statistics Authority](https://psa.gov.ph/classification/psgc).
The conversion uses the [community PSGC API](https://psgc.billyjamesramos.com/docs),
release `2026-Q3-20261021T073327Z`, which references the
[PSA publication workbook](https://psa.gov.ph/system/files/scd/PSGC-3Q-2026-Publication-Datafile.xlsx).
PSA publishes its data under CC BY 4.0 unless otherwise stated. This package
selects geographic identifiers, names, former names and parent relationships
from the source. It does not include coordinates or copy the source workbook.

The tools give the current 10-digit code in `psgc_10digit_code`. They keep a
unique published 9-digit correspondence code in `psgc_code` when one exists.
The field `correspondence_code` gives the original PSA correspondence value.
Use `psgc_edition` with the code. Historical observations keep the geography
and reference period of the source table. Add a separate edition before
claiming that a historical grouping is equivalent to today's boundaries.

For a release refresh, confirm the PSA workbook date and published totals.
Run the importer from the repository root.

```sh
python3 scripts/update_psgc.py --edition 2026-Q3
uv run pytest -q tests/test_psgc.py
```

The importer checks that all pages report the same release. It checks
record counts, code uniqueness and whether every area has a valid route up
the hierarchy. It prints added, retired and changed codes before replacing
the file. Review transferred places and renamed areas against the official
PSA change summary. Test the released wheel for the bundled data.
