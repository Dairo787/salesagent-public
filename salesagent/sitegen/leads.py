"""Qualified lead in the database -> demo site on disk, plus a `sites` row per version."""

from __future__ import annotations

import re
import shutil
from collections import Counter
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any, Optional

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from salesagent.core import status as st
from salesagent.core.config import Settings
from salesagent.core.events import count_events_this_month, log_event
from salesagent.core.models import Business as Lead
from salesagent.core.models import Site, SourceSnapshot, utcnow
from salesagent.core.normalize import classify_url
from salesagent.sitegen.assets import (
    MAX_PHOTOS, TEXT_AREA_MAX, Photo, accent_from, download, drop_duplicates, measure, photos_from_media, text_area,
    write_og_image, write_variants,
)
from salesagent.sitegen.compose import compose, opening_photo, photo_free, slugify, stock_images
from salesagent.sitegen.content import Sources, format_rating, write_content
from salesagent.sitegen.render import build
from salesagent.sitegen.spec import Business, Demo, Hours, Profile

AI_CALL = "api_call.anthropic"
DAYS = ["sun", "mon", "tue", "wed", "thu", "fri", "sat"]  # Google numbers days from Sunday
WEEK = [1, 2, 3, 4, 5, 6, 0]
MAX_REVIEW = 18  # photos sent to the AI review
MAX_SITE_PHOTOS = 12
MIN_QUALITY = 0.35
LONGEST_DAY_MIN = 20 * 60  # a "day" longer than this is a data error ("open 24 hours" at a nail studio)

_SYMBOLS = re.compile(r"[^\w\s&'’+/.,()!-]", re.UNICODE)
_TAGS = re.compile(r"[#@]\w+")


def clean_name(name: str) -> str:
    """Google/Instagram names carry keyword lists and emojis: 'Nora Hair | Makeup | Lashes' -> 'Nora Hair'."""
    first = re.split(r"\s[|•·]\s|\|", name or "")[0]
    return re.sub(r"\s+", " ", _SYMBOLS.sub(" ", first)).strip(" -–—") or (name or "").strip()


_TAIL = re.compile(r"\s[-–—]\s|(?<=[^\W\d])\s?/|_\s|\(|\sv/", re.I)  # what follows is a second name, a keyword list or an owner
_COMPANY = re.compile(r"[\s,]+(aps|a/s|ltd\.?|limited)$", re.I)
_LOOKALIKES = str.maketrans("ΑΒΕΖΗΙΚΜΝΟΡΤΥΧАВЕКМНОРСТХаеорсух", "ABEZHIKMNOPTYXABEKMHOPCTXaeopcyx")  # Greek, Cyrillic


def short_name(name: str, city: str = "") -> str:
    """The name as the salon would put it on its sign: 'Nora Beauty - Skønhedsklinik i Odense' -> 'Nora Beauty'.

    For display only. The address of the demo comes from clean_name, so links already sent keep working.
    """
    out = _COMPANY.sub("", _TAIL.split(_COMPANY.sub("", name))[0].strip(" -–—,"))
    if city:
        out = re.sub(rf"\s+(in|i)\s+{re.escape(city)}(\s\w)?$", "", out, flags=re.I)
    if re.search(r"[A-Za-z]", out):  # a Greek letter inside a Latin name is a typing slip or a trick
        out = out.translate(_LOOKALIKES)
    return out if len(re.findall(r"\w", out)) >= 2 else name


_POSTAL = re.compile(r"\b(\d{4}) ([^\d,]+?)(?: [A-Z])?$")  # "..., 8000 Aarhus C"
CITY_CODES = {"København": range(1000, 3000), "Odense": range(5000, 5300), "Aarhus": range(8000, 8400)}


def place_city(city: str, address: str) -> str:
    """The city of the Google address when the lead was filed under another Danish city than it lies in."""
    m = _POSTAL.search((address or "").strip())
    return m[2] if m and city in CITY_CODES and int(m[1]) not in CITY_CODES[city] else city


