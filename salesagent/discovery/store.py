"""Save candidates without creating duplicates.

Matching order:
1. Any shared identity (Google place id, OSM id, Instagram username, phone, website domain).
2. Same city + very similar name, and (if both have coordinates) within 250 m.
"""

from __future__ import annotations

from typing import Any, Optional

from rapidfuzz import fuzz
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from salesagent.core import status as st
from salesagent.core.events import log_event
from salesagent.core.models import Business, Email, Fact, Identity, SourceSnapshot, utcnow
from salesagent.core.normalize import (
    classify_url,
    handle_from_instagram_url,
    haversine_m,
    host_of,
    name_key,
    normalize_handle,
    normalize_phone,
)
from salesagent.discovery.base import Candidate

FACT_FIELDS = [
    "name", "category", "city", "address", "lat", "lon", "phone", "website", "email",
    "opening_hours", "rating", "rating_count", "business_status", "maps_url",
]
SOURCE_ID_KIND = {"google_places": "google_place_id", "osm": "osm_id"}
NAME_MATCH_NEARBY = 85      # token_sort_ratio needed when within 250 m
NAME_MATCH_NO_COORDS = 95   # needed when coordinates are missing
NEARBY_METERS = 250


def candidate_handle(c: Candidate) -> Optional[str]:
    h = normalize_handle(c.instagram) if c.instagram else None
    if not h and c.website and classify_url(c.website) == "instagram":
        h = handle_from_instagram_url(c.website)
    return h


def identities_for(c: Candidate) -> list[tuple[str, str]]:
    ids: list[tuple[str, str]] = []
    if c.source in SOURCE_ID_KIND:
        ids.append((SOURCE_ID_KIND[c.source], c.source_id))
    handle = candidate_handle(c)
    if handle:
        ids.append(("ig_username", handle))
    phone = normalize_phone(c.phone, c.country)
    if phone:
        ids.append(("phone", phone))
    if c.website and classify_url(c.website) in {"website", "free_builder"}:
        host = host_of(c.website)
        if host:
            ids.append(("domain", host))
    return ids


def find_existing(session: Session, ids: list[tuple[str, str]], c: Candidate) -> Optional[Business]:
    for kind, value in ids:
        ident = session.scalar(select(Identity).where(Identity.kind == kind, Identity.value == value))
        if ident:
            return ident.business
    if not c.city or c.source == "manual":
        return None
    key = name_key(c.name)
    if not key:
        return None
    rows = session.scalars(select(Business).where(func.lower(Business.city) == c.city.lower())).all()
    for b in rows:
        sim = fuzz.token_sort_ratio(key, name_key(b.name))
        if c.lat is not None and c.lon is not None and b.lat is not None and b.lon is not None:
            if sim >= NAME_MATCH_NEARBY and haversine_m(c.lat, c.lon, b.lat, b.lon) <= NEARBY_METERS:
                return b
        elif sim >= NAME_MATCH_NO_COORDS:
            return b
    return None


def set_fact(session: Session, b: Business, field: str, value: Any, source: str, source_ref: Optional[str]) -> None:
    for f in b.facts:
        if f.field == field and f.source == source:
            f.value = value
            f.source_ref = source_ref
            f.observed_at = utcnow()
            return
    b.facts.append(Fact(field=field, value=value, source=source, source_ref=source_ref))


NAME_PRIORITY = ["google_places", "osm", "instagram", "manual"]
CONTACT_PRIORITY = ["manual", "google_places", "osm", "website", "instagram"]


def _best(b: Business, field: str, order: list[str]) -> Any:
    for src in order:
        v = b.fact(field, src)
        if v not in (None, "", []):
            return v
    return None


