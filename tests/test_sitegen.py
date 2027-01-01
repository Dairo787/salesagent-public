import re
from collections import Counter
from pathlib import Path

import pytest

from salesagent.sitegen.compose import (
    DS, compose, contrast, fit_accent, load_json, opening_photo, photo_free, resolve_colors, stock_images,
)
from salesagent.sitegen.live import live_spec
from salesagent.sitegen.render import render, srcset, star_fill
from salesagent.sitegen.spec import Business, Demo, Image, Profile, Review, Service

SAMPLES = sorted((DS / "samples").glob("*.json"))


def _profile(path: Path) -> Profile:
    return Profile.model_validate_json(path.read_text(encoding="utf-8"))


def _cta(spec):
    return next(s for s in spec.sections if s.type == "cta")


def _sample(name: str) -> Profile:
    return _profile(DS / "samples" / f"{name}.json")


@pytest.mark.parametrize("path", SAMPLES, ids=lambda p: p.stem)
def test_every_sample_renders(path):
    spec = compose(_profile(path))
    html = render(spec)
    assert spec.business.name in html
    assert "noindex" in html and 'class="ribbon"' in html  # demo mode is the default
    assert "None" not in html and "Undefined" not in html
    assert not re.search(r"<(ul|ol|dl|p|h[1-4])[^>]*>\s*</\1>", html)  # no empty blocks


def test_name_only_business_still_gives_a_page():
    spec = compose(Profile(business=Business(name="Solo")), mode="live")
    assert [s.type for s in spec.sections] == ["hero"]  # no way to book: no booking section
    html = render(spec)
    assert "Solo" in html and 'class="dock"' not in html and 'id="book"' not in html
    demo = compose(Profile(business=Business(name="Solo")))
    assert [s.type for s in demo.sections] == ["hero", "cta"] and "Solo" in render(demo)


def test_booking_form_sends_nothing_in_a_demo():
    spec = compose(_sample("maison-ondine"))
    html = render(spec)
    form = html[html.index('<form class="book on-base"') : html.index("</form>")]
    assert "data-preview" in form and "action=" not in form
    assert spec.action.href == "#book" and spec.alt_action.kind == "instagram"
    assert "Classic manicure" in form and "&#34;tue&#34;: [&#34;10:00&#34;" in form  # real services and hours
    assert "This is only an example" in html


def test_live_booking_form_needs_somewhere_to_send():
    p = _sample("maison-ondine")
    assert _cta(compose(p, mode="live")).variant == "band"  # no endpoint: their own channel
    html = render(compose(p, mode="live", booking_endpoint="https://book.example/maison"))
    assert '<form class="book on-base" data-reveal method="post" action="https://book.example/maison"' in html
    assert "This is only an example" not in html


def test_own_booking_system_is_kept():
    spec = compose(_sample("atelier-nord"))
    assert spec.action.kind == "url" and _cta(spec).variant == "band"


def test_live_mode_drops_every_demo_mark():
    html = render(compose(_sample("maison-ondine"), mode="live"))
    body = html.split("</style>")[-1]
    assert "noindex" not in html and 'class="ribbon"' not in body and "foot__note" not in body
    assert "©" in html


def test_real_demo_names_the_business_as_unofficial():
    p = _sample("maison-ondine")
    p.sample = False
    html = render(compose(p))
    assert "not the official website of Maison Ondine" in html


def test_missing_prices_are_not_invented():
    spec = compose(_sample("studio-lune"), mode="live")
    html = render(spec)
    assert "__price" not in html.split("</style>")[-1]  # no price markup in the body
    assert "Message for prices" in html
    assert not {"reviews", "intro", "about"} & {s.type for s in spec.sections}


def test_review_without_a_source_is_dropped():
    p = Profile(
        business=Business(name="X", handle="x"),
        reviews=[Review(text="Great", author="A", source=""), Review(text="Fine", author="B", source="Google")],
    )
    spec = compose(p)
    assert [r.author for r in spec.reviews] == ["B"]


def test_sections_can_be_removed_and_reordered():
    spec = compose(_sample("maison-ondine"))
    spec.sections = [s for s in reversed(spec.sections) if s.type != "gallery"]
    html = render(spec)
    assert ".gal--" not in html and 'id="gallery"' not in html  # its CSS is not shipped either
    assert html.index('id="book"') < html.index('id="services"')


def test_same_business_same_design_and_businesses_differ():
    def look(handle: str) -> tuple:
        d = compose(Profile(business=Business(name="N", handle=handle, industry="nails"))).design
        return (d.palette, d.voice, d.shape, d.heads, d.index)

    assert look("luna.nails") == look("luna.nails")
    assert len({look(f"studio{i}") for i in range(40)}) >= 20


