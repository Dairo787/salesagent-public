"""The daily email report: a private page next to the DM list, so names never reach the public job log."""

from __future__ import annotations

import html
from collections import Counter
from datetime import datetime, timedelta
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from salesagent.core import status as st
from salesagent.core.config import Settings
from salesagent.core.models import Business, Email, Event, Site
from salesagent.outreach.mail import FINAL, MOST, PLAN, SHORT, allowance, aware, conf, due, first_text, paused, reasons
from salesagent.outreach.prospects import SCREENED
from salesagent.outreach.queue import queue_key, queue_url
from salesagent.sitegen.leads import clean_name

PREVIEWS = 5

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex"><title>Email report</title>
<style>
body{{margin:0;background:#f6f2ec;color:#1d1a17;font:16px/1.45 system-ui,sans-serif}}
main{{max-width:40rem;margin:0 auto;padding:1rem}} h1{{font:600 1.5rem Georgia,serif;margin:.5rem 0}}
section{{background:#fff;border-radius:12px;padding:1rem;margin:1rem 0}} h2{{font-size:1.05rem;margin:0 0 .5rem}}
table{{width:100%;border-collapse:collapse}} td,th{{text-align:right;padding:.3rem 0;border-top:1px solid #eee}}
td+td,th+th{{padding-left:.9rem;white-space:nowrap}} td:first-child,th:first-child{{text-align:left}} ul{{margin:0;padding-left:1.1rem}} li{{margin:.3rem 0}}
.stop{{color:#a33}} .ok{{color:#2c6e3f}} pre{{white-space:pre-wrap;overflow-wrap:anywhere;font:inherit;font-size:.9rem;margin:.5rem 0}}
summary{{cursor:pointer;padding:.4rem 0}} a{{color:inherit}}
.big{{width:100%;padding:.9rem;border-radius:8px;border:1px solid #1d1a17;background:#1d1a17;color:#fff;font:inherit}}
.big:disabled{{opacity:.5}} #late{{background:#a33;color:#fff}}
</style></head><body><main data-made="{made}" data-paused="{paused}">
<h1>Email report · {date}</h1>
<p><a href="./">Back to the DM list</a></p>
<section id="late" hidden><h2>The system has not run since {date}</h2>
<p>It should run every day. Open GitHub &gt; Actions &gt; mail: press "Enable workflow" if it says disabled, or open the red run to see why it failed.</p></section>
<section><h2 id="state"></h2><p id="note"></p><button class="big" id="press"></button></section>
{sections}
</main>
<script>
const main = document.querySelector("main"), made = Date.parse(main.dataset.made), press = document.querySelector("#press");
document.querySelector("#late").hidden = Date.now() - made < {late} * 36e5;
let paused = main.dataset.paused === "yes";
function show(note) {{
  document.querySelector("#state").textContent = paused ? "Paused" : "Not paused";
  document.querySelector("#note").textContent = note;
  press.textContent = paused ? "Resume" : "Pause";
}}
const told = (b) => paused ? "Pressed " + new Date(b.at).toLocaleString() + ". Nothing is sent from now on; an email already on its way still arrives."
  : "Pressed " + new Date(b.at).toLocaleString() + ". The next run sends again if nothing else is open below, starting at the lowest daily number.";
show(paused ? "Nothing is sent." : "Pause stops all sending, also in the middle of a run.");
fetch("mail-button.json", {{cache: "no-store"}}).then((r) => r.ok ? r.json() : null).then((b) => {{
  if (b && Date.parse(b.at) > made) {{ paused = b.action === "pause"; show(told(b)); }}  // pressed after this report was made
}}).catch(() => {{}});
press.addEventListener("click", async () => {{
  press.disabled = true;
  const r = await fetch("mail", {{method: "POST", headers: {{"content-type": "application/json"}},
    body: JSON.stringify({{action: paused ? "resume" : "pause"}})}}).catch(() => null);
  press.disabled = false;
  if (!r || !r.ok) return alert("Not saved. Check your connection and tap again.");
  const b = await r.json(); paused = b.action === "pause"; show(told(b));
}});
</script></body></html>
"""
LATE_HOURS = 36  # one daily run missed, with room for GitHub's delays


def _section(title: str, body: str) -> str:
    return f"<section><h2>{html.escape(title)}</h2>{body}</section>"


def _list(rows: list[str], cls: str = "") -> str:
    return f'<ul class="{cls}">' + "".join(f"<li>{r}</li>" for r in rows) + "</ul>"


def numbers(session: Session, since: Optional[datetime]) -> dict[str, int]:
    """The day's or week's figures, or everything when `since` is None."""
    def events(kind: str) -> int:
        q = select(func.count(Event.id)).where(Event.kind == kind)
        return session.scalar(q.where(Event.ts >= since) if since else q) or 0

    def mails(*where: Any, at: Any = Email.sent_at) -> int:
        q = select(func.count(Email.id)).where(*where)
        return session.scalar(q.where(at >= since) if since else q) or 0

    screened: Counter[str] = Counter()
    q = select(Event).where(Event.kind == SCREENED)
    for ev in session.scalars(q.where(Event.ts >= since) if since else q):
        screened.update((ev.data or {}).get("counts") or {})
    return {
        "Businesses checked": sum(screened.values()) - screened["already known"],
        "Qualified (UK company, business mailbox, website that needs work)": events("mail.ready"),
        "Emails sent": mails(Email.status.in_(FINAL)),
        "of these follow-ups": mails(Email.status.in_(FINAL), Email.kind == "followup"),
        "Bounced or refused": mails(Email.status == "bounced"),
        "Replies": mails(Email.replied_at.is_not(None), at=Email.replied_at),
        "Replies that look positive": mails(Email.outcome == "positive", at=Email.replied_at),
        "Asked to stop": events("mail.stop") + events("mail.complaint"),
        "Demos opened (can include security scanners)": mails(Email.clicked_at.is_not(None), at=Email.clicked_at),
    }


def left_out(session: Session, since: datetime) -> Counter[str]:
    c: Counter[str] = Counter()
    for ev in session.scalars(select(Event).where(Event.kind == SCREENED, Event.ts >= since)):
        c.update((ev.data or {}).get("counts") or {})
    c.pop("fit", None)
    return c


def problems(session: Session) -> list[str]:
    out = []
    for e, b in session.execute(select(Email, Business).join(Business, Business.id == Email.business_id)
                                .where(Email.status.in_(("sending", "failed")))).all():
        what = ("may or may not have gone out: check the Sent folder" if e.status == "sending"
                else "could not be delivered after 3 tries")
        out.append(f"{html.escape(clean_name(b.name))}: {what}")
    return out


def render(session: Session, settings: Settings, blocked: list[str], notes: list[str], now: datetime) -> str:
    day, week = numbers(session, now - timedelta(hours=24)), numbers(session, now - timedelta(days=7))
    total = numbers(session, None)
    done = total["Emails sent"]
    bad = total["Bounced or refused"]
    parts = []
    if blocked:
        parts.append(_section("Not sending", _list([html.escape(x) for x in blocked], "stop")))
    else:
        parts.append(_section("Sending", f'<p class="ok">When this report was made: active, {allowance(session, now)} more can go out that day.</p>'))

    replies = session.execute(select(Email, Business, Site.slug).join(Business, Business.id == Email.business_id)
                              .outerjoin(Site, (Site.business_id == Business.id) & (Site.status == "published"))
                              .where(Email.outcome.in_(("positive", "reply")),
                                     Email.replied_at >= now - timedelta(days=14)).order_by(Email.replied_at.desc())).all()
    if replies:
        base = settings.site_base_url.rstrip("/")
        parts.append(_section("Answer these", _list([
            f'{html.escape(clean_name(b.name))} ({html.escape(e.to_addr)}), {aware(e.replied_at):%d %b}'
            f'{" · looks positive" if e.outcome == "positive" else ""}'
            f'{f" · <a href={chr(34)}{base}/{slug}/{chr(34)}>their demo</a>" if slug else ""}' for e, b, slug in replies])))

    rows = "".join(f"<tr><td>{html.escape(k)}</td><td>{day[k]}</td><td>{week[k]}</td><td>{total[k]}</td></tr>" for k in day)
    parts.append(_section("Numbers", f"<table><tr><th></th><th>24 h</th><th>7 days</th><th>All</th></tr>{rows}</table>"))

    waiting = session.scalar(select(func.count(Email.id)).join(Business, Business.id == Email.business_id).where(
        Email.kind == "first", Email.status == "sent", Email.outcome.is_(None), Business.status == st.EMAILED,
        Business.id.not_in(select(Email.business_id).where(Email.kind == "followup")))) or 0
    ready = session.scalar(select(func.count(Business.id)).where(Business.status == st.EMAIL_READY)) or 0
    stage = next((n for limit, n in PLAN if done < limit), MOST)
    parts.append(_section("Health", _list([
        f"Plan: up to {min(stage, int(conf().get('max_per_day', MOST)))} emails a day at this stage",
        f"{bad} of {done} emails bounced or were refused" if done else "Nothing sent yet",
        f"Follow-ups waiting for their day: {waiting}", f"Businesses ready for a first email: {ready}",
        "Paused: " + html.escape(paused(session) or "") if paused(session) is not None else "Not paused",
    ])))
    if trouble := problems(session) + [html.escape(n) for n in notes]:
        parts.append(_section("Needs attention", _list(trouble, "stop")))
    why_now = Counter(k for b in session.scalars(select(Business).where(Business.status.in_((st.EMAIL_READY, st.EMAILED))))
                      for k in reasons(b))
    if why_now:
        parts.append(_section("What we saw on their websites", _list([f"{SHORT[k]}: {n}" for k, n in why_now.most_common()])))
    if out := left_out(session, now - timedelta(days=7)):
        parts.append(_section("Left out in the last 7 days", _list([f"{html.escape(k)}: {n}" for k, n in out.most_common()])))

    previews = []
    for job in due(session, now):
        if job.kind == "first" and len(previews) < PREVIEWS:
            subject, body = first_text(job.business, job.address, "(link to their demo)", "0" * 24, settings)
            why = ", ".join(SHORT[k] for k in reasons(job.business))
            previews.append(f"<details><summary>{html.escape(subject)} · {html.escape(job.address)}<br><small>{html.escape(why)}"
                            f"</small></summary>"
                            f"<pre>{html.escape(body)}</pre></details>")
    if previews:
        parts.append(_section("Next emails", "".join(previews)))
    return PAGE.format(date=f"{now:%Y-%m-%d %H:%M} UTC", made=f"{now:%Y-%m-%dT%H:%M:%SZ}", late=LATE_HOURS,
                       paused="yes" if paused(session) is not None else "no", sections="\n".join(parts))


def publish_report(settings: Settings, s3: Any, page: str) -> str:
    s3.put_object(Bucket=settings.r2_bucket, Key=f"queue/{queue_key(settings)}/email.html", Body=page.encode(),
                  ContentType="text/html; charset=utf-8", CacheControl="no-store")
    return queue_url(settings) + "email.html"
