"""The morning DM list: a private page on the demo domain with today's DMs and follow-ups.

The page lives at /queue/<key>/ in the R2 bucket. The key is derived from the R2 secret, so nobody can guess it
and there is no extra secret to set up. Buttons on the page ("Sent", "Replied", "Skip") make the Worker store a
small marker file next to the page; `sync_marks` reads those markers into lead statuses on the next run.
"""

from __future__ import annotations

import hashlib
import hmac
import html
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from salesagent.core import status as st
from salesagent.core.config import Settings, load_config
from salesagent.core.events import log_event
from salesagent.core.models import Business, Event, Site, utcnow
from salesagent.discovery.store import set_fact
from salesagent.outreach.dm import booking_offer, first_dm, follow_up, lead_lang, prices_for
from salesagent.sitegen.compose import STOCK
from salesagent.sitegen.leads import clean_name

LANGS = ("da", "en")
SENT = "outreach.sent"
FOLLOWED_UP = "outreach.followed_up"
# marker kind -> (statuses it applies to, new status, event)
MARKS = {
    "dm": ({st.SITE_BUILT}, st.CONTACTED, SENT),
    "followup": ({st.CONTACTED}, st.FOLLOWED_UP, FOLLOWED_UP),
    "replied": ({st.SITE_BUILT, st.CONTACTED, st.FOLLOWED_UP}, st.REPLIED, "outreach.replied"),
    "skip": ({st.SITE_BUILT}, st.REJECTED, "outreach.skipped"),
    # they said yes to their own photos: rebuilt with them on the next run, then listed with a "here it is" DM
    "photos": ({st.SITE_BUILT, st.CONTACTED, st.FOLLOWED_UP, st.REPLIED}, st.QUALIFIED, "outreach.photos_ok"),
}


def queue_key(settings: Settings) -> Optional[str]:
    if not settings.r2_secret_access_key:
        return None
    return hmac.new(settings.r2_secret_access_key.encode(), b"salonside-dm-list", hashlib.sha256).hexdigest()[:24]


def queue_url(settings: Settings) -> str:
    return f"{settings.site_base_url.rstrip('/')}/queue/{queue_key(settings)}/"


@dataclass
class Item:
    handle: str
    name: str
    kind: str  # dm | followup
    url: str
    text: str
    angle: str
    warnings: list[str]
    requested: bool = False  # asked for a demo on the form
    texts: dict[str, str] = field(default_factory=dict)  # the same message in each language: da, en
    photos_ok: bool = False  # said yes to their own photos: this is the version with them


def _site(session: Session, b: Business) -> Optional[Site]:
    site = session.scalar(select(Site).where(Site.business_id == b.id).order_by(Site.version.desc()))
    return site if site and site.status == "published" else None


def asked(b: Business) -> bool:
    """They asked for something: a demo on the form, or their own photos in it. Built first, listed first."""
    return b.fact("demo_request", "form") is not None or b.fact("photo_ok") is not None


def waiting_requests(session: Session, now: Optional[datetime] = None) -> list[str]:
    """Form requests from the last week that have no demo yet, so none is forgotten."""
    since = (now or utcnow()) - timedelta(days=7)
    rows = session.execute(select(Business, func.max(Event.ts)).join(Event, Event.business_id == Business.id)
                           .where(Event.kind == "demo.requested").group_by(Business.id)).all()
    notes = []
    for b, ts in rows:
        if ts.tzinfo is None:  # SQLite drops the time zone
            ts = ts.replace(tzinfo=since.tzinfo)
        if ts < since or b.status in (st.SITE_BUILT, st.CONTACTED, st.FOLLOWED_UP, st.REPLIED, st.DO_NOT_CONTACT):
            continue
        email = (b.fact("demo_request", "form") or {}).get("email")
        if b.status in (st.NOT_ON_INSTAGRAM, st.NEEDS_HANDLE):
            why = "we couldn't read this Instagram (private or personal account?): write to them yourself"
        else:
            why = "demo is being made, it shows up here when it's ready"
        notes.append(f"@{b.ig_username or b.name}{f' ({email})' if email else ''}: {why}")
    return notes