def test_layout_follows_the_photos_available():
    def hero(n: int) -> str:
        imgs = [Image(id=str(i), src=f"https://x/{i}.jpg", w=2000, h=2500, quality=0.9) for i in range(n)]
        return compose(Profile(business=Business(name="N", handle="h"), images=imgs)).sections[0].variant

    assert hero(0) == "type"
    assert hero(1) in {"cover", "split"}
    low = [Image(id="a", src="https://x/a.jpg", w=600, h=600, quality=0.3)]
    spec = compose(Profile(business=Business(name="N", handle="h"), images=low))
    assert spec.sections[0].variant == "type"  # a poor photo is never used as the hero


def test_pins_override_the_composer():
    p = _sample("maison-ondine")
    p.design = {"palette": "noir", "voice": "press", "hero": "cover"}
    spec = compose(p)
    assert (spec.design.palette, spec.design.voice, spec.sections[0].variant) == ("noir", "press", "cover")


def test_colours_stay_readable():
    for name, pal in [x for t in ("atelier", "barber") for x in load_json(f"themes/{t}.json")["palettes"].items()]:
        for accent in ("", "#FFE14D", "#101010", "#F2F2F2", "#3366FF"):
            c = resolve_colors(pal, accent)
            assert contrast(c["accent"], c["bg"]) >= 4.5, (name, accent)
            assert contrast(c["accent_ink"], c["accent"]) >= 4.5, (name, accent)
            assert contrast(c["on_deep"], c["deep"]) >= 7 and contrast(c["pop"], c["deep"]) >= 4.5, (name, accent)
            assert contrast(c["pop_ink"], c["pop"]) >= 4.5, (name, accent)
        assert contrast(pal["muted"], pal["bg"]) >= 4.5, name
    assert fit_accent("#A0492B", "#F2EDE3") == "#A0492B"  # an already readable brand colour is kept


def test_srcset_never_upscales():
    img = Image(id="a", src="https://x/a-1600.jpg", src_template="https://x/a-{w}.jpg", w=1000)
    assert srcset(img) == "https://x/a-480.jpg 480w, https://x/a-800.jpg 800w, https://x/a-1000.jpg 1000w"
    assert srcset(Image(id="b", src="https://x/b.jpg")) == ""


def test_business_text_is_escaped():
    p = Profile(business=Business(name="<script>x</script>", handle="h"), services=[Service(name="<b>cut</b>")])
    html = render(compose(p))
    assert "<script>x</script>" not in html and "<b>cut</b>" not in html


def _bare(**kw):
    b = {"name": "Luna Nails", "handle": "luna", "industry": "nails", "rating": "4.9", "rating_count": "213",
         "rating_source": "Google", **kw}
    return photo_free(compose(Profile(business=Business(**b), images=stock_images("nails", "luna"),
                                      services=[Service(name="Gel manicure")])))


def test_short_menu_is_filled_with_marked_examples_that_never_go_live():
    spec = _bare()
    names = [(s.name, s.example) for s in spec.services]
    assert names[0] == ("Gel manicure", False) and len(names) == 5 and all(x for _, x in names[1:])
    assert sum(n == "Gel manicure" for n, _ in names) == 1
    html = render(spec).split("</style>")[-1]
    assert html.count('class="tag"') == 4 and "Rows marked Example" in html
    live = live_spec(spec, "https://x/book/luna", "https://x/luna/")
    assert [s.name for s in live.services] == ["Gel manicure"]
    page = render(live).split("</style>")[-1]
    assert 'class="tag"' not in page and "Your price" not in page and "demo-note" not in page and "Pedicure" not in page


def test_google_rating_shows_only_when_it_helps():
    assert "213 Google reviews" in render(_bare()) and "213 Google reviews" not in render(_bare(rating="3.9"))
    for weak in ({"rating": "3.9"}, {"rating_count": "1"}):
        assert "reviews" not in {s.type for s in _bare(**weak).sections}


def test_salons_in_one_trade_open_with_different_photos():
    used = Counter()
    for i in range(40):
        b = Business(name="Luna", handle=f"salon{i}", industry="nails", city="Leeds")
        spec = photo_free(compose(Profile(business=b, images=stock_images("nails", b.handle, used))))
        used[opening_photo(spec.model_dump()["sections"])] += 1
    pool = [x for x in load_json("stock.json")["nails"] if x.get("hero")]
    assert "" not in used and max(used.values()) <= 40 // len(pool) + 2