def used_openings(session: Session, but_not: int = 0) -> Counter:
    """How many other demos open with each photo."""
    rows = session.scalars(select(Site.spec["sections"]).where(
        Site.business_id != but_not, Site.status.not_in(("expired", "replaced", "cancelled"))))
    return Counter(p for s in rows if (p := opening_photo(s)))


def alt_from_caption(caption: str) -> str:
    line = next((ln for ln in (caption or "").splitlines() if ln.strip()), "")
    return re.sub(r"\s+", " ", _SYMBOLS.sub(" ", _TAGS.sub(" ", line))).strip(" -–—.,")[:100]


def hours_from_periods(periods: Optional[list[dict]]) -> list[Hours]:
    """Google `regularOpeningHours.periods` -> one row per weekday; [] when the data looks unreliable."""
    if not periods:
        return []
    by_day: dict[int, tuple[str, str]] = {}
    for p in periods:
        o, c = p.get("open") or {}, p.get("close")
        if not c or "day" not in o or o["day"] in by_day:
            return []  # always-open marker, or split shifts (lunch break): not shown rather than shown wrong
        start, end = o.get("hour", 0) * 60 + o.get("minute", 0), c.get("hour", 0) * 60 + c.get("minute", 0)
        span = ((c.get("day", o["day"]) - o["day"]) % 7) * 1440 + end - start
        if not 0 < span < LONGEST_DAY_MIN:
            return []
        by_day[o["day"]] = (f"{o.get('hour', 0):02d}:{o.get('minute', 0):02d}", f"{c.get('hour', 0):02d}:{c.get('minute', 0):02d}")
    return [Hours(day=DAYS[d], open=by_day[d][0], close=by_day[d][1]) if d in by_day else Hours(day=DAYS[d], closed=True)
            for d in WEEK]


def preview_slug(session: Session, lead: Lead, name: str) -> str:
    """Readable address from the business name ("nora-hair"): random codes in a link look like spam.

    Demos hold only public information, so a guessable address costs nothing. Another business with the
    same name gets "-2", "-3"; a rebuild keeps the slug it had.
    """
    mine = session.scalar(select(Site.slug).where(Site.business_id == lead.id).order_by(Site.version.desc()))
    base = slugify(re.sub(r"['’]", "", name)) or slugify(lead.ig_username or "") or f"studio-{lead.id}"  # "Mia's" -> "mias"
    if mine and (mine == base or re.fullmatch(rf"{re.escape(base)}-\d+", mine)):
        return mine
    taken = set(session.scalars(select(Site.slug).where(Site.business_id != lead.id)))
    slug, n = base, 1
    while slug in taken:
        n += 1
        slug = f"{base}-{n}"
    return slug


@dataclass
class LeadSite:
    business_id: int
    name: str
    slug: str = ""
    path: Optional[Path] = None
    version: int = 0
    sections: list[str] = field(default_factory=list)
    used_ai: bool = False
    notes: list[str] = field(default_factory=list)
    error: str = ""


def _google(session: Session, lead: Lead) -> dict[str, Any]:
    snap = session.execute(
        select(SourceSnapshot).where(SourceSnapshot.business_id == lead.id, SourceSnapshot.source == "google_places")
        .order_by(SourceSnapshot.fetched_at.desc())
    ).scalars().first()
    return snap.payload if snap and isinstance(snap.payload, dict) else {}


