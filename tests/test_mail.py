import io
import json
import smtplib
import time
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage

import httpx
import pytest
from sqlalchemy import select

from salesagent.core import status as st
from salesagent.core.config import Settings
from salesagent.core.events import log_event
from salesagent.core.models import Business, Email, Event, Site, Suppression, utcnow
from salesagent.discovery.base import Candidate
from salesagent.discovery.store import merge_businesses, set_fact
from salesagent.enrich.contact import booking_way, business_mailbox, needs_website, read_contact, signs
from salesagent.outreach import inbox, mail
from salesagent.outreach.mail_report import render
from salesagent.outreach.prospects import CompaniesHouse, find_prospects, suppressed

S = Settings(_env_file=None, site_base_url="https://salonside.dk", r2_secret_access_key="k", email_mode="live",
             companies_house_api_key="key", mail_smtp_host="smtp.test", mail_imap_host="imap.test",
             mail_user="hi@mail.salonside.dk", mail_password="pw", mail_dkim_selector="sel", mail_sender_name="Sam",
             mail_legal_name="Salonside", mail_postal_address="Example Street 1", mail_test_to="owner@example.org")
TUESDAY = datetime(2027, 2, 2, 11, 0, tzinfo=timezone.utc)
PHONE_OK = '<meta name="viewport" content="width=device-width, initial-scale=1">'
FILLER = "<p>" + "We cut and colour with care in the heart of town. " * 12 + "</p>"
HOME = '<a href="/contact">Contact</a><p>Call us to make an appointment</p>' + FILLER
CONTACT = 'info@lunasalon.test, mia@lunasalon.test, luna@gmail.com. LUNA HAIR STUDIO LTD, Company No. 1234567'
MAILBOXES = " ".join(f"info{n}@lunasalon.test" for n in range(41))  # the ones lead() writes to
COMPANY = {"company_name": "LUNA HAIR STUDIO LTD", "company_status": "active", "type": "ltd"}


def web(pages=None, company=COMPANY, search=(), dns=None):
    pages = {"lunasalon.test/": HOME, "lunasalon.test/contact": CONTACT + " " + MAILBOXES} if pages is None else pages
    records = {("mail.salonside.dk", "TXT"): "v=spf1 include:x ~all", ("sel._domainkey.mail.salonside.dk", "TXT"): "v=DKIM1; p=abc",
               ("_dmarc.salonside.dk", "TXT"): "v=DMARC1; p=none", ("mail.salonside.dk", "MX"): "10 mx.test.",
               ("lunasalon.test", "MX"): "10 mx.lunasalon.test."} if dns is None else dns

    def answer(r):
        if r.url.host == "cloudflare-dns.com":
            hit = records.get((r.url.params["name"], r.url.params["type"]))
            return httpx.Response(200, json={"Answer": [{"data": hit}] if hit else []})
        if "company-information" in r.url.host:
            assert r.headers["authorization"].startswith("Basic ")
            if r.url.path.startswith("/company/"):
                return httpx.Response(200 if company else 404, json=company or {})
            return httpx.Response(200, json={"items": list(search)})
        if r.url.host == "salonside.dk":
            return httpx.Response(200, html="Example Street 1")
        page = pages.get(r.url.host + r.url.path)
        return httpx.Response(200, html=page) if page is not None else httpx.Response(404)
    return httpx.Client(transport=httpx.MockTransport(answer))


class R2:
    def __init__(self):
        self.objects = {}

    def put_object(self, Bucket, Key, Body=b"", **_):
        self.objects[Key] = Body

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(self.objects[Key])}

    def delete_object(self, Bucket, Key):
        del self.objects[Key]

    def get_paginator(self, _):
        o = self.objects
        return type("P", (), {"paginate": lambda self, **kw: [{"Contents": [
            {"Key": k, "LastModified": utcnow()} for k in list(o) if k.startswith(kw["Prefix"])]}]})()


class Server:
    def __init__(self, error=None):
        self.sent, self.error = [], error

    def send_message(self, m):
        if self.error:
            raise self.error
        self.sent.append(m)

    def quit(self):
        pass


