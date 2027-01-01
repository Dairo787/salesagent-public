import json
from datetime import timedelta

import pytest

from salesagent.core import status as st
from salesagent.core.config import Settings
from salesagent.core.models import Business, Fact, Site, utcnow
from salesagent.sitegen.compose import DS, compose
from salesagent.sitegen.live import LiveError, go_live
from salesagent.sitegen.publish import expire_sites
from salesagent.sitegen.spec import Demo, Profile

SETTINGS = Settings(site_base_url="https://salonside.dk", r2_bucket="demos")


class R2:
    def __init__(self):
        self.store = {}

    def put_object(self, Bucket, Key, Body, ContentType="", CacheControl=""):
        self.store[Key] = Body


def _demo(session, sample):
    spec = compose(Profile.model_validate_json((DS / "samples" / sample).read_text()), mode="demo",
                   demo=Demo(expires="2000-01-01"))
    spec = spec.model_copy(update={"url": f"https://salonside.dk/{spec.slug}/"})
    lead = Business(name=spec.business.name, ig_username=spec.slug, status=st.REPLIED, facts=[])
    session.add(lead)
    session.flush()
    session.add(Site(business_id=lead.id, version=1, slug=spec.slug, spec=spec.model_dump(mode="json"),
                     status="published", expires_at=utcnow() - timedelta(days=1)))
    session.commit()
    return lead, spec


def test_go_live_publishes_finished_site_that_never_expires(session):
    lead, spec = _demo(session, "rosa-negle.json")
    s3 = R2()
    url = go_live(session, SETTINGS, s3, lead.ig_username, "owner@rosa.dk", "da")
    assert url == f"https://salonside.dk/{spec.slug}/"
    page = s3.store[f"{spec.slug}/index.html"].decode()
    assert f'action="https://salonside.dk/book/{spec.slug}"' in page and "data-preview onsubmit" not in page
    assert 'class="ribbon"' not in page and "noindex" not in page and f'rel="canonical" href="{url}"' in page
    assert json.loads(s3.store[f"owners/{spec.slug}.json"]) == {"email": "owner@rosa.dk", "lang": "da"}
    assert s3.store[f"live/{spec.slug}"] == b"1"
    site = session.query(Site).one()
    assert site.status == "live" and site.expires_at is None and lead.status == st.CUSTOMER
    assert expire_sites(session, SETTINGS, None) == []  # past the demo's date, still not taken down


def test_booking_page_alone_and_own_domain(session):
    lead, spec = _demo(session, "rosa-negle.json")
    s3 = R2()
    url = go_live(session, SETTINGS, s3, lead.ig_username, "o@x.co.uk", "en", booking_only=True,
                  domain="www.RosaNegle.dk")
    assert url == "https://rosanegle.dk/"
    kept = [s["type"] for s in session.query(Site).one().spec["sections"]]
    assert kept == [t for t in ("hero", "services", "cta", "visit") if t in kept] and "cta" in kept
    assert not {"gallery", "about", "reviews", "intro", "ticker"} & set(kept)
    assert s3.store["hosts/rosanegle.dk"] == s3.store["hosts/www.rosanegle.dk"] == spec.slug.encode()
    assert 'rel="canonical" href="https://rosanegle.dk/"' in s3.store[f"{spec.slug}/index.html"].decode()


def test_go_live_refuses_what_cannot_work(session):
    lead, _ = _demo(session, "atelier-nord.json")  # has its own booking system
    with pytest.raises(LiveError, match="own booking system"):
        go_live(session, SETTINGS, R2(), lead.ig_username, "o@x.dk", "da", booking_only=True)
    with pytest.raises(LiveError, match="valid email"):
        go_live(session, SETTINGS, R2(), lead.ig_username, "nope", "da")
    with pytest.raises(LiveError, match="not a domain"):
        go_live(session, SETTINGS, R2(), lead.ig_username, "o@x.dk", "da", domain="not a domain")
    with pytest.raises(LiveError, match="no demo online"):
        go_live(session, SETTINGS, R2(), "nobody", "o@x.dk", "da")
    assert go_live(session, SETTINGS, R2(), lead.ig_username, "o@x.dk", "da")  # full site with its own booking link


def test_how_to_book_lines_are_not_headlines():
    from salesagent.sitegen.compose import pick_headline

    assert pick_headline("DM to book an appointment", "Polished by Nora") == "Polished by Nora"
    assert pick_headline("𝐃𝐌 𝐭𝐨 𝐛𝐨𝐨𝐤", "Polished by Nora") == "Polished by Nora"  # Instagram "bold" letters
    assert pick_headline("Bestil tid via linket", "Rosa Negle") == "Rosa Negle"
    from salesagent.sitegen.compose import site_texts
    from salesagent.sitegen.spec import Texts

    assert site_texts(Texts(tagline="𝐃𝐌 𝐭𝐨 𝐛𝐨𝐨𝐤 𝐧𝐨𝐰")).tagline == ""
    assert site_texts(Texts(tagline="Soft gel nails")).tagline == "Soft gel nails"
    assert pick_headline("Soft gel nails in Manchester", "X") == "Soft gel nails in Manchester"


