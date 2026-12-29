"""The outreach email: text, safety checks, sending and the volume plan. See docs/EMAIL_OUTREACH.md.

Nothing is sent to a business unless every item in `blockers` is clear and the plan has room today.
"""

from __future__ import annotations

import json
import secrets
import smtplib
import ssl
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr, format_datetime
from pathlib import Path
from typing import Any, Callable, Optional
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from salesagent.core import status as st
from salesagent.core.config import Settings, load_config
from salesagent.core.events import log_event
from salesagent.core.models import Business, Email, Event, Fact, Site, utcnow
from salesagent.core.normalize import host_of
from salesagent.outreach.dm import _num, prices_for
from salesagent.outreach.prospects import still_true, suppress, suppressed
from salesagent.outreach.queue import queue_key
from salesagent.sitegen.leads import build_lead_site, clean_name, short_name
from salesagent.sitegen.publish import publish_lead

PAUSED, RESUMED, TEST_SENT, TEST_OK = "mail.paused", "mail.resumed", "mail.test_sent", "mail.test_ok"
BUTTON = "mail.button"
LONDON = ZoneInfo("Europe/London")
DOH = "https://cloudflare-dns.com/dns-query"
# Emails a day, by how many have gone out since the start or the last pause. Why these numbers: docs/EMAIL_OUTREACH.md
PLAN = [(30, 3), (80, 5), (160, 8), (300, 12)]
MOST = 15
BOUNCE_WINDOW, BOUNCE_STOP = 100, 2  # two dead addresses in the last 100 emails (2%) pause everything
GAP_SECONDS = 90
FINAL = ("sent", "bounced")


def conf() -> dict[str, Any]:
    return load_config("settings").get("email", {})


def aware(ts: Optional[datetime]) -> Optional[datetime]:
    return ts.replace(tzinfo=timezone.utc) if ts is not None and ts.tzinfo is None else ts  # SQLite drops the zone


# --- text --------------------------------------------------------------------------------------------

def shown_name(b: Business) -> str:
    """The name as it stands on their demo."""
    return short_name(clean_name(b.fact("name", "google_places") or b.name), b.city or "")


def stop_url(settings: Settings, token: str) -> str:
    return f"{settings.site_base_url.rstrip('/')}/stop/{token}"


def privacy_url(settings: Settings) -> str:
    return f"{settings.site_base_url.rstrip('/')}/en/privacy/"


def _footer(settings: Settings, address: str, token: str) -> str:
    return (f"--\n{settings.mail_legal_name}, {settings.mail_postal_address}\n"
            f"This is a marketing email to a company. I found {address} on your website.\n"
            f"Unsubscribe: {stop_url(settings, token)} or reply \"stop\"\n"
            f"How I use your details: {privacy_url(settings)}")


# What we saw on their website, most important first. Each is a fact anybody can check by opening it.
OPENING = {
    "mobile": "noticed that it isn't set up for phones: on a small screen the text comes out tiny and you have to zoom in",
    "insecure": "noticed that browsers show \"Not secure\" next to its address, because it opens without https",
    "old_build": "noticed that it's built in an older way that today's phones and browsers don't always show well",
    "no_booking": "couldn't find a way to book online",
    "booking_by_hand": "noticed that the booking button leads to a phone number or a message, so clients have to wait for an answer",
    "broken_link": "noticed that one of the links ({0}) leads to a page that isn't there any more",
    "old_year": "noticed that the year at the bottom still says {0}",
    "no_prices": "couldn't find your prices on it",
}
# what the report calls them
SHORT = {"mobile": "not set up for phones", "insecure": "not secure (no https)", "old_build": "built with old techniques",
         "no_booking": "no online booking", "booking_by_hand": "booking by phone or message",
         "broken_link": "broken link", "old_year": "old year in the footer", "no_prices": "no prices shown"}


def reasons(b: Business) -> dict[str, str]:
    """What we saw, strongest first (the database does not keep the order)."""
    found = b.fact("reasons", "website") or {}
    return {k: found[k] for k in OPENING if k in found}


