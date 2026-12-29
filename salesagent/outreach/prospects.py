"""Who may get the outreach email: UK companies with a business mailbox and a website that a new one would clearly improve.

What counts as "would improve" is in enrich/contact.py: one strong sign or two weak ones, all of them checkable.

The rules are in code, not in config, because they are the law we rely on (sources in docs/EMAIL_OUTREACH.md):
- Denmark: marketing by email needs prior consent, also to businesses. Never sent.
- UK: consent is not needed for companies, LLPs and Scottish partnerships. It is for sole traders and ordinary
  partnerships, so a business counts only when Companies House confirms it is an active company. Not found or not
  sure means no email.
- Only a shared mailbox on the business's own domain, never a person's address.
"""

from __future__ import annotations

import re
import time
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import date
from typing import Any, Iterable, Optional

import httpx
from rapidfuzz import fuzz
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from salesagent.core import status as st
from salesagent.core.config import Settings, load_config
from salesagent.core.events import log_event
from salesagent.core.models import Business, Email, Event, Suppression
from salesagent.core.normalize import classify_url, host_of, name_key
from salesagent.discovery.base import Candidate, DiscoverySource, SearchArea, SourceUnavailable
from salesagent.discovery.store import find_existing, identities_for, set_fact, upsert_candidate
from salesagent.enrich.contact import Contact, booking_way, needs_website, read_contact, signs

COUNTRY = "GB"
COMPANIES_HOUSE = "https://api.company-information.service.gov.uk"
CORPORATE = {"ltd", "llp", "plc", "private-limited-guarant-nsc", "scottish-partnership"}
SCREENED = "mail.screened"  # one per run: how many businesses were looked at and why they were left out
_POSTCODE = re.compile(r"\b[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2}\b", re.I)
OK = "website is fine as it is"
_LEGAL_FORM = re.compile(r"\b(ltd|limited|llp|plc|uk|the)\b")
# never contacted, and left out of the DM list for reasons that do not matter here (a DM needs a salon without
# online booking; an email does not)
REUSABLE = (st.NEEDS_HANDLE, st.NOT_ON_INSTAGRAM, st.REJECTED)
NOT_FOR_US = ("skipped", "closed", "chain", "agency", "erased")


@dataclass
class Company:
    number: str
    name: str
    type: str
    evidence: str


class CompaniesHouse:
    """The free public register. Without a key nothing can be confirmed, so nobody is emailed."""

    def __init__(self, http: httpx.Client, key: Optional[str]) -> None:
        self.http, self.key = http, key

    def _get(self, path: str, **params: Any) -> dict[str, Any]:
        r = self.http.get(COMPANIES_HOUSE + path, params=params, auth=(self.key or "", ""))
        if r.status_code == 404:
            return {}
        r.raise_for_status()  # 401 wrong key, 429 too many: stop, never guess
        return r.json()

    def confirm(self, name: str, address: str, contact: Contact) -> Optional[Company]:
        """The company behind this salon: its number is on the salon's own website together with its name, or the
        register has the salon's name at the salon's postcode."""
        said = name_key(contact.text)
        for number in contact.company_numbers:
            c = self._get(f"/company/{number}")
            core = _LEGAL_FORM.sub("", name_key(c.get("company_name") or "")).strip()
            if core and core in said and self._ok(c.get("company_status"), c.get("type")):
                return Company(number, c["company_name"], c["type"], "company number on its own website")
        code = _POSTCODE.search(address or "") or _POSTCODE.search(contact.postcode)
        core = _LEGAL_FORM.sub("", name_key(name)).strip()
        if not code or len(core) < 4:
            return None
        for c in self._get("/search/companies", q=name, items_per_page=10).get("items") or []:
            same_place = _squash((c.get("address") or {}).get("postal_code")) == _squash(code.group())
            same_name = fuzz.ratio(core, _LEGAL_FORM.sub("", name_key(c.get("title") or "")).strip()) >= 92
            if same_place and same_name and self._ok(c.get("company_status"), c.get("company_type")):
                return Company(c["company_number"], c["title"], c["company_type"], "same name and postcode on the register")
        return None

    @staticmethod
    def _ok(status: Optional[str], kind: Optional[str]) -> bool:
        return status == "active" and kind in CORPORATE


