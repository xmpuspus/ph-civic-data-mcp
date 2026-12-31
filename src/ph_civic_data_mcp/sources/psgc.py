"""PSA Philippine Standard Geographic Code, served from a dated local index."""

from __future__ import annotations

import json
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from difflib import SequenceMatcher
from functools import lru_cache
from lzma import LZMAError
from lzma import open as open_xz
from pathlib import Path

from ph_civic_data_mcp._mcp import mcp
from ph_civic_data_mcp.models.location import PSGCRecord
from ph_civic_data_mcp.utils.envelope import (
    DATA_STATUS_EMPTY,
    DATA_STATUS_INVALID_REQUEST,
    DATA_STATUS_UNAVAILABLE,
    failure_envelope,
    failure_result,
)

PSGC_BASE = "https://psa.gov.ph/classification/psgc"
PSGC_LICENSE = "CC BY 4.0 (Philippine Statistics Authority, unless otherwise stated)"
_SNAPSHOT = Path(__file__).parent / "data" / "psgc.json.xz"
_CODE_RE = re.compile(r"[0-9]{1,10}")
_NAMED_LEVEL = re.compile(r"^(barangay|brgy\.?|city of|municipality of|province of)\s+(.+)$", re.I)
_END_LEVEL = re.compile(r"^(.+?)\s+(city|municipality|province)$", re.I)
_NUMBERED_BARANGAY = re.compile(r"^((?:barangay|brgy\.?)\s+[0-9]+[a-z-]*)\s+(.+)$", re.I)
_LEVELS = frozenset(
    ("region", "province", "city", "municipality", "special-area", "sub-municipality", "barangay")
)
_CITY_LEVELS = frozenset(("city", "municipality"))

LOCATION_ALIASES = {
    "qc": "Quezon City",
    "gensan": "General Santos City",
    "cdo": "Cagayan de Oro City",
    "zambo": "Zamboanga City",
    "bgc": "Taguig City",
    "metro manila": "NCR",
    "mm": "NCR",
    "cordillera": "CAR",
    "bicol": "Region V",
    "bangsamoro": "BARMM",
    "region xviii": "NIR",
    "region 18": "NIR",
    "region 4a": "Region IV-A",
    "region 4b": "MIMAROPA Region",
    "region iv-b": "MIMAROPA Region",
    "region iv b": "MIMAROPA Region",
    "mimaropa": "MIMAROPA Region",
}
for _number, _roman in enumerate(
    ("I", "II", "III", "", "V", "VI", "VII", "VIII", "IX", "X", "XI", "XII", "XIII"), 1
):
    if _roman:
        LOCATION_ALIASES[f"region {_number}"] = f"Region {_roman}"


class PSGCFetchError(RuntimeError):
    """The installed PSGC publication could not be read."""


@dataclass(frozen=True, slots=True)
class Place:
    code: str
    correspondence: str | None
    name: str
    level: str
    parent: str | None
    region: str
    geographic_province: str | None
    former_names: str | None


def _normal(value: str) -> str:
    value = unicodedata.normalize("NFKD", value.casefold())
    value = "".join(c for c in value if not unicodedata.combining(c))
    value = re.sub(r"\bsta\b\.?", "santa", value)
    value = re.sub(r"\bsto\b\.?", "santo", value)
    return re.sub(r"[^\w]+", " ", value).strip()


def _query_parts(value: str) -> tuple[str, str | None]:
    prefix = _NAMED_LEVEL.fullmatch(value)
    if prefix:
        hint, name = prefix.groups()
        level = "barangay" if hint.lower().startswith("brgy") else hint.split(" ")[0].lower()
        return _normal(name), level
    suffix = _END_LEVEL.fullmatch(value)
    if suffix:
        name, hint = suffix.groups()
        return _normal(name), hint.lower()
    return _normal(value), None


def _aliases(place: Place) -> set[str]:
    labels = [place.name]
    if place.former_names:
        labels.extend(re.split(r";|\s*/\s*", place.former_names))
    suffix = re.search(r"\s*\(([^)]+)\)$", place.name)
    if suffix:
        labels.append(place.name[: suffix.start()])
        if place.level == "region":
            labels.append(suffix.group(1))
    return {name for label in labels for name in (_normal(label), _query_parts(label)[0]) if name}