def first_text(b: Business, address: str, demo: str, token: str, settings: Settings) -> tuple[str, str]:
    """Subject and body. Every sentence is something we checked; what we do not know is not claimed."""
    name = shown_name(b)
    pr = prices_for(b, load_config("settings").get("outreach", {}))
    if not pr:
        raise ValueError(f"no prices for country {b.country!r}")
    money = lambda n: pr["format"].format(_num(n, "en"))  # noqa: E731
    rating, count = b.fact("rating", "google_places"), b.fact("rating_count", "google_places") or 0
    praise = (f" Your {float(rating):.1f} rating from {count} Google reviews is on it too, so new clients see it "
              f"straight away." if rating and float(rating) >= 4.5 and count >= 10 else "")
    spots = load_config("settings").get("outreach", {}).get("founder_spots", 5)
    price = (f"{money(pr['founder'])} (normally {money(pr['once'])}, this is my price for the first {spots} customers)"
             if pr.get("founder") else money(pr["once"]))
    seen = reasons(b)
    if not seen:
        raise ValueError("no reason to write")
    why = next(iter(seen))
    does = {"online": "It works on any phone, shows the treatments clearly, and the booking system you use now can be linked "
                      "from it.",
            "unclear": "It works on any phone and shows the treatments clearly."}.get(
        b.fact("booking_way", "website") or "",
        "It works on any phone, and clients pick a treatment and a time and send you the booking themselves, day or night.")
    body = "\n\n".join([
        f"Hi {name},",
        f"I was looking at {host_of(b.website)} and {OPENING[why].format(seen[why])}.",
        f"I make websites for salons and barbershops, and I've made a draft of a new one for you:\n{demo}",
        f"{does}{praise} The photos and treatments are examples, because I haven't used anything of yours without asking.",
        "Would you like to see it with your own photos and prices? Just reply and I'll put them in.",
        f"If you want to keep it, it's {price}, and then {money(pr['monthly'])} a month for hosting and changes. If "
        f"it's not for you, that's fine too.",
        f"{settings.mail_sender_name}\nSalonside",
        _footer(settings, address, token)])
    return f"A website draft for {name}", body


def followup_text(b: Business, address: str, demo: str, until: date, token: str, settings: Settings) -> str:
    return "\n\n".join([
        f"Hi {shown_name(b)},",
        f"Just checking that you saw the draft website I made for you:\n{demo}",
        f"It stays online until {until.day} {until:%B}. If you'd like your own photos on it, reply here. If not, no "
        f"need to answer: I won't write again.",
        f"{settings.mail_sender_name}\nSalonside",
        _footer(settings, address, token)])


def message_id(token: str, settings: Settings) -> str:
    return f"<{token}@{settings.mail_user.partition('@')[2]}>"