def _squash(code: Optional[str]) -> str:
    return re.sub(r"\s", "", code or "").upper() or "-"


def suppressed(session: Session, address: str) -> bool:
    return session.get(Suppression, address.lower()) is not None


def suppress(session: Session, address: str, reason: str) -> None:
    if not suppressed(session, address):
        session.add(Suppression(address=address.lower(), reason=reason))


def screen(session: Session, http: httpx.Client, register: CompaniesHouse, name: str, website: Optional[str],
           address: str, today: Optional[date] = None) -> tuple[str, Optional[Contact], Optional[Company], dict[str, str]]:
    """Why this business is out, or "fit" with the mailbox, the company and what a new website would improve."""
    if classify_url(website) not in ("website", "free_builder"):
        return "no website of its own", None, None, {}
    contact = read_contact(http, website or "", name)
    if contact is None:
        return "website could not be read", None, None, {}
    if not contact.emails:
        return "no business mailbox", contact, None, {}
    if any(suppressed(session, e) for e in contact.emails):
        return "asked not to be contacted", contact, None, {}
    found = signs(http, contact, today)
    if not needs_website(found):
        return OK, contact, None, found
    if not register.key:
        return "company not checked (no Companies House key)", contact, None, found
    company = register.confirm(name, address, contact)
    return ("fit" if company else "not a confirmed company"), contact, company, found


def _remember(session: Session, b: Business, contact: Contact, found: dict[str, str]) -> None:
    set_fact(session, b, "reasons", found, "website", contact.url)
    set_fact(session, b, "booking_way", booking_way(contact), "website", contact.url)
    if contact.booking_url:  # the demo's booking button then opens the system they already use
        set_fact(session, b, "website", contact.booking_url, "booking", contact.url)


def _ready(session: Session, b: Business, contact: Contact, company: Company, found: dict[str, str]) -> None:
    set_fact(session, b, "email", contact.emails[0], "website", contact.url)
    set_fact(session, b, "company", asdict(company), "companies_house", company.number)
    _remember(session, b, contact, found)
    b.status = st.EMAIL_READY
    log_event(session, "mail.ready", b.id)


def still_true(session: Session, http: httpx.Client, b: Business, today: Optional[date] = None) -> Optional[bool]:
    """Read the website again right before writing: it may have changed since. None when it cannot be read now."""
    contact = read_contact(http, b.website or "", b.name)
    if contact is None:
        return None
    found = signs(http, contact, today)
    if b.fact("email", "website") not in contact.emails or not needs_website(found):
        return False
    _remember(session, b, contact, found)
    return True


def known_leads(session: Session, limit: int) -> list[Business]:
    """UK leads we already have that were never contacted and that the DM list cannot use."""
    contacted = select(Event.business_id).where(Event.kind.like("outreach.%"), Event.business_id.is_not(None))
    emailed = select(Email.business_id)
    rows = session.scalars(select(Business).where(
        Business.country == COUNTRY, Business.status.in_(REUSABLE), Business.id.not_in(contacted),
        Business.id.not_in(emailed)).order_by(Business.id))
    out = []
    for b in rows:
        if any(w in d for d in b.disqualifiers or [] for w in NOT_FOR_US) or b.fact("mail_check") is not None:
            continue
        out.append(b)
        if len(out) >= limit:
            break
    return out