def _region_name(place: Place) -> str:
    area = re.fullmatch(r"Region [\w-]+ \((.+)\)", place.name)
    if area:
        return area[1]
    return place.name.split(" (")[0]


class Index:
    def __init__(self, metadata: dict, rows: list[list]):
        self.metadata = metadata
        self.places = {row[0]: Place(*row) for row in rows}
        if not self.places or len(self.places) != len(rows):
            raise ValueError("PSGC dataset is empty or has duplicate codes")
        self.by_correspondence: dict[str, list[Place]] = defaultdict(list)
        self.by_name: dict[str, list[Place]] = defaultdict(list)
        self.by_level: dict[str, list[Place]] = defaultdict(list)
        self.names: dict[str, set[str]] = {}
        for place in self.places.values():
            self.names[place.code] = _aliases(place)
            self.by_level[place.level].append(place)
            if place.correspondence:
                self.by_correspondence[place.correspondence].append(place)
            for alias in self.names[place.code]:
                self.by_name[alias].append(place)

    def match_code(self, code: str) -> list[Place]:
        if len(code) == 10:
            current = self.places.get(code)
            return [current] if current else []
        return self.by_correspondence.get(code.zfill(9), [])

    def contract_code(self, place: Place) -> str:
        if place.correspondence and len(self.by_correspondence[place.correspondence]) == 1:
            return place.correspondence
        return place.code

    def ancestors(self, place: Place) -> list[Place]:
        result = []
        current = place
        while current.parent:
            parent = self.places[current.parent]
            result.append(parent)
            current = parent
        return result

    def source(self) -> dict:
        meta = self.metadata
        return {
            "source": "PSGC",
            "source_url": meta["source_url"],
            "license": meta["license"],
            "psgc_edition": meta["edition"],
            "psgc_as_of": meta["as_of"],
            "psgc_release": meta["release"],
            "psgc_publication_date": meta["publication_date"],
            "provider_url": meta["provider_url"],
            "attribution": meta["attribution"],
            "data_retrieved_at": datetime.now(timezone.utc).isoformat(),
        }

    def describe(self, place: Place) -> dict:
        parent = self.places.get(place.parent)
        region = self.places[place.region]
        province = next(
            (
                self.places[p.geographic_province]
                for p in (place, *self.ancestors(place))
                if p.geographic_province
            ),
            None,
        )
        island = (
            "visayas"
            if region.code[:2] in {"06", "07", "08", "18"}
            else "mindanao"
            if region.code[:2] in {"09", "10", "11", "12", "16", "19"}
            else "luzon"
        )
        return PSGCRecord(
            **self.source(),
            psgc_code=self.contract_code(place),
            psgc_10digit_code=place.code,
            correspondence_code=place.correspondence,
            name=place.name,
            level=place.level,
            parent_code=self.contract_code(parent) if parent else None,
            parent_psgc_10digit_code=place.parent,
            region_code=self.contract_code(region) if place.level != "region" else None,
            region_psgc_10digit_code=region.code,
            region_name=_region_name(region) if place.level != "region" else None,
            geographic_province_code=province.code if province else None,
            geographic_province_name=province.name if province else None,
            island_group=island,
        ).model_dump(mode="json")

    def in_scope(self, place: Place, qualifiers: list[str]) -> bool:
        if not qualifiers:
            return True
        ancestors = self.ancestors(place)
        geographic_provinces = {
            self.places[p.geographic_province] for p in (place, *ancestors) if p.geographic_province
        }
        ancestors.extend(geographic_provinces)
        return all(
            any(_qualifier_matches(p, qualifier) for p in ancestors) for qualifier in qualifiers
        )


def _qualifier_matches(place: Place, qualifier: str) -> bool:
    raw = _normal(qualifier)
    variant = LOCATION_ALIASES.get(raw, qualifier)
    name, level = _query_parts(variant)
    if raw in {place.code, place.correspondence}:
        return True
    names = _aliases(place)
    return (level is None or level == place.level) and (
        name in names
        or (place.level == "sub-municipality" and any(x.startswith(name + " ") for x in names))
    )


