from datetime import date, datetime, timedelta, timezone

import httpx
from sqlalchemy import select

from salesagent.core import status as st
from salesagent.core.models import Business
from salesagent.discovery.base import Candidate
from salesagent.discovery.sources.manual import candidate_from_handle
from salesagent.discovery.store import set_fact, upsert_candidate
from salesagent.enrich.instagram import InstagramClient
from salesagent import pipeline as pl


def _bd(username, name, bio):
    now = datetime.now(timezone.utc)
    media = [{"id": str(i), "media_type": "IMAGE", "caption": "💅",
              "timestamp": (now - timedelta(days=1 + i * 2)).strftime("%Y-%m-%dT%H:%M:%S%z"),
              "like_count": 50, "comments_count": 4} for i in range(20)]
    return {"username": username, "name": name, "biography": bio, "id": "77" + username[:3],
            "followers_count": 2000, "media_count": 150, "media": {"data": media}}


def _client(profiles):
    def handler(request):
        fields = request.url.params["fields"]
        user = fields.split("username(")[1].split(")")[0]
        if user in profiles:
            return httpx.Response(200, json={"business_discovery": profiles[user]})
        return httpx.Response(400, json={"error": {"code": 110, "message": "not found"}})
    return InstagramClient(httpx.Client(transport=httpx.MockTransport(handler)), "t", "1", "v23.0")


def test_full_flow_manual_handle(session):
    upsert_candidate(session, candidate_from_handle("luna.nails", category="nails", city="Copenhagen"))
    session.commit()
    ig = _client({"luna.nails": _bd("luna.nails", "Luna Nails", "Gel nails Copenhagen · DM to book")})
    res = pl.enrich(session, ig, 10)
    assert res.enriched == 1
    q = pl.qualify(session)
    b = session.scalar(select(Business))
    assert q.qualified == 1 and b.status == st.QUALIFIED and b.name == "Luna Nails", b.score_reasons


def test_qualify_reads_website_for_booking_system(session):
    upsert_candidate(session, candidate_from_handle("luna.nails", category="nails", city="Copenhagen"))
    session.commit()
    pl.enrich(session, _client({"luna.nails": _bd("luna.nails", "Luna Nails", "Gel nails · DM to book")}), 10)
    b = session.scalar(select(Business))
    set_fact(session, b, "website", "https://lunanails.dk", "google_places", None)
    pages = []

    def site(request):
        pages.append(str(request.url))
        return httpx.Response(200, html='<a href="https://booking.planway.com/luna">Book tid</a>')

    http = httpx.Client(transport=httpx.MockTransport(site))
    pl.qualify(session, http=http)
    assert b.status == st.REJECTED and b.fact("website_booking", "website") == ["planway"], b.disqualifiers
    pl.qualify(session, rescore=True, http=http)
    assert len(pages) == 1  # read once, stored as a fact


def test_map_lead_resolves_handle_and_merges_duplicate(session):
    upsert_candidate(session, Candidate(source="osm", source_id="node/1", name="Luna Nails", category="nails",
                                        city="København", country="DK"))
    # Same salon was also added by hand earlier, under its username.
    upsert_candidate(session, candidate_from_handle("luna.nails"))
    session.commit()
    ig = _client({"luna.nails": _bd("luna.nails", "Luna Nails", "Gel nails · København · DM to book")})
    res = pl.enrich(session, ig, 10)
    assert res.enriched >= 1
    rows = session.scalars(select(Business)).all()
    assert len(rows) == 1 and rows[0].ig_username == "luna.nails" and rows[0].status == st.ENRICHED


def test_unresolved_map_lead_goes_to_manual_queue(session):
    upsert_candidate(session, Candidate(source="osm", source_id="node/9", name="Hidden Salon",
                                        city="Aarhus", country="DK"))
    session.commit()
    res = pl.enrich(session, _client({}), 10)
    assert res.needs_handle == 1
    assert session.scalar(select(Business)).status == st.NEEDS_HANDLE


def test_scheduled_pairs_rotate():
    a = pl.scheduled_pairs(date(2026, 12, 11), 3)
    b = pl.scheduled_pairs(date(2026, 12, 12), 3)
    assert len(a) == 3 and a != b


def test_website_link_finds_handle_without_guessing(session):
    upsert_candidate(session, Candidate(source="google_places", source_id="g1", name="Rosa Lash Studio",
                                        category="lashes_brows", city="Copenhagen", country="DK",
                                        website="https://rosalash.dk/"))
    session.commit()

    def site(request):
        html = '<a href="https://www.instagram.com/rosa.lash/">IG</a><footer><a href="https://instagram.com/rosa.lash">'
        return httpx.Response(200, html=html)

    ig = _client({"rosa.lash": _bd("rosa.lash", "Rosa", "Lashes")})  # name differs: guessing would fail
    res = pl.enrich(session, ig, 10, http=httpx.Client(transport=httpx.MockTransport(site)))
    b = session.scalar(select(Business))
    assert res.enriched == 1 and b.ig_username == "rosa.lash" and b.status == st.ENRICHED


def test_enrich_takes_google_leads_first(session):
    upsert_candidate(session, Candidate(source="osm", source_id="node/5", name="Old Osm Salon", city="Aarhus", country="DK"))
    session.commit()
    upsert_candidate(session, Candidate(source="google_places", source_id="g2", name="New Google Salon",
                                        city="Aarhus", country="DK"))
    session.commit()
    pl.enrich(session, _client({}), 1)
    done = session.scalar(select(Business).where(Business.status == st.NEEDS_HANDLE))
    assert done.name == "New Google Salon"


def test_rate_limit_still_reads_websites(session):
    from salesagent.enrich.instagram import RateLimited

    for i, site in enumerate(["a.dk", "b.dk"]):
        upsert_candidate(session, Candidate(source="google_places", source_id=f"g{i}", name=f"Salon {i}",
                                            city="Aarhus", country="DK", website=f"https://{site}/"))
    session.commit()

    class Blocked(InstagramClient):
        def business_discovery(self, username):
            raise RateLimited("x-app-usage at 95%")

    web = httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, html=f'<a href="https://instagram.com/{r.url.host[0]}.salon">')))
    res = pl.enrich(session, Blocked(web, "t", "1", "v23.0"), 10, http=web)
    assert res.stopped and res.enriched == 0
    rows = session.scalars(select(Business).order_by(Business.id)).all()
    assert [b.ig_username for b in rows] == ["a.salon", "b.salon"]
    assert all(b.status == st.DISCOVERED for b in rows)  # looked up on the next run