def lead(session, n=1, status=st.EMAIL_READY, country="GB", **extra):
    b = Business(name=f"Luna Hair {n}", country=country, language="en", status=status, website="https://lunasalon.test", **extra)
    session.add(b)
    session.flush()
    set_fact(session, b, "email", f"info{n}@lunasalon.test", "website", None)
    set_fact(session, b, "company", {"number": "01234567"}, "companies_house", None)
    set_fact(session, b, "reasons", {"mobile": "", "no_booking": ""}, "website", None)
    session.add(Site(business_id=b.id, version=1, slug=f"luna-{n}", status="published", spec={}, notes=[],
                     expires_at=TUESDAY + timedelta(days=20)))
    session.commit()
    return b


def run(session, server, http=None, now=TUESDAY, r2=None):
    return mail.send_batch(session, S, http or web(), r2 or R2(), None, now, connect=lambda _: server, wait=lambda _: None)


# --- who may be emailed ---

def test_only_shared_mailboxes_on_the_own_domain():
    ok = lambda e: business_mailbox(e, "lunasalon.test", "Luna Salon")  # noqa: E731
    assert ok("info@lunasalon.test") and ok("lunasalon@lunasalon.test") and ok("hello@lunasalon.test")
    assert not ok("mia@lunasalon.test") and not ok("luna@gmail.com") and not ok("info@webdesigner.test")


def test_contact_page_is_read_and_a_hidden_address_found():
    code = bytes([7] + [ord(c) ^ 7 for c in "hello@lunasalon.test"]).hex()
    c = read_contact(web({"lunasalon.test/": HOME + f'<a data-cfemail="{code}">x</a>', "lunasalon.test/contact": CONTACT}),
                     "lunasalon.test", "Luna")
    assert sorted(c.emails) == ["hello@lunasalon.test", "info@lunasalon.test"] and c.company_numbers == ["01234567"] and booking_way(c) == "none"
    booked = read_contact(web({"lunasalon.test/": '<a href="https://www.fresha.com/a/luna">Appointments</a>'}), "https://lunasalon.test", "Luna")
    assert booking_way(booked) == "online" and booked.booking_url == "https://www.fresha.com/a/luna"


@pytest.mark.parametrize("company,fit", [
    (COMPANY, True), ({**COMPANY, "company_status": "dissolved"}, False), ({**COMPANY, "type": "registered-overseas-entity"}, False),
    ({**COMPANY, "company_name": "SOME WEB AGENCY LTD"}, False), (None, False)])
def test_only_an_active_company_named_on_the_site_counts(company, fit):
    http = web(company=company)
    found = CompaniesHouse(http, "key").confirm("Luna Hair", "", read_contact(http, "https://lunasalon.test", "Luna Hair"))
    assert bool(found) is fit


def test_register_search_needs_the_same_postcode():
    item = {"title": "LUNA HAIR LIMITED", "company_number": "1", "company_status": "active", "company_type": "ltd",
            "address": {"postal_code": "M1 1AA"}}
    http = web({"lunasalon.test/": "info@lunasalon.test"}, search=[item])
    c = read_contact(http, "https://lunasalon.test", "Luna Hair")
    assert CompaniesHouse(http, "key").confirm("Luna Hair", "1 High St, Manchester M1 1AA, UK", c)
    assert not CompaniesHouse(http, "key").confirm("Luna Hair", "1 High St, Leeds LS1 1AA, UK", c)


def found_on(home, today=date(2027, 2, 2), **pages):
    """The signs on a homepage made of these pieces."""
    http = web({"lunasalon.test/": home, **{f"lunasalon.test/{k}": v for k, v in pages.items()}})
    return signs(http, read_contact(http, "https://lunasalon.test", "Luna"), today)


MODERN = PHONE_OK + FILLER + '<a href="https://www.fresha.com/a/luna">Book now</a> Cut £30 <footer>© 2026 Luna</footer>'


def test_a_modern_site_with_online_booking_has_nothing_to_improve():
    assert found_on(MODERN) == {} and not needs_website({})


