"""Command line: `uv run salesagent --help`."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any, Optional

import typer
from rich.console import Console
from rich.table import Table
from sqlalchemy import func, select

from salesagent.core import status as st
from salesagent.core.config import find_location, get_settings, load_config
from salesagent.core.db import session_scope, upgrade_db
from salesagent.core.events import count_events_this_month, log_event
from salesagent.core.models import Business, Event, utcnow
from salesagent.discovery.base import SearchArea
from salesagent.discovery.sources.manual import candidate_from_handle, candidates_from_csv
from salesagent.discovery.store import upsert_candidate
from salesagent.enrich.instagram import AuthError
from salesagent import pipeline as pl

app = typer.Typer(help="Website sales agent: find, enrich and score leads.", no_args_is_help=True,
                  pretty_exceptions_enable=False)  # rich tracebacks print local variables: the job log is public
console = Console()


def _area(city: str, country: Optional[str], language: Optional[str]) -> SearchArea:
    loc = find_location(city) or {}
    country = country or loc.get("country")
    if not country:
        raise typer.BadParameter(f"{city} is not in config/settings.yaml: pass --country")
    return SearchArea(city=loc.get("city", city), country=country.upper(), language=language or loc.get("language", "en"))


def _check_category(category: str) -> None:
    cats = load_config("settings").get("categories", {})
    if category not in cats:
        raise typer.BadParameter(f"Unknown category '{category}'. Options: {', '.join(cats)}")


@app.command("db-upgrade")
def db_upgrade() -> None:
    """Create or update database tables."""
    upgrade_db()
    console.print("[green]Database is up to date.[/green]")


@app.command()
def discover(
    category: str = typer.Option(..., help="nails, hair, barber, lashes_brows, beauty"),
    city: str = typer.Option(...),
    country: Optional[str] = typer.Option(None, help="2-letter code, if city is not in settings"),
    language: Optional[str] = typer.Option(None),
    source: list[str] = typer.Option(["osm", "google_places"], help="osm and/or google_places"),
    limit: int = typer.Option(60, help="max results per source"),
) -> None:
    """Find businesses of one category in one city."""
    _check_category(category)
    settings = get_settings()
    area = _area(city, country, language)
    with pl.make_http(settings) as http, session_scope() as s:
        res = pl.discover(s, pl.build_sources(s, settings, http, source), category, area, limit)
    console.print(f"Found {res.found}: {res.created} new, {res.merged} already known.")
    for e in res.errors:
        console.print(f"[yellow]! {e}[/yellow]")


@app.command("add")
def add_handle(
    handle: str,
    category: Optional[str] = typer.Option(None),
    city: Optional[str] = typer.Option(None),
    name: Optional[str] = typer.Option(None),
) -> None:
    """Add one Instagram account by username or URL."""
    cand = candidate_from_handle(handle, name=name, category=category, city=city)
    if not cand:
        raise typer.BadParameter(f"Not a valid Instagram username: {handle}")
    with session_scope() as s:
        b, created = upsert_candidate(s, cand)
        console.print(f"{'Added' if created else 'Already known'}: #{b.id} @{b.ig_username}")


@app.command("import-csv")
def import_csv(path: Path) -> None:
    """Import Instagram accounts from CSV (columns: instagram,name,category,city,country)."""
    created = known = 0
    with session_scope() as s:
        for cand in candidates_from_csv(path):
            _, c = upsert_candidate(s, cand)
            created += c
            known += not c
    console.print(f"Imported: {created} new, {known} already known.")


@app.command()
def enrich(
    limit: int = typer.Option(50),
    guess: Optional[bool] = typer.Option(None, help="guess Instagram usernames for map-only leads"),
) -> None:
    """Fetch Instagram data for discovered businesses."""
    settings = get_settings()
    with pl.make_http(settings) as http, session_scope() as s:
        ig = pl.make_instagram(settings, http)
        if not ig.configured:
            console.print("[yellow]Instagram API not configured (META_ACCESS_TOKEN, META_IG_USER_ID). Skipping.[/yellow]")
            raise typer.Exit(0)
        try:
            res = pl.enrich(s, ig, limit, guess)
        except AuthError as e:
            console.print(f"[red]Instagram token problem: {e}[/red]")
            raise typer.Exit(1)
    console.print(f"Enriched {res.enriched}, not on Instagram {res.not_on_instagram}, needs username {res.needs_handle}.")
    if res.stopped:
        console.print(f"[yellow]{res.stopped}[/yellow]")
    for e in res.errors[:10]:
        console.print(f"[yellow]! {e}[/yellow]")


@app.command()
def qualify(rescore: bool = typer.Option(False, help="also re-score already scored leads")) -> None:
    """Score enriched businesses."""
    with pl.make_http(get_settings()) as http, session_scope() as s:
        res = pl.qualify(s, rescore, http)
    console.print(f"Qualified {res.qualified}, rejected {res.rejected}.")


@app.command()
def run(
    category: str = typer.Option(...),
    city: str = typer.Option(...),
    source: list[str] = typer.Option(["osm", "google_places"]),
    limit: int = typer.Option(60),
    enrich_limit: int = typer.Option(60),
) -> None:
    """Discover, enrich and qualify in one go."""
    _take_requests()
    discover(category=category, city=city, country=None, language=None, source=source, limit=limit)
    _enrich_if_configured(enrich_limit)
    qualify(rescore=False)


def _take_requests() -> None:
    """Demo requests from the form on salonside.dk become leads first, so this run enriches and scores them."""
    from salesagent.outreach.requests import take_requests
    from salesagent.sitegen.publish import make_r2

    settings = get_settings()
    s3 = make_r2(settings)
    if s3 is None:
        console.print("[yellow]R2 not configured: skipping demo requests.[/yellow]")
        return
    with session_scope() as s:
        console.print(f"Demo requests from the form: {take_requests(s, settings, s3)}.")


def _enrich_if_configured(limit: int) -> None:
    settings = get_settings()
    if settings.meta_access_token and settings.meta_ig_user_id:
        enrich(limit=limit, guess=None)
    else:
        console.print("[yellow]Instagram API not configured: skipping enrichment.[/yellow]")


@app.command("run-scheduled")
def run_scheduled() -> None:
    """Daily job (GitHub Actions): a few category x city pairs, then enrich and score."""
    cfg = load_config("settings").get("schedule", {})
    _take_requests()
    for category, loc in pl.scheduled_pairs(date.today(), int(cfg.get("pairs_per_day", 3))):
        console.rule(f"{category} in {loc['city']}")
        discover(category=category, city=loc["city"], country=loc["country"], language=loc.get("language"),
                 source=cfg.get("sources", ["osm", "google_places"]), limit=60)
    _enrich_if_configured(int(cfg.get("enrich_limit", 60)))
    qualify(rescore=False)
    stats()


@app.command()
def leads(
    status: Optional[str] = typer.Option(st.QUALIFIED, help=f"one of: {', '.join(st.ALL)}, or 'all'"),
    min_score: int = typer.Option(0),
    category: Optional[str] = typer.Option(None),
    city: Optional[str] = typer.Option(None),
    limit: int = typer.Option(30),
) -> None:
    """List leads, best first."""
    q = select(Business)
    if status and status != "all":
        q = q.where(Business.status == status)
    if min_score:
        q = q.where(Business.score >= min_score)
    if category:
        q = q.where(Business.category == category)
    if city:
        q = q.where(func.lower(Business.city) == city.lower())
    q = q.order_by(Business.score.desc().nullslast(), Business.id).limit(limit)
    table = Table("id", "score", "status", "name", "instagram", "category", "city", "website")
    with session_scope() as s:
        for b in s.scalars(q):
            table.add_row(str(b.id), str(b.score if b.score is not None else "-"), b.status, b.name[:32],
                          f"@{b.ig_username}" if b.ig_username else "-", b.category or "-", b.city or "-",
                          (b.signals or {}).get("website_kind") or ("-" if not b.website else "website"))
    console.print(table)


@app.command()
def show(business_id: int) -> None:
    """Everything known about one business, with sources."""
    with session_scope() as s:
        b = s.get(Business, business_id)
        if not b:
            raise typer.BadParameter(f"No business #{business_id}")
        console.print(f"[bold]#{b.id} {b.name}[/bold]  status={b.status} score={b.score}")
        console.print(f"Instagram: {'https://instagram.com/' + b.ig_username if b.ig_username else '-'}")
        console.print(f"City: {b.city}, {b.country}   Category: {b.category}   Phone: {b.phone or '-'}")
        for r in b.score_reasons or []:
            console.print(f"  {r}")
        for d in b.disqualifiers or []:
            console.print(f"  [red]x {d}[/red]")
        t = Table("field", "source", "value")
        for f in sorted(b.facts, key=lambda f: (f.field, f.source)):
            if f.field in {"ig_media"}:
                val = f"{len(f.value or [])} posts"
            elif f.field == "ig_profile":
                val = (f.value or {}).get("biography", "")[:80].replace("\n", " ")
            else:
                val = str(f.value)[:80]
            t.add_row(f.field, f.source, val)
        console.print(t)


@app.command("dnc")
def do_not_contact(business_id: int) -> None:
    """Mark a business 'do not contact' (opt-out). It will never be contacted."""
    with session_scope() as s:
        b = s.get(Business, business_id)
        if not b:
            raise typer.BadParameter(f"No business #{business_id}")
        b.status = st.DO_NOT_CONTACT
        log_event(s, "business.do_not_contact", b.id)
    console.print(f"#{business_id} marked do-not-contact.")


@app.command()
def stats() -> None:
    """Counts per status and API usage this month."""
    settings = get_settings()
    with session_scope() as s:
        rows = s.execute(select(Business.status, func.count()).group_by(Business.status)).all()
        google = count_events_this_month(s, pl.GOOGLE_CALL)
        ig = count_events_this_month(s, pl.IG_CALL)
    t = Table("status", "count")
    for status_, n in sorted(rows):
        t.add_row(status_, str(n))
    console.print(t)
    console.print(f"Google Places requests this month: {google} / cap {settings.google_places_monthly_cap}")
    console.print(f"Instagram lookups this month: {ig}")


@app.command("site-build")
def site_build(
    profile: list[Path] = typer.Argument(None, help="profile JSON files; default: all design-system samples"),
    out: Path = typer.Option(Path("out/sites")),
    mode: str = typer.Option("demo", help="demo or live"),
) -> None:
    """Compose and render a site from each business profile."""
    from salesagent.sitegen.compose import DS, compose
    from salesagent.sitegen.render import build
    from salesagent.sitegen.spec import Profile

    t = Table("site", "palette", "type", "shape", "order", "sections")
    for path in profile or sorted((DS / "samples").glob("*.json")):
        spec = compose(Profile.model_validate_json(path.read_text(encoding="utf-8")), mode=mode)
        build(spec, out)
        d = spec.design
        t.add_row(spec.slug, d.palette, d.voice, d.shape, d.arrangement,
                  " ".join(f"{x.type}.{x.variant}" for x in spec.sections))
    console.print(t)
    console.print(f"Written to {out}/<site>/index.html")


@app.command("site-leads")
def site_leads(
    handle: list[str] = typer.Argument(None, help="Instagram handles; default: the best qualified leads without a site"),
    limit: int = typer.Option(5, help="how many leads when no handles are given"),
    out: Path = typer.Option(Path("out/sites"), help="output folder"),
    ai: bool = typer.Option(False, help="paid option: texts and photo review by Claude (needs ANTHROPIC_API_KEY)"),
) -> None:
    """Build demo sites for real leads from their Instagram and Google data."""
    from salesagent.sitegen.content import make_client
    from salesagent.sitegen.leads import build_sites

    settings = get_settings()
    client = make_client(settings.anthropic_api_key) if ai else None
    if ai and client is None:
        console.print("[yellow]No Claude credentials: building without AI texts.[/yellow]")
    with pl.make_http(settings) as http, session_scope() as s:
        results = build_sites(s, settings, http, out, limit=limit, handles=handle or None, ai_client=client)
    table = Table("lead", "site", "AI", "sections", "notes")
    for r in results:
        table.add_row(r.name, r.slug or "[red]failed[/red]", "yes" if r.used_ai else "no",
                      " ".join(r.sections), r.error or "; ".join(r.notes))
    console.print(table)
    if not results:
        console.print("No qualified leads without a site.")


@app.command("site-publish")
def site_publish(
    handle: list[str] = typer.Argument(..., help="Instagram handles whose newest built demo goes online"),
    out: Path = typer.Option(Path("out/sites"), help="folder the sites were built in"),
) -> None:
    """Put demo sites online on the shared demo domain (Cloudflare R2, see worker/README.md)."""
    from salesagent.sitegen.publish import make_r2, publish_sites

    settings = get_settings()
    s3 = make_r2(settings)
    if s3 is None:
        console.print("[red]Set R2_ACCOUNT_ID, R2_ACCESS_KEY_ID and R2_SECRET_ACCESS_KEY in .env first.[/red]")
        raise typer.Exit(1)
    with session_scope() as s:
        results = publish_sites(s, settings, s3, out, handle)
    table = Table("lead", "link", "files")
    for r in results:
        table.add_row(r.handle, r.url or f"[red]{r.error}[/red]", str(r.files or ""))
    console.print(table)


@app.command("site-restyle")
def site_restyle() -> None:
    """Give every online demo with example photos the current design; links, dates and lead status stay."""
    from salesagent.sitegen.live import restyle_demos
    from salesagent.sitegen.publish import make_r2

    settings = get_settings()
    s3 = make_r2(settings)
    if s3 is None:
        console.print("[red]Set the R2 keys in .env first.[/red]")
        raise typer.Exit(1)
    with session_scope() as s:
        console.print(f"Restyled {restyle_demos(s, settings, s3)} demos.")  # no names: job logs are public


@app.command("site-expire")
def site_expire() -> None:
    """Take down demos past their expiry date (DEMO_DAYS after they were built)."""
    from salesagent.sitegen.publish import expire_sites, make_r2

    settings = get_settings()
    s3 = make_r2(settings)
    if s3 is None:
        console.print("R2 keys not set: nothing to expire.")
        return
    with session_scope() as s:
        gone = expire_sites(s, settings, s3)
    console.print(f"Expired {len(gone)} demos.")  # no names: the job log is public


@app.command("site-owner")
def site_owner(
    slug: str = typer.Argument(..., help="the site's slug, e.g. polished-by-nora"),
    email: str = typer.Argument("", help="where the site's booking requests are emailed"),
    lang: str = typer.Option("da", help="language of the booking emails: da or en"),
    remove: bool = typer.Option(False, help="stop the booking emails and delete the stored address"),
) -> None:
    """Change where a live site's booking requests are emailed (site-live sets it the first time)."""
    from salesagent.sitegen.live import LiveError, save_owner
    from salesagent.sitegen.publish import make_r2

    settings = get_settings()
    s3 = make_r2(settings)
    if s3 is None or not settings.site_base_url:
        console.print("[red]Set the R2 keys and SITE_BASE_URL first.[/red]")
        raise typer.Exit(1)
    if remove:
        s3.delete_object(Bucket=settings.r2_bucket, Key=f"owners/{slug}.json")
        console.print(f"Booking emails for {slug} stopped and the address deleted.")
        return
    try:
        save_owner(s3, settings.r2_bucket, slug, email, lang)
    except LiveError as e:
        console.print(f"[red]{e}.[/red]")
        raise typer.Exit(1)
    console.print(f"Saved. {VERIFY_EMAIL}")


