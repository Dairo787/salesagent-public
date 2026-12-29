"""Read the outreach mailbox: bounces, "stop", complaints, automatic answers and real replies.

Mail is only read, never changed: it stays unread for the owner, who answers it. Mail that has nothing to do with an
outreach email is skipped and nothing about it is stored.
"""

from __future__ import annotations

import email
import email.policy
import imaplib
import re
from collections import Counter
from datetime import timedelta
from email.message import EmailMessage
from typing import Any, Iterable, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from salesagent.core import status as st
from salesagent.core.config import Settings
from salesagent.core.events import log_event
from salesagent.core.models import Business, Email, Event, Site, utcnow
from salesagent.outreach.mail import TEST_OK, TEST_SENT, pause
from salesagent.outreach.prospects import suppress

SEEN = "mail.inbox"  # how far the mailbox has been read
LOOK_BACK_DAYS = 14
MAX_BYTES = 200_000
_QUOTED = re.compile(r"^\s*(>|On .{5,200}wrote:|-{2,}\s*Original Message|From: )", re.I | re.M)
_STOP = re.compile(r"\b(stop|unsubscribe|opt[ -]?out|(remove|delete) (me|us|my|our)|take (me|us) off|not interested|"
                   r"no,? thank(s| you)|(do not|don'?t|never) (contact|e-?mail|write|message))\b", re.I)
_COMPLAINT = re.compile(r"\b((?i:spam|spamming|reported|reporting|complaint|harass\w*|illegal)|ICO)\b")
_POSITIVE = re.compile(r"\b(interested|love|great|sounds good|yes|how much|price|cost|call me|tell me more|looks (good|nice))\b", re.I)
_AUTO_SUBJECT = re.compile(r"out of (the )?office|automatic reply|auto.?reply|autosvar|on holiday|we have received your", re.I)


def fetch(settings: Settings, session: Session) -> Iterable[bytes]:
    """New messages since the last run. Moves the bookmark only for messages that were handed over."""
    box = imaplib.IMAP4_SSL(settings.mail_imap_host, timeout=40)
    try:
        box.login(settings.mail_user, settings.mail_password or "")
        box.select("INBOX", readonly=True)
        validity = (box.response("UIDVALIDITY")[1] or [b""])[0]
        validity = validity.decode() if isinstance(validity, bytes) else str(validity)
        ev = session.scalar(select(Event).where(Event.kind == SEEN).order_by(Event.id.desc()))
        last = int((ev.data or {}).get("uid", 0)) if ev and (ev.data or {}).get("validity") == validity else 0
        since = (utcnow() - timedelta(days=LOOK_BACK_DAYS)).strftime("%d-%b-%Y")
        _, data = box.uid("search", None, f"(SINCE {since} UID {last + 1}:*)")
        for uid in [int(u) for u in (data[0] or b"").split() if int(u) > last]:
            _, parts = box.uid("fetch", str(uid), f"(BODY.PEEK[]<0.{MAX_BYTES}>)")
            raw = next((p[1] for p in parts if isinstance(p, tuple)), None)
            if raw:
                yield raw
            log_event(session, SEEN, None, uid=uid, validity=validity)
            session.commit()
    finally:
        try:
            box.logout()
        except (imaplib.IMAP4.error, OSError):
            pass


def _body(m: EmailMessage) -> str:
    part = m.get_body(preferencelist=("plain", "html"))
    try:
        text = part.get_content() if part else ""
    except (LookupError, UnicodeError):
        text = ""
    return re.sub(r"<[^<>]{1,2000}>", " ", text)[:20_000]


def own_words(text: str) -> str:
    """What they wrote, without our quoted email below it (that one contains the word "stop")."""
    m = _QUOTED.search(text)
    return (text[:m.start()] if m else text).strip()[:3000]


def classify(m: EmailMessage) -> str:
    """bounce, blocked, later, complaint, auto, stop, positive or reply."""
    kind = m.get_content_type()
    report = str(m.get_param("report-type") or "").lower()
    sender = str(m.get("From", "")).lower()
    if report == "feedback-report":
        return "complaint"
    if report == "delivery-status" or "mailer-daemon@" in sender or "postmaster@" in sender:
        text = m.as_string()[:MAX_BYTES]
        code = re.search(r"^Status:\s*([245])\.(\d+)\.(\d+)", text, re.M | re.I) or re.search(r"\b([45])\.(\d+)\.(\d+)\b", text)
        if not code or code.group(1) == "4":
            return "later"
        if code.group(1) == "2":
            return "auto"
        return "blocked" if code.group(2) == "7" else "bounce"
    subject = str(m.get("Subject", ""))
    if str(m.get("Auto-Submitted", "no")).lower() != "no" or m.get("X-Autoreply") or _AUTO_SUBJECT.search(subject):
        return "auto"
    if kind.startswith("multipart/report"):
        return "auto"
    words = own_words(_body(m))
    if _COMPLAINT.search(words):
        return "complaint"
    if _STOP.search(words) or re.fullmatch(r"\s*(stop|unsubscribe)\s*", subject, re.I):
        return "stop"
    return "positive" if _POSITIVE.search(words) else "reply"