@pytest.mark.parametrize("home,sign", [
    (MODERN.replace(PHONE_OK, ""), "mobile"), (MODERN.replace("device-width", "1024"), "mobile"),
    (MODERN + "<marquee>Sale</marquee>", "old_build")])
def test_one_strong_sign_is_enough(home, sign):
    assert found_on(home) == {sign: ""} and needs_website({sign: ""})


def test_missing_booking_alone_is_no_reason():
    only = found_on(PHONE_OK + FILLER + "Cut £30")
    assert only == {"no_booking": ""} and not needs_website(only)
    two = found_on(PHONE_OK + FILLER + "Cut £30 © 2012 - 2019 Luna")
    assert two == {"no_booking": "", "old_year": "2019"} and needs_website(two)


@pytest.mark.parametrize("home,way", [
    ('<a href="tel:0123">Book now</a>', "by_hand"), ('<a href="/contact">Book now</a>', "by_hand"),
    ('<a href="/bookings">Book now</a>', "unclear"), ('<a href="/contact">Book</a> Use our online booking', "unclear"),
    ('<a href="https://unknown-tool.test/luna">Book now</a>', "online"), ("Please book in with Mia", "unclear")])
def test_booking_is_only_called_missing_when_it_is(home, way):
    http = web({"lunasalon.test/": PHONE_OK + FILLER + home})
    c = read_contact(http, "https://lunasalon.test", "Luna")
    signs(http, c)
    assert booking_way(c) == way


def test_unsure_is_not_a_sign():
    assert found_on(PHONE_OK + "<div id=app></div>") == {}  # drawn by scripts: nothing may be called missing
    assert found_on(MODERN.replace("2026", "2012 - ")) == {}  # a script may write the last year
    assert found_on(MODERN + '<a href="/prices">Prices</a>', prices="Cut") == {}
    assert found_on(MODERN + '<a href="/contact">Contact</a>') == {"broken_link": "/contact"}
    assert found_on(MODERN + '<a href="/contact/{{id}}">Contact</a>') == {}


def test_parked_domain_is_no_website():
    assert read_contact(web({"lunasalon.test/": "This domain is for sale"}), "https://lunasalon.test", "Luna") is None


def test_no_page_can_hang_the_reader():
    """A pattern that backtracks forever stopped a whole run."""
    nasty = ["<font>x" * 20000, "<a " * 60000, '<a href="x">' * 20000, "company " * 40000, "<meta " * 50000, "copyright " * 30000]
    start = time.monotonic()
    for home in nasty:
        found_on(home)
    assert time.monotonic() - start < 20


class Places:
    name = "google_places"

    def __init__(self, *found, known=()):
        self.found, self.known = found, known

    def search(self, category, area, limit):
        yield from self.found

    def look_up(self, name, address, category, area):
        yield from self.known


class Map:
    name = "osm"

    def __init__(self, *found):
        self.found = found

    def websites(self, country, language, part, parts):
        assert country == "GB" and 0 <= part < parts
        yield from self.found


def test_openstreetmap_finds_and_google_adds_the_rating(session):
    a = Candidate(source="osm", source_id="node/1", name="Luna Hair", country="GB", website="https://lunasalon.test")
    g = Candidate(source="google_places", source_id="g", name="Luna Hair Studio", city="Leeds", country="GB",
                  website="http://www.lunasalon.test/", rating=4.9, rating_count=80, business_status="OPERATIONAL")
    other = g.model_copy(update={"source_id": "x", "website": "https://other.test", "rating": 1.0})
    seen = find_prospects(session, S, web(), [Map(a), Places(known=[other, g])], date(2027, 2, 2))
    b = session.scalars(select(Business)).one()
    assert seen["fit"] == 1 and b.status == st.EMAIL_READY and b.fact("rating", "google_places") == 4.9 and b.city == "Leeds"
    assert b.fact("reasons", "website") == {"mobile": "", "no_booking": "", "no_prices": ""}