VERIFY_EMAIL = ("One step left: in Cloudflare open Email > Email Routing > Destination addresses, add the owner's "
                "address, and ask the owner to click the link in Cloudflare's email. Until then the booking form "
                "shows its error text instead of sending.")


@app.command("site-down")
def site_down(
    handle: str = typer.Argument(..., help="the customer's Instagram handle"),
    yes: bool = typer.Option(False, "--yes", help="don't ask before deleting"),
) -> None:
    """A customer cancelled: take their site offline and delete its photos, owner email and domain mapping."""
    from salesagent.sitegen.live import LiveError, take_down
    from salesagent.sitegen.publish import make_r2

    settings = get_settings()
    s3 = make_r2(settings)
    if s3 is None or not settings.site_base_url:
        console.print("[red]Set the R2 keys and SITE_BASE_URL first.[/red]")
        raise typer.Exit(1)
    if not yes and not typer.confirm(f"Take @{handle.lstrip('@')}'s site offline for good? The files can't be "
                                     "brought back, only rebuilt from Instagram.", default=False):
        raise typer.Exit(1)
    with session_scope() as s:
        try:
            slug, domain = take_down(s, settings, s3, handle)
        except LiveError as e:
            console.print(f"[red]{e}.[/red]")
            raise typer.Exit(1)
    console.print(f"{slug} is offline. Booking emails stopped, owner address deleted.")
    console.print("If you added the owner's address in Cloudflare (Email Routing > Destination addresses), "
                  "delete it there too.")
    if domain:
        console.print(f"Remove the {domain} and www.{domain} lines from routes in worker/wrangler.toml and push, "
                      f"then remove {domain} from Cloudflare if you no longer manage it.")