def _match(session: Session, m: EmailMessage, settings: Settings) -> Optional[Email]:
    """The outreach email this belongs to: by our Message-ID anywhere in it, else by the sender's address."""
    domain = re.escape(settings.mail_user.partition("@")[2])
    tokens = re.findall(rf"\b([0-9a-f]{{24}})@{domain}", m.as_string()[:MAX_BYTES])
    if tokens:
        row = session.scalar(select(Email).where(Email.token.in_(tokens)))
        if row:
            return row
    sender = (re.search(r"[\w.+%-]+@[\w.-]+", str(m.get("From", ""))) or [""])[0].lower()
    return session.scalar(select(Email).where(Email.to_addr == sender).order_by(Email.id.desc())) if sender else None


def _is_test_answer(session: Session, m: EmailMessage, settings: Settings) -> bool:
    sender = str(m.get("From", "")).lower()
    if not settings.mail_test_to or settings.mail_test_to.lower() not in sender:
        return False
    tokens = [(e.data or {}).get("token") for e in session.scalars(select(Event).where(Event.kind == TEST_SENT))]
    refs = f"{m.get('In-Reply-To', '')} {m.get('References', '')}"
    return any(t and t in refs for t in tokens) and bool(re.match(r"\s*ok\b", own_words(_body(m)), re.I))


def apply(session: Session, settings: Settings, raw: bytes) -> Optional[str]:
    """Record one message. Returns what it was, or None when it is not ours."""
    m = email.message_from_bytes(raw, policy=email.policy.default)
    if _is_test_answer(session, m, settings):
        log_event(session, TEST_OK, None, **{"from": settings.mail_user})
        return "test confirmed"
    row = _match(session, m, settings)
    if row is None:
        return None
    what = classify(m)
    if what in ("later", "auto"):
        return what
    row.outcome = what
    if what in ("complaint", "blocked"):  # at once, also when the email went out before an earlier pause
        pause(session, "somebody complained" if what == "complaint" else "a mail server blocked us")
    b = session.get(Business, row.business_id)
    if what == "bounce":
        row.status = "bounced"
        suppress(session, row.to_addr, "bounce")
    elif what == "blocked":
        row.status = "bounced"
    else:
        row.replied_at = utcnow()
        if what in ("stop", "complaint"):
            opt_out(session, b, row, what)
        elif b.status != st.DO_NOT_CONTACT:
            b.status = st.REPLIED
    log_event(session, f"mail.{what}", row.business_id)
    return what


def opt_out(session: Session, b: Optional[Business], row: Email, why: str) -> None:
    """Never write to them again, on any channel."""
    row.outcome = why
    suppress(session, row.to_addr, why)
    if b is not None:
        b.status = st.DO_NOT_CONTACT


def read_inbox(session: Session, settings: Settings, messages: Optional[Iterable[bytes]] = None) -> Counter[str]:
    seen: Counter[str] = Counter()
    for raw in messages if messages is not None else fetch(settings, session):
        what = apply(session, settings, raw)
        if what:
            seen[what] += 1
        session.commit()
    return seen


def read_marks(session: Session, settings: Settings, s3: Any) -> int:
    """Stop links pressed and demos opened since the last run (stored by the Worker). Returns the number of stops."""
    stops = 0
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=settings.r2_bucket, Prefix="stops/"):
        for obj in page.get("Contents", []):
            row = session.scalar(select(Email).where(Email.token == obj["Key"].partition("/")[2]))
            if row:
                opt_out(session, session.get(Business, row.business_id), row, "stop")
                log_event(session, "mail.stop", row.business_id)
                stops += 1
            session.commit()
            s3.delete_object(Bucket=settings.r2_bucket, Key=obj["Key"])  # only after the commit
    views = {o["Key"].partition("/")[2]: o["LastModified"]
             for page in s3.get_paginator("list_objects_v2").paginate(Bucket=settings.r2_bucket, Prefix="views/")
             for o in page.get("Contents", [])}
    for row, slug in session.execute(select(Email, Site.slug).join(Site, Site.business_id == Email.business_id)
                                     .where(Email.clicked_at.is_(None), Email.sent_at.is_not(None))).all():
        seen, sent = views.get(slug), row.sent_at
        if seen and seen.replace(tzinfo=None) > sent.replace(tzinfo=None):
            row.clicked_at = seen
    session.commit()
    return stops
