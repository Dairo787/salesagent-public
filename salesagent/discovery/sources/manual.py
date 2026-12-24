"""Leads you add yourself: single Instagram usernames or a CSV file.

CSV columns (header row required; only `instagram` is mandatory):
    instagram,name,category,city,country
"""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Iterator, Optional

from salesagent.core.config import find_location
from salesagent.core.normalize import normalize_handle
from salesagent.discovery.base import Candidate


def candidate_from_handle(
    handle: str,
    name: Optional[str] = None,
    category: Optional[str] = None,
    city: Optional[str] = None,
    country: Optional[str] = None,
) -> Optional[Candidate]:
    h = normalize_handle(handle)
    if not h:
        return None
    loc = find_location(city) if city else None
    return Candidate(
        source="manual",
        source_id=h,
        name=name or h,
        category=category,
        city=city,
        country=country or (loc or {}).get("country"),
        language=(loc or {}).get("language"),
        instagram=h,
    )


def candidates_from_csv(path: Path) -> Iterator[Candidate]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            row = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
            cand = candidate_from_handle(
                row.get("instagram", ""),
                name=row.get("name") or None,
                category=row.get("category") or None,
                city=row.get("city") or None,
                country=row.get("country") or None,
            )
            if cand:
                yield cand
