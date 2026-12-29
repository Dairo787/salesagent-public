"""Pipeline stages: discover -> enrich -> qualify. Every stage is safe to re-run."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Optional

import httpx
from sqlalchemy import inspect as sa_inspect
from sqlalchemy import case, exists, select
from sqlalchemy.orm import Session

from salesagent.core import status as st
from salesagent.core.config import Settings, load_config
from salesagent.core.events import count_events_this_month, log_event
from salesagent.core.models import Business, Fact, Identity, SourceSnapshot, utcnow
from salesagent.core.normalize import classify_url, name_key
from salesagent.discovery.base import DiscoverySource, SearchArea, SourceUnavailable
from salesagent.discovery.sources.google_places import GooglePlacesSource
from salesagent.discovery.sources.osm import OSMSource
from salesagent.discovery.store import add_identity, merge_businesses, refresh_summary, set_fact, upsert_candidate
from salesagent.enrich.handles import resolve_handle
from salesagent.enrich.instagram import AuthError, InstagramClient, InstagramError, RateLimited, split_profile
from salesagent.enrich.website import booking_from_website, instagram_from_website
from salesagent.qualify.scoring import score_signals
from salesagent.qualify.signals import compute_signals

GOOGLE_CALL = "api_call.google_places"
IG_CALL = "api_call.instagram"


def make_http(settings: Settings) -> httpx.Client:
    return httpx.Client(
        headers={"User-Agent": settings.http_user_agent},
        timeout=settings.http_timeout,
        follow_redirects=True,
    )


def build_sources(session: Session, settings: Settings, http: httpx.Client, names: list[str]) -> list[DiscoverySource]:
    sources: list[DiscoverySource] = []
    for name in names:
        if name == "osm":
            sources.append(OSMSource(http))
        elif name == "google_places":
            sources.append(
                GooglePlacesSource(
                    http,
                    settings.google_places_api_key,
                    budget=lambda: count_events_this_month(session, GOOGLE_CALL) < settings.google_places_monthly_cap,
                    on_call=lambda: log_event(session, GOOGLE_CALL),
                )
            )
        else:
            raise ValueError(f"Unknown source: {name}")
    return sources


def make_instagram(settings: Settings, http: httpx.Client) -> InstagramClient:
    return InstagramClient(http, settings.meta_access_token, settings.meta_ig_user_id, settings.meta_graph_version)


# --- discover ------------------------------------------------------------------------

@dataclass
class DiscoverResult:
    found: int = 0
    created: int = 0
    merged: int = 0
    errors: list[str] = field(default_factory=list)


def discover(session: Session, sources: list[DiscoverySource], category: str, area: SearchArea, limit: int) -> DiscoverResult:
    res = DiscoverResult()
    for src in sources:
        try:
            for cand in src.search(category, area, limit):
                _, created = upsert_candidate(session, cand)
                res.found += 1
                res.created += created
                res.merged += not created
            log_event(session, "discover.done", source=src.name, category=category, city=area.city)
        except SourceUnavailable as e:
            res.errors.append(str(e))
            log_event(session, "source.unavailable", source=src.name, error=str(e))
        except httpx.HTTPError as e:
            res.errors.append(f"{src.name}: {e}")
            log_event(session, "source.error", source=src.name, error=str(e))
        session.commit()
    return res


# --- enrich --------------------------------------------------------------------------

@dataclass
class EnrichResult:
    enriched: int = 0
    not_on_instagram: int = 0
    needs_handle: int = 0
    errors: list[str] = field(default_factory=list)
    stopped: Optional[str] = None


def apply_instagram(session: Session, b: Business, bd: dict[str, Any]) -> None:
    profile, media = split_profile(bd)
    ref = str(profile.get("id") or "")
    username = (profile.get("username") or "").lower()
    session.add(SourceSnapshot(business_id=b.id, source="instagram", source_ref=ref, payload=bd))
    set_fact(session, b, "ig_profile", profile, "instagram", ref)
    set_fact(session, b, "ig_media", media, "instagram", ref)
    if profile.get("name"):
        set_fact(session, b, "name", profile["name"], "instagram", ref)
    if profile.get("website"):
        set_fact(session, b, "website", profile["website"], "instagram", ref)
    if username:
        set_fact(session, b, "instagram", username, "instagram", ref)
        add_identity(session, b, "ig_username", username)
    if ref:
        add_identity(session, b, "ig_id", ref)
    refresh_summary(b)
    if b.status not in st.CONTACTED_BEFORE:
        b.status = st.ENRICHED
    b.enriched_at = utcnow()


def _claim_handle(session: Session, b: Business, handle: str) -> None:
    """If another record already owns this username, merge it into `b`."""
    other = session.scalar(select(Identity).where(Identity.kind == "ig_username", Identity.value == handle))
    if other and other.business_id != b.id:
        merge_businesses(session, b, other.business)


def _handle_from_websites(session: Session, b: Business, http: httpx.Client) -> None:
    """Read the business's own web pages for an Instagram link; free, so done before any guessing."""
    for url in dict.fromkeys(f.value for f in b.facts_for("website") if f.value):
        handle = instagram_from_website(http, url)
        log_event(session, "handle.website", b.id, url=url, found=handle)
        if handle:
            _claim_handle(session, b, handle)
            set_fact(session, b, "instagram", handle, "website", url)
            refresh_summary(b)
            return


