"""Explainable lead score: weights and limits come from config/scoring.yaml."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from salesagent.core.config import config_fingerprint, load_config


@dataclass
class ScoreResult:
    score: int
    qualified: bool
    reasons: list[str] = field(default_factory=list)
    disqualifiers: list[str] = field(default_factory=list)
    version: str = ""


def score_signals(s: dict[str, Any], cfg: Optional[dict[str, Any]] = None) -> ScoreResult:
    cfg = cfg or load_config("scoring")
    w, t = cfg["weights"], cfg["thresholds"]
    pts = 0
    reasons: list[str] = []
    dq: list[str] = []

    def add(key: str, why: str) -> None:
        nonlocal pts
        pts += int(w.get(key, 0))
        reasons.append(f"+{w.get(key, 0)} {why}")

    # Website status
    kind = s.get("website_kind")
    if kind is None:
        add("no_website", "no website, Instagram only")
    elif kind == "link_in_bio":
        add("link_in_bio_only", "only a link-in-bio page")
    elif kind == "free_builder":
        add("free_builder_site", "weak website on a free site builder")
    else:
        reasons.append("+0 has a website (quality check in a later phase)")

    if s.get("dm_booking"):
        add("dm_booking", f"books through DM ({s['dm_booking']})")
    if s.get("booking_platforms"):
        reasons.append(f"+0 uses booking platform: {', '.join(s['booking_platforms'])}")
    else:
        add("no_booking_platform", "no booking system found")

    days = s.get("last_post_days")
    if days is not None and days <= 14:
        add("active_14d", f"posted {days} days ago")
    elif days is not None and days <= 30:
        add("active_30d", f"posted {days} days ago")

    images = s.get("image_posts") or 0
    if images >= t["content_depth_images"]:
        add("content_depth", f"{images} photo posts to build from")
    elif images >= t["content_some_images"]:
        add("content_some", f"only {images} photo posts")

    eng = s.get("engagement_rate")
    if eng is not None and t["engagement_min"] <= eng <= t["engagement_max"]:
        add("engagement_ok", f"engagement {eng:.1%} looks like real customers")
    elif eng is None:
        reasons.append("+0 likes hidden, engagement unknown")
    else:
        reasons.append(f"+0 engagement {eng:.1%} outside normal range")

    if s.get("category_match"):
        add("category_match", f"category: {s.get('category')}")
    if s.get("contact_available"):
        add("contact_available", "phone or address known")

    # Disqualifiers
    if kind == "website" and s.get("booking_on_website"):
        dq.append(f"website already takes bookings ({', '.join(s['booking_on_website'])})")
    if s.get("business_status") == "CLOSED_PERMANENTLY":
        dq.append("permanently closed on Google")
    media_count = s.get("media_count")
    if media_count is not None and media_count < t["min_posts"]:
        dq.append(f"only {media_count} posts")
    if days is None:
        dq.append("no posts found")
    elif days > t["inactive_days"]:
        dq.append(f"inactive: last post {days} days ago")
    followers = s.get("followers")
    if followers is not None and followers < t["min_followers"]:
        dq.append(f"only {followers} followers")
    if followers is not None and followers > t["max_followers"]:
        dq.append(f"{followers} followers: likely has an agency or is a chain")
    if (s.get("chain_count") or 1) >= t["chain_min_locations"]:
        dq.append(f"same name in {s['chain_count']} cities: likely a chain")

    score = max(0, min(100, pts))
    return ScoreResult(
        score=score,
        qualified=not dq and score >= int(cfg["qualify_threshold"]),
        reasons=reasons,
        disqualifiers=dq,
        version=f"v{cfg.get('version', 1)}-{config_fingerprint('scoring')}" if cfg is load_config("scoring") else f"v{cfg.get('version', 1)}-custom",
    )