def _photos(session: Session, lead: Lead, settings: Settings, http: httpx.Client, notes: list[str]) -> list[Photo]:
    photos = photos_from_media(lead.fact("ig_media") or [])[:MAX_PHOTOS]
    ok = [p for p in photos if download(http, p)]
    if photos and len(ok) < len(photos) / 2 and lead.ig_username:
        # Instagram media links expire after a few days: fetch the profile again once.
        from salesagent.pipeline import IG_CALL, apply_instagram, make_instagram

        try:
            log_event(session, IG_CALL, username=lead.ig_username)
            bd = make_instagram(settings, http).business_discovery(lead.ig_username)
        except Exception as e:  # not configured, rate limited: build with what downloaded
            bd = None
            notes.append(f"instagram refresh failed: {type(e).__name__}")
        if bd:
            apply_instagram(session, lead, bd)
            photos = photos_from_media(lead.fact("ig_media") or [])[:MAX_PHOTOS]
            ok = [p for p in photos if download(http, p)]
    measured = []
    for p in ok:
        try:
            measure(p)
            measured.append(p)
        except Exception:  # not an image (error page, broken file)
            notes.append(f"photo {p.id} unreadable")
    return measured


def photos_allowed(lead: Lead) -> bool:
    """Their photos only with their OK: tapped "Wants own photos" on the DM list, or asked on the company page."""
    return lead.fact("photo_ok") is not None or lead.fact("demo_request", "form") is not None


def trade_clues(session: Session, lead: Lead) -> dict[str, Any]:
    """Everything stored that says what the business does, as Sources fields (see detect_industry)."""
    return {
        "full_name": lead.fact("name", "google_places") or lead.name or "",
        "google_type": _google(session, lead).get("primaryType") or "",
        "bio": (lead.fact("ig_profile") or {}).get("biography") or "",
        "captions": [p.caption for p in photos_from_media(lead.fact("ig_media") or []) if p.caption],
    }