def test_a_closed_or_known_business_from_the_map_is_left_out(session):
    a = Candidate(source="osm", source_id="node/1", name="Luna Hair", country="GB", website="https://lunasalon.test")
    g = Candidate(source="google_places", source_id="g", name="Luna", country="GB", website="https://lunasalon.test",
                  business_status="CLOSED_PERMANENTLY")
    assert find_prospects(session, S, web(), [Map(a), Places(known=[g])], date(2027, 2, 2))["closed"] == 1
    assert session.scalar(select(Business)) is None


def test_search_stops_when_enough_wait_or_time_is_up(session):
    a = Candidate(source="osm", source_id="node/1", name="Luna Hair", country="GB", website="https://lunasalon.test")
    clock = iter([0, 0, 10**6, 10**6, 10**6]).__next__
    assert find_prospects(session, S, web(), [Map(a, a.model_copy(update={"source_id": "node/2"}))], date(2027, 2, 2), clock=clock)["fit"] == 1
    for n in range(2, 42):
        lead(session, n)
    b = Candidate(source="google_places", source_id="b", name="New Cuts", country="GB", website="https://new.test")
    assert find_prospects(session, S, web(), [Places(b)], date(2027, 2, 3)) == {}


def test_search_stores_only_businesses_that_may_be_emailed(session):
    a = Candidate(source="google_places", source_id="a", name="Luna Hair", city="Leeds", country="GB", website="https://lunasalon.test")
    b = Candidate(source="google_places", source_id="b", name="Sole Trader Cuts", city="Leeds", country="GB", website="https://cuts.test")
    http = web({"lunasalon.test/": HOME, "lunasalon.test/contact": CONTACT, "cuts.test/": HOME + "info@cuts.test"})
    seen = find_prospects(session, S, http, [Places(a, b)], date(2027, 2, 2))
    rows = session.scalars(select(Business)).all()
    assert [r.name for r in rows] == ["Luna Hair"] and rows[0].status == st.EMAIL_READY
    assert seen["fit"] == 1 and seen["not a confirmed company"] == 1
    assert find_prospects(session, S, http, [Places(a)], date(2027, 2, 3))["already known"] == 1


def test_known_leads_danish_or_contacted_are_left_alone(session):
    ok = lead(session, 1, st.NEEDS_HANDLE)
    dk = lead(session, 2, st.NEEDS_HANDLE, country="DK")
    dm = lead(session, 3, st.REJECTED)
    log_event(session, "outreach.sent", dm.id)
    booked = lead(session, 4, st.REJECTED, disqualifiers=["website already takes bookings (fresha)"])  # a DM reason only
    lead(session, 6, st.REJECTED, disqualifiers=["skipped on the DM list"])
    lead(session, 5, st.SITE_BUILT)
    session.commit()
    find_prospects(session, S, web(), [Places()], date(2027, 2, 2))
    ready = session.scalars(select(Business.id).where(Business.status == st.EMAIL_READY)).all()
    assert ready == [ok.id, booked.id] and dk.status == st.NEEDS_HANDLE


def test_no_key_means_nobody_is_ready(session):
    lead(session, 1, st.NEEDS_HANDLE)
    find_prospects(session, S.model_copy(update={"companies_house_api_key": None}), web(), [Places()], date(2027, 2, 2))
    b = session.scalar(select(Business))
    assert b.status == st.NEEDS_HANDLE and b.fact("mail_check") is None  # looked at again when there is a key


# --- sending ---

