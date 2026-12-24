from sqlalchemy import func, select

from salesagent.core import status as st
from salesagent.core.models import Business, Identity
from salesagent.discovery.base import Candidate
from salesagent.discovery.sources.manual import candidate_from_handle
from salesagent.discovery.store import upsert_candidate


def _places(**kw):
    base = dict(source="google_places", source_id="gp1", name="Luna Nails", category="nails",
                city="Copenhagen", country="DK", lat=55.6761, lon=12.5683, phone="+45 12 34 56 78")
    base.update(kw)
    return Candidate(**base)


def _count(session):
    return session.scalar(select(func.count(Business.id)))


def test_same_place_twice_is_one_business(session):
    upsert_candidate(session, _places())
    _, created = upsert_candidate(session, _places())
    assert not created and _count(session) == 1


def test_osm_and_google_merge_by_phone(session):
    upsert_candidate(session, _places())
    osm = Candidate(source="osm", source_id="node/1", name="Luna Nails & Beauty", city="Copenhagen",
                    country="DK", phone="12345678")
    _, created = upsert_candidate(session, osm)
    assert not created and _count(session) == 1


def test_merge_by_name_and_distance(session):
    upsert_candidate(session, _places(phone=None))
    osm = Candidate(source="osm", source_id="node/2", name="Luna nails", city="Copenhagen",
                    country="DK", lat=55.6762, lon=12.5684)
    _, created = upsert_candidate(session, osm)
    assert not created


def test_far_apart_same_name_stays_separate(session):
    upsert_candidate(session, _places(phone=None))
    osm = Candidate(source="osm", source_id="node/3", name="Luna Nails", city="Copenhagen",
                    country="DK", lat=55.70, lon=12.60)
    _, created = upsert_candidate(session, osm)
    assert created and _count(session) == 2


def test_instagram_url_as_website_becomes_handle(session):
    b, _ = upsert_candidate(session, _places(website="https://www.instagram.com/luna.nails/"))
    assert b.ig_username == "luna.nails"
    assert b.website is None  # an Instagram link is not a website
    manual = candidate_from_handle("@luna.nails")
    _, created = upsert_candidate(session, manual)
    assert not created


def test_manual_handle_keeps_status_and_identity(session):
    b, created = upsert_candidate(session, candidate_from_handle("https://instagram.com/new.salon"))
    assert created and b.status == st.DISCOVERED and b.ig_username == "new.salon"
    kinds = {i.kind for i in session.scalars(select(Identity))}
    assert kinds == {"ig_username"}
