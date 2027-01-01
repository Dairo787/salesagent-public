"""Turn a sold demo into the finished site, or into the booking page alone.

The demo already lives in the R2 bucket (`<slug>/index.html`, `<slug>/img/...`). Going live re-renders only the
page from the stored spec: no ribbon, no noindex, no expiry, and a booking form that posts to the Worker, which
emails the owner. The photos stay where they are, and the same folder can also answer on the owner's own domain.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from typing import Any, Optional

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from salesagent.core import status as st
from salesagent.core.config import Settings
from salesagent.core.events import log_event
from salesagent.core.models import utcnow
from salesagent.core.models import Business, Email, Event, Fact, Identity, Site, SourceSnapshot, Suppression
from salesagent.sitegen.compose import (
    _headline_size, compose, has_photos, opening_photo, photo_free, pick_headline, site_texts, stock_images,
)
from salesagent.sitegen.content import Sources, detect_industry, treatment_name
from salesagent.sitegen.leads import place_city, short_name, trade_clues
from salesagent.sitegen.publish import remove_site
from salesagent.sitegen.render import render
from salesagent.sitegen.spec import Demo, Profile, SiteSpec

BOOKING_PAGE = ("hero", "services", "team", "cta", "visit")  # the booking page alone: who, what, book, where
EMAIL = re.compile(r"[^\s@]+@[^\s@]+\.[^\s@]+")
SLUG = re.compile(r"[a-z0-9-]{1,60}")
DOMAIN = re.compile(r"(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,}")


class LiveError(Exception):
    pass


def save_owner(s3: Any, bucket: str, slug: str, email: str, lang: str) -> None:
    """Where the Worker emails this site's booking requests (owners/<slug>.json, never served)."""
    if not SLUG.fullmatch(slug):
        raise LiveError("a slug is lowercase letters, digits and dashes")
    if not EMAIL.fullmatch(email) or lang not in ("da", "en"):
        raise LiveError("give a valid email address, and da or en")
    s3.put_object(Bucket=bucket, Key=f"owners/{slug}.json", ContentType="application/json",
                  Body=json.dumps({"email": email, "lang": lang}).encode())


def live_spec(spec: SiteSpec, endpoint: str, url: str, booking_only: bool = False,
              team: Optional[list[str]] = None) -> SiteSpec:
    sections = []
    for s in spec.sections:  # demos built before the headline rule may still say "DM to book"
        if s.type == "hero" and (h := pick_headline(s.props.get("headline", ""), spec.business.name)) != s.props.get("headline"):
            s = s.model_copy(update={"props": {**s.props, "headline": h, "size": _headline_size(h)}})
        sections.append(s)
    services = [x for x in spec.services if not x.example]  # example rows are for demos only
    if not services:
        sections = [s for s in sections if s.type != "services"]
    team = team or spec.team
    if not team:  # the demo's barbers are examples
        sections = [s for s in sections if s.type != "team"]
    elif not spec.team:  # ... and so are their faces
        sections = [s.model_copy(update={"props": {"images": []}}) if s.type == "team" else s for s in sections]
    if booking_only:
        sections = sorted((s for s in sections if s.type in BOOKING_PAGE), key=lambda s: BOOKING_PAGE.index(s.type))
    return spec.model_copy(update={"mode": "live", "demo": Demo(), "booking_endpoint": endpoint, "url": url,
                                   "sections": sections, "services": services, "team": team, "texts": site_texts(spec.texts)})


def find_lead(session: Session, handle: str) -> Optional[Business]:
    """By Instagram username, or by the demo's address (nora-hair) for a lead without one."""
    ref = handle.strip().lstrip("@").lower()
    return session.scalar(select(Business).where(Business.ig_username == ref)) or session.scalar(
        select(Business).join(Site, Site.business_id == Business.id).where(Site.slug == ref).order_by(Site.id.desc()))