@app.command("lead-erase")
def lead_erase(
    handle: str = typer.Argument(..., help="Instagram handle of the business that asked to be deleted"),
    yes: bool = typer.Option(False, "--yes", help="don't ask before deleting"),
) -> None:
    """They asked us to delete their data: remove every demo, photo, fact and event, and never contact them again."""
    from salesagent.sitegen.live import LiveError, erase_lead
    from salesagent.sitegen.publish import make_r2

    settings = get_settings()
    s3 = make_r2(settings)
    if s3 is None or not settings.site_base_url:
        console.print("[red]Set the R2 keys and SITE_BASE_URL first.[/red]")
        raise typer.Exit(1)
    if not yes and not typer.confirm(f"Permanently delete everything about @{handle.lstrip('@')}? This can't be "
                                     "undone.", default=False):
        raise typer.Exit(1)
    with session_scope() as s:
        try:
            slugs = erase_lead(s, settings, s3, handle)
        except LiveError as e:
            console.print(f"[red]{e}.[/red]")
            raise typer.Exit(1)
    console.print(f"Erased. Pages removed: {', '.join(slugs) or 'none'}. Kept only the handle as do-not-contact. "
                  "Run outreach-daily or wait for tomorrow's list to drop it from the DM list.")


@app.command("site-live")
def site_live(
    handle: str = typer.Argument(..., help="the customer's Instagram handle"),
    email: str = typer.Argument(..., help="where booking requests are emailed"),
    lang: str = typer.Option("da", help="language of the booking emails: da or en"),
    booking_only: bool = typer.Option(False, "--booking-only", help="sold the booking page alone, not the website"),
    domain: str = typer.Option("", help="the customer's own domain, e.g. polishedbynora.co.uk"),
    barbers: str = typer.Option("", help="barbershops: first names clients can choose, e.g. \"Ali, Sam, Jo\""),
) -> None:
    """A customer paid: publish their demo as the finished site (or the booking page alone), for good."""
    from salesagent.sitegen.live import LiveError, go_live
    from salesagent.sitegen.publish import make_r2

    settings = get_settings()
    s3 = make_r2(settings)
    if s3 is None or not settings.site_base_url:
        console.print("[red]Set the R2 keys and SITE_BASE_URL first.[/red]")
        raise typer.Exit(1)
    with session_scope() as s:
        try:
            url = go_live(s, settings, s3, handle, email, lang, booking_only, domain or None,
                          [n.strip() for n in barbers.split(",") if n.strip()])
        except LiveError as e:
            console.print(f"[red]{e}.[/red]")
            raise typer.Exit(1)
    console.print(f"Live: {url}")
    console.print(VERIFY_EMAIL)
    if domain:
        console.print(f"For {domain}: add it to Cloudflare (Add a domain, Free plan) and switch its nameservers at "
                      f"the registrar. Once Cloudflare shows it as active, add "
                      f'{{ pattern = "{domain}", custom_domain = true }} and the same for www.{domain} to routes '
                      f"in worker/wrangler.toml, and push. Until then it answers on its "
                      f"{settings.site_base_url.rstrip('/')} address.")


