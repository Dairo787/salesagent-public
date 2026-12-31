"""Real-lead site building: hours, names, fact checks, photos, and the full path with fakes."""
import re

import io
import json

import httpx
import pytest
from PIL import Image as PILImage
from PIL import ImageDraw

from salesagent.core import status as st
from salesagent.core.config import Settings
from salesagent.core.models import Business as Lead
from salesagent.core.models import Fact, Site, SourceSnapshot
from salesagent.sitegen.assets import Photo, accent_from, drop_duplicates, measure
from salesagent.sitegen.content import Sources, check_services, clean_text, services_from_bio, treatment_name, write_content
from salesagent.sitegen.leads import alt_from_caption, build_sites, clean_name, hours_from_periods, place_city, preview_slug, short_name, used_openings
from salesagent.sitegen.spec import Service

MIA_BIO = "✨ Manicure med shellac \n✨ Pedicure med Shellac \n✨ Bio Sculpture Gel \n✨ Lash Lift\n✨ Ring 12 34 56 78"


def _period(day, oh, om, ch, cm, cday=None):
    return {"open": {"day": day, "hour": oh, "minute": om}, "close": {"day": day if cday is None else cday, "hour": ch, "minute": cm}}


def test_hours_from_google_periods():
    rows = hours_from_periods([_period(1, 8, 30, 17, 0), _period(6, 10, 0, 16, 0)])
    assert [r.day for r in rows] == ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
    assert (rows[0].open, rows[0].close, rows[0].closed) == ("08:30", "17:00", False)
    assert rows[1].closed and rows[6].closed and rows[5].open == "10:00"


def test_suspicious_hours_are_left_out():
    assert hours_from_periods([_period(1, 9, 0, 17, 0), _period(5, 0, 0, 0, 0, cday=6)]) == []  # "open 24 hours"
    assert hours_from_periods([_period(1, 9, 0, 12, 0), _period(1, 13, 0, 17, 0)]) == []  # lunch break
    assert hours_from_periods([{"open": {"day": 0, "hour": 0, "minute": 0}}]) == []  # always-open marker
    assert hours_from_periods(None) == []


def test_names_and_alt_text_are_cleaned():
    assert clean_name("Nora Hair | Makeup | Lashes | Brows") == "Nora Hair"
    assert clean_name("🌷🌷MIA’s MANICURE & PEDICURE 🌷🌷") == "MIA’s MANICURE & PEDICURE"
    assert alt_from_caption("Christmas nails ideas 🎄🎄\n\n#christmasnails #manicure") == "Christmas nails ideas"


def test_shown_name_is_what_would_stand_on_the_sign():
    for raw, city, shown in [
        ("Nora Beauty - Skønhedsklinik i Aarhus C", "Aarhus", "Nora Beauty"),
        ("Nora Studio / Permanent Makeup and Lash Extensions", "Leeds", "Nora Studio"),
        ("Nora Salon_ Nora Nail Bar (Kensington, London)", "London", "Nora Salon"),
        ("Hair & Beauty v/Nora - N. Hansen", "Odense", "Hair & Beauty"),
        ("Nora Lashes & Brows in Leeds", "Leeds", "Nora Lashes & Brows"),
        ("Salon Nora ApS", "Odense", "Salon Nora"), ("Salon Nora ApS - Odense", "Odense", "Salon Nora"),
        ("Nora \u0392eauty", "Leeds", "Nora Beauty"),  # Greek capital beta
        # nothing to cut
        ("Nora Nails Leeds", "Leeds", "Nora Nails Leeds"), ("High-end nails", "Leeds", "High-end nails"),
        ("brow+testlab", "Leeds", "brow+testlab"), ("24/7 Barber", "Leeds", "24/7 Barber"), ("Νόρα", "Leeds", "Νόρα"),
    ]:
        assert short_name(raw, city) == shown and short_name(shown, city) == shown


def test_city_follows_the_google_address():
    assert place_city("København", "Testgade 1, 8000 Aarhus C") == "Aarhus"
    assert place_city("København", "Testgade 1, 2500 København") == "København"
    assert place_city("Beder", "Testgade 1, 8330 Aarhus") == "Beder"  # a town inside the area keeps its own name
    assert place_city("Leeds", "1 Test St, Leeds LS1 1AA") == "Leeds" and place_city("Odense", "") == "Odense"


def test_openings_of_other_demos_are_counted(session):
    leads = [Lead(name=f"Nora {n}", ig_username=f"nora{n}") for n in range(3)]
    session.add_all(leads)
    session.flush()
    spec = {"sections": [{"type": "hero", "props": {"image": "a"}}]}
    for lead, status in zip(leads, ("published", "expired", "built")):
        session.add(Site(business_id=lead.id, version=1, slug=lead.ig_username, spec=spec, status=status))
    session.flush()
    assert used_openings(session) == {"a": 2} and used_openings(session, leads[0].id) == {"a": 1}


