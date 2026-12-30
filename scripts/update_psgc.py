"""Refresh the bundled PSA PSGC index from a single versioned release.

Run python scripts/update_psgc.py --edition 2026-Q3 after checking the PSA
publication and licence. Review the printed changes before committing the data.
"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from lzma import compress, decompress
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

API = "https://psgc.billyjamesramos.com/api/v1"
PSA = "https://psa.gov.ph/classification/psgc"
DATAFILE = Path(__file__).resolve().parents[1] / "src/ph_civic_data_mcp/sources/data/psgc.json.xz"
LEVEL_COUNTERS = {
    "region": "regions",
    "province": "provinces",
    "city": "cities",
    "municipality": "municipalities",
    "sub-municipality": "subMunicipalities",
    "barangay": "barangays",
}


def read(path, *, params=None, release=None):
    url = API + path
    if params:
        url += "?" + urlencode(params)
    with urlopen(url, timeout=30) as reply:
        release_header = reply.headers.get("X-PSGC-Release")
        if release and release_header != release:
            raise ValueError(f"PSGC release changed during import on {path}")
        payload = json.loads(reply.read(4_000_000 + 1))
    return payload, release_header


def collect(path, release, executor, *, limit=500):
    first, _ = read(path, params={"limit": limit, "page": 1}, release=release)
    pages = first["meta"]["totalPages"]
    if not 1 <= pages <= 150:
        raise ValueError(f"Unexpected page count for {path}: {pages}")

    def page(number):
        payload, _ = read(path, params={"limit": limit, "page": number}, release=release)
        if payload["meta"]["page"] != number or payload["meta"]["totalPages"] != pages:
            raise ValueError(f"Unexpected page metadata for {path} page {number}")
        return payload["data"]

    rows = first["data"] + [
        item for result in executor.map(page, range(2, pages + 1)) for item in result
    ]
    if len(rows) != first["meta"]["total"]:
        raise ValueError(f"Missing rows for {path}")
    return rows


def normalize(item, level):
    code = item["code"]
    region = item.get("regionCode") or (code if level == "region" else None)
    if level == "barangay":
        parent = item.get("subMunicipalityCode") or item.get("cityMunicipalityCode")
    elif level == "sub-municipality":
        parent = item["cityMunicipalityCode"]
    elif level in {"city", "municipality"}:
        parent = item.get("provinceCode") or item.get("specialAreaCode") or region
    else:
        parent = None if level == "region" else region
    return [
        code,
        item.get("correspondenceCode"),
        item["name"],
        level,
        parent,
        region,
        item.get("geographicProvinceCode") or item.get("provinceCode"),
        item.get("oldNames"),
    ]


def validate(records, counts):
    indexes = {row[0]: row for row in records}
    if len(indexes) != len(records):
        raise ValueError("Duplicate current PSGC code")
    for code, legacy, name, level, parent, region, geographic_province, _ in records:
        if not re.fullmatch(r"[0-9]{10}", code) or (
            legacy and not re.fullmatch(r"[0-9]{9}", legacy)
        ):
            raise ValueError(f"Invalid PSGC or correspondence code for {code}")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"Missing area name for {code}")
        if region not in indexes or indexes[region][3] != "region":
            raise ValueError(f"Missing or invalid region for {code}")
        if geographic_province and (
            geographic_province not in indexes or indexes[geographic_province][3] != "province"
        ):
            raise ValueError(f"Unknown geographic province {geographic_province} for {code}")
        if level == "region" and (parent is not None or region != code):
            raise ValueError(f"Unexpected parent for region {code}")
        if level != "region":
            if parent not in indexes or indexes[parent][5] != region:
                raise ValueError(f"Missing or inconsistent parent {parent} for {code}")
            current = parent
            seen = {code}
            while current is not None:
                if current in seen:
                    raise ValueError(f"Hierarchy cycle for {code}")
                seen.add(current)
                current = indexes[current][4]
            if region not in seen:
                raise ValueError(f"Hierarchy never reaches region {region} for {code}")

    counted = Counter(row[3] for row in records)
    for level, key in LEVEL_COUNTERS.items():
        if counted[level] != counts[key]:
            raise ValueError(f"PSA count for {level} is {counts[key]}. Import has {counted[level]}")
    return counted


def report_changes(old, new):
    previous = {row[0]: tuple(row) for row in old}
    current = {row[0]: tuple(row) for row in new}
    added = current.keys() - previous.keys()
    removed = previous.keys() - current.keys()
    changes = {code for code in current.keys() & previous.keys() if previous[code] != current[code]}
    print(f"{len(added)} added, {len(removed)} removed, {len(changes)} changed")
    for code in sorted(added | removed | changes):
        print(code, previous.get(code), "->", current.get(code))


def update(edition, output):
    payload, release = read("/meta")
    metadata = payload["data"]
    if not release or release != metadata["releaseId"] or metadata["version"] != edition:
        raise ValueError(f"Expected {edition}. Source reports {metadata['version']} ({release})")
    if not metadata["totalsMatch"]:
        raise ValueError("Community PSGC release does not agree with PSA's published totals")
    if metadata["sourcePage"] != PSA or not metadata["sourceFile"].startswith(
        "https://psa.gov.ph/"
    ):
        raise ValueError("PSGC release does not cite the PSA publication file")

    with ThreadPoolExecutor(max_workers=4) as executor:
        regions = collect("/regions", release, executor, limit=100)
        provinces = collect("/provinces", release, executor, limit=100)
        cities_and_municipalities = collect("/cities-municipalities", release, executor)
        barangays = collect("/barangays", release, executor)
        # The API exposes Manila's Municipal Districts as children of the City of Manila.
        districts = collect(
            "/cities-municipalities/1380600000/sub-municipalities", release, executor, limit=100
        )
    grouping_codes = {
        row["specialAreaCode"] for row in cities_and_municipalities if row.get("specialAreaCode")
    }
    special_areas = [
        read("/codes/" + code, release=release)[0]["data"] for code in sorted(grouping_codes)
    ]
    records = [
        *(normalize(row, "region") for row in regions),
        *(normalize(row, "province") for row in provinces),
        *(normalize(row, "special-area") for row in special_areas),
        *(
            normalize(row, "city" if row["type"] == "City" else "municipality")
            for row in cities_and_municipalities
        ),
        *(normalize(row, "sub-municipality") for row in districts),
        *(normalize(row, "barangay") for row in barangays),
    ]
    records.sort(key=lambda row: row[0])
    expected = metadata["counts"]
    for key, count in metadata["psaPublishedTotals"].items():
        if expected.get(key) != count:
            raise ValueError(f"PSGC reported {key} count conflicts with PSA's published total")
    print(dict(validate(records, expected)))
    if output.exists():
        report_changes(
            list(zip(*json.loads(decompress(output.read_bytes()))["columns"], strict=True)), records
        )
    publication = {
        "edition": edition,
        "as_of": metadata["asOf"],
        "publication_date": metadata["releaseDate"],
        "release": release,
        "source_url": metadata["sourceFile"],
        "source_page": PSA,
        "provider_url": API + "/meta",
        "attribution": metadata["attribution"],
        "license": "CC BY 4.0 (Philippine Statistics Authority, unless otherwise stated)",
        "counts": expected,
        "columns": list(zip(*records, strict=True)),
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary_output = output.with_suffix(".tmp")
    temporary_output.write_bytes(
        compress(
            json.dumps(publication, separators=(",", ":"), ensure_ascii=False).encode(), preset=6
        )
    )
    temporary_output.replace(output)
    print(f"Wrote {edition} to {output}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--edition", required=True)
    parser.add_argument("--output", type=Path, default=DATAFILE)
    args = parser.parse_args()
    update(args.edition, args.output)