@app.command("outreach-daily")
def outreach_daily(out: Path = typer.Option(Path("out/sites"), help="where new demos are built")) -> None:
    """Morning DM list: record the buttons pressed, build demos to fill the list, publish the list."""
    from salesagent.outreach.queue import (asked, live_demos, publish_queue, select_items, sync_marks,
                                           waiting_requests)
    from salesagent.sitegen.leads import build_sites
    from salesagent.sitegen.publish import make_r2, publish_sites

    settings = get_settings()
    s3 = make_r2(settings)
    if s3 is None or not settings.site_base_url:
        console.print("[red]Set the R2 keys and SITE_BASE_URL first.[/red]")
        raise typer.Exit(1)
    per_day = int(load_config("settings").get("outreach", {}).get("per_day", 10))
    with pl.make_http(settings) as http, session_scope() as s:
        marked = sync_marks(s, settings, s3)
        requests = [b.ig_username for b in s.scalars(select(Business).where(Business.status == st.QUALIFIED))
                    if asked(b) and b.ig_username]  # form requests: always built, on top of the daily number
        built = [r for r in build_sites(s, settings, http, out, handles=requests) if r.slug] if requests else []
        # every day, also when yesterday's DMs are still unsent: those stay on the list until sent or expired
        built += [r for r in build_sites(s, settings, http, out, limit=per_day) if r.slug]
        published = publish_sites(s, settings, s3, out, [
            b.ig_username for r in built if (b := s.get(Business, r.business_id)) and b.ig_username])
        items = select_items(s, settings)
        publish_queue(settings, s3, items, date.today().isoformat(), waiting_requests(s), live_demos(s, settings))
    console.print(f"Marks applied: {marked}. New demos online: {sum(bool(p.url) for p in published)}. "
                  f"DM list: {sum(i.kind == 'dm' for i in items)} new, {sum(i.kind == 'followup' for i in items)} "
                  "follow-ups.")  # the list's link is a secret: get it with `salesagent queue-url`