def go_live(session: Session, settings: Settings, s3: Any, handle: str, email: str, lang: str,
            booking_only: bool = False, domain: Optional[str] = None, team: Optional[list[str]] = None) -> str:
    """Publish the lead's demo as its finished site (or booking page) and return its address."""
    base = settings.site_base_url.rstrip("/")
    lead = find_lead(session, handle)
    site = lead and session.scalar(select(Site).where(Site.business_id == lead.id, Site.status.in_(("published", "live")))
                                   .order_by(Site.version.desc()))
    if not lead or not site:
        raise LiveError("no demo online for this handle: rebuild it with site-leads and site-publish first")
    spec = SiteSpec.model_validate(site.spec)
    if not has_photos(spec):
        raise LiveError("this demo has no photos yet: tap 'They want their own photos' on the DM list, wait for the "
                        "next morning's rebuild, then run site-live")
    form = any(s.type == "cta" and s.variant == "form" for s in spec.sections)
    if booking_only and not form:
        raise LiveError("this business has its own booking system, so there is no booking page to sell")
    domain = (domain or "").lower().removeprefix("www.").strip("/") or None
    if domain and not DOMAIN.fullmatch(domain):
        raise LiveError(f"not a domain name: {domain}")
    if team and "team" not in {x.type for x in spec.sections}:
        raise LiveError("this page has no barber section, so names cannot be shown (an older demo must be rebuilt first)")
    save_owner(s3, settings.r2_bucket, site.slug, email, lang)

    spec = live_spec(spec, f"{base}/book/{site.slug}", f"https://{domain}/" if domain else f"{base}/{site.slug}/",
                     booking_only, team)
    s3.put_object(Bucket=settings.r2_bucket, Key=f"{site.slug}/index.html", Body=render(spec).encode(),
                  ContentType="text/html; charset=utf-8", CacheControl="public, max-age=300")
    s3.put_object(Bucket=settings.r2_bucket, Key=f"live/{site.slug}", Body=b"1")  # the Worker lets search engines in
    for host in ([domain, f"www.{domain}"] if domain else []):
        s3.put_object(Bucket=settings.r2_bucket, Key=f"hosts/{host}", Body=site.slug.encode())

    for old in session.scalars(select(Site).where(Site.business_id == lead.id, Site.id != site.id,
                                                  Site.status.in_(("published", "live")))):
        old.status = "replaced"  # only this row owns the folder now; nothing may expire it
    site.spec, site.status, site.expires_at = spec.model_dump(mode="json"), "live", None
    lead.status = st.CUSTOMER
    log_event(session, "site.live", lead.id, slug=site.slug, booking_only=booking_only, domain=domain or "")
    session.commit()
    return spec.url


def restyle(old: SiteSpec, address: str = "", used: Optional[Counter] = None, clues: Optional[dict] = None) -> SiteSpec:
    """The same demo, same facts and link, in today's design. Only for demos with stock photos.

    `address` is the salon's Google address: it corrects a wrong city and is never shown.
    `clues` (trade_clues) are what the business says about itself: they correct a wrong trade.
    """
    b = old.business
    city = place_city(b.city, address)
    b = b.model_copy(update={"city": city, "name": short_name(b.name, city)})
    trade = detect_industry(Sources(name=b.name, industry=b.industry, lang=b.lang, city=b.city, **(clues or {})))
    b = b.model_copy(update={"industry": trade})
    services = [s if s.price else s.model_copy(update={"name": treatment_name(s.name)})
                for s in old.services if not s.example]
    profile = Profile(business=b, services=[s for s in services if s.name], hours=old.hours,
                      images=stock_images(trade, b.handle or old.slug, used))
    return photo_free(compose(profile, demo=old.demo)).model_copy(update={"slug": old.slug, "url": old.url})