def test_preview_slug_is_readable_and_unique(session):
    a, b = Lead(name="Nora Hair", ig_username="nora"), Lead(name="Nora Hair", ig_username="nora.cph")
    session.add_all([a, b])
    session.flush()
    assert preview_slug(session, a, "Nora Hair") == "nora-hair"
    session.add(Site(business_id=a.id, version=1, slug="nora-hair", spec={}))
    session.flush()
    assert preview_slug(session, b, "Nora Hair") == "nora-hair-2"  # same name, other studio
    assert preview_slug(session, a, "Nora Hair") == "nora-hair"  # rebuild keeps its address


def test_services_must_come_from_the_sources():
    got = check_services([
        Service(name="Manicure med shellac", price="350 kr"),  # named, price invented
        Service(name="Pedicure med Shellac", price="400 kr"),  # named, price in sources
        Service(name="Hot stone massage"),  # never mentioned
    ], MIA_BIO + "\nPedicure 400 kr")
    assert [(s.name, s.price) for s in got] == [("Manicure med shellac", ""), ("Pedicure med Shellac", "400 kr")]


def test_claims_and_numbers_need_a_source():
    src = "Neglestudie på Østerbro. 10 years experience."
    out = clean_text("Vi har 10 års erfaring. Vi er Københavns bedste studie. Over 5000 glade kunder.", src, 400)
    assert out == "Vi har 10 års erfaring."
    assert clean_text("x" * 50, "x", 10) == ""  # too long: dropped, not cut mid-sentence


def test_services_from_bio_lines():
    names = [s.name for s in services_from_bio(MIA_BIO, "nails")]
    assert names == ["Manicure med shellac", "Pedicure med Shellac", "Bio Sculpture Gel", "Lash Lift"]


@pytest.mark.parametrize("line, shown", [
    ("Brow Lamination", "Brow Lamination"), ("LASHES", "Lashes"), ("CND Shellac", "CND Shellac"), ("BIAB", "BIAB"),
    ("Brows&lashes", "Brows & lashes"), ("\U0001d67d\U0001d68a\U0001d692\U0001d695\U0001d69c", "Nails"),
    ("12 Nail Road South", ""), ("Neglevej 4", ""), ("TOP LASH ARTIST", ""), ("Brand Ambassador lashbrand", ""),
    ("Luxury Nail Salon", ""), ("Lashes by Test", ""), ("Vippetekniker", ""), ("Lashesbytest.lab", ""),
    ("Avanceret hudpleje. Synlige resultater", ""), ("Kosmetolog/hudterapeut", ""),
])
def test_a_menu_row_is_a_treatment_in_plain_letters(line, shown):
    assert treatment_name(line) == shown


def _jpeg(color=(200, 120, 140), size=(1080, 1350), stripes=True, seed=0) -> bytes:
    img = PILImage.new("RGB", size, color)
    if stripes:
        d = ImageDraw.Draw(img)
        for x in range(seed % 7, size[0], 23 + seed):
            d.line([(x, 0), (x + 200, size[1])], fill=(30, 30, 30), width=3)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    return buf.getvalue()


def test_photo_measures_and_duplicates():
    sharp, flat = Photo(id="a", url="", data=_jpeg()), Photo(id="b", url="", data=_jpeg(stripes=False))
    copy = Photo(id="c", url="", data=_jpeg())
    for p in (sharp, flat, copy):
        measure(p)
    assert (sharp.w, sharp.h) == (1080, 1350) and sharp.quality > flat.quality
    assert len(drop_duplicates([sharp, copy, flat])) == 2


def test_accent_from_logo():
    assert accent_from(_jpeg(color=(190, 40, 90), stripes=False)).startswith("#")
    assert accent_from(_jpeg(color=(240, 240, 240), stripes=False)) == ""  # grey logo: keep theme accent


def test_free_texts_use_only_facts():
    src = Sources(name="Mia", industry="nails", lang="da", city="København", seed="mia", bio=MIA_BIO,
                  facts={"rating": 4.9, "rating_count": 71})
    c = write_content(src, [], client=None)
    assert not c.used_ai and len(c.services) == 4 and c.texts.tagline == ""
    first, second = c.texts.intro.split("\n\n")
    assert "Mia" in first and "København" in first and "manicure med shellac" in first
    assert "71" in second and "4,9" in second
    assert write_content(src, [], client=None).texts == c.texts  # same business, same words
    bare = write_content(Sources(name="Mia", industry="nails", lang="da"), [], client=None)
    assert bare.texts.intro == ""  # no city, no services, no rating: nothing to say


