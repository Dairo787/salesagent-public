import re
from pathlib import Path

import pytest

from salesagent.sitegen.compose import DS, compose, contrast, fit_accent, load_json, resolve_colors
from salesagent.sitegen.render import render, srcset
from salesagent.sitegen.spec import Business, Image, Profile, Review, Service

SAMPLES = sorted((DS / "samples").glob("*.json"))


def _profile(path: Path) -> Profile:
    return Profile.model_validate_json(path.read_text(encoding="utf-8"))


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
    form = html[html.index('<form class="book"') : html.index("</form>")]
    assert "data-preview" in form and "action=" not in form
    assert spec.action.href == "#book" and spec.alt_action.kind == "instagram"
    assert "Classic manicure" in form and "&#34;tue&#34;: [&#34;10:00&#34;" in form  # real services and hours
    assert "This is only an example" in html


def test_live_booking_form_needs_somewhere_to_send():
    p = _sample("maison-ondine")
    assert compose(p, mode="live").sections[-1].variant == "band"  # no endpoint: their own channel
    html = render(compose(p, mode="live", booking_endpoint="https://book.example/maison"))
    assert '<form class="book" data-reveal method="post" action="https://book.example/maison"' in html
    assert "This is only an example" not in html


def test_own_booking_system_is_kept():
    spec = compose(_sample("atelier-nord"))
    assert spec.action.kind == "url" and spec.sections[-1].variant == "band"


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
    spec = compose(_sample("studio-lune"))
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
    for name, pal in load_json("themes/atelier.json")["palettes"].items():
        for accent in ("", "#FFE14D", "#101010", "#F2F2F2", "#3366FF"):
            c = resolve_colors(pal, accent)
            assert contrast(c["accent"], c["bg"]) >= 4.5, (name, accent)
            assert contrast(c["accent_ink"], c["accent"]) >= 4.5, (name, accent)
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
