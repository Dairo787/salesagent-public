import io
import json
from datetime import datetime, timedelta, timezone

from salesagent.core import status as st
from salesagent.core.config import Settings
from salesagent.core.models import Business, Site
from salesagent.outreach.dm import first_dm
from salesagent.outreach.queue import queue_key, render, select_items, sync_marks
from sqlalchemy import select

DK = {"format": "{} kr.", "once": 2495, "monthly": 199, "founder": 1495}
CFG = {"prices": {"DK": DK, "GB": {"format": "£{}", "once": 279, "monthly": 22, "founder": 169}}, "founder_spots": 5}


def _lead(handle, signals, language="da", country="DK"):
    return Business(name="Luna Nails | Gel | BIAB", ig_username=handle, language=language, country=country,
                    signals=signals, status=st.SITE_BUILT, score=80, facts=[])


def test_booking_platform_angle_in_english():
    b = _lead("luna", {"booking_platforms": ["onlinebooq"], "dm_booking": "en: DM to book", "rating": 5.0,
                       "rating_count": 71, "followers": 486}, country="GB")
    m = first_dm(b, "https://salonside.dk/luna-nails/", CFG)
    assert "When people google Luna Nails, they see your 5.0 rating from 71 Google reviews" in m.text
    assert "straight to your onlinebooq" in m.text
    assert "yours for £169 instead of £279, because you'd be one of my first 5 customers. After that, £22/month" in m.text
    assert "https://salonside.dk/luna-nails/" in m.text and m.angle.startswith("books via onlinebooq")


def test_dm_angle_in_danish_with_and_without_followers():
    many = first_dm(_lead("a", {"dm_booking": "da: Skriv en DM", "followers": 6633}), "u", CFG).text
    assert "Med 6.600 følgere må det være mange beskeder at svare på i hånden, og dem, der skriver" in many
    no_founder = {**CFG, "prices": {"DK": {**DK, "founder": 0}}}
    few = first_dm(_lead("b", {"dm_booking": "da: Skriv en DM", "followers": 400}), "u", no_founder)
    assert "via DM. Dem, der skriver om aftenen" in few.text  # starts a sentence: capitalized
    assert "din for 2.495 kr., og 199 kr./md." in few.text and "første" not in few.text


class FakeR2:
    def __init__(self, keys):
        self.objects = {k: datetime(2026, 12, 14, 9, 30, tzinfo=timezone.utc) for k in keys}
        self.puts = {}

    def get_paginator(self, _):
        objects = self.objects
        return type("P", (), {"paginate": lambda self, **kw: [{"Contents": [
            {"Key": k, "LastModified": t} for k, t in objects.items() if k.startswith(kw["Prefix"])]}]})()

    def delete_object(self, Bucket, Key):
        del self.objects[Key]

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(self.bodies[Key])}


def test_sent_button_then_follow_up(session):
    settings = Settings(site_base_url="https://salonside.dk", r2_secret_access_key="secret")
    b = _lead("luna", {"dm_booking": "en: DM to book"})
    session.add(b)
    session.flush()
    session.add(Site(business_id=b.id, version=1, slug="luna-nails", status="published", spec={},
                     notes=["only 3 usable photos: check the demo before sending"]))
    session.commit()

    [item] = select_items(session, settings)
    assert item.kind == "dm" and item.url == "https://salonside.dk/luna-nails/" and item.warnings

    key = queue_key(settings)
    r2 = FakeR2([f"queue/{key}/sent/luna/dm", f"queue/{key}/sent/unknown/dm"])
    assert sync_marks(session, settings, r2) == 1
    assert b.status == st.CONTACTED and not r2.objects  # markers are deleted after reading
    assert select_items(session, settings, now=datetime(2026, 12, 16, tzinfo=timezone.utc)) == []
    [fu] = select_items(session, settings, now=datetime(2026, 12, 14, 9, 30, tzinfo=timezone.utc) + timedelta(days=4))
    assert fu.kind == "followup" and fu.text.startswith("Hi again") and "2026-12-14" in fu.angle

    page = render([fu], "2026-12-18")
    assert 'href="https://ig.me/m/luna"' in page and 'data-mark="replied"' in page


def test_page_escapes_lead_text():
    from salesagent.outreach.queue import Item

    page = render([Item("x", "<b>X</b>", "dm", "u", "<script>alert(1)</script>", "a", [])], "d")
    assert "<script>alert(1)" not in page and "&lt;b&gt;X" in page


def test_country_without_prices_gets_no_dm(session):
    settings = Settings(site_base_url="https://salonside.dk", r2_secret_access_key="secret")
    b = _lead("anna", {"dm_booking": "en: DM to book"}, country="SE")
    session.add(b)
    session.flush()
    session.add(Site(business_id=b.id, version=1, slug="anna", status="published", spec={}, notes=[]))
    session.commit()
    assert select_items(session, settings) == []