def test_low_or_thin_rating_is_not_quoted():
    src = Sources(name="Mia", industry="nails", lang="en", city="Odense", facts={"rating": 4.9, "rating_count": 3})
    assert "4.9" not in write_content(src, []).texts.intro


def test_bio_sentence_becomes_text():
    line = "Opnå din drømmehud ved hjælp af effektive og dokumenterede behandlinger"  # 72 chars: too long for a tagline
    bio = f"✨Kosmetolog\n📍H.C Ørsteds Vej 66\n🫧{line}\n👇Book din næste behandling her👇"
    c = write_content(Sources(name="Skin", industry="beauty", lang="da", city="Frederiksberg", bio=bio), [])
    assert c.texts.tagline == "" and c.texts.intro.startswith(line)
    short = write_content(Sources(name="S", industry="beauty", lang="da", bio="Rolige behandlinger for travle mennesker"), [])
    assert short.texts.tagline == "Rolige behandlinger for travle mennesker"


def test_industry_from_bio_and_hashtags():
    hair = Sources(name="Nina", industry="lashes_brows", lang="da", bio="Frisør i Valby • balayage og farve",
                   captions=["Balayage #hair #balayage", "Soft waves #hairstyle", "Brows #brows",
                             "Blonde #hair #hairsalon", "Keratin #hair", "Long hair #hairstyle"])
    assert write_content(hair, []).industry == "hair"
    mixed = Sources(name="Nora", industry="lashes_brows", lang="da", bio="Hair • Makeup • Lashes • Brows",
                    captions=["Brows #brows", "Lash lift #lashes", "Balayage #hair", "Blonde #hair"])
    assert write_content(mixed, []).industry == "beauty"
    mia = Sources(name="Mia", industry="nails", lang="da", bio=MIA_BIO)
    assert write_content(mia, []).industry == ""  # agrees with the category: nothing to change


def test_ocr_spots_text_graphics():
    pytest.importorskip("rapidocr_onnxruntime")
    from PIL import ImageFont
    from salesagent.sitegen.assets import TEXT_AREA_MAX, text_area

    img = PILImage.new("RGB", (1080, 1080), (245, 235, 225))
    d = ImageDraw.Draw(img)
    font = ImageFont.load_default(size=90)
    for i, line in enumerate(["DECEMBER", "TILBUD 799 KR", "BOOK NU"]):
        d.text((120, 250 + i * 160), line, fill=(40, 30, 30), font=font)
    buf = io.BytesIO()
    img.save(buf, "JPEG")
    assert text_area(Photo(id="f", url="", data=buf.getvalue())) >= TEXT_AREA_MAX
    assert text_area(Photo(id="p", url="", data=_jpeg())) < TEXT_AREA_MAX


class FakeAI:
    """Stands in for anthropic.Anthropic: one structured reply, invented parts included."""

    def __init__(self):
        reply = {
            "industry": "nails",
            "tagline": "Negle med ro på, midt på Østerbro",
            "intro": "Manicure og pedicure med shellac. Byens bedste negle.",
            "about": "",
            "services": [{"name": "Manicure med shellac", "price": "299 kr", "duration": "", "description": "", "group": ""},
                         {"name": "Diamond facial", "price": "", "duration": "", "description": "", "group": ""}],
            "photos": [{"index": i, "use": i != 1, "quality": 0.9, "kind": "work", "alt": f"Negle {i}",
                        "focal_x": 0.5, "focal_y": 0.4} for i in range(6)],
        }
        msg = type("M", (), {"stop_reason": "end_turn",
                             "content": [type("T", (), {"type": "text", "text": json.dumps(reply)})()]})()
        self.beta = type("B", (), {"messages": type("Msgs", (), {"create": lambda _s, **kw: msg})()})()