def build_lead_site(
    session: Session, lead: Lead, settings: Settings, http: httpx.Client, out_dir: Path, ai_client=None,
) -> LeadSite:
    notes: list[str] = []
    ig = lead.fact("ig_profile") or {}
    google = _google(session, lead)
    name = clean_name(lead.fact("name", "google_places") or lead.name)
    address = lead.fact("address", "google_places") or ""
    city = place_city(lead.city or "", address)
    shown = short_name(name, city)
    industry = lead.category or "generic"
    lang = lead.language or "en"

    allowed = photos_allowed(lead)
    photos = drop_duplicates(_photos(session, lead, settings, http, notes)) if allowed else []  # not even fetched
    graphics = 0
    for p in photos:  # flyers, price lists and post graphics: text covers too much of the photo
        area = text_area(p)
        if area is None:
            notes.append("OCR not installed (`--extra ocr`): text graphics not filtered")
            break
        if area >= TEXT_AREA_MAX:
            p.rejected, graphics = True, graphics + 1
    if graphics:
        notes.append(f"{graphics} text graphics left out")
    review = sorted((p for p in photos if not p.rejected), key=lambda p: -p.quality)[:MAX_REVIEW]
    for p in review:
        p.alt = alt_from_caption(p.caption)

    src = Sources(
        name=shown, industry=industry, lang=lang, city=city, seed=lead.ig_username or name,
        **trade_clues(session, lead),
        facts={k: v for k, v in {
            "address": address,
            "phone": lead.phone,
            "opening_hours": lead.fact("opening_hours", "google_places"),
            "rating": lead.fact("rating", "google_places"),
            "rating_count": lead.fact("rating_count", "google_places"),
        }.items() if v},
    )
    use_ai = ai_client is not None and count_events_this_month(session, AI_CALL) < settings.ai_monthly_cap
    if ai_client is not None and not use_ai:
        notes.append("AI monthly cap reached")
    if use_ai:
        log_event(session, AI_CALL, lead.id, model=settings.ai_model)
    content = write_content(src, review, ai_client if use_ai else None, settings.ai_model)
    notes += content.notes
    if content.industry and content.industry != industry:
        notes.append(f"industry {industry} -> {content.industry}")
        industry = content.industry

    keep = [p for p in review if not p.rejected and p.quality >= MIN_QUALITY][:MAX_SITE_PHOTOS]
    slug = preview_slug(session, lead, name)
    site_dir = out_dir / slug
    shutil.rmtree(site_dir, ignore_errors=True)  # a photo-free build must not upload photos an older build left
    images = [write_variants(p, site_dir) for p in keep] if allowed else stock_images(
        industry, lead.ig_username or name, used_openings(session, lead.id))
    if allowed and len(keep) < 4:
        notes.append(f"only {len(keep)} usable photos: check the demo before sending")

    accent = ""
    if allowed and ig.get("profile_picture_url"):
        pic = Photo(id="avatar", url=ig["profile_picture_url"])
        if download(http, pic):
            try:
                accent = accent_from(pic.data)
            except Exception:
                notes.append("profile picture unreadable")

    websites = [f.value for f in lead.facts_for("website") if isinstance(f.value, str)]
    booking_url = next((w for w in websites if (classify_url(w) or "").startswith("booking:")), "")
    hours = hours_from_periods((google.get("regularOpeningHours") or {}).get("periods"))
    if google.get("regularOpeningHours") and not hours:
        notes.append("Google opening hours look wrong: left out")

    rating = lead.fact("rating", "google_places")
    rating_text = format_rating(rating, lang)
    profile = Profile(
        business=Business(
            name=shown, handle=lead.ig_username or "", industry=industry, lang=lang, city=city,
            address=address,
            phone=lead.fact("phone", "google_places") or lead.phone or "",  # Google's is formatted: "+45 12 34 56 78"
            booking_url=booking_url,
            rating=rating_text, rating_count=str(lead.fact("rating_count", "google_places") or ""),
            rating_source="Google" if rating else "",
            rating_url=lead.fact("maps_url", "google_places") or "",
        ),
        texts=content.texts, services=content.services, images=images, hours=hours, accent=accent,
    )
    expires = utcnow() + timedelta(days=settings.demo_days)
    spec = compose(profile, mode="demo", demo=Demo(expires=expires.date().isoformat()))
    if not allowed:
        spec = photo_free(spec)
    hero = next((s for s in spec.sections if s.type == "hero"), None)
    hero_photo = next((p for p in keep if hero and p.id == hero.props.get("image")), keep[0] if keep else None)
    site_dir.mkdir(parents=True, exist_ok=True)
    base = settings.site_base_url.rstrip("/")
    spec = spec.model_copy(update={
        "slug": slug,
        "url": f"{base}/{slug}/" if base else "",
        "og_image": write_og_image(hero_photo, site_dir) if hero_photo else "",
    })
    path = build(spec, out_dir)

    version = (session.scalar(select(func.max(Site.version)).where(Site.business_id == lead.id)) or 0) + 1
    session.add(Site(business_id=lead.id, version=version, slug=slug, spec=spec.model_dump(mode="json"),
                     notes=notes, expires_at=expires))
    lead.status = st.SITE_BUILT
    log_event(session, "site.built", lead.id, slug=slug, version=version, ai=content.used_ai)
    return LeadSite(business_id=lead.id, name=name, slug=slug, path=path, version=version,
                    sections=[f"{s.type}.{s.variant}" for s in spec.sections], used_ai=content.used_ai, notes=notes)


def build_sites(
    session: Session, settings: Settings, http: httpx.Client, out_dir: Path,
    limit: int = 5, handles: Optional[list[str]] = None, ai_client=None,
) -> list[LeadSite]:
    """Build demos for the best qualified leads without one, or for the given Instagram handles."""
    q = select(Lead)
    if handles:
        q = q.where(Lead.ig_username.in_([h.lstrip("@").lower() for h in handles]))
    else:
        q = q.where(Lead.status == st.QUALIFIED).order_by(Lead.score.desc().nulls_last()).limit(limit)
    results = []
    for lead in session.execute(q).scalars().all():
        try:
            results.append(build_lead_site(session, lead, settings, http, out_dir, ai_client))
            session.commit()
        except Exception as e:
            session.rollback()
            results.append(LeadSite(business_id=lead.id, name=lead.name, error=f"{type(e).__name__}: {e}"))
    return results