@lru_cache(maxsize=1)
def _load_index() -> Index:
    try:
        with open_xz(_SNAPSHOT, "rt", encoding="utf-8") as source:
            payload = json.load(source)
        index = Index(payload, list(zip(*payload.pop("columns"), strict=True)))
        index.source()
        return index
    except (OSError, LZMAError, EOFError, ValueError, KeyError, TypeError) as exc:
        raise PSGCFetchError("Cannot read the installed PSGC data. Reinstall the package.") from exc


def psgc_release() -> dict:
    """Return the edition and source of the installed classification."""
    try:
        return _load_index().source()
    except PSGCFetchError as exc:
        return _failure(str(exc))


async def lookup_psgc_code(code: str) -> dict | None:
    """Find one record by current or unique correspondence code."""
    code = code.strip()
    if not _CODE_RE.fullmatch(code):
        return None
    index = _load_index()
    choices = index.match_code(code)
    if len(choices) != 1:
        return None
    place = choices[0]
    province = next((p for p in index.ancestors(place) if p.level == "province"), None)
    return {
        **index.describe(place),
        "province_code": index.contract_code(province) if province else None,
    }


def _ordered(places: list[Place], qualifier_parts: list[str], index: Index) -> list[Place]:
    return sorted(
        (p for p in places if index.in_scope(p, qualifier_parts)),
        key=lambda p: (p.level == "barangay", p.name.casefold(), p.code),
    )


def _resolve_candidates(
    index: Index, query: str, *, fuzzy: bool = True
) -> tuple[list[Place], float]:
    if _CODE_RE.fullmatch(query):
        return index.match_code(query), 1.0
    whole = _normal(query)
    # Some official names include commas, particularly historical names.
    if whole in index.by_name and "," in query:
        exact_full_label = [p for p in index.by_name[whole] if _normal(p.name) == whole]
        if exact_full_label:
            return _ordered(exact_full_label, [], index), 1.0
    parts = [part.strip() for part in query.split(",")]
    if any(not _normal(part) for part in parts):
        return [], 0.0
    if len(parts) > 1 and _normal(parts[-1]) in {"philippines", "ph", "pilipinas"}:
        parts.pop()
    if len(parts) == 1:
        numbered_barangay = _NUMBERED_BARANGAY.fullmatch(parts[0])
        if numbered_barangay:
            parts = list(numbered_barangay.groups())
    if _CODE_RE.fullmatch(parts[0]):
        return _ordered(index.match_code(parts[0]), parts[1:], index), 1.0
    if len(parts) == 1 and _normal(parts[0]) == "caraga":
        return index.match_code("1600000000"), 1.0
    first = LOCATION_ALIASES.get(_normal(parts[0]), parts[0])
    name, level = _query_parts(first)
    qualifiers = parts[1:]

    def allowed(place: Place) -> bool:
        return level is None or place.level == level

    direct = _ordered([p for p in index.by_name.get(name, []) if allowed(p)], qualifiers, index)
    if not level and not qualifiers and any(p.level != "barangay" for p in direct):
        direct = [p for p in direct if p.level != "barangay"]
    if direct:
        return direct, 1.0
    # Qualified place names must actually match their named area and parents.
    if not fuzzy or qualifiers or level == "barangay" or len(name) < 4:
        return [], 0.0

    scores: dict[Place, float] = {}
    for place_level in (level,) if level else sorted(_LEVELS - {"barangay"}):
        for place in index.by_level.get(place_level, ()):
            score = max(
                SequenceMatcher(None, name, alias).ratio() for alias in index.names[place.code]
            )
            if score >= 0.86:
                scores[place] = score
    if not scores:
        return [], 0.0
    top = max(scores.values())
    chosen = _ordered([p for p, score in scores.items() if top - score <= 0.04], [], index)
    return chosen, top


def _failure(problem: str, status: str = DATA_STATUS_UNAVAILABLE, **fields) -> dict:
    return failure_result(
        "PSGC", PSGC_BASE, problem, license=PSGC_LICENSE, data_status=status, **fields
    )