@app.command("queue-url")
def queue_url_cmd() -> None:
    """Print the private link to the morning DM list. Keep it to yourself: anyone with it can see the list."""
    from salesagent.outreach.queue import queue_key, queue_url

    settings = get_settings()
    if not queue_key(settings) or not settings.site_base_url:
        console.print("[red]Set R2_SECRET_ACCESS_KEY and SITE_BASE_URL first.[/red]")
        raise typer.Exit(1)
    console.print(queue_url(settings))

@app.command("mail-daily")
def mail_daily(out: Path = typer.Option(Path("out/sites"), help="where new demos are built")) -> None:
    """Email outreach: read the mailbox, find UK companies, send what the plan allows, write the private report.

    Sends to businesses only when EMAIL_MODE is live and nothing in `mail-status` is open. Safe to run several times a
    day. Prints numbers only: the job log is public.
    """
    from salesagent.outreach import inbox, mail
    from salesagent.outreach.mail_report import publish_report, render
    from salesagent.outreach.prospects import SCREENED, find_prospects
    from salesagent.sitegen.publish import make_r2

    settings = get_settings()
    s3 = make_r2(settings)
    if s3 is None or settings.email_mode == "off":
        console.print("Email outreach is off." if s3 else "[red]Set the R2 keys first.[/red]")
        raise typer.Exit(0 if s3 else 1)
    notes: list[str] = []

    def step(name: str, work: Any) -> Any:
        """One failing part must not stop the rest; it is retried on the next run. Only the error's type is shown."""
        try:
            return work()
        except Exception as e:  # noqa: BLE001
            s.rollback()
            notes.append(f"{name} failed: {type(e).__name__}. It is tried again on the next run.")
            return None

    with pl.make_http(settings) as http, session_scope() as s:
        read = None
        if settings.mail_imap_host and settings.mail_password:
            read = step("Reading the mailbox", lambda: inbox.read_inbox(s, settings))
        marks = step("Reading the stop links", lambda: inbox.read_marks(s, settings, s3))
        button = step("Reading the pause button", lambda: mail.read_button(s, settings, s3) or True)
        now = utcnow()
        mail.check_health(s)
        mail.forget_old(s, now)
        s.commit()
        today = s.scalar(select(func.count(Event.id)).where(Event.kind == SCREENED, Event.ts >= now - timedelta(hours=20)))
        if not today:
            sources = pl.build_sources(s, settings, http, ["osm", "google_places"])
            step("Finding businesses", lambda: find_prospects(s, settings, http, sources, date.today()))
        blocked = mail.blockers(s, http, settings)
        if marks is None or (read is None and settings.mail_imap_host):
            blocked.append("replies and stops could not be read: nothing is sent until they are")
        if button is None:
            blocked.append("the pause button could not be read: nothing is sent until it can")
        sent: dict[str, int] = {}
        if not blocked and mail.office_hours(now):
            sent = step("Sending", lambda: mail.send_batch(s, settings, http, s3, out, now)) or {}
        s.commit()
        step("Reading the pause button", lambda: mail.read_button(s, settings, s3))  # pressed during the run
        publish_report(settings, s3, render(s, settings, blocked, notes, utcnow()))
    console.print(f"Inbox: {dict(read or {})}. Sent: {sent}. Open points before sending: {len(blocked)}.")
    for line in [*blocked, *notes]:
        console.print(f"- {line}")
    if notes:
        raise typer.Exit(1)  # the job turns red, so GitHub tells the owner