def enrich(
    session: Session, ig: InstagramClient, limit: int, guess: Optional[bool] = None,
    http: Optional[httpx.Client] = None,
) -> EnrichResult:
    res = EnrichResult()
    hcfg = load_config("settings").get("handle_resolution", {})
    guess = hcfg.get("guess_handles", True) if guess is None else guess
    http = http or ig.http
    # Google leads first: they carry website/phone/address, so matching is cheaper and surer.
    from_google = exists().where(Identity.business_id == Business.id, Identity.kind == "google_place_id")
    requested = exists().where(Fact.business_id == Business.id, Fact.field == "demo_request")
    pending = session.scalars(
        select(Business)
        .where(Business.status == st.DISCOVERED)
        .order_by(case((requested, 0), (from_google, 1), else_=2), Business.created_at)
        .limit(limit)
    ).all()

    def lookup(username: str) -> Optional[dict[str, Any]]:
        log_event(session, IG_CALL, username=username)
        return ig.business_discovery(username)

    ig_blocked = False  # after a rate limit, keep reading websites (free) but skip Meta calls
    for b in pending:
        state = sa_inspect(b)
        if state.detached or state.deleted:
            continue  # merged into another record earlier in this batch
        try:
            if not b.ig_username and not b.fact("instagram", "website") and b.facts_for("website"):
                _handle_from_websites(session, b, http)
            if ig_blocked:
                session.commit()
                continue
            if b.ig_username:
                bd = lookup(b.ig_username)
                if bd:
                    apply_instagram(session, b, bd)
                    res.enriched += 1
                else:
                    b.status = st.NOT_ON_INSTAGRAM
                    res.not_on_instagram += 1
                    log_event(session, "enrich.not_found", b.id, username=b.ig_username)
            elif guess:
                handle, bd, lines = resolve_handle(
                    lookup, b.name, b.city, b.phone, b.website, b.country,
                    int(hcfg.get("max_guesses", 4)), int(hcfg.get("min_name_similarity", 85)),
                    address=b.fact("address"),
                )
                log_event(session, "handle.search", b.id, found=handle, log=lines)
                if handle and bd:
                    _claim_handle(session, b, handle)
                    apply_instagram(session, b, bd)
                    res.enriched += 1
                else:
                    b.status = st.NEEDS_HANDLE
                    res.needs_handle += 1
            else:
                b.status = st.NEEDS_HANDLE
                res.needs_handle += 1
            session.commit()
        except RateLimited as e:
            session.commit()
            res.stopped = f"Instagram rate limit: {e}. Continues on next run."
            log_event(session, "enrich.rate_limited", error=str(e))
            session.commit()
            ig_blocked = True
        except AuthError:
            session.rollback()
            raise
        except (InstagramError, httpx.HTTPError) as e:
            session.rollback()
            res.errors.append(f"lead #{b.id}: {type(e).__name__}")  # no names: public job log
            log_event(session, "enrich.error", b.id, error=str(e))
            session.commit()
    return res


# --- qualify -------------------------------------------------------------------------

@dataclass
class QualifyResult:
    qualified: int = 0
    rejected: int = 0


def _chain_counts(session: Session) -> dict[str, int]:
    cities: dict[str, set[str]] = defaultdict(set)
    for name, city in session.execute(select(Business.name, Business.city)):
        cities[name_key(name or "")].add((city or "").lower())
    return {k: len(v) for k, v in cities.items()}


def _check_website_booking(session: Session, b: Business, http: httpx.Client) -> None:
    """Read the lead's own website once for a booking system (free), so studios that already have one drop out."""
    if b.fact("website_booking", "website") is not None:
        return
    profile = b.fact("ig_profile", "instagram") or {}
    urls = [f.value for f in b.facts_for("website") if isinstance(f.value, str)] + [profile.get("website")]
    found: set[str] = set()
    read = None
    for url in dict.fromkeys(u for u in urls if u and classify_url(u) in ("website", "free_builder")):
        platforms = booking_from_website(http, url)
        if platforms is not None:
            found.update(platforms)
            read = read or url
    if read:
        set_fact(session, b, "website_booking", sorted(found), "website", read)


def qualify(session: Session, rescore: bool = False, http: Optional[httpx.Client] = None) -> QualifyResult:
    res = QualifyResult()
    statuses = [st.ENRICHED] + ([st.QUALIFIED, st.REJECTED] if rescore else [])
    chains = _chain_counts(session)
    for b in session.scalars(select(Business).where(Business.status.in_(statuses))).all():
        if http is not None:
            _check_website_booking(session, b, http)
        signals = compute_signals(b, chain_count=chains.get(name_key(b.name), 1))
        result = score_signals(signals)
        b.signals = signals
        b.category = b.category or signals.get("category")
        b.score = result.score
        b.score_reasons = result.reasons
        b.disqualifiers = result.disqualifiers
        b.scoring_version = result.version
        asked = b.fact("demo_request", "form") is not None  # they asked for a demo: always make one
        b.status = st.QUALIFIED if result.qualified or asked else st.REJECTED
        b.qualified_at = utcnow()
        res.qualified += b.status == st.QUALIFIED
        res.rejected += b.status == st.REJECTED
        log_event(session, "qualify.scored", b.id, score=result.score, qualified=result.qualified,
                  version=result.version)
    session.commit()
    return res


# --- scheduled run (GitHub Actions) --------------------------------------------------

def scheduled_pairs(day: date, pairs_per_day: int) -> list[tuple[str, dict[str, Any]]]:
    """Rotate through every category x city pair, a few per day."""
    cfg = load_config("settings")
    pairs = [(cat, loc) for loc in cfg["locations"] for cat in cfg["categories"]]
    if not pairs:
        return []
    start = (day.toordinal() * pairs_per_day) % len(pairs)
    return [pairs[(start + i) % len(pairs)] for i in range(min(pairs_per_day, len(pairs)))]