def test_text_names_the_salon_the_sender_and_the_way_out(session):
    b = lead(session)
    set_fact(session, b, "rating", 4.8, "google_places", None)
    set_fact(session, b, "rating_count", 120, "google_places", None)
    set_fact(session, b, "booking_way", "none", "website", None)
    subject, body = mail.first_text(b, "info@lunasalon.test", "https://salonside.dk/luna-1/", "t" * 24, S)
    assert subject == "A website draft for Luna Hair 1" and "https://salonside.dk/luna-1/" in body
    for part in ("lunasalon.test", "4.8 rating from 120", "£169", "£22 a month", "Example Street 1", "/stop/" + "t" * 24, "marketing email",
                 "/en/privacy/", "Sam\nSalonside", "Unsubscribe: https://", "isn't set up for phones", "send you the booking themselves"):
        assert part in body, part
    m = mail.build_message(S, "info@lunasalon.test", subject, body, "t" * 24)
    assert m["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click" and m["Message-ID"].endswith("@mail.salonside.dk>")
    assert m.get_content_type() == "text/plain"


@pytest.mark.parametrize("sign,detail", [(k, "/prices" if k == "broken_link" else "2017") for k in mail.OPENING])
def test_the_opening_names_the_true_reason(session, sign, detail):
    b = lead(session)
    set_fact(session, b, "reasons", {sign: detail}, "website", None)
    set_fact(session, b, "booking_way", "online", "website", None)
    body = mail.first_text(b, "info@lunasalon.test", "https://salonside.dk/luna-1/", "t" * 24, S)[1]
    opening = body.split("\n\n")[1]
    assert opening == f"I was looking at lunasalon.test and {mail.OPENING[sign].format(detail)}." and "{" not in body
    assert "booking system you use now can be linked" in body and "send you the booking themselves" not in body
    assert sign in mail.SHORT


def test_website_is_read_again_right_before_writing(session):
    a, b, server = lead(session, 1), lead(session, 2), Server()
    better = {"lunasalon.test/": MODERN, "lunasalon.test/contact": MAILBOXES}
    assert run(session, server, http=web(better)) == {"website or mailbox changed since the check": 2} and not server.sent
    assert a.status == b.status == st.REJECTED
    c = lead(session, 3)
    assert run(session, server, http=web({})) == {"website could not be read today": 1} and c.status == st.EMAIL_READY


def push(r2, action, at="2027-02-02T10:00:00.000Z"):
    r2.objects[mail.button_key(S)] = json.dumps({"action": action, "at": at}).encode()


def test_pause_and_resume_from_the_phone(session):
    r2 = R2()
    mail.read_button(session, S, r2)
    assert mail.paused(session) is None  # never pressed
    push(r2, "pause")
    mail.read_button(session, S, r2)
    assert "report page" in mail.paused(session)
    log_event(session, mail.RESUMED)  # resumed another way: the old press must not count again
    mail.read_button(session, S, r2)
    assert mail.paused(session) is None
    mail.pause(session, "somebody complained")
    push(r2, "resume", "2027-02-02T11:00:00.000Z")
    mail.read_button(session, S, r2)
    assert mail.paused(session) is None


def test_pause_works_in_the_middle_of_a_run(session):
    for n in range(3):
        lead(session, n)
    server, r2 = Server(), R2()
    done = mail.send_batch(session, S, web(), r2, None, TUESDAY, connect=lambda _: server, wait=lambda _: push(r2, "pause"))
    assert done == {"sent": 1, "stopped: paused": 1} and len(server.sent) == 1


def test_plan_starts_at_three_and_never_repeats(session):
    for n in range(5):
        lead(session, n)
    server, r2 = Server(), R2()
    assert run(session, server, r2=r2) == {"sent": 3}
    for e in session.scalars(select(Email)):
        e.created_at = e.sent_at = TUESDAY
    session.commit()
    assert run(session, server) == {}  # today's plan is used up
    assert run(session, server, now=TUESDAY + timedelta(days=1)) == {"sent": 2}
    assert len({m["To"] for m in server.sent}) == 5 and len([k for k in r2.objects if k.startswith("mail/")]) == 3


def test_one_follow_up_in_the_same_thread_then_silence(session):
    b = lead(session)
    server = Server()
    run(session, server)
    first = session.scalar(select(Email))
    first.sent_at = first.created_at = TUESDAY - timedelta(days=8)
    session.commit()
    assert run(session, server) == {"sent": 1}
    m = server.sent[1]
    assert m["Subject"] == "Re: A website draft for Luna Hair 1" and m["In-Reply-To"] == f"<{first.token}@mail.salonside.dk>"
    for e in session.scalars(select(Email)):
        e.sent_at = e.created_at = TUESDAY - timedelta(days=30)
    session.commit()
    assert run(session, server) == {} and b.status == st.EMAILED


def test_crash_while_sending_is_never_repeated(session):
    lead(session)
    with pytest.raises(smtplib.SMTPServerDisconnected):
        run(session, Server(smtplib.SMTPServerDisconnected("gone")))
    session.rollback()
    assert session.scalar(select(Email)).status == "sending"
    server = Server()
    assert run(session, server, now=TUESDAY + timedelta(days=1)) == {} and not server.sent
    assert "may or may not have gone out" in render(session, S, [], [], TUESDAY)


def refusal(code, text):
    return Server(smtplib.SMTPRecipientsRefused({"x": (code, text)}))


def test_temporary_refusal_is_tried_three_times(session):
    lead(session)
    for day, status in enumerate(["retry", "retry", "failed"]):
        assert run(session, refusal(451, b"4.7.1 greylisted"), now=TUESDAY + timedelta(days=day)) == {status: 1}
    assert run(session, Server(), now=TUESDAY + timedelta(days=4)) == {} and mail.paused(session) is None


def test_two_dead_addresses_pause_everything(session):
    for n in range(4):
        lead(session, n)
    assert run(session, refusal(550, b"5.1.1 user unknown")) == {"bounced": 2}
    assert "2 dead addresses" in mail.paused(session) and suppressed(session, "info0@lunasalon.test")
    log_event(session, mail.RESUMED)
    session.commit()
    assert mail.paused(session) is None and mail.check_health(session) is None  # judged on what is sent from now on


def test_a_block_pauses_at_once_and_the_address_is_not_blamed(session):
    lead(session, 1), lead(session, 2)
    assert run(session, refusal(550, b"5.7.1 blocked by policy")) == {"bounced": 1}
    assert "blocked" in mail.paused(session) and session.scalar(select(Suppression)) is None


def test_suppressed_or_unreachable_address_gets_nothing(session):
    a, b = lead(session, 1), lead(session, 2)
    session.add(Suppression(address="info1@lunasalon.test", reason="stop"))
    session.commit()
    server = Server()
    assert run(session, server, http=web(dns={})) == {"no mail server": 1} and not server.sent
    assert b.status == st.REJECTED and a.status == st.EMAIL_READY


def test_plan_grows_with_healthy_mail_and_restarts_after_a_pause(session):
    b = [lead(session, n) for n in range(40)]
    old = TUESDAY - timedelta(days=3)
    for x in b[:35]:
        session.add(Email(business_id=x.id, kind="first", to_addr="x", token=str(x.id), subject="", status="sent", created_at=old, sent_at=old))
    session.commit()
    assert mail.allowance(session, TUESDAY) == 5
    log_event(session, mail.RESUMED).ts = TUESDAY - timedelta(days=1)
    session.commit()
    assert mail.allowance(session, TUESDAY) == 3


def test_a_demo_that_is_not_ready_does_not_hold_up_the_others(session):
    for n in range(4):
        lead(session, n)
    for site in session.scalars(select(Site).order_by(Site.id).limit(3)):
        site.notes = ["check the demo first"]
    session.commit()
    server = Server()
    assert run(session, server) == {"demo not ready": 3, "sent": 1} and server.sent[0]["To"] == "info3@lunasalon.test"


def test_no_second_try_after_they_answered(session):
    b = lead(session)
    run(session, refusal(451, b"4.7.1 greylisted"))
    b.status = st.REPLIED
    session.commit()
    assert run(session, Server(), now=TUESDAY + timedelta(days=1)) == {}


def test_late_complaint_after_a_restart_still_pauses(session):
    lead(session)
    run(session, Server())
    log_event(session, mail.RESUMED).ts = utcnow() + timedelta(seconds=5)
    session.commit()
    inbox.read_inbox(session, S, [letter("This is spam")])
    assert mail.paused(session) == "somebody complained"


def test_office_hours_are_british():
    assert mail.office_hours(TUESDAY) and not mail.office_hours(TUESDAY + timedelta(days=4))
    assert mail.office_hours(datetime(2027, 7, 6, 8, 30, tzinfo=timezone.utc)) and not mail.office_hours(datetime(2027, 1, 6, 8, 30, tzinfo=timezone.utc))


def test_every_condition_blocks_until_met(session):
    later = date(2027, 2, 2)
    todo = mail.blockers(session, web(), S, later)
    assert todo == ["test email not confirmed yet"]
    log_event(session, mail.TEST_OK, None, **{"from": S.mail_user})
    session.commit()
    assert mail.blockers(session, web(), S, later) == []
    assert "too new" in mail.blockers(session, web(), S, date(2027, 1, 12))[0]
    other = S.model_copy(update={"mail_user": "hi@other.test"})
    assert any("registration date" in x for x in mail.blockers(session, web(), other, later))
    assert "DMARC record missing" in mail.blockers(session, web(dns={}), S, later)
    empty = mail.blockers(session, web(dns={}), Settings(_env_file=None, database_url="x"), later)
    assert empty[0].startswith("not activated") and len(empty) > 6
    mail.pause(session, "by the owner")
    assert mail.blockers(session, web(), S, later) == ["paused: by the owner"]


# --- the mailbox ---

def letter(text, sender="info1@lunasalon.test", subject="Re: A website draft", refs="", **headers):
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = sender, S.mail_user, subject
    if refs:
        m["In-Reply-To"] = refs
    for k, v in headers.items():
        m[k.replace("_", "-")] = v
    m.set_content(text)
    return m.as_bytes()


def dsn(status, token):
    return (f"From: MAILER-DAEMON@mx.test\nTo: {S.mail_user}\nSubject: Undelivered\nMIME-Version: 1.0\n"
            f"Content-Type: multipart/report; report-type=delivery-status; boundary=b\n\n--b\nContent-Type: text/plain\n\nfailed\n"
            f"--b\nContent-Type: message/delivery-status\n\nReporting-MTA: dns; mx\n\nFinal-Recipient: rfc822; x\nAction: failed\nStatus: {status}\n\n"
            f"--b\nContent-Type: text/rfc822-headers\n\nMessage-ID: <{token}@mail.salonside.dk>\n\n--b--\n").encode()


@pytest.mark.parametrize("text,what,status", [
    ("Sounds good, how much is it?\n\nOn Tue, 2 Feb 2027 at 11:00, Sam wrote:\n> reply \"stop\"", "positive", st.REPLIED),
    ("Who is this?", "reply", st.REPLIED),
    ("Not interested, thanks", "stop", st.DO_NOT_CONTACT), ("STOP", "stop", st.DO_NOT_CONTACT),
    ("This is spam, I am reporting you", "complaint", st.DO_NOT_CONTACT)])
def test_replies(session, text, what, status):
    b = lead(session)
    run(session, Server())
    assert inbox.read_inbox(session, S, [letter(text)]) == {what: 1}
    assert b.status == status and suppressed(session, "info1@lunasalon.test") is (status == st.DO_NOT_CONTACT)
    assert (mail.check_health(session) == "somebody complained") is (what == "complaint")
    session.scalar(select(Email)).sent_at = TUESDAY - timedelta(days=9)
    session.commit()
    assert mail.due(session, TUESDAY) == []  # no follow-up after any answer


def test_bounces_and_automatic_answers(session):
    b = lead(session)
    run(session, Server())
    token = session.scalar(select(Email.token))
    auto = letter("Back on Monday", refs=f"<{token}@mail.salonside.dk>", Auto_Submitted="auto-replied")
    strange = letter("Your invoice", sender="shop@elsewhere.test")
    assert inbox.read_inbox(session, S, [auto, strange, dsn("4.4.1", token)]) == {"auto": 1, "later": 1}
    assert b.status == st.EMAILED and session.scalar(select(Email.outcome)) is None
    assert inbox.read_inbox(session, S, [dsn("5.1.1", token)]) == {"bounce": 1}
    assert suppressed(session, "info1@lunasalon.test") and session.scalar(select(Email.status)) == "bounced"


def test_the_owners_ok_confirms_the_test_email(session):
    server = Server()
    mail.send_test(session, S, connect=lambda _: server)
    mid = server.sent[0]["Message-ID"]
    inbox.read_inbox(session, S, [letter("ok", sender="stranger@example.org", refs=mid), letter("Not in the inbox", sender=S.mail_test_to, refs=mid)])
    assert "test email not confirmed yet" in mail.blockers(session, web(), S, date(2027, 2, 2))
    assert inbox.read_inbox(session, S, [letter("OK", sender=f"Owner <{S.mail_test_to}>", refs=mid)]) == {"test confirmed": 1}
    assert mail.blockers(session, web(), S, date(2027, 2, 2)) == []


def test_stop_link_and_opened_demo(session):
    b, r2 = lead(session), R2()
    run(session, Server(), r2=r2)
    token = session.scalar(select(Email.token))
    r2.objects["views/luna-1"] = b""
    assert inbox.read_marks(session, S, r2) == 0 and session.scalar(select(Email.clicked_at))
    r2.objects[f"stops/{token}"] = b""
    assert inbox.read_marks(session, S, r2) == 1
    assert b.status == st.DO_NOT_CONTACT and suppressed(session, "info1@lunasalon.test") and f"stops/{token}" not in r2.objects


def test_mailbox_is_read_once_and_never_changed(session, monkeypatch):
    lead(session)
    run(session, Server())
    asked = []

    class Box:
        def __init__(self, host, timeout): assert host == "imap.test"  # noqa: E704
        def login(self, user, password): assert (user, password) == (S.mail_user, "pw")  # noqa: E704
        def select(self, box, readonly): assert readonly  # noqa: E704
        def response(self, _): return "OK", [b"77"]  # noqa: E704
        def logout(self): pass  # noqa: E704

        def uid(self, command, *args):
            asked.append((command, *args))
            if command == "search":
                return "OK", [b"4 5"]  # a server repeats the last message for "6:*"
            return "OK", [(b"head", letter("Who is this?") if args[0] == "5" else letter("Invoice", sender="x@y.test")), b")"]

    monkeypatch.setattr(inbox.imaplib, "IMAP4_SSL", Box)
    assert inbox.read_inbox(session, S) == {"reply": 1}
    assert inbox.read_inbox(session, S) == {} and "UID 6:*" in asked[-1][2]
    assert all("PEEK" in a[2] for a in asked if a[0] == "fetch")


def test_failed_dns_lookup_blames_nobody(session):
    b = lead(session)
    broken = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"Status": 2})))
    with pytest.raises(httpx.HTTPError):
        run(session, Server(), http=broken)
    assert b.status == st.EMAIL_READY and not suppressed(session, "info1@lunasalon.test")