def select_items(session: Session, settings: Settings, now: Optional[datetime] = None) -> list[Item]:
    cfg = load_config("settings").get("outreach", {})
    now = now or utcnow()
    base = settings.site_base_url.rstrip("/")
    items: list[Item] = []
    new = session.scalars(select(Business).where(Business.status == st.SITE_BUILT)
                          .order_by(Business.score.desc().nulls_last(), Business.id))
    for b in sorted(new, key=lambda b: not asked(b)):  # requests first, the rest by score; unsent ones roll over
        site = _site(session, b)
        if site and prices_for(b, cfg):  # no price, no DM
            url = f"{base}/{site.slug}/"
            m = first_dm(b, url, cfg)
            warn = [n for n in site.notes or [] if "check the demo" in n]
            texts = {lang: first_dm(b, url, cfg, lang).text for lang in LANGS}
            items.append(Item(b.ig_username or "", clean_name(b.name), "dm", url, m.text, m.angle, warn,
                              b.fact("demo_request", "form") is not None, texts, b.fact("photo_ok") is not None))

    due = now - timedelta(days=int(cfg.get("followup_days", 4)))
    last_sent = (select(Event.business_id, func.max(Event.ts).label("ts")).where(Event.kind == SENT)
                 .group_by(Event.business_id).subquery())
    contacted = (select(Business, last_sent.c.ts).join(last_sent, last_sent.c.business_id == Business.id)
                 .where(Business.status == st.CONTACTED).order_by(last_sent.c.ts))
    for b, sent in session.execute(contacted):
        if sent.tzinfo is None:  # SQLite drops the time zone
            sent = sent.replace(tzinfo=now.tzinfo)
        site = _site(session, b)
        if sent <= due and site:  # demo gone: a follow-up would point to a dead link
            url = f"{base}/{site.slug}/"
            items.append(Item(b.ig_username or "", clean_name(b.name), "followup", url, follow_up(b, url),
                              f"DM sent {sent.date().isoformat()}, no answer yet", [], False,
                              {lang: follow_up(b, url, lang) for lang in LANGS}))
    return items