def restyle_demos(session: Session, settings: Settings, s3: Any) -> int:
    """Refresh every online stock-photo demo. The lead's status, link and expiry date stay as they are."""
    n, used = 0, Counter()  # from zero and in a fixed order, so running it twice gives the same pages
    for site in session.scalars(select(Site).where(Site.status == "published").order_by(Site.id)).all():
        old = SiteSpec.model_validate(site.spec)
        if has_photos(old):
            continue
        lead = session.get(Business, site.business_id)
        spec = restyle(old, lead.fact("address", "google_places") or "", used, trade_clues(session, lead))
        s3.put_object(Bucket=settings.r2_bucket, Key=f"{site.slug}/index.html", Body=render(spec).encode(),
                      ContentType="text/html; charset=utf-8", CacheControl="public, max-age=300")
        site.spec = spec.model_dump(mode="json")
        used[opening_photo(site.spec["sections"])] += 1
        session.commit()
        n += 1
    return n


def _unpublish(s3: Any, settings: Settings, site: Site) -> str:
    """Delete a site's folder and everything pointing at it. Returns its own domain, if it had one."""
    url = (site.spec or {}).get("url", "")
    base = settings.site_base_url.rstrip("/")
    domain = "" if not url or url.startswith(base) else url.split("//", 1)[-1].strip("/")
    remove_site(s3, settings.r2_bucket, site.slug)
    for key in [f"owners/{site.slug}.json", f"owners/{site.slug}.count", f"live/{site.slug}",
                *([f"hosts/{domain}", f"hosts/www.{domain}"] if domain else [])]:
        s3.delete_object(Bucket=settings.r2_bucket, Key=key)
    return domain


def take_down(session: Session, settings: Settings, s3: Any, handle: str) -> tuple[str, str]:
    """A customer cancelled: delete their site, photos, owner address and domain mapping. Returns (slug, domain)."""
    lead = find_lead(session, handle)
    site = lead and session.scalar(select(Site).where(Site.business_id == lead.id, Site.status == "live"))
    if not lead or not site:
        raise LiveError("no live site for this handle")
    domain = _unpublish(s3, settings, site)
    site.status = "cancelled"
    lead.status = st.CANCELLED
    log_event(session, "site.cancelled", lead.id, slug=site.slug, domain=domain)
    session.commit()
    return site.slug, domain


KEEP_IDS = ("ig_username", "ig_id", "google_place_id", "osm_id")  # only to recognise them and never contact again


def erase_lead(session: Session, settings: Settings, s3: Any, handle: str) -> list[str]:
    """They asked to be deleted (GDPR art. 17/21): remove every demo, photo, fact and event about them. What stays is
    their handle and public IDs marked do-not-contact, so discovery never adds them again. Returns removed slugs."""
    lead = find_lead(session, handle)
    if not lead:
        raise LiveError("no lead with this handle")
    sites = list(session.scalars(select(Site).where(Site.business_id == lead.id)))
    slugs = sorted({s.slug for s in sites})
    for site in {s.slug: s for s in sites}.values():
        _unpublish(s3, settings, site)
    for address in session.scalars(select(Email.to_addr).where(Email.business_id == lead.id)).all():
        if session.get(Suppression, address) is None:
            session.add(Suppression(address=address, reason="erased"))
            session.flush()
    for model in (Site, Fact, Event, SourceSnapshot, Email):
        session.execute(delete(model).where(model.business_id == lead.id))
    session.execute(delete(Identity).where(Identity.business_id == lead.id, Identity.kind.notin_(KEEP_IDS)))
    for f in ("category", "city", "lat", "lon", "phone", "website", "score", "score_reasons", "signals",
              "scoring_version", "enriched_at", "qualified_at"):
        setattr(lead, f, None)
    lead.name, lead.status = "(erased on request)", st.DO_NOT_CONTACT
    lead.disqualifiers = [f"asked to be erased {utcnow().date().isoformat()}"]
    session.expire(lead, ["facts", "identities"])
    log_event(session, "lead.erased", lead.id)
    session.commit()
    return slugs