def build_message(settings: Settings, to: str, subject: str, body: str, token: str,
                  reply_to_token: Optional[str] = None) -> EmailMessage:
    m = EmailMessage()
    m["From"] = formataddr((f"{settings.mail_sender_name}, Salonside", settings.mail_user))
    m["To"], m["Subject"] = to, " ".join(subject.split())
    m["Date"], m["Message-ID"] = format_datetime(utcnow()), message_id(token, settings)
    m["List-Unsubscribe"] = f"<{stop_url(settings, token)}>, <mailto:{settings.mail_user}?subject=stop>"
    m["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    if reply_to_token:
        m["In-Reply-To"] = m["References"] = message_id(reply_to_token, settings)
    m.set_content(body)
    return m


# --- safety ------------------------------------------------------------------------------------------

def dns(http: httpx.Client, name: str, kind: str) -> list[str]:
    r = http.get(DOH, params={"name": name, "type": kind}, headers={"accept": "application/dns-json"})
    r.raise_for_status()
    if r.json().get("Status", 0) not in (0, 3):  # 3 = no such name; anything else is a failed lookup, not an answer
        raise httpx.HTTPError("DNS lookup failed")
    return [a["data"].replace('" "', "").strip('"') for a in r.json().get("Answer") or [] if a.get("data")]


def accepts_mail(http: httpx.Client, address: str) -> bool:
    """The domain has a mail server. The mailbox itself is not probed: receivers treat that as abuse."""
    return any(not mx.endswith(" .") for mx in dns(http, address.partition("@")[2], "MX"))


def button_key(settings: Settings) -> str:
    return f"queue/{queue_key(settings)}/mail-button.json"


def read_button(session: Session, settings: Settings, s3: Any) -> None:
    """Apply the last press of Pause or Resume on the report page (stored by the Worker). An error here means no sending."""
    key = button_key(settings)
    pages = s3.get_paginator("list_objects_v2").paginate(Bucket=settings.r2_bucket, Prefix=key)
    if not any(o["Key"] == key for page in pages for o in page.get("Contents", [])):
        return
    press = json.loads(s3.get_object(Bucket=settings.r2_bucket, Key=key)["Body"].read())
    last = session.scalar(select(Event).where(Event.kind == BUTTON).order_by(Event.id.desc()))
    if last and (last.data or {}).get("at") == press["at"]:
        return  # applied before
    log_event(session, BUTTON, None, at=press["at"], action=press["action"])
    if press["action"] == "resume":
        if paused(session) is not None:
            log_event(session, RESUMED)
    else:
        pause(session, "by the owner, from the report page")
    session.commit()


def pause(session: Session, why: str) -> None:
    if paused(session) is None:
        log_event(session, PAUSED, None, why=why)
        session.flush()


def paused(session: Session) -> Optional[str]:
    """Why sending is paused, or None."""
    ev = session.scalar(select(Event).where(Event.kind.in_((PAUSED, RESUMED))).order_by(Event.id.desc()))
    return (ev.data or {}).get("why", "paused") if ev and ev.kind == PAUSED else None


def _happened(session: Session, kind: str, address: str) -> bool:
    return any((e.data or {}).get("from") == address
               for e in session.scalars(select(Event).where(Event.kind == kind)))


def auth_problems(http: httpx.Client, settings: Settings) -> list[str]:
    """SPF, DKIM and DMARC for the sending domain, read from public DNS."""
    domain = settings.mail_user.partition("@")[2]
    if not domain:
        return ["no sending mailbox"]
    parent = ".".join(domain.split(".")[-2:])
    out = []
    try:
        if not any(t.startswith("v=spf1") for t in dns(http, domain, "TXT")):
            out.append("SPF record missing")
        selector = settings.mail_dkim_selector
        if not selector or not any("p=" in t for t in dns(http, f"{selector}._domainkey.{domain}", "TXT")):
            out.append("DKIM record missing")
        if not any(t.startswith("v=DMARC1") for d in {domain, parent} for t in dns(http, f"_dmarc.{d}", "TXT")):
            out.append("DMARC record missing")
        if not dns(http, domain, "MX"):
            out.append("the sending domain cannot receive replies (no MX record)")
    except httpx.HTTPError as e:
        out.append(f"DNS check failed ({type(e).__name__})")
    return out


def blockers(session: Session, http: httpx.Client, settings: Settings, today: Optional[date] = None) -> list[str]:
    """Everything that still stands between now and a real email. Empty means ready."""
    out = []
    if settings.email_mode != "live":
        out.append("not activated (EMAIL_MODE is not live)")
    if (why := paused(session)) is not None:
        out.append(f"paused: {why}")
    for value, label in ((settings.mail_smtp_host and settings.mail_imap_host and settings.mail_password, "mailbox login"),
                         (settings.mail_sender_name, "sender name"), (settings.mail_legal_name, "business name"),
                         (settings.mail_postal_address, "postal address"),
                         (settings.companies_house_api_key, "Companies House key"),
                         (settings.site_base_url, "SITE_BASE_URL")):
        if not value:
            out.append(f"{label} not set")
    out += auth_problems(http, settings)
    domain = settings.mail_user.partition("@")[2]
    since = next((v for k, v in conf()["domains_registered"].items() if domain == k or domain.endswith("." + k)), None)
    if since is None:
        out.append("registration date of the sending domain not set (domains_registered in config/settings.yaml)")
    elif (today or utcnow().date()) < (
            first := date.fromisoformat(str(since)) + timedelta(days=int(conf().get("domain_min_days", 30)))):
        out.append(f"the domain is too new: first send {first.isoformat()}")
    if not _happened(session, TEST_OK, settings.mail_user):
        out.append("test email not confirmed yet")
    if settings.site_base_url and settings.mail_postal_address:
        try:
            page = http.get(privacy_url(settings))
            if page.status_code != 200 or settings.mail_postal_address not in page.text:
                out.append("privacy page is not online with the postal address")
        except httpx.HTTPError:
            out.append("privacy page could not be read")
    return out


def check_health(session: Session) -> Optional[str]:
    """Pause when addresses bounce, a server blocks us or somebody complains. Returns the reason."""
    since = session.scalar(select(func.max(Event.ts)).where(Event.kind == RESUMED))
    q = select(Email).where(Email.status.in_(FINAL)).order_by(Email.id.desc()).limit(BOUNCE_WINDOW)
    if since is not None:
        q = q.where(Email.sent_at > since)
    last = session.scalars(q).all()
    count = lambda o: sum(e.outcome == o for e in last)  # noqa: E731
    why = ("somebody complained" if count("complaint") else
           "a mail server blocked us" if count("blocked") else
           f"{count('bounce')} dead addresses in the last {len(last)} emails" if count("bounce") >= BOUNCE_STOP else None)
    if why:
        pause(session, why)
    return why


def allowance(session: Session, now: datetime) -> int:
    """How many emails may still go out today: the plan for this stage minus what was sent today."""
    since = session.scalar(select(func.max(Event.ts)).where(Event.kind == RESUMED))
    q = select(func.count(Email.id)).where(Email.status.in_(FINAL))
    done = session.scalar(q.where(Email.sent_at > since) if since is not None else q) or 0
    cap = min(next((n for limit, n in PLAN if done < limit), MOST), int(conf().get("max_per_day", MOST)))
    midnight = now.astimezone(LONDON).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    today = session.scalar(select(func.count(Email.id)).where(Email.created_at >= midnight)) or 0
    retried = session.scalar(select(func.count(Email.id)).where(Email.created_at < midnight, Email.sent_at >= midnight)) or 0
    return max(0, cap - today - retried)


def office_hours(now: datetime) -> bool:
    t = now.astimezone(LONDON)
    return t.weekday() < 5 and 9 <= t.hour < 17


def forget_old(session: Session, now: datetime) -> None:
    """The privacy page promises it: a year after the email its address is deleted (opt-outs stay on the stop list)."""
    old = session.scalars(select(Email).where(Email.created_at < now - timedelta(days=365), Email.to_addr != "")).all()
    for e in old:
        e.to_addr = ""
        session.execute(delete(Fact).where(Fact.business_id == e.business_id, Fact.field == "email"))


# --- sending -----------------------------------------------------------------------------------------

def smtp(settings: Settings) -> smtplib.SMTP:
    ctx = ssl.create_default_context()
    if settings.mail_smtp_port == 465:
        s: smtplib.SMTP = smtplib.SMTP_SSL(settings.mail_smtp_host, 465, timeout=40, context=ctx)
    else:
        s = smtplib.SMTP(settings.mail_smtp_host, settings.mail_smtp_port, timeout=40)
        s.starttls(context=ctx)
    s.login(settings.mail_user, settings.mail_password or "")
    return s


@dataclass
class Job:
    business: Business
    kind: str
    address: str
    row: Optional[Email] = None  # a failed attempt to repeat


def due(session: Session, now: datetime) -> list[Job]:
    """Failed attempts first, then the one follow-up, then new businesses, best rated first."""
    jobs = [Job(b, e.kind, e.to_addr, e) for e, b in session.execute(
        select(Email, Business).join(Business, Business.id == Email.business_id)
        .where(Email.status == "retry", Business.status.in_((st.EMAIL_READY, st.EMAILED))).order_by(Email.id))]
    before = now - timedelta(days=int(conf().get("followup_days", 7)))
    second = select(Email.business_id).where(Email.kind == "followup")
    jobs += [Job(b, "followup", e.to_addr) for e, b in session.execute(
        select(Email, Business).join(Business, Business.id == Email.business_id)
        .where(Email.kind == "first", Email.status == "sent", Email.outcome.is_(None), Email.sent_at <= before,
               Business.status == st.EMAILED, Business.id.not_in(second)).order_by(Email.sent_at))]
    new = session.scalars(select(Business).where(
        Business.status == st.EMAIL_READY, Business.country == "GB",
        Business.id.not_in(select(Email.business_id)))).all()
    new = sorted(new, key=lambda b: (-(b.fact("rating", "google_places") or 0), b.id))
    jobs += [Job(b, "first", b.fact("email", "website")) for b in new
             if b.fact("email", "website") and b.fact("company", "companies_house") and reasons(b)]
    return [j for j in jobs if not suppressed(session, j.address)]


def _demo(session: Session, settings: Settings, http: httpx.Client, s3: Any, out: Path, b: Business) -> Optional[Site]:
    """The demo online for this business, built now if there is none."""
    site = session.scalar(select(Site).where(Site.business_id == b.id, Site.status == "published"))
    if site is None:
        before = b.status
        build_lead_site(session, b, settings, http, out)
        b.status = before  # building puts a lead on the DM list; this one belongs to email
        session.commit()
        if publish_lead(session, settings, s3, out, b).error:
            return None
        site = session.scalar(select(Site).where(Site.business_id == b.id, Site.status == "published"))
    if site and http.get(f"{settings.site_base_url.rstrip('/')}/{site.slug}/").status_code == 200:
        return site
    return None


def write(session: Session, settings: Settings, job: Job, demo: str, until: date, token: str) -> tuple[str, str, Optional[str]]:
    """Subject, body and the token of the email it answers (follow-up)."""
    if job.kind == "first":
        return (*first_text(job.business, job.address, demo, token, settings), None)
    first = session.scalar(select(Email).where(Email.business_id == job.business.id, Email.kind == "first"))
    return f"Re: {first.subject}", followup_text(job.business, job.address, demo, until, token, settings), first.token


def deliver(session: Session, settings: Settings, server: Any, job: Job, demo: str, until: date, s3: Any) -> str:
    """Send one email. The row is saved before the server gets it, so a crash can never send it twice."""
    row = job.row or Email(business_id=job.business.id, kind=job.kind, to_addr=job.address, status="sending",
                           token=secrets.token_hex(12), subject="", attempts=0)
    subject, body, parent = write(session, settings, job, demo, until, row.token)
    row.subject, row.status, row.attempts = subject, "sending", (row.attempts or 0) + 1
    session.add(row)
    session.commit()
    s3.put_object(Bucket=settings.r2_bucket, Key=f"mail/{row.token}", Body=b"1")  # lets the stop link and clicks work
    try:
        server.send_message(build_message(settings, job.address, subject, body, row.token, parent))
        row.status, row.sent_at = "sent", utcnow()
        job.business.status = st.EMAILED
        log_event(session, "mail.sent", job.business.id, which=job.kind)
    except smtplib.SMTPRecipientsRefused as e:
        code, text = next(iter(e.recipients.values()))
        refused(session, row, job.business, code, text.decode(errors="replace") if isinstance(text, bytes) else str(text))
    except smtplib.SMTPResponseException as e:  # our own server refused the sender or the text, not the address
        refused(session, row, job.business, e.smtp_code, "5.7.0")
    session.commit()  # any other error leaves "sending": it may have gone out, so it is reported and never repeated
    return row.status


def refused(session: Session, row: Email, b: Business, code: int, text: str) -> None:
    """4xx: try again on a later run, three times. 5xx: dead address, or a block that pauses everything."""
    if 400 <= code < 500:
        row.status = "retry" if row.attempts < 3 else "failed"
        return
    row.status, row.sent_at = "bounced", utcnow()
    blocked = "5.7." in text or code == 554
    row.outcome = "blocked" if blocked else "bounce"
    if not blocked:
        suppress(session, row.to_addr, "bounce")
    b.status = st.EMAILED


def send_batch(session: Session, settings: Settings, http: httpx.Client, s3: Any, out: Path, now: datetime,
               connect: Callable[[Settings], Any] = smtp, wait: Callable[[float], None] = time.sleep) -> dict[str, int]:
    """Send what the plan allows, one at a time. Stops at the first sign of trouble."""
    done: dict[str, int] = {}
    left, tried = allowance(session, now), 0
    for job in due(session, now):
        if tried >= left:
            break
        if not accepts_mail(http, job.address):
            suppress(session, job.address, "no mail server")
            job.business.status = st.REJECTED
            session.commit()
            done["no mail server"] = done.get("no mail server", 0) + 1
            continue
        if job.kind == "first" and (true := still_true(session, http, job.business, now.date())) is not True:
            why = "website could not be read today" if true is None else "website or mailbox changed since the check"
            if true is False:
                job.business.status = st.REJECTED
            session.commit()
            done[why] = done.get(why, 0) + 1
            continue
        site = _demo(session, settings, http, s3, out, job.business)
        if site is None or any("check the demo" in n for n in site.notes or []):
            done["demo not ready"] = done.get("demo not ready", 0) + 1
            continue
        if tried:
            wait(GAP_SECONDS)
        read_button(session, settings, s3)  # right before every email, so a press on the phone counts within two minutes
        if paused(session) is not None:
            done["stopped: paused"] = 1
            break
        tried += 1
        demo = f"{settings.site_base_url.rstrip('/')}/{site.slug}/"
        server = connect(settings)  # one connection per email: servers drop idle ones during the gap
        try:
            status = deliver(session, settings, server, job, demo, aware(site.expires_at).date(), s3)
        finally:
            try:
                server.quit()
            except smtplib.SMTPException:
                pass
        done[status] = done.get(status, 0) + 1
        if check_health(session):
            session.commit()
            break
    return done


def send_test(session: Session, settings: Settings, connect: Callable[[Settings], Any] = smtp) -> None:
    """One real email to the owner. Answering it "OK" is the proof that sending and receiving both work."""
    token = secrets.token_hex(12)
    body = ("This is the Salonside test email.\n\n"
            "1. Did it land in the inbox, not in spam?\n"
            "2. In Gmail: open the three dots, \"Show original\". SPF, DKIM and DMARC must all say PASS.\n\n"
            "If both are fine, reply with: OK\n"
            "If not, do not reply: sending stays off.\n")
    server = connect(settings)
    server.send_message(build_message(settings, settings.mail_test_to, "Salonside test email", body, token))
    server.quit()
    log_event(session, TEST_SENT, None, token=token, **{"from": settings.mail_user})
    session.commit()