def test_merging_a_duplicate_keeps_that_it_was_emailed(session):
    old, new = lead(session, 1), Business(name="Luna Hair", country="GB", status=st.DISCOVERED)
    session.add(new)
    run(session, Server())
    merge_businesses(session, new, old)
    session.commit()
    assert new.status == st.EMAILED and session.scalar(select(Email.business_id)) == new.id


def test_old_addresses_are_forgotten_but_opt_outs_stay(session):
    b = lead(session)
    run(session, Server())
    session.scalar(select(Email)).created_at = utcnow() - timedelta(days=400)
    session.add(Suppression(address="a@b.test", reason="stop"))
    session.commit()
    mail.forget_old(session, utcnow())
    session.commit()
    session.expire(b)
    assert session.scalar(select(Email.to_addr)) == "" and b.fact("email") is None and suppressed(session, "a@b.test")


def test_report_shows_what_matters_and_escapes_names(session):
    b = lead(session, 1)
    b.name = "Luna <b>Hair</b>"
    lead(session, 2)
    page = render(session, S, ["not activated"], ["Sending failed: OSError."], TUESDAY)
    assert "Not sending" in page and "Next emails" in page and "<b>Hair" not in page and "OSError" in page
    assert 'data-made="2027-02-02T11:00:00Z" data-paused="no"' in page and "not set up for phones: 2" in page
    mail.pause(session, "x")
    assert 'data-paused="yes"' in render(session, S, [], [], TUESDAY)


def test_event_data_may_be_called_kind(session):
    """A shared phone or profile logs kind=...: this crashed the daily search on two days."""
    assert log_event(session, "identity.conflict", None, kind="phone").data == {"kind": "phone"}