@app.command("mail-status")
def mail_status() -> None:
    """What still has to be done before real emails can go out."""
    from salesagent.outreach.mail import allowance, blockers

    settings = get_settings()
    with pl.make_http(settings) as http, session_scope() as s:
        left = blockers(s, http, settings)
        console.print("\n".join(f"- {x}" for x in left) or f"Ready. {allowance(s, utcnow())} emails can go out today.")


@app.command("mail-test")
def mail_test() -> None:
    """Send one test email to the owner's own address (MAIL_TEST_TO). Answer it with OK to confirm it arrived."""
    from salesagent.outreach.mail import send_test

    settings = get_settings()
    if not (settings.mail_test_to and settings.mail_smtp_host and settings.mail_password and settings.mail_sender_name):
        console.print("[red]Set the MAIL_ settings first (docs/EMAIL_OUTREACH.md).[/red]")
        raise typer.Exit(1)
    with session_scope() as s:
        send_test(s, settings)
    console.print("Test email sent.")


@app.command("mail-pause")
def mail_pause() -> None:
    """Stop sending now."""
    from salesagent.outreach.mail import pause

    with session_scope() as s:
        pause(s, "by the owner")
    console.print("Paused.")


@app.command("mail-resume")
def mail_resume() -> None:
    """Start again after a pause, at the lowest daily number."""
    from salesagent.outreach.mail import RESUMED

    with session_scope() as s:
        log_event(s, RESUMED)
    console.print("Resumed.")


if __name__ == "__main__":
    app()
