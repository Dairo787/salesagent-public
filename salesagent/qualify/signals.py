"""Turn stored facts into plain signals. Deterministic: no AI."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from functools import lru_cache
from typing import Any, Optional

from salesagent.core.config import load_config
from salesagent.core.models import Business
from salesagent.core.normalize import classify_url, find_urls, fold

WEBSITE_RANK = ["website", "free_builder", "link_in_bio"]  # best first
CAPTIONS_SCANNED = 12


@lru_cache
def _patterns() -> tuple[list[tuple[str, re.Pattern[str]]], list[re.Pattern[str]]]:
    cfg = load_config("phrases")
    dm = [(lang, re.compile(p, re.I)) for lang, pats in (cfg.get("dm_booking") or {}).items() for p in pats]
    phone = [re.compile(p, re.I) for p in cfg.get("phone_booking") or []]
    return dm, phone


def match_dm_booking(text: str) -> Optional[str]:
    dm, _ = _patterns()
    for lang, pat in dm:
        m = pat.search(text)
        if m:
            return f"{lang}: {m.group(0)}"
    return None


def match_phone_booking(text: str) -> bool:
    _, phone = _patterns()
    return any(p.search(text) for p in phone)


def infer_category(text: str) -> Optional[str]:
    words = set(re.findall(r"[a-zæøåäöüéèáíóúñ]+", fold(text)))
    best, best_hits = None, 0
    for cat, spec in load_config("settings").get("categories", {}).items():
        hits = sum(1 for k in spec.get("keywords", []) if fold(k) in words)
        if hits > best_hits:
            best, best_hits = cat, hits
    return best


def _parse_ts(ts: str) -> Optional[datetime]:
    try:
        return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S%z")
    except (TypeError, ValueError):
        try:
            return datetime.fromisoformat(ts)
        except (TypeError, ValueError):
            return None


def compute_signals(b: Business, chain_count: int = 1, now: Optional[datetime] = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    profile: dict[str, Any] = b.fact("ig_profile", "instagram") or {}
    media: list[dict[str, Any]] = b.fact("ig_media", "instagram") or []
    bio = profile.get("biography") or ""
    captions = [m.get("caption") or "" for m in media[:CAPTIONS_SCANNED]]
    text = "\n".join([bio, *captions])

    # Websites from every source + URLs written in the bio.
    urls = [f.value for f in b.facts_for("website") if isinstance(f.value, str)]
    if profile.get("website"):
        urls.append(profile["website"])
    urls += find_urls(bio)
    kinds = {u: classify_url(u) for u in urls}
    kinds = {u: k for u, k in kinds.items() if k}
    website_booking: list[str] = b.fact("website_booking", "website") or []
    booking = sorted({k.split(":", 1)[1] for k in kinds.values() if k.startswith("booking:")} | set(website_booking))
    website_kind = next((k for k in WEBSITE_RANK if k in kinds.values()), None)

    stamps = sorted((t for t in (_parse_ts(m.get("timestamp", "")) for m in media) if t), reverse=True)
    last_post_days = (now - stamps[0]).days if stamps else None
    posts_30d = sum(1 for t in stamps if (now - t).days <= 30)
    image_posts = sum(1 for m in media if m.get("media_type") in {"IMAGE", "CAROUSEL_ALBUM"})

    followers = profile.get("followers_count")
    interactions = [
        (m.get("like_count") or 0) + (m.get("comments_count") or 0)
        for m in media[:CAPTIONS_SCANNED]
        if m.get("like_count") is not None
    ]
    engagement = (sum(interactions) / len(interactions) / followers) if interactions and followers else None

    category = b.category or infer_category(text)
    dm_match = match_dm_booking(text)

    return {
        "website_kind": website_kind,                  # website | free_builder | link_in_bio | None
        "website_urls": {u: k for u, k in kinds.items()},
        "booking_platforms": booking,
        "booking_on_website": website_booking,          # found on the lead's own homepage
        "dm_booking": dm_match,
        "phone_booking": match_phone_booking(text),
        "followers": followers,
        "media_count": profile.get("media_count"),
        "last_post_days": last_post_days,
        "posts_30d": posts_30d,
        "image_posts": image_posts,
        "engagement_rate": round(engagement, 4) if engagement is not None else None,
        "category": category,
        "category_match": category in load_config("settings").get("categories", {}),
        "contact_available": bool(b.phone or b.fact("address")),
        "business_status": b.fact("business_status", "google_places"),
        "rating": b.fact("rating", "google_places"),
        "rating_count": b.fact("rating_count", "google_places"),
        "chain_count": chain_count,
    }
