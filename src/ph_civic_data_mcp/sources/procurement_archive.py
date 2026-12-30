"""Import dated PhilGEPS exports and query the resulting local snapshots.

Build one partition at a time. A failed import never replaces a readable file.
The MCP tool reads only the local snapshots and does not download a large file
inside an interactive request.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import hashlib
import os
import re
import sqlite3
import tempfile
import time
from contextlib import closing, nullcontext
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

import httpx
from bs4 import BeautifulSoup

from ph_civic_data_mcp._mcp import mcp
from ph_civic_data_mcp.utils.envelope import (
    DATA_STATUS_EMPTY,
    DATA_STATUS_INDETERMINATE,
    DATA_STATUS_INVALID_REQUEST,
    DATA_STATUS_SUCCESS,
    failure_result,
)
from ph_civic_data_mcp.utils.http import USER_AGENT

CATALOG_URL = "https://philgeps.gov.ph/CmsHomePages/open-data"
SOURCES = ("PhilGEPS 1.5", "mPhilGEPS")
SYSTEM_KEYS = dict(zip(SOURCES, ("legacy", "modern")))
SCHEMA_VERSION = 2
MAX_BYTES = 1024**3
DRIVE_HOSTS = {"drive.google.com", "drive.usercontent.google.com"}
MISSING = {"", "null", "none", "nan", "-", "n/a", "0"}
COLUMNS = {
    "bid": ("Bid Reference No.",),
    "award": ("Award Reference No.",),
    "title": ("Notice Title",),
    "award_title": ("Award Title",),
    "buyer": ("Procuring Entity (PE)", "Procuring Entity"),
    "buyer_region": ("Region",),
    "buyer_province": ("Province",),
    "buyer_city": ("City/Municipality",),
    "delivery_location": ("Area of Delivery", "Area of Delivery/Project Location"),
    "classification": ("Classification",),
    "category": ("Procurement Category", "Business Category"),
    "funding": ("Funding Source", "Source of Funds"),
    "tender_date": ("Published Date",),
    "award_date": ("Award Date",),
    "award_publication_date": ("Published Date (Award)", "Published Date(Award)"),
    "tender_amount": (
        "Approved Budget of the Contract",
        "Approved Budget of the Contract (ABC)",
        "Approved Budget for the Contract (ABC)",
    ),
    "award_amount": ("Contract Amount",),
    "award_status": ("Award Notice Status", "Award Notice Status (Item)"),
    "tender_status": ("Bid Notice Status",),
    "awardee": ("Awardee Organization Name",),
    "notice_to_proceed": ("Notice to Proceed Date",),
    "contract_effectivity": ("Contract Effectivity Date",),
    "contract_end": ("Contract End Date",),
    "item_code": ("Item Code", "Line Item No"),
}
DATE_FIELDS = {
    "tender_date",
    "award_date",
    "award_publication_date",
    "notice_to_proceed",
    "contract_effectivity",
    "contract_end",
}
AMOUNT_FIELDS = {"tender_amount", "award_amount"}
OPTIONAL_FIELDS = {"buyer_region", "buyer_province", "buyer_city"}

ROW_COLUMNS = ", ".join(COLUMNS)
EXPLICIT_AWARD = {"awarded", "posted/published", "published", "posted", "award notice"}
UPDATED_AWARD = {"updated", "updated/ntp issued"}
ARCHIVE_NOTE = (
    "The export quarter indexes the source files. Bid publication, award and payment are "
    "different events. Event dates can fall outside the source partition."
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _archive_dir() -> Path:
    configured = os.environ.get("PH_CIVIC_PROCUREMENT_ARCHIVE")
    if configured:
        return Path(configured).expanduser()
    user_data = os.environ.get("XDG_DATA_HOME")
    base = Path(user_data).expanduser() if user_data else Path.home() / ".local" / "share"
    return base / "ph-civic-data-mcp" / "procurement"


def _source_path(system: str, year: int, quarter: int) -> str:
    return f"{SYSTEM_KEYS[system]}-{year}-Q{quarter}"


def _parse_catalog(html: str, year: int) -> dict[tuple[str, int], str]:
    soup = BeautifulSoup(html, "lxml")
    section = soup.select_one(f"#content-{year}")
    if section is None:
        raise ValueError(f"Official catalog did not list export year {year}.")
    found: dict[tuple[str, int], str] = {}
    for card in section.select(".dataset-card"):
        heading = card.find("h3")
        system = heading.get_text(strip=True) if heading else None
        if system not in SOURCES:
            continue
        for link in card.select("a[href]"):
            quarter = re.fullmatch(r"Quarter\s+([1-4])", link.get_text(" ", strip=True))
            url = str(link.get("href"))
            if not quarter or not _drive_file_id(url):
                continue
            key = (system, int(quarter[1]))
            if key in found:
                raise ValueError(f"Catalog lists duplicate files for {system} Q{quarter[1]}.")
            found[key] = url
    if not found:
        raise ValueError("Catalog did not identify any supported downloads.")
    return found


def _drive_file_id(url: str) -> str | None:
    candidate = httpx.URL(url)
    file_id = candidate.params.get("id", "")
    if candidate.scheme != "https" or candidate.host not in DRIVE_HOSTS or candidate.userinfo:
        return None
    if candidate.path not in {"/uc", "/download"}:
        return None
    return file_id if re.fullmatch(r"[A-Za-z0-9_-]{10,100}", file_id) else None


def _download(client: httpx.Client, url: str, target: Path, *, deadline_seconds: int = 900) -> None:
    """Stream a Drive download after checking file identity on every step."""
    file_id = _drive_file_id(url)
    if file_id is None:
        raise ValueError("Expected an official catalog link to a Google Drive export.")
    for _attempt in range(5):
        if _drive_file_id(url) != file_id:
            raise ValueError("Download changed the source file identity.")
        with client.stream("GET", url, follow_redirects=False) as response:
            if response.is_redirect:
                url = str(response.url.join(response.headers["location"]))
                continue
            response.raise_for_status()
            if response.status_code != 200:
                raise ValueError(f"Expected a complete export, got HTTP {response.status_code}.")
            if "text/html" in response.headers.get("content-type", ""):
                chunks = bytearray()
                for chunk in response.iter_bytes(chunk_size=16 * 1024):
                    chunks.extend(chunk)
                    if len(chunks) > 64 * 1024:
                        raise ValueError("Drive did not return the expected download form.")
                page = BeautifulSoup(bytes(chunks), "lxml")
                form = page.select_one("form#download-form")
                if (
                    form is None
                    or form.get("action") != "https://drive.usercontent.google.com/download"
                ):
                    raise ValueError("Drive did not return the expected download form.")
                params = {
                    str(field["name"]): str(field["value"])
                    for field in form.select("input[type=hidden][name][value]")
                    if field["name"] in {"id", "export", "confirm", "uuid"}
                }
                url = str(httpx.URL(str(form["action"]), params=params))
                continue
            size = 0
            deadline = time.monotonic() + deadline_seconds
            length = response.headers.get("content-length", "")
            if length.isdigit() and int(length) > MAX_BYTES:
                raise ValueError("The source file exceeds the 1 GiB partition limit.")
            with target.open("wb") as output:
                for chunk in response.iter_bytes(chunk_size=256 * 1024):
                    size += len(chunk)
                    if size > MAX_BYTES or time.monotonic() > deadline:
                        raise ValueError("The download exceeded its partition size or time limit.")
                    output.write(chunk)
            if response.headers.get("content-encoding", "identity") == "identity":
                if length.isdigit() and int(length) != size:
                    raise ValueError("The download length differs from the provider's length.")
            return
    raise ValueError("Drive did not return the file within five requests.")


def _headers(row: list[str]) -> dict[str, int]:
    normalized = [field.strip().casefold() for field in row]
    positions = {}
    for field, labels in COLUMNS.items():
        indices = [i for i, name in enumerate(normalized) if name in {s.casefold() for s in labels}]
        if not indices and field in OPTIONAL_FIELDS:
            continue
        if len(indices) != 1:
            raise ValueError(f"Expected one unambiguous CSV column for {field}.")
        positions[field] = indices[0]
    return positions


def _date_value(value: str) -> str | None:
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        pass
    # Legacy PhilGEPS exports use D/M/YYYY, including dates such as 30/01/2025.
    for pattern in ("%d/%m/%Y", "%d-%b-%Y"):
        try:
            return datetime.strptime(value, pattern).date().isoformat()
        except ValueError:
            continue
    return None


def _centavos(value: str) -> int | None:
    try:
        amount = Decimal(value.replace(",", ""))
    except InvalidOperation:
        return None
    if not amount.is_finite() or not 0 < amount < Decimal("1e12"):
        return None
    cents = amount * 100
    if cents != cents.to_integral_value():
        return None
    return int(cents)


def _line_values(row: list[str], positions: dict[str, int]) -> dict:
    values: dict[str, object] = dict.fromkeys(COLUMNS)
    for key, index in positions.items():
        raw = row[index].strip()
        if raw.casefold() in MISSING:
            values[key] = None
        elif key in {"bid", "award"}:
            values[key] = raw if re.fullmatch(r"[0-9]{1,24}", raw) else None
        elif key in DATE_FIELDS:
            values[key] = _date_value(raw)
        elif key in AMOUNT_FIELDS:
            values[key] = _centavos(raw)
        else:
            values[key] = " ".join(raw.split())[:1800]
    return values


def _file_digest(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _import(
    source_path: Path,
    output: Path,
    source_url: str,
    system: str,
    year: int,
    quarter: int,
    downloaded: bool,
    strict_csv: bool = True,
    encoding: str = "utf-8-sig",
) -> dict:
    if source_path.stat().st_size > MAX_BYTES:
        raise ValueError("The source file exceeds the 1 GiB partition limit.")
    digest = _file_digest(source_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="build-", dir=output.parent) as staging:
        pending = Path(staging) / output.name
        with (
            closing(sqlite3.connect(pending)) as db,
            source_path.open(
                "r",
                encoding=encoding,
                newline="",
                errors="replace" if encoding == "cp1252" else "strict",
            ) as csv_file,
        ):
            db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            db.execute(
                "CREATE TABLE rows (record_number INTEGER PRIMARY KEY, "
                + ", ".join(
                    f"{name} {'INTEGER' if name in AMOUNT_FIELDS else 'TEXT'}" for name in COLUMNS
                )
                + ")"
            )
            header_line = csv_file.readline()
            csv_file.seek(0)
            delimiter = "\t" if header_line.count("\t") > header_line.count(",") else ","
            reader = csv.reader(csv_file, delimiter=delimiter, strict=strict_csv)
            header = next(reader, [])
            positions = _headers(header)
            malformed = 0
            decoding_replacements = 0
            unlinked = 0
            raw_count = 0
            batch = []
            placeholders = ", ".join("?" for _ in range(len(COLUMNS) + 1))
            insert = f"INSERT INTO rows (record_number, {ROW_COLUMNS}) VALUES ({placeholders})"
            for record_number, row in enumerate(reader, start=2):
                if not row:
                    continue
                raw_count += 1
                if len(row) != len(header):
                    malformed += 1
                    continue
                if any("\ufffd" in field for field in row):
                    decoding_replacements += 1
                values = _line_values(row, positions)
                if not (values["bid"] or values["award"]):
                    unlinked += 1
                    continue
                batch.append((record_number, *(values[k] for k in COLUMNS)))
                if len(batch) == 4096:
                    db.executemany(insert, batch)
                    batch.clear()
            db.executemany(insert, batch)
            kept = raw_count - malformed - unlinked
            if kept == 0 or (strict_csv and malformed):
                raise ValueError(
                    f"Export not installed: {kept} identified rows and {malformed} malformed rows."
                )
            if digest != _file_digest(source_path):
                raise ValueError("The source file changed during import.")
            tender_dates = db.execute(
                "SELECT min(tender_date), max(tender_date), count(tender_date) FROM rows"
            ).fetchone()
            award_dates = db.execute(
                "SELECT min(award_date), max(award_date), count(award_date) FROM rows "
                "WHERE award IS NOT NULL"
            ).fetchone()
            db.execute("CREATE INDEX bids ON rows(bid)")
            db.execute("CREATE INDEX awards ON rows(award)")
            manifest = {
                "source_system": system,
                "export_year": year,
                "export_quarter": quarter,
                "source_url": source_url,
                "source_file_sha256": digest,
                "locally_supplied": not downloaded,
                "imported_at": _now(),
                "csv_rows": raw_count,
                "indexed_rows": kept,
                "rows_without_usable_references": unlinked,
                "rows_with_wrong_width": malformed,
                "delimiter": "tab" if delimiter == "\t" else "comma",
                "strict_csv": strict_csv,
                "encoding": encoding,
                "rows_with_decoding_replacements": decoding_replacements,
                "source_has_buyer_region": "buyer_region" in positions,
                "tender_date_min": tender_dates[0],
                "tender_date_max": tender_dates[1],
                "rows_with_tender_date": tender_dates[2],
                "award_date_min": award_dates[0],
                "award_date_max": award_dates[1],
                "rows_with_award_date": award_dates[2],
            }
            db.execute("CREATE TABLE manifest (key TEXT PRIMARY KEY, value ANY) STRICT")
            db.executemany("INSERT INTO manifest VALUES (?, ?)", manifest.items())
            db.commit()
        pending.replace(output)
    return manifest


def _attach(
    db: sqlite3.Connection,
    root: Path,
    year: int,
    quarters: tuple[int, ...],
    systems: tuple[str, ...],
) -> tuple[list, list]:
    partitions = []
    missing = []
    position = 0
    for quarter in quarters:
        for system in systems:
            label = _source_path(system, year, quarter)
            path = root / f"{label}.sqlite3"
            if not path.is_file():
                missing.append(
                    {"source_system": system, "export_quarter": quarter, "reason": "not indexed"}
                )
                continue
            alias = f"p{position}"
            position += 1
            try:
                db.execute(f"ATTACH DATABASE ? AS {alias}", (f"{path.resolve().as_uri()}?mode=ro",))
                version = db.execute(f"PRAGMA {alias}.user_version").fetchone()[0]
                manifest = dict(db.execute(f"SELECT key, value FROM {alias}.manifest"))
                expected = (system, year, quarter)
                actual = tuple(
                    manifest.get(k) for k in ("source_system", "export_year", "export_quarter")
                )
                if version != SCHEMA_VERSION or actual != expected:
                    raise ValueError("Schema or partition identity mismatch.")
                partitions.append((alias, manifest))
            except (sqlite3.Error, ValueError):
                missing.append(
                    {
                        "source_system": system,
                        "export_quarter": quarter,
                        "reason": "unreadable or mismatched index",
                    }
                )
    return partitions, missing


def _read_groups(db: sqlite3.Connection, partitions: list, stage: str, filters: dict):
    is_award = stage == "award"
    ref_key = "award" if is_award else "bid"
    record_date = "award_date" if is_award else "tender_date"
    amount = f"{stage}_amount"
    state = f"{stage}_status"
    configured = [
        "bid",
        "title",
        "buyer",
        "buyer_region",
        "buyer_province",
        "buyer_city",
        "delivery_location",
        "classification",
        "category",
        "funding",
        amount,
        record_date,
        state,
    ]
    if is_award:
        configured += [
            "award_title",
            "awardee",
            "award_publication_date",
            "notice_to_proceed",
            "contract_effectivity",
            "contract_end",
        ]
    # Reconcile repeats before applying filters. If two rows disagree, do
    # not infer the record's geography, time or amount from one of them.
    early_conditions = [f"{ref_key} IS NOT NULL"]
    early_values = []
    if filters[ref_key]:
        early_conditions.append(f"{ref_key} = ?")
        early_values.append(filters[ref_key])
    remaining = {
        "bid": ("bid = ?", filters["bid"] if is_award else None),
        "award": (
            "EXISTS (SELECT 1 FROM raw WHERE raw.system = grouped.system "
            "AND raw.bid = grouped.reference AND raw.award = ?)",
            filters["award"] if not is_award else None,
        ),
        "buyer_region": ("lower(buyer_region) = lower(?)", filters["buyer_region"]),
        "keyword": (
            "instr(lower(coalesce(title, '') || ' ' || coalesce(buyer, '')"
            + (" || ' ' || coalesce(award_title, '')" if is_award else "")
            + "), lower(?)) > 0",
            filters["keyword"],
        ),
        "project_location": (
            "instr(lower(coalesce(delivery_location, '')), lower(?)) > 0",
            filters["project_location"],
        ),
        "event_year": (f"substr({record_date}, 1, 4) = ?", filters["event_year"]),
    }
    end_clauses = []
    end_values = []
    for clause, value in remaining.values():
        if value is not None:
            end_clauses.append(clause)
            end_values.append(str(value))
    branches = []
    params = []
    raw_keys = list(dict.fromkeys([*configured, ref_key, "award"]))
    for alias, manifest in partitions:
        branches.append(
            f"SELECT ? AS system, {', '.join(raw_keys)} FROM {alias}.rows "
            f"WHERE {' AND '.join(early_conditions)}"
        )
        params.extend([manifest["source_system"], *early_values])
    reconciled = [
        f"CASE WHEN count(DISTINCT {col}) = 1 THEN min({col}) END AS {col}" for col in configured
    ]
    reconciled.extend(
        [
            f"count(DISTINCT {amount}) AS amount_variants",
            f"count(DISTINCT {state}) AS status_variants",
            f"count(DISTINCT {record_date}) AS date_variants",
            "count(DISTINCT bid) AS bid_variants",
            "count(*) AS csv_record_count",
        ]
    )
    where = " WHERE " + " AND ".join(end_clauses) if end_clauses else ""
    query = (
        f"WITH raw AS ({' UNION ALL '.join(branches)}), grouped AS ("
        f"SELECT system, {ref_key} AS reference, {', '.join(reconciled)} "
        f"FROM raw GROUP BY system, {ref_key}) "
        f"SELECT * FROM grouped{where} ORDER BY {record_date} DESC, system, reference"
    )
    return db.execute(query, [*params, *end_values])


def _money_string(cents: int) -> str:
    return f"{cents // 100}.{cents % 100:02d}"


def _matching_rows(
    db: sqlite3.Connection,
    partitions: list,
    stage: str,
    record: dict,
    requested_award: str | None,
) -> list:
    key = "award" if stage == "award" else "bid"
    order = "record_number"
    params = [record["reference"]]
    if stage == "tender" and requested_award is not None:
        # Keep evidence of why the search selected this tender within the row limit.
        order = "(award = ?) DESC, record_number"
        params.append(requested_award)
    output = []
    for alias, manifest in partitions:
        if manifest["source_system"] != record["system"]:
            continue
        entries = db.execute(
            f"SELECT record_number, bid, award, item_code FROM {alias}.rows "
            f"WHERE {key} = ? ORDER BY {order} LIMIT 6",
            params,
        )
        output.extend(
            {
                "export_quarter": manifest["export_quarter"],
                "source_url": manifest["source_url"],
                "source_csv_record_number": entry[0],
                "bid_reference": entry[1],
                "award_reference": entry[2],
                "source_item_code": entry[3],
            }
            for entry in entries
        )
    return output


def _write_record(
    db: sqlite3.Connection,
    partitions: list,
    stage: str,
    record: dict,
    requested_award: str | None,
) -> dict:
    sources = _matching_rows(db, partitions, stage, record, requested_award)
    is_award = stage == "award"
    cents = record.pop(f"{stage}_amount")
    system = record.pop("system")
    reference = record.pop("reference")
    consistency = {
        "amount_conflict": record.pop("amount_variants") > 1,
        "date_conflict": record.pop("date_variants") > 1,
        "status_conflict": record.pop("status_variants") > 1,
        "conflicting_bid_references": record.pop("bid_variants") > 1,
    }
    supports_total = _usable_amount(stage, consistency, record)
    record["bid_reference"] = record.pop("bid")
    record["award_reference"] = reference if is_award else None
    if not is_award:
        record["award_references"] = sorted(
            {src["award_reference"] for src in sources if src.get("award_reference")}
        )
    else:
        updated_amount = (
            cents is not None
            and not any(consistency.values())
            and _award_status(record) in UPDATED_AWARD
        )
        record["source_contract_amount_php"] = (
            _money_string(cents)
            if cents is not None and (supports_total or updated_amount)
            else None
        )
        record["amount_excluded_reason"] = (
            "The source status is outside the subtotal rules." if updated_amount else None
        )
    amount_key = (
        "reported_award_contract_amount_php" if is_award else "approved_budget_for_contract_php"
    )
    return {
        **record,
        "source_system": system,
        "source_url": sources[0]["source_url"] if sources else CATALOG_URL,
        "source_records": sources,
        "source_records_truncated": len(sources) < record["csv_record_count"],
        amount_key: _money_string(cents) if cents and supports_total else None,
        "currency": "PHP",
        "amount_included_in_subtotal": cents is not None and supports_total,
        **consistency,
    }


def _award_status(record: dict) -> str:
    return str(record.get("award_status") or "").strip().casefold()


def _usable_amount(stage: str, conflicts: dict, record: dict) -> bool:
    if any(conflicts.values()):
        return False
    if stage == "tender":
        return True
    return _award_status(record) in EXPLICIT_AWARD and bool(record.get("award_date"))


def _query(
    year: int,
    quarters: tuple[int, ...],
    systems: tuple[str, ...],
    stage: str,
    filters: dict,
    limit: int,
) -> dict:
    root = _archive_dir()
    with closing(sqlite3.connect(":memory:", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA trusted_schema = OFF")
        deadline = time.monotonic() + 25
        db.set_progress_handler(lambda: int(time.monotonic() > deadline), 30000)
        partitions, missing = _attach(db, root, year, quarters, systems)
        source_warnings = []
        coverage_issues = []
        for _, manifest in partitions:
            unidentified = manifest.get("rows_without_usable_references", 0)
            if unidentified:
                source_warnings.append(
                    f"{manifest['source_system']} Q{manifest['export_quarter']} had "
                    f"{unidentified} rows without a usable bid or award reference. "
                    "Reference counts exclude those rows."
                )
            if stage == "award" and manifest.get("rows_with_award_date") == 0:
                coverage_issues.append(
                    {
                        "source_system": manifest["source_system"],
                        "export_quarter": manifest["export_quarter"],
                        "reason": "The partition supplies no dated awards.",
                    }
                )
            replacements = manifest.get("rows_with_decoding_replacements", 0)
            if replacements:
                source_warnings.append(
                    f"{manifest['source_system']} Q{manifest['export_quarter']} contains "
                    f"{replacements} rows with characters the source encoding could not decode."
                )
            if manifest.get("strict_csv") is not None and not manifest["strict_csv"]:
                source_warnings.append(
                    f"{manifest['source_system']} Q{manifest['export_quarter']} needed "
                    "tolerant CSV quote parsing. Check the original CSV for disputed figures."
                )
            excluded = manifest.get("rows_with_wrong_width", 0)
            if excluded:
                coverage_issues.append(
                    {
                        "source_system": manifest["source_system"],
                        "export_quarter": manifest["export_quarter"],
                        "reason": f"{excluded} source rows did not fit the header",
                    }
                )
            if (
                filters["buyer_region"]
                and manifest.get("source_has_buyer_region") is not None
                and not manifest["source_has_buyer_region"]
            ):
                coverage_issues.append(
                    {
                        "source_system": manifest["source_system"],
                        "export_quarter": manifest["export_quarter"],
                        "reason": "The export does not publish a structured buyer region.",
                    }
                )
        fields = {
            "export_year": year,
            "export_quarters": list(quarters),
            "stage": stage,
            "filters": filters,
            "currency": "PHP",
            "reporting_scope": "published export rows",
            "loaded_partitions": [manifest for _, manifest in partitions],
            "missing_partitions": missing,
            "all_requested_partitions_indexed": not missing,
            "coverage_issues": coverage_issues,
        }
        if not partitions:
            command = f"ph-civic-procurement-cache --year {year}"
            return failure_result(
                "PhilGEPS Open Data",
                CATALOG_URL,
                f"Install the official CSV snapshots with {command}.",
                install_command=command,
                results=[],
                totals_by_source={},
                **fields,
            )
        results: list[dict] = []
        counts: dict[str, dict] = {}
        for row in _read_groups(db, partitions, stage, filters):
            item = dict(row)
            bucket = counts.setdefault(
                item["system"],
                {
                    "distinct_references": 0,
                    "csv_records": 0,
                    "amounts_included": 0,
                    "amounts_withheld": 0,
                    "missing_or_conflicting_event_dates": 0,
                    "missing_or_conflicting_project_location": 0,
                    "sum_centavos": 0,
                },
            )
            bucket["distinct_references"] += 1
            bucket["csv_records"] += item["csv_record_count"]
            bucket["missing_or_conflicting_event_dates"] += item[f"{stage}_date"] is None
            bucket["missing_or_conflicting_project_location"] += item["delivery_location"] is None
            cents = item[f"{stage}_amount"]
            conflicts = (
                item["amount_variants"] > 1,
                item["status_variants"] > 1,
                item["date_variants"] > 1,
                item["bid_variants"] > 1,
            )
            allowed = _usable_amount(stage, dict(enumerate(conflicts)), item)
            if allowed and cents is not None:
                bucket["amounts_included"] += 1
                bucket["sum_centavos"] += cents
            else:
                bucket["amounts_withheld"] += 1
            if len(results) < limit:
                results.append(_write_record(db, partitions, stage, item, filters["award"]))
        for bucket in counts.values():
            cents = bucket.pop("sum_centavos")
            bucket["observed_amount_subtotal_php"] = (
                _money_string(cents) if bucket["amounts_included"] else None
            )
        note = [
            ARCHIVE_NOTE,
            "Totals count distinct references within each source system. The two systems may "
            "overlap. Amounts are documented subtotals of matching source records.",
            "Geography from buyers and project delivery fields has different meanings. "
            "Delivery location filtering uses the source text; it cannot allocate project amounts.",
            "Amounts do not establish actual expenditures or vendor payments.",
            *source_warnings,
        ]
        matched = sum(source["distinct_references"] for source in counts.values())
        outcome = {
            **fields,
            "results": results,
            "totals_by_source": counts,
            "results_truncated": matched > len(results),
        }
        if missing or coverage_issues:
            return failure_result(
                "PhilGEPS Open Data",
                CATALOG_URL,
                ["Review the partition coverage before using these results.", *note],
                data_status=DATA_STATUS_INDETERMINATE,
                **outcome,
            )
        if not results:
            return failure_result(
                "PhilGEPS Open Data",
                CATALOG_URL,
                ["No matching records in the indexed exports.", *note],
                data_status=DATA_STATUS_EMPTY,
                **outcome,
            )
        return {
            **outcome,
            "source": "PhilGEPS Open Data",
            "source_url": CATALOG_URL,
            "data_retrieved_at": _now(),
            "data_status": DATA_STATUS_SUCCESS,
            "upstream_error": False,
            "validation_error": False,
            "caveats": note,
        }


@mcp.tool(
    title="Query official PhilGEPS quarterly exports",
    tags={"philgeps", "procurement", "archive", "philippines"},
    annotations={
        "title": "Query official PhilGEPS quarterly exports",
        "readOnlyHint": True,
        "idempotentHint": True,
        "openWorldHint": True,
        "destructiveHint": False,
    },
)
async def query_procurement_archive(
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
) -> dict:
    """Find tenders or awards and summarize published amounts by source system.

    Install official exports first with ph-civic-procurement-cache --year 2025.
    Year and quarter refer to the exported files. Set event_year to filter
    the notice publication year or award date separately. Use an optional
    exact buyer region, source delivery-location text, keyword, or identifier.
    Set source_system to PhilGEPS 1.5 or mPhilGEPS when you mean one system.
    Partial coverage stays visible. Amount fields use decimal PHP strings.
    """

    def invalid(reason: str) -> dict:
        return failure_result(
            "PhilGEPS Open Data",
            CATALOG_URL,
            reason,
            data_status=DATA_STATUS_INVALID_REQUEST,
            results=[],
        )

    if not 2000 <= year <= 2100 or (event_year is not None and not 2000 <= event_year <= 2100):
        return invalid("Export and event years must be between 2000 and 2100.")
    if quarter is not None and quarter not in (1, 2, 3, 4):
        return invalid("Quarter must be 1 through 4.")
    if stage not in {"tender", "award"}:
        return invalid("Stage must be tender or award.")
    if not 1 <= limit <= 100:
        return invalid("Limit must be 1 through 100.")
    if source_system is not None and source_system not in SOURCES:
        return invalid("Source system must be PhilGEPS 1.5 or mPhilGEPS.")
    for reference in (bid_reference, award_reference):
        if reference is not None and not re.fullmatch(r"[0-9]{1,24}", reference.strip()):
            return invalid("References must contain 1 to 24 digits.")
    for value in (keyword, buyer_region, project_location):
        if value is not None and (not value.strip() or len(value.strip()) > 140):
            return invalid("Text filters must contain 1 to 140 characters.")
    filters = {
        "keyword": keyword.strip() if keyword is not None else None,
        "bid": bid_reference.strip() if bid_reference is not None else None,
        "award": award_reference.strip() if award_reference is not None else None,
        "buyer_region": buyer_region.strip() if buyer_region is not None else None,
        "project_location": project_location.strip() if project_location is not None else None,
        "event_year": event_year,
    }
    systems = (source_system,) if source_system else SOURCES
    quarters = (quarter,) if quarter else (1, 2, 3, 4)
    try:
        return await asyncio.to_thread(_query, year, quarters, systems, stage, filters, limit)
    except (sqlite3.Error, ValueError) as exc:
        return failure_result(
            "PhilGEPS Open Data",
            CATALOG_URL,
            f"Archive query failed ({type(exc).__name__}). Try one quarter or a reference.",
            data_status=DATA_STATUS_INDETERMINATE,
            results=[],
        )


def main() -> int:
    parser = argparse.ArgumentParser(description="Index official PhilGEPS quarterly CSV exports.")
    parser.add_argument("--year", required=True, type=int)
    parser.add_argument("--quarter", type=int, choices=(1, 2, 3, 4))
    parser.add_argument("--system", choices=("legacy", "modern"))
    parser.add_argument(
        "--directory", type=Path, help="Read matching source CSVs from this directory."
    )
    parser.add_argument("--output", type=Path, default=_archive_dir())
    parser.add_argument("--refresh", action="store_true", help="Rebuild installed partitions.")
    options = parser.parse_args()
    if not 2000 <= options.year <= 2100:
        parser.error("--year must be between 2000 and 2100")
    options.output.mkdir(parents=True, exist_ok=True)
    failures = 0
    connection = (
        nullcontext()
        if options.directory is not None
        else httpx.Client(
            timeout=httpx.Timeout(45, connect=10),
            headers={"User-Agent": USER_AGENT},
            follow_redirects=False,
        )
    )
    with connection as client:
        if options.directory is not None:
            # A local CSV cannot assert the exact URL of a downloaded export.
            # Retain the publisher catalog, locally_supplied flag and file digest.
            catalog = {
                (system, quarter): CATALOG_URL
                for system in SOURCES
                for quarter in range(1, 5)
                if (
                    options.directory / (_source_path(system, options.year, quarter) + ".csv")
                ).is_file()
            }
        else:
            try:
                index = client.get(CATALOG_URL)
                index.raise_for_status()
                catalog = _parse_catalog(index.text, options.year)
            except (httpx.HTTPError, ValueError) as exc:
                parser.exit(1, f"Could not read the official PhilGEPS export catalog: {exc}\n")
        selected = sorted(
            (pair, url)
            for pair, url in catalog.items()
            if (options.quarter is None or pair[1] == options.quarter)
            and (options.system is None or SYSTEM_KEYS[pair[0]] == options.system)
        )
        if not selected:
            parser.exit(1, "The requested scope did not match a source file.\n")
        systems = [system for system in SOURCES if options.system in (None, SYSTEM_KEYS[system])]
        quarters = [options.quarter] if options.quarter else list(range(1, 5))
        for system in systems:
            for quarter in quarters:
                if (system, quarter) not in catalog:
                    origin = "local directory" if options.directory else "catalog"
                    print(f"{system} Q{quarter}: {origin} does not list a file.")
        for (system, quarter), url in selected:
            label = _source_path(system, options.year, quarter)
            output = options.output / f"{label}.sqlite3"
            if output.exists() and options.directory is None and not options.refresh:
                with closing(sqlite3.connect(":memory:", uri=True)) as db:
                    installed, _missing = _attach(
                        db, options.output, options.year, (quarter,), (system,)
                    )
                if installed and installed[0][1].get("source_url") == url:
                    print(f"{label}: file already indexed. Use --refresh to fetch it again.")
                    continue
            try:
                with tempfile.TemporaryDirectory(prefix="download-", dir=options.output) as temp:
                    source = (
                        options.directory / f"{label}.csv"
                        if options.directory
                        else Path(temp) / f"{label}.csv"
                    )
                    if options.directory is None:
                        _download(client, url, source)
                    try:
                        manifest = _import(
                            source,
                            output,
                            url,
                            system,
                            options.year,
                            quarter,
                            downloaded=options.directory is None,
                        )
                    except csv.Error:
                        # Some mPhilGEPS files contain quotes generated by the export
                        # writer. Check width and disclose when tolerant reading ran.
                        manifest = _import(
                            source,
                            output,
                            url,
                            system,
                            options.year,
                            quarter,
                            downloaded=options.directory is None,
                            strict_csv=False,
                        )
                    except UnicodeDecodeError:
                        if system != "PhilGEPS 1.5":
                            raise
                        manifest = _import(
                            source,
                            output,
                            url,
                            system,
                            options.year,
                            quarter,
                            downloaded=options.directory is None,
                            encoding="cp1252",
                        )
                print(f"{label}: {manifest['indexed_rows']} indexed rows")
                print(f"SHA-256 {manifest['source_file_sha256']}")
            except (httpx.HTTPError, OSError, ValueError, sqlite3.Error, csv.Error) as exc:
                failures += 1
                print(f"{label}: partition did not install ({type(exc).__name__}: {exc}).")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