def test_form_request_becomes_lead_that_always_qualifies_and_goes_first(session):
    from salesagent.outreach.queue import live_demos, waiting_requests
    from salesagent.outreach.requests import take_requests
    from salesagent.pipeline import qualify

    settings = Settings(site_base_url="https://salonside.dk", r2_secret_access_key="secret")
    from salesagent.discovery.sources.manual import candidate_from_handle
    from salesagent.discovery.store import upsert_candidate

    old, _ = upsert_candidate(session, candidate_from_handle("old.one", name="Old"))
    old.status = st.REJECTED
    session.commit()
    r2 = FakeR2(["requests/1-luna.nails.json", "requests/2-old.one.json", "requests/3-bad.json",
                 "requests/4-uk.json"])
    r2.bodies = {"requests/1-luna.nails.json": json.dumps({"name": "Luna", "instagram": "Luna.Nails",
                                                           "email": "a@b.dk", "at": "x"}).encode(),
                 "requests/2-old.one.json": json.dumps({"name": "Old", "instagram": "old.one"}).encode(),
                 "requests/3-bad.json": b"not json",
                 "requests/4-uk.json": json.dumps({"name": "UK", "instagram": "uk.salon", "lang": "en"}).encode()}
    assert take_requests(session, settings, r2) == 3 and not r2.objects  # read requests are deleted
    luna = session.scalar(select(Business).where(Business.ig_username == "luna.nails"))
    assert luna.country == "DK" and luna.fact("demo_request", "form") == {"email": "a@b.dk", "at": "x"}
    uk = session.scalar(select(Business).where(Business.ig_username == "uk.salon"))
    assert (uk.country, uk.language) == ("GB", "en")  # asked on the English page
    assert old.status == st.ENRICHED  # rejected before, scored again now that they asked
    assert sorted(waiting_requests(session)) == ["@luna.nails (a@b.dk): demo is being made, it shows up here when it's ready",
                                         "@old.one: demo is being made, it shows up here when it's ready",
                                                 "@uk.salon: demo is being made, it shows up here when it's ready"]

    qualify(session)  # no Instagram data: the search would reject it, a request still qualifies
    assert old.status == st.QUALIFIED

    cold = [_lead(f"cold{i}", {"dm_booking": "da: Skriv en DM"}) for i in range(11)]
    session.add_all(cold)
    old.status, old.language, old.country = st.SITE_BUILT, "da", "DK"
    session.flush()
    for i, b in enumerate([*cold, old]):
        session.add(Site(business_id=b.id, version=1, slug=f"s{i}", status="published", spec={}, notes=[]))
    session.commit()
    items = select_items(session, settings)
    assert len(items) == 12 and items[0].handle == "old.one" and items[0].requested  # unsent DMs roll over
    assert "Tak fordi du bad om et udkast på salonside.dk!" in items[0].text
    assert "asked for a demo" in render(items, "d")
    assert items[0].texts["da"] == items[0].text and items[0].texts["en"].startswith(("Hi", "Hello"))
    assert "Thanks for asking for a draft on salonside.dk!" in items[0].texts["en"]
    page = render(items[:1], "d", demos=live_demos(session, settings))
    assert 'data-lang="da" class=on>Dansk' in page and 'data-lang="en">English' in page and "data-en=" in page
    assert "All live demos (12)" in page and "waiting for DM" in page and 'rel="apple-touch-icon"' in page


def test_booking_page_offer_only_for_dm_and_phone_leads():
    from salesagent.outreach.dm import booking_offer

    cfg = {**CFG, "prices": {"DK": {**DK, "booking_once": 795, "booking_monthly": 99},
                             "GB": {**CFG["prices"]["GB"], "booking_once": 89, "booking_monthly": 11}}}
    dm = booking_offer(_lead("a", {"dm_booking": "da: Skriv en DM"}), cfg)
    assert "795 kr. én gang og 99 kr./md." in dm and "trækkes det, du har betalt, fra prisen" in dm
    phone = booking_offer(_lead("b", {"phone_booking": True}, "en", "GB"), cfg)
    assert "£89 once and £11/month" in phone
    assert booking_offer(_lead("c", {"booking_platforms": ["fresha"]}), cfg) is None  # has a booking system
    assert booking_offer(_lead("d", {}), cfg) is None
    assert booking_offer(_lead("e", {"dm_booking": "da: DM"}), CFG) is None  # no booking price set
    page = render([], "d", demos=[("Luna", "https://x/luna/", "DM sent", {"en": phone, "da": dm}, ""),
                                  ("Mia", "https://x/mia/", "DM sent", {}, "mia.nails")])
    assert page.count('class="offer"') == 1 and "booking page only" in page
    assert 'data-lang="en" class=on>English' in page and "data-da=" in page
    assert page.count('data-mark="photos"') == 1 and 'data-handle="mia.nails"' in page


def test_yes_to_photos_rebuilds_and_lists_a_short_reply(session):
    from salesagent.outreach.queue import asked, live_demos

    settings = Settings(r2_secret_access_key="k", site_base_url="https://salonside.dk")
    b = _lead("mia.nails", {"dm_booking": "en: DM to book"}, "en", "GB")
    b.status = st.CONTACTED
    session.add(b)
    session.flush()
    session.add(Site(business_id=b.id, version=1, slug="mia", status="published",
                     spec={"images": [{"src": "https://images.unsplash.com/x", "source": "stock:unsplash"}]}))
    session.commit()
    first = first_dm(b, "u", CFG).text
    assert "The photos are examples for now" in first and "with your own photos" not in first
    assert live_demos(session, settings)[0][4] == "mia.nails"  # photo-free: button shown

    r2 = FakeR2([f"queue/{queue_key(settings)}/sent/mia.nails/photos"])
    assert sync_marks(session, settings, r2) == 1
    assert b.status == st.QUALIFIED and b.fact("photo_ok") is True and asked(b)  # rebuilt first on the next run
    assert live_demos(session, settings)[0][4] == ""  # button gone once tapped
    b.status = st.SITE_BUILT
    m = first_dm(b, "https://salonside.dk/mia/", CFG)
    assert m.text == "Here's your draft with your own photos, as promised:\n\nhttps://salonside.dk/mia/\n\n" \
                     "Anything else you'd like changed?"
    assert "£" not in m.text and m.angle == "said yes to their own photos"