def find_prospects(session: Session, settings: Settings, http: httpx.Client, sources: list[DiscoverySource],
                   today: date, clock: Any = time.monotonic) -> Counter[str]:
    """Check leads we already have, then a part of OpenStreetMap's UK shops, then a few UK cities on Google Places.

    Stops when enough are waiting or the time is up. New businesses that are not a fit are not stored.
    """
    cfg = load_config("settings").get("email", {})
    register = CompaniesHouse(http, settings.companies_house_api_key)
    seen: Counter[str] = Counter()
    by_name = {s.name: s for s in sources}
    google = by_name.get("google_places")
    stop_at = clock() + 60 * float(cfg.get("search_minutes", 25))

    def enough() -> bool:
        waiting = session.scalar(select(func.count(Business.id)).where(Business.status == st.EMAIL_READY)) or 0
        return waiting >= int(cfg.get("enough_ready", 40)) or clock() > stop_at

    for b in known_leads(session, int(cfg.get("known_leads_per_day", 60))):
        try:
            why, contact, company, found = screen(session, http, register, b.name, b.website, b.fact("address") or "", today)
        except httpx.HTTPError as e:  # the register refused or is down: try again on the next run
            seen[f"Companies House problem ({type(e).__name__})"] += 1
            break
        seen[why] += 1
        if register.key:  # without the key the check is not finished: look again when there is one
            set_fact(session, b, "mail_check", why, "website", None)
        if contact and company:
            _ready(session, b, contact, company, found)
        session.commit()

    tried: set[str] = set()  # one salon turns up under hair, nails and beauty

    def look(candidates: Iterable[Candidate]) -> None:
        for cand in candidates:
            if enough():
                break
            if cand.source_id in tried:
                continue
            tried.add(cand.source_id)
            _screen_new(session, http, register, cand, seen, google, today)

    if register.key:  # without the key nobody can be confirmed, so searching would find nobody
        parts = int(cfg.get("osm_parts", 60))
        try:
            if "osm" in by_name:
                look(by_name["osm"].websites(COUNTRY, "en", today.toordinal() % parts, parts))
        except (SourceUnavailable, httpx.HTTPError) as e:
            session.rollback()
            seen[f"OpenStreetMap search stopped ({type(e).__name__})"] += 1
        session.commit()
        pairs = [(cat, city) for city in cfg.get("cities", []) for cat in load_config("settings")["categories"]]
        n = min(int(cfg.get("searches_per_day", 0)), len(pairs)) if google else 0
        start = (today.toordinal() * n) % len(pairs) if pairs else 0
        for category, city in [pairs[(start + i) % len(pairs)] for i in range(n)]:
            if enough():
                break
            try:
                look(google.search(category, SearchArea(city=city, country=COUNTRY, language="en"), 60))
            except (SourceUnavailable, httpx.HTTPError) as e:
                session.rollback()
                seen[f"Google search stopped ({type(e).__name__})"] += 1
                break
            session.commit()
    log_event(session, SCREENED, **{"counts": dict(seen)})
    session.commit()
    return seen


def _screen_new(session: Session, http: httpx.Client, register: CompaniesHouse, cand: Candidate,
                seen: Counter[str], google: Any, today: date) -> None:
    if cand.business_status not in (None, "OPERATIONAL"):
        return
    if find_existing(session, identities_for(cand), cand):
        seen["already known"] += 1
        return
    why, contact, company, found = screen(session, http, register, cand.name, cand.website, cand.address or "", today)
    if contact and company:
        extra = _on_google(google, cand) if cand.source == "osm" else None
        if extra and extra.business_status not in (None, "OPERATIONAL"):
            why = "closed"
        elif extra and find_existing(session, identities_for(extra), extra):
            why = "already known"
        else:
            b, _ = upsert_candidate(session, cand)
            if extra:
                upsert_candidate(session, extra)
            _ready(session, b, contact, company, found)
    seen[why] += 1
    session.commit()


def _on_google(google: Any, cand: Candidate) -> Optional[Candidate]:
    """The same business on Google Places (same website): it has the rating and hours that OpenStreetMap lacks."""
    if google is None:
        return None
    area = SearchArea(city=cand.city or "", country=COUNTRY, language="en")
    try:
        hits = list(google.look_up(cand.name, cand.address or cand.city or "UK", cand.category or "beauty", area))
    except (SourceUnavailable, httpx.HTTPError):
        return None  # nice to have, never a reason to lose a good business
    return next((h for h in hits if host_of(h.website) and host_of(h.website) == host_of(cand.website)), None)
