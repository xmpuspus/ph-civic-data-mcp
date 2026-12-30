from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

PSGCLevel = Literal[
    "region",
    "province",
    "city",
    "municipality",
    "district",
    "barangay",
    "sub-municipality",
    "special-area",
]


class PSGCRecord(BaseModel):
    psgc_code: str
    name: str
    level: PSGCLevel
    # The 2023 PSGC edition widened codes from 9 to 10 digits. PSA OpenSTAT's
    # 2024 Census tables key their geography on the 10-digit form.
    psgc_10digit_code: str | None = None
    correspondence_code: str | None = None
    psgc_edition: str | None = None
    psgc_as_of: str | None = None
    psgc_release: str | None = None
    psgc_publication_date: str | None = None
    parent_code: str | None = None
    parent_psgc_10digit_code: str | None = None
    region_code: str | None = None
    region_psgc_10digit_code: str | None = None
    region_name: str | None = None
    geographic_province_code: str | None = None
    geographic_province_name: str | None = None
    island_group: str | None = None
    lat: float | None = None
    lng: float | None = None
    source: Literal["PSGC"] = "PSGC"
    source_url: str
    license: str = "CC BY 4.0 (Philippine Statistics Authority, unless otherwise stated)"
    provider_url: str | None = None
    attribution: str | None = None
    data_retrieved_at: str | None = None


class PSGCHierarchyLevel(BaseModel):
    psgc_code: str
    name: str
    level: PSGCLevel
    source_url: str


class PSGCHierarchy(BaseModel):
    psgc_code: str
    chain: list[PSGCHierarchyLevel]
    source: Literal["PSGC"] = "PSGC"
    license: str = "CC BY 4.0 (Philippine Statistics Authority, unless otherwise stated)"
