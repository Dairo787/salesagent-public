"""Turn a sold demo into the finished site, or into the booking page alone.

The demo already lives in the R2 bucket (`<slug>/index.html`, `<slug>/img/...`). Going live re-renders only the
page from the stored spec: no ribbon, no noindex, no expiry, and a booking form that posts to the Worker, which
emails the owner. The photos stay where they are, and the same folder can also answer on the owner's own domain.
"""

from __future__ import annotations

import json
import re
from typing import Any, Optional

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from salesagent.core import status as st
from salesagent.core.config import Settings
from salesagent.core.events import log_event
from salesagent.core.models import utcnow
from salesagent.core.models import Business, Event, Fact, Identity, Site, SourceSnapshot
from salesagent.sitegen.compose import _headline_size, has_photos, pick_headline, site_texts
from salesagent.sitegen.publish import remove_site
from salesagent.sitegen.render import render
from salesagent.sitegen.spec import Demo, SiteSpec

BOOKING_PAGE = ("hero", "services", "cta", "visit")  # the booking page alone: who, what, book, where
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


def live_spec(spec: SiteSpec, endpoint: str, url: str, booking_only: bool = False) -> SiteSpec:
    sections = []
    for s in spec.sections:  # demos built before the headline rule may still say "DM to book"
        if s.type == "hero" and (h := pick_headline(s.props.get("headline", ""), spec.business.name)) != s.props.get("headline"):
            s = s.model_copy(update={"props": {**s.props, "headline": h, "size": _headline_size(h)}})
        sections.append(s)
    if booking_only:
        sections = sorted((s for s in sections if s.type in BOOKING_PAGE), key=lambda s: BOOKING_PAGE.index(s.type))
    return spec.model_copy(update={"mode": "live", "demo": Demo(), "booking_endpoint": endpoint, "url": url,
                                   "sections": sections, "texts": site_texts(spec.texts)})


def go_live(session: Session, settings: Settings, s3: Any, handle: str, email: str, lang: str,
            booking_only: bool = False, domain: Optional[str] = None) -> str:
    """Publish the lead's demo as its finished site (or booking page) and return its address."""
    base = settings.site_base_url.rstrip("/")
    lead = session.scalar(select(Business).where(Business.ig_username == handle.lstrip("@").lower()))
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
    save_owner(s3, settings.r2_bucket, site.slug, email, lang)

    spec = live_spec(spec, f"{base}/book/{site.slug}", f"https://{domain}/" if domain else f"{base}/{site.slug}/",
                     booking_only)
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
    lead = session.scalar(select(Business).where(Business.ig_username == handle.lstrip("@").lower()))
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
    lead = session.scalar(select(Business).where(Business.ig_username == handle.lstrip("@").lower()))
    if not lead:
        raise LiveError("no lead with this handle")
    sites = list(session.scalars(select(Site).where(Site.business_id == lead.id)))
    slugs = sorted({s.slug for s in sites})
    for site in {s.slug: s for s in sites}.values():
        _unpublish(s3, settings, site)
    for model in (Site, Fact, Event, SourceSnapshot):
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