def known_city(query: str) -> bool:
    """Check a local coordinate key directly against the bundled city index."""
    places, score = _resolve_candidates(_load_index(), query)
    return score == 1 and len(places) == 1 and places[0].level == "city"


def exact_area_code(text: str) -> str | None:
    """Resolve a whole CAP area label without guessing from similar names."""
    if not text or len(text) > 200:
        return None
    places, _ = _resolve_candidates(_load_index(), text.strip(), fuzzy=False)
    return places[0].code if len(places) == 1 else None


def unique_area_label(text: str, level: str) -> bool:
    """An untyped warning must distinguish every place with that label."""
    name, explicit = _query_parts(text)
    try:
        candidates = {
            p.code: p.level
            for p in _load_index().by_name.get(name, [])
            if explicit is None or explicit == p.level
        }
        return len(candidates) == 1 and level in candidates.values()
    except PSGCFetchError:
        return False


def _alternative(index: Index, place: Place, score: float) -> dict:
    summary = index.describe(place)
    return {
        **{
            k: summary[k]
            for k in (
                "psgc_code",
                "psgc_10digit_code",
                "name",
                "level",
                "region_name",
                "geographic_province_name",
                "psgc_edition",
            )
        },
        "match_score": round(score, 3),
        "hierarchy": [p.name for p in reversed(index.ancestors(place))],
    }


_ANNOTATIONS = {
    "readOnlyHint": True,
    "idempotentHint": True,
    "openWorldHint": False,
    "destructiveHint": False,
}


def _sawata_rename(index: Index, query: str) -> Place | None:
    # PSA Q2 2026, RA 11814. Sawata changed levels as a name, so these
    # historical addresses must never become bare aliases or parent keys.
    if index.metadata["edition"] != "2026-Q3":
        return None
    parts = [" ".join(part.lower().split()) for part in query.split(",")]
    if len(parts) not in (2, 3) or any(
        not re.fullmatch(r"(?:brgy\. )?[a-z ]+", part) for part in parts
    ):
        return None
    province, parent = _query_parts(parts[-1]), _query_parts(parts[-2])
    if province not in {("davao del norte", None), ("davao del norte", "province")}:
        return None
    if parent != ("san isidro", "municipality") and not (
        len(parts) == 3 and parent == ("san isidro", None)
    ):
        return None
    municipality = index.places.get("1102324000")
    if not municipality or (municipality.name, municipality.level, municipality.parent) != (
        "Sawata",
        "municipality",
        "1102300000",
    ):
        return None
    if len(parts) == 2:
        return municipality
    if _query_parts(parts[0]) == ("sawata", "barangay"):
        barangay = index.places.get("1102324013")
        if barangay and (barangay.name, barangay.level, barangay.parent) == (
            "Poblacion",
            "barangay",
            municipality.code,
        ):
            return barangay
    return None


@mcp.tool(
    title="Resolve a Philippine place to its PSGC code",
    tags={"location", "philippines", "psgc"},
    annotations=_ANNOTATIONS,
)
async def resolve_ph_location(query: str) -> dict:
    """Find a Philippine place by name, 10-digit PSGC or 9-digit correspondence code.

    Examples include "Barangay 1, Caloocan City", "Bacolod City", "QC" and
    "Negros Island Region". An ambiguous query returns matched=false and
    candidate names, codes and parents. Ask the caller to choose one or add
    the municipality or province. The result names the edition it describes.
    """
    query = query.strip()
    if not query or len(query) > 200:
        return _failure(
            "Enter a place name or PSGC code of up to 200 characters.",
            DATA_STATUS_INVALID_REQUEST,
            matched=False,
            alternatives=[],
        )
    try:
        index = _load_index()
    except PSGCFetchError as exc:
        return _failure(str(exc), matched=False, alternatives=[])
    places, score = _resolve_candidates(index, query)
    renamed = None if places else _sawata_rename(index, query)
    if renamed:
        places, score = [renamed], 1.0
    if len(places) != 1:
        if places:
            caveat = (
                f"{len(places)} PSGC records match '{query}'. "
                "Add its parent or use a specific code."
            )
        else:
            caveat = f"No place in the {index.metadata['edition']} PSGC edition matched '{query}'."
        return {
            **_failure(
                caveat,
                DATA_STATUS_EMPTY,
                matched=False,
                ambiguous=bool(places),
                alternatives=[_alternative(index, p, score) for p in places[:12]],
                alternative_count=len(places),
            ),
            **index.source(),
        }
    description = index.describe(places[0])
    if renamed:
        description["caveats"] = [
            "Matched a former name under RA 11814 (PSA Q2 2026). "
            "The name and hierarchy shown are current for the returned PSGC edition."
        ]
    return {
        **description,
        "data_status": "success",
        "matched": True,
        "ambiguous": False,
        "match_score": round(score, 3),
        "alternatives": [],
    }