def sync_marks(session: Session, settings: Settings, s3: Any) -> int:
    """Apply the buttons pressed on the DM list since the last run, then delete their marker files."""
    prefix = f"queue/{queue_key(settings)}/sent/"
    done = 0
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=settings.r2_bucket, Prefix=prefix):
        for obj in page.get("Contents", []):
            handle, _, kind = obj["Key"][len(prefix):].partition("/")
            b = session.scalar(select(Business).where(Business.ig_username == handle))
            if b and kind in MARKS and b.status in MARKS[kind][0]:
                b.status = MARKS[kind][1]
                ev = log_event(session, MARKS[kind][2], b.id)
                ev.ts = obj["LastModified"]  # when the button was pressed, so follow-ups count from the real send
                if kind == "photos":
                    set_fact(session, b, "photo_ok", True, "manual", None)
                if kind == "skip":
                    b.disqualifiers = [*(b.disqualifiers or []), "skipped on the DM list"]
                done += 1
            s3.delete_object(Bucket=settings.r2_bucket, Key=obj["Key"])
            session.commit()
    return done


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex"><title>DM list</title>
<link rel="apple-touch-icon" href="icon.png"><meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-title" content="DM list"><meta name="theme-color" content="#f6f2ec">
<style>
body{{margin:0;background:#f6f2ec;color:#1d1a17;font:16px/1.45 system-ui,sans-serif}}
main{{max-width:40rem;margin:0 auto;padding:1rem}}
h1{{font:600 1.5rem Georgia,serif;margin:.5rem 0}}
article{{background:#fff;border-radius:12px;padding:1rem;margin:1rem 0;box-shadow:0 1px 3px #0001}}
article.done{{opacity:.35}} article.done .row{{display:none}}
h2{{font-size:1.1rem;margin:0}} .tag{{font-size:.75rem;background:#1d1a17;color:#fff;border-radius:99px;
padding:.1rem .5rem;margin-left:.4rem;vertical-align:middle}} .why{{color:#6b625a;margin:.2rem 0 .6rem}}
.warn{{color:#a33;margin:.2rem 0}} a{{color:inherit}}
details{{margin:2rem 0}} summary{{font-weight:600;cursor:pointer}} details li{{margin:.4rem 0}}
details small{{color:#6b625a}}
.yes{{display:block;margin:.3rem 0;padding:.4rem .8rem;border-radius:8px;border:1px solid #1d1a17;background:#fff;
font:inherit;font-size:.85rem}}
.offer{{margin:.3rem 0 .8rem}} .offer summary{{font-weight:400;font-size:.9rem}} .offer textarea{{height:9rem}}
textarea{{width:100%;box-sizing:border-box;font:inherit;font-size:.9rem;border:1px solid #ddd;border-radius:8px;
padding:.5rem;height:12rem}}
.row{{display:flex;gap:.5rem;margin-top:.6rem;flex-wrap:wrap}}
.row a,.row button{{flex:1;min-width:6rem;padding:.75rem;border-radius:8px;border:1px solid #1d1a17;
background:#fff;font:inherit;text-align:center;text-decoration:none}}
.row .go{{background:#1d1a17;color:#fff}}
.langs{{display:flex;gap:.4rem;margin:.2rem 0 .5rem}}
.langs button{{padding:.35rem .9rem;border-radius:99px;border:1px solid #1d1a17;background:#fff;font:inherit;
font-size:.85rem}} .langs .on{{background:#1d1a17;color:#fff}}
</style></head><body><main>
<h1>DM list · {date}</h1>
<p>{summary} Tap <b>Copy + open DM</b>, paste, send, then tap <b>Sent</b>.</p>
<p><a href="email.html">Email report</a></p>
{cards}
{demos}
</main>
<script>
for (const box of document.querySelectorAll(".offer")) {{
  const text = box.querySelector("textarea");
  for (const l of box.querySelectorAll(".langs button")) l.addEventListener("click", () => {{
    text.value = text.dataset[l.dataset.lang];
    for (const o of box.querySelectorAll(".langs button")) o.classList.toggle("on", o === l);
  }});
  box.querySelector(".copy").addEventListener("click", () => {{
    navigator.clipboard.writeText(text.value).catch(() => {{ text.select(); document.execCommand("copy"); }});
  }});
}}
for (const b of document.querySelectorAll("button.yes")) b.addEventListener("click", async () => {{
  b.disabled = true;
  const r = await fetch("sent", {{method: "POST", headers: {{"content-type": "application/json"}},
    body: JSON.stringify({{handle: b.dataset.handle, kind: "photos"}})}}).catch(() => null);
  if (!r || !r.ok) {{ b.disabled = false; return alert("Not saved. Check your connection and tap again."); }}
  b.textContent = "Saved: the version with their photos is on tomorrow's list";
}});
const done = JSON.parse(localStorage.getItem("done") || "{{}}");
for (const a of document.querySelectorAll("article")) {{
  const id = a.dataset.handle + "/" + a.dataset.kind, text = a.querySelector("textarea");
  if (done[id]) a.classList.add("done");
  for (const l of a.querySelectorAll(".langs button")) l.addEventListener("click", () => {{
    text.value = text.dataset[l.dataset.lang];
    for (const o of a.querySelectorAll(".langs button")) o.classList.toggle("on", o === l);
  }});
  a.querySelector(".go").addEventListener("click", () => {{
    navigator.clipboard.writeText(text.value).catch(() => {{ text.select(); document.execCommand("copy"); }});
  }});
  for (const b of a.querySelectorAll("button[data-mark]")) b.addEventListener("click", async () => {{
    b.disabled = true;
    const r = await fetch("sent", {{method: "POST", headers: {{"content-type": "application/json"}},
      body: JSON.stringify({{handle: a.dataset.handle, kind: b.dataset.mark}})}}).catch(() => null);
    b.disabled = false;
    if (!r || !r.ok) return alert("Not saved. Check your connection and tap again.");
    done[id] = b.dataset.mark; localStorage.setItem("done", JSON.stringify(done)); a.classList.add("done");
  }});
}}
</script></body></html>
"""

CARD = """<article data-handle="{handle}" data-kind="{kind}">
<h2>{name}<span class="tag">{tag}</span></h2>
<p class="why"><a href="https://www.instagram.com/{handle}/" target="_blank">@{handle}</a> · {angle}</p>{warnings}
<p><a href="{url}" target="_blank">Open the demo</a></p>{langs}
<textarea readonly{data}>{text}</textarea>
<div class="row"><a class="go" href="https://ig.me/m/{handle}">Copy + open DM</a>{buttons}</div>
</article>"""


STATUS_NAMES = {st.SITE_BUILT: "waiting for DM", st.CONTACTED: "DM sent", st.FOLLOWED_UP: "follow-up sent",
                st.REPLIED: "replied", st.REJECTED: "skipped", st.QUALIFIED: "new version coming",
                st.EMAIL_READY: "waiting for email", st.EMAILED: "email sent", st.DO_NOT_CONTACT: "asked not to be contacted"}


def live_demos(session: Session, settings: Settings) -> list[tuple[str, str, str, dict[str, str], str]]:
    """Every demo online now, newest first: (name, link, what happened with the lead, booking-page reply per
    language, the lead's own language first (empty when the booking page doesn't fit the lead), and the handle
    when the demo is still without their photos and they haven't said yes yet)."""
    base = settings.site_base_url.rstrip("/")
    newest = (select(Site.business_id, func.max(Site.version).label("v")).group_by(Site.business_id).subquery())
    rows = session.execute(select(Business, Site).join(Site, Site.business_id == Business.id)
                           .join(newest, (newest.c.business_id == Site.business_id) & (newest.c.v == Site.version))
                           .where(Site.status == "published").order_by(Site.id.desc())).all()
    cfg = load_config("settings").get("outreach", {})
    out = []
    for b, site in rows:
        first = lead_lang(b)
        offer = {lang: text for lang in sorted(LANGS, key=lambda x: x != first)
                 if (text := booking_offer(b, cfg, lang))}
        photo_free = not any(i.get("src") and i.get("source") != STOCK for i in (site.spec or {}).get("images", []))
        ask = b.ig_username or "" if photo_free and b.status != st.QUALIFIED else ""
        out.append((clean_name(b.name), f"{base}/{site.slug}/", STATUS_NAMES.get(b.status, b.status), offer, ask))
    return out


def render(items: list[Item], today: str, notes: Optional[list[str]] = None,
           demos: Optional[list[tuple[str, str, str, dict[str, str], str]]] = None) -> str:
    names = {"da": "Dansk", "en": "English"}
    cards = []
    for it in items:
        buttons = ('<button data-mark="dm">Sent</button><button data-mark="skip">Skip</button>' if it.kind == "dm"
                   else '<button data-mark="followup">Sent</button><button data-mark="replied">They replied</button>')
        e = {k: html.escape(v) for k, v in
             {"handle": it.handle, "name": it.name, "angle": it.angle, "url": it.url, "text": it.text}.items()}
        warnings = "".join(f'\n<p class="warn">{html.escape(w)}</p>' for w in it.warnings)
        langs = "".join(f'<button type="button" data-lang="{k}"{" class=on" if v == it.text else ""}>{names[k]}</button>'
                        for k, v in it.texts.items())
        langs = f'\n<div class="langs">{langs}</div>' if langs else ""
        data = "".join(f' data-{k}="{html.escape(v)}"' for k, v in it.texts.items())
        tag = ("asked for a demo" if it.requested else "with their photos" if it.photos_ok
               else "new" if it.kind == "dm" else "follow-up")
        cards.append(CARD.format(**e, kind=it.kind, tag=tag,
                                 warnings=warnings, buttons=buttons, langs=langs, data=data))
    n_new = sum(it.kind == "dm" for it in items)
    summary = (f"{n_new} new, {len(items) - n_new} follow-ups." if items
               else "Nothing to send today.")
    if notes:
        summary += "</p><p><b>Demo requests without a demo yet:</b><br>" + "<br>".join(html.escape(n) for n in notes)
    def offer_box(offer: dict[str, str]) -> str:
        if not offer:
            return ""
        first = next(iter(offer.values()))
        langs = "".join(f'<button type="button" data-lang="{k}"{" class=on" if v == first else ""}>{names[k]}</button>'
                        for k, v in offer.items())
        data = "".join(f' data-{k}="{html.escape(v)}"' for k, v in offer.items())
        return (f'<details class="offer"><summary>Too expensive? Offer the booking page only</summary>'
                f'<div class="langs">{langs}</div><textarea readonly{data}>{html.escape(first)}</textarea>'
                f'<div class="row"><button class="copy" type="button">Copy</button></div></details>')

    def photos_button(handle: str) -> str:
        return (f'<button class="yes" type="button" data-mark="photos" data-handle="{html.escape(handle)}">'
                f'They want their own photos</button>' if handle else "")

    rows = "".join(f'<li><a href="{html.escape(u)}" target="_blank">{html.escape(n)}</a> <small>{html.escape(w)}</small>'
                   f'{photos_button(h)}{offer_box(o)}</li>' for n, u, w, o, h in demos or [])
    demo_list = f"<details><summary>All live demos ({len(demos)})</summary><ul>{rows}</ul></details>" if demos else ""
    return PAGE.format(date=today, summary=summary, cards="\n".join(cards), demos=demo_list)


def icon_png() -> bytes:
    """Home-screen icon for the list: a serif S on the company page's dark colour."""
    from io import BytesIO

    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (180, 180), "#1d1a17")
    ImageDraw.Draw(img).text((90, 92), "S", fill="#f6f2ec", anchor="mm", font=ImageFont.load_default(size=120))
    out = BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


def publish_queue(settings: Settings, s3: Any, items: list[Item], today: str,
                  notes: Optional[list[str]] = None, demos: Optional[list[tuple[str, str, str]]] = None) -> None:
    s3.put_object(Bucket=settings.r2_bucket, Key=f"queue/{queue_key(settings)}/index.html",
                  Body=render(items, today, notes, demos).encode(), ContentType="text/html; charset=utf-8",
                  CacheControl="no-store")  # changes every morning and after taps
    s3.put_object(Bucket=settings.r2_bucket, Key=f"queue/{queue_key(settings)}/icon.png", Body=icon_png(),
                  ContentType="image/png", CacheControl="max-age=86400")