def _mia(session, photo_ok=True):
    lead = Lead(name="Mia's Manicure & Pedicure", category="nails", city="København", language="da",
                ig_username="mia.nails", phone="+45 12 34 56 78", status=st.QUALIFIED, score=90)
    session.add(lead)
    session.flush()
    media = [{"id": f"m{i}", "media_type": "IMAGE", "media_url": f"https://cdn.test/m{i}.jpg",
              "caption": "Shellac negle #nails", "permalink": f"https://instagram.com/p/{i}"} for i in range(6)]
    for field, value, source in [
        ("ig_profile", {"biography": MIA_BIO, "profile_picture_url": "https://cdn.test/avatar.jpg"}, "instagram"),
        ("ig_media", media, "instagram"), ("address", "Eksempelvej 1, 2100 København", "google_places"),
        ("rating", 5.0, "google_places"), ("rating_count", 71, "google_places"), ("name", lead.name, "google_places"),
        ("website", "https://mia.onlinebooq.dk/", "google_places"),
    ] + ([("photo_ok", True, "manual")] if photo_ok else []):
        session.add(Fact(business_id=lead.id, field=field, value=value, source=source))
    session.add(SourceSnapshot(business_id=lead.id, source="google_places", payload={
        "regularOpeningHours": {"periods": [_period(d, 9, 0, 17, 0) for d in range(1, 6)]}}))
    session.commit()
    fetched = []

    def serve(request):
        fetched.append(request.url.path)
        name = request.url.path.strip("/")
        if name == "avatar.jpg":
            return httpx.Response(200, content=_jpeg(color=(190, 40, 90), stripes=False))
        return httpx.Response(200, content=_jpeg(seed=int(name[1]) * 3 + 1))

    return lead, httpx.Client(transport=httpx.MockTransport(serve)), fetched


def test_full_lead_to_site(session, tmp_path):
    lead, http, _ = _mia(session)
    [r] = build_sites(session, Settings(site_base_url="https://demo.test"), http, tmp_path, ai_client=FakeAI())
    assert not r.error and r.used_ai and r.version == 1
    html = (tmp_path / r.slug / "index.html").read_text()
    assert "Byens bedste" not in html and "Negle med ro på" in html  # unbacked claim dropped
    assert "Diamond facial" not in html and "299 kr" not in html  # invented service and price dropped
    assert "mia.onlinebooq.dk" in html and '<form class="book"' not in html  # own booking system kept
    assert "17:00" in html and "noindex" in html and r.slug == "mias-manicure-pedicure"
    assert 'og:image" content="https://demo.test/mias-manicure-pedicure/og.jpg"' in html
    assert "Et udkast til en hjemmeside for Mia" in html
    assert PILImage.open(tmp_path / r.slug / "og.jpg").size == (1200, 630)
    assert len(list((tmp_path / r.slug / "img").glob("m1-*"))) == 0  # photo the review rejected
    assert session.query(Site).count() == 1 and lead.status == st.SITE_BUILT


def test_demo_without_their_ok_has_no_photos_texts_or_contact(session, tmp_path):
    lead, http, fetched = _mia(session, photo_ok=False)
    [r] = build_sites(session, Settings(site_base_url="https://demo.test"), http, tmp_path, ai_client=FakeAI())
    assert not r.error and fetched == []  # their photos and profile picture are not even downloaded
    html = (tmp_path / r.slug / "index.html").read_text()
    imgs = re.findall(r'<img[^>]+src="([^"]+)"', html)
    assert imgs and all(i.startswith("https://images.unsplash.com/") for i in imgs)  # stock photos only
    assert "og.jpg" not in html  # the link preview shows stock too
    assert not (tmp_path / r.slug / "img").exists() and not (tmp_path / r.slug / "og.jpg").exists()
    assert "Eksempelvej" not in html and "12 34 56 78" not in html and "tel:" not in html  # no contact
    assert "Negle med ro på" not in html and "Manicure og pedicure" not in html  # no copied texts
    assert "17:00" in html and "Mia" in html and "mia.onlinebooq.dk" in html  # facts and their booking link stay


def test_trade_in_the_name_beats_the_category_google_gave():
    from salesagent.sitegen.content import Sources, detect_industry

    def trade(name, category, google="", **more):
        return detect_industry(Sources(name=name, industry=category, lang="en", google_type=google, **more))

    assert trade("Nora Hair", "beauty") == "hair"
    assert trade("Nora Hair", "barber") == "barber"  # hair is what barbers do too
    assert trade("Nora Nails & Lashes", "beauty") == "beauty"
    assert trade("Studio Nora", "nails") == "nails"
    assert trade("Nora Skønhedsklinik", "nails") == "beauty"
    # hair or barber: Google's type, then the name, then what the posts are about
    assert trade("Nora Barber", "hair", "barber_shop") == "barber"
    assert trade("Nora Barber", "hair", "hair_salon") == "barber"
    assert trade("M&N Frisør", "barber", "barber_shop", captions=["#frisør #frisør #hairstyle #barber"]) == "barber"
    assert trade("Nora", "beauty", "hair_salon", captions=["Skin fade #barberlife #barber #hud"]) == "barber"
    assert trade("Nora Frisør", "barber", "hair_salon", captions=["Balayage #barber #frisør"]) == "hair"
    assert trade("Nora Hair", "hair", full_name="Nora Hair | Makeup | Lashes", bio="Hair Makeup Lashes") == "beauty"