@mcp.tool(
    title="List Philippine administrative units",
    tags={"location", "philippines", "psgc"},
    annotations=_ANNOTATIONS,
)
async def list_admin_units(
    parent_code: str | None = None,
    level: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[dict] | dict:
    """List PSGC areas, with optional parent and level filters and paging.

    Without a parent or level, list the regions. With a parent and without a
    level, use provinces under a region, cities/municipalities under a
    province, and barangays under a city or municipality. Supply a level to
    find other descendants, such as cities under a region.
    """
    if level is not None and level not in _LEVELS | {"city-municipality", "district"}:
        return _failure("Choose a PSGC level.", DATA_STATUS_INVALID_REQUEST, results=[])
    try:
        index = _load_index()
    except PSGCFetchError as exc:
        return failure_envelope("PSGC", PSGC_BASE, str(exc), license=PSGC_LICENSE)
    members = []
    parent = None
    if parent_code is not None:
        code = parent_code.strip()
        parents = index.match_code(code) if _CODE_RE.fullmatch(code) else []
        if len(parents) != 1:
            return _failure(
                "Choose an unambiguous parent PSGC code.", DATA_STATUS_INVALID_REQUEST, results=[]
            )
        parent = parents[0]
    if level is None:
        level = (
            {
                "region": "province",
                "province": "city-municipality",
                "special-area": "city-municipality",
            }.get(parent.level, "barangay")
            if parent
            else "region"
        )
    levels = sorted(_CITY_LEVELS) if level == "city-municipality" else [level]
    for target in levels:
        for place in index.by_level.get(target, ()):
            if parent is None or parent in index.ancestors(place):
                members.append(place)
    members.sort(key=lambda p: p.code)
    start = max(0, offset)
    return [index.describe(place) for place in members[start : start + max(1, min(limit, 500))]]


@mcp.tool(
    title="Full PSGC hierarchy for a place",
    tags={"location", "philippines", "psgc"},
    annotations=_ANNOTATIONS,
)
async def get_location_hierarchy(psgc_code: str) -> dict:
    """Return the official administrative chain for a 9- or 10-digit PSGC code.

    The chain begins at the region and ends at the requested place. Highly
    urbanized or independent cities may have a geographic province without
    being administered by that province. Manila's sub-municipalities and
    BARMM's Special Geographic Area appear where applicable.
    """
    code = psgc_code.strip()
    if not _CODE_RE.fullmatch(code):
        return _failure(
            "Use a numeric PSGC code with up to 10 digits.",
            DATA_STATUS_INVALID_REQUEST,
            psgc_code=code,
            chain=[],
        )
    try:
        index = _load_index()
    except PSGCFetchError as exc:
        return _failure(f"PSGC lookup for {code} failed. {exc}", psgc_code=code, chain=[])
    places = index.match_code(code)
    if len(places) != 1:
        return {
            **_failure(
                "Use a current 10-digit PSGC code."
                if places
                else f"No PSGC record found for '{code}'.",
                DATA_STATUS_EMPTY,
                psgc_code=code,
                chain=[],
                alternatives=[_alternative(index, place, 1.0) for place in places],
            ),
            **index.source(),
        }
    place = places[0]
    chain = [index.describe(ancestor) for ancestor in reversed(index.ancestors(place))]
    chain.append(index.describe(place))
    return {
        **index.source(),
        "data_status": "success",
        "psgc_code": code,
        "psgc_10digit_code": place.code,
        "chain": chain,
    }