def test_take_down_deletes_everything_of_the_customer(session):
    from salesagent.sitegen.live import take_down

    class R2Full(R2):
        def get_paginator(self, _):
            store = self.store

            class P:
                def paginate(self, Bucket, Prefix):
                    return [{"Contents": [{"Key": k} for k in store if k.startswith(Prefix)]}]
            return P()

        def delete_objects(self, Bucket, Delete):
            for o in Delete["Objects"]:
                self.store.pop(o["Key"], None)

        def delete_object(self, Bucket, Key):
            self.store.pop(Key, None)

    lead, spec = _demo(session, "rosa-negle.json")
    other, _ = _demo(session, "studio-lune.json")
    s3 = R2Full()
    s3.store.update({f"{spec.slug}/img/a.webp": b"x", f"owners/{spec.slug}.count": b"{}"})
    go_live(session, SETTINGS, s3, lead.ig_username, "o@x.dk", "da", domain="rosanegle.dk")
    go_live(session, SETTINGS, s3, other.ig_username, "o@y.dk", "da")
    assert take_down(session, SETTINGS, s3, "@" + lead.ig_username) == (spec.slug, "rosanegle.dk")
    assert not [k for k in s3.store if spec.slug in k or "rosanegle" in k]  # site, photos, owner, count, hosts, live
    assert s3.store[f"owners/{other.ig_username}.json"]  # the other customer is untouched
    assert lead.status == st.CANCELLED and session.query(Site).filter_by(business_id=lead.id).one().status == "cancelled"
    with pytest.raises(LiveError, match="no live site"):
        take_down(session, SETTINGS, s3, lead.ig_username)


def test_erase_lead_keeps_only_a_do_not_contact_marker(session):
    from salesagent.core.models import Event, Fact, Identity
    from salesagent.sitegen.live import erase_lead

    class R2Full(R2):
        def get_paginator(self, _):
            store = self.store
            return type("P", (), {"paginate": lambda self, Bucket, Prefix: [
                {"Contents": [{"Key": k} for k in store if k.startswith(Prefix)]}]})()

        def delete_objects(self, Bucket, Delete):
            for o in Delete["Objects"]:
                self.store.pop(o["Key"], None)

        def delete_object(self, Bucket, Key):
            self.store.pop(Key, None)

    lead, spec = _demo(session, "rosa-negle.json")
    lead.phone = "+45 11 22 33 44"
    session.add_all([Fact(business_id=lead.id, field="address", value="Gade 1", source="google_places"),
                     Identity(business_id=lead.id, kind="phone", value="+4511223344"),
                     Identity(business_id=lead.id, kind="ig_username", value=lead.ig_username),
                     Event(business_id=lead.id, kind="outreach.sent")])
    session.commit()
    s3 = R2Full()
    s3.store.update({f"{spec.slug}/index.html": b"x", f"{spec.slug}/img/a.webp": b"x", "other/index.html": b"x"})
    assert erase_lead(session, SETTINGS, s3, "@" + lead.ig_username) == [spec.slug]
    assert list(s3.store) == ["other/index.html"]
    assert session.query(Site).count() == 0 and session.query(Fact).count() == 0
    assert [e.kind for e in session.query(Event).all()] == ["lead.erased"]
    assert [i.kind for i in session.query(Identity).all()] == ["ig_username"]
    assert lead.status == st.DO_NOT_CONTACT and lead.phone is None and lead.name == "(erased on request)"


def test_go_live_needs_their_photos_first(session):
    from salesagent.sitegen.compose import photo_free
    from salesagent.sitegen.spec import SiteSpec

    lead, _ = _demo(session, "rosa-negle.json")
    site = session.query(Site).one()
    site.spec = photo_free(SiteSpec.model_validate(site.spec)).model_dump(mode="json")
    session.commit()
    with pytest.raises(LiveError, match="no photos yet"):
        go_live(session, SETTINGS, R2(), lead.ig_username, "o@x.dk", "da")


def test_restyle_keeps_link_status_and_date_and_adds_nothing_private(session):
    from salesagent.sitegen.compose import photo_free
    from salesagent.sitegen.live import restyle_demos
    from salesagent.sitegen.spec import Service, SiteSpec

    lead, spec = _demo(session, "rosa-negle.json")
    _demo(session, "maison-ondine.json")  # shows the owner's photos: left alone
    site = session.query(Site).filter_by(business_id=lead.id).one()
    old = photo_free(SiteSpec.model_validate(site.spec))
    old.services.append(Service(name="12 Nail Road South"))  # older demos took any bio line for a treatment
    site.spec = old.model_dump(mode="json")
    session.commit()
    before, s3 = site.expires_at, R2()
    assert restyle_demos(session, SETTINGS, s3) == 1 and list(s3.store) == [f"{spec.slug}/index.html"]
    page = s3.store[f"{spec.slug}/index.html"].decode()
    assert f'content="https://salonside.dk/{spec.slug}/"' in page and spec.business.phone not in page and "Nail Road" not in page
    assert (lead.status, site.status, site.expires_at, site.slug) == (st.REPLIED, "published", before, spec.slug)
    session.add(Fact(business_id=lead.id, field="address", value="Testgade 1, 9000 Aalborg", source="google_places"))
    session.commit()
    session.expire(lead)
    assert restyle_demos(session, SETTINGS, s3) == 1  # a wrong city is corrected, the address stays out
    page = s3.store[f"{spec.slug}/index.html"].decode()
    assert "Aalborg" in page and "Testgade" not in page
    assert restyle_demos(session, SETTINGS, s3) == 1  # running it twice changes nothing more
    assert s3.store[f"{spec.slug}/index.html"].decode() == page


def test_barber_names_are_refused_on_a_page_without_a_barber_section(session):
    lead, _ = _demo(session, "rosa-negle.json")
    s3 = R2()
    with pytest.raises(LiveError, match="no barber section"):
        go_live(session, SETTINGS, s3, lead.ig_username, "o@x.dk", "da", team=["Ali"])
    assert s3.store == {}  # nothing published