def test_every_stock_photo_is_listed_once_and_square_ones_can_open():
    stock = load_json("stock.json")
    ids = [x["photo"] for photos in stock.values() for x in photos]
    assert any(i.focal[1] < 0.5 for i in stock_images("beauty"))  # faces stay in view in wide crops
    assert len(ids) == len(set(ids)) and all(x["alt"] and x["w"] and x["h"] for v in stock.values() for x in v)
    square = [Image(id=str(n), src="s", w=1200, h=1200, quality=0.9) for n in range(5)]
    wide = Image(id="wide", src="s", w=1200, h=1000, quality=0.95)
    spec = compose(Profile(business=Business(name="Luna"), images=[wide, *square], design={"hero": "split"}))
    assert opening_photo(spec.model_dump()["sections"]) == "0"


def test_stars_show_the_rating_and_no_more():
    html = render(_bare(rating="4.3"))
    assert '<svg width="86.0"' in html and '<svg width="100.0"' not in html
    assert star_fill("4,9") == 98 and star_fill("5.0") == 100 and star_fill("") == 0


def test_stock_photos_are_never_called_their_work():
    for trade in ("nails", "hair", "beauty", "lashes_brows", "barber"):
        for lang, neutral in (("en", "Gallery"), ("da", "Galleri")):
            b = Business(name="Luna", handle="luna", industry=trade, lang=lang)
            html = render(photo_free(compose(Profile(business=b, images=stock_images(trade, "luna")))))
            assert neutral in html
            assert not re.search("Recent work|From the chair|Seneste arbejde|Fra stolen", html)
    own = render(compose(_sample("rosa-negle")))  # their own photos keep the proud title
    assert "Seneste arbejde" in own


def test_demo_says_how_to_go_on_and_that_nothing_is_sent():
    spec = _bare()
    html = render(spec.model_copy(update={"demo": Demo(expires="2027-01-28")}))
    assert "reply to our message on Instagram" in html and "nothing is sent" in html
    assert "28 January 2027" in html and "2027-01-28" not in html
    assert 'type="submit" disabled' in html  # without JavaScript a demo form cannot post anywhere
    live = render(live_spec(spec, "https://x/book/luna", "https://x/luna/")).split("</style>")[-1]
    assert "nothing is sent" not in live and 'type="submit" disabled' not in live and "our message" not in live


def test_each_trade_has_its_own_opening_line():
    for lang in ("en", "da"):
        for key in ("hero.form", "hero.url"):
            lines = [load_json(f"industries/{t}.json")["vocab"][lang][key]
                     for t in ("nails", "hair", "beauty", "lashes_brows", "barber")]
            assert len(set(lines)) == 5


def test_demo_from_before_the_redesign_still_renders():
    spec = compose(_sample("maison-ondine"))
    for role in ("deep", "on_deep", "pop", "pop_ink"):
        del spec.design.colors[role]
    assert "--b-deep:#" in render(spec)


def _barbershop(**kw):
    b = Business(name="Harbour Barbers", handle="harbour", industry="barber", lang="en", city="Leeds")
    return photo_free(compose(Profile(business=b, images=stock_images("barber", "harbour"), **kw)))


def test_barbers_get_the_black_look_and_an_example_team():
    spec = _barbershop()
    assert spec.design.theme == "barber" and spec.design.colors["scheme"] == "dark"
    assert _bare().design.theme == "atelier" and "team" not in {s.type for s in _bare().sections}
    team = next(s for s in spec.sections if s.type == "team").props["images"]
    shown = [i for s in spec.sections for i in [s.props.get("image", ""), *s.props.get("images", [])] if i]
    assert len(team) == 3 and len(shown) == len(set(shown))  # no photo twice on a page
    html = render(spec)
    assert 'data-barber="Barber 1"' in html and 'name="barber" value="Barber 3"' in html
    assert "Name, photo and speciality go here" in html and "This is an example menu" in html
    mixed = render(_barbershop(services=[Service(name="Cut throat shave")])).split("</style>")[-1]
    assert mixed.count('<span class="tag">Example</span>') == 6  # 5 example rows and the team, never the real service


def test_example_barbers_never_go_live():
    demo = _barbershop()
    live = live_spec(demo, "https://x/book/h", "https://x/h/")
    assert "team" not in {s.type for s in live.sections} and 'name="barber"' not in render(live)
    html = render(live_spec(demo, "https://x/book/h", "https://x/h/", team=["Ali", "Sam"]))
    assert 'name="barber" value="Ali"' in html and "Barber 1" not in html and "speciality go here" not in html
    section = html.split('id="team"')[1].split("</section>")[0]
    assert "<img" not in section  # a stock face is not Ali