def refresh_summary(b: Business) -> None:
    """Derive the display columns from facts, using source priority."""
    b.name = _best(b, "name", NAME_PRIORITY) or b.name
    b.category = b.category or _best(b, "category", CONTACT_PRIORITY)
    b.city = b.city or _best(b, "city", CONTACT_PRIORITY)
    lat, lon = _best(b, "lat", ["google_places", "osm"]), _best(b, "lon", ["google_places", "osm"])
    if lat is not None and lon is not None:
        b.lat, b.lon = lat, lon
    phone = _best(b, "phone", CONTACT_PRIORITY)
    b.phone = normalize_phone(phone, b.country) if phone else b.phone
    for src in CONTACT_PRIORITY:
        for f in b.facts_for("website"):
            if f.source == src and classify_url(f.value) in {"website", "free_builder"}:
                b.website = f.value
                break
        else:
            continue
        break
    handle = _best(b, "instagram", CONTACT_PRIORITY)
    if handle:
        b.ig_username = handle
        if b.status == st.NEEDS_HANDLE:
            b.status = st.DISCOVERED


def add_identity(session: Session, b: Business, kind: str, value: str) -> None:
    existing = session.scalar(select(Identity).where(Identity.kind == kind, Identity.value == value))
    if existing is None:
        b.identities.append(Identity(kind=kind, value=value))
    elif existing.business_id != b.id:
        log_event(session, "identity.conflict", b.id, kind=kind, value=value, other_business_id=existing.business_id)


def merge_businesses(session: Session, keep: Business, drop: Business) -> None:
    """Move everything from `drop` into `keep`, then delete `drop`."""
    if keep.id == drop.id:
        return
    # Load both sides first: a lazy load mid-move would autoflush and delete moved rows as orphans.
    _ = (keep.identities, keep.facts, drop.identities, drop.facts)
    with session.no_autoflush:
        for ident in list(drop.identities):
            drop.identities.remove(ident)
            keep.identities.append(ident)
        for f in list(drop.facts):
            drop.facts.remove(f)
            if any(k.field == f.field and k.source == f.source for k in keep.facts):
                session.delete(f)
            else:
                keep.facts.append(f)
    session.query(SourceSnapshot).filter(SourceSnapshot.business_id == drop.id).update({"business_id": keep.id})
    from salesagent.core.models import Event  # local import keeps module header short

    session.query(Event).filter(Event.business_id == drop.id).update({"business_id": keep.id})
    session.query(Email).filter(Email.business_id == drop.id).update({"business_id": keep.id})
    if drop.status in st.CONTACTED_BEFORE:
        keep.status = drop.status  # a duplicate must not be contacted as if it were new
    keep.category = keep.category or drop.category
    keep.city = keep.city or drop.city
    keep.country = keep.country or drop.country
    keep.language = keep.language or drop.language
    session.flush()
    session.delete(drop)
    refresh_summary(keep)
    log_event(session, "business.merged_duplicate", keep.id, removed_business_id=drop.id)
    session.flush()


def upsert_candidate(session: Session, c: Candidate) -> tuple[Business, bool]:
    """Create or merge. Returns (business, created)."""
    ids = identities_for(c)
    b = find_existing(session, ids, c)
    created = b is None
    if b is None:
        b = Business(
            name=c.name, category=c.category, city=c.city, country=c.country,
            language=c.language, status=st.DISCOVERED,
        )
        session.add(b)
        session.flush()
    else:
        b.country = b.country or c.country
        b.language = b.language or c.language

    for kind, value in ids:
        add_identity(session, b, kind, value)

    session.add(SourceSnapshot(business_id=b.id, source=c.source, source_ref=c.source_id,
                               payload=c.raw or c.model_dump(exclude={"raw"})))
    for field in FACT_FIELDS:
        value = getattr(c, field)
        if value in (None, "", []):
            continue
        if field == "name" and c.source == "manual" and value == c.instagram:
            continue  # name defaulted to the username: not a real name
        set_fact(session, b, field, value, c.source, c.source_id)
    handle = candidate_handle(c)
    if handle:
        set_fact(session, b, "instagram", handle, c.source, c.source_id)

    refresh_summary(b)
    log_event(session, "business.created" if created else "business.merged", b.id,
              source=c.source, source_id=c.source_id)
    session.flush()
    return b, created
