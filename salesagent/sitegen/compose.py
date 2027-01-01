"""compose(): Profile -> SiteSpec.

Decides everything visual, with no AI and no randomness between runs: the same
business always gets the same site. Two kinds of rule:

- content rules: a section or variant is only allowed if the business has what it
  needs (enough photos, prices, a sourced review ...). Missing facts drop the
  section; nothing is ever invented.
- identity rules: among what is allowed, palette, typography, shapes, section
  order and layouts are picked from weights (theme x industry) using a seed made
  from the business handle, so two businesses rarely get the same combination.
"""

from __future__ import annotations

import colorsys
import json
import random
import re
import unicodedata
from collections import Counter
from functools import lru_cache
from pathlib import Path
from typing import Optional

from salesagent.sitegen.spec import Action, Business, Demo, Design, Image, Profile, Section, Service, SiteSpec, Texts

DS = Path(__file__).resolve().parents[2] / "design-system"
MIN_QUALITY = 0.4
MAX_GALLERY = 8
GRID_COUNTS = (8, 6, 4)
MENU_ROWS = 6
TEAM = 3  # example barbers in a demo
MIN_RATING, MIN_REVIEWS = 4.3, 5  # below this a rating does not help the salon: leave it out


@lru_cache
def load_json(rel: str) -> dict:
    return json.loads((DS / rel).read_text(encoding="utf-8"))


def load_industry(name: str) -> dict:
    path = DS / "industries" / f"{name}.json"
    return load_json(f"industries/{name if path.exists() else 'generic'}.json")


# ---- colour -----------------------------------------------------------------

_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


def _rgb(hex_: str) -> tuple[float, float, float]:
    return tuple(int(hex_[i : i + 2], 16) / 255 for i in (1, 3, 5))  # type: ignore[return-value]


def _hex(rgb: tuple[float, float, float]) -> str:
    return "#" + "".join(f"{round(max(0.0, min(1.0, c)) * 255):02X}" for c in rgb)


def _luminance(hex_: str) -> float:
    return sum(
        k * (c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
        for k, c in zip((0.2126, 0.7152, 0.0722), _rgb(hex_))
    )


def contrast(a: str, b: str) -> float:
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def _mix(a: str, b: str, t: float) -> str:
    return _hex(tuple(x + (y - x) * t for x, y in zip(_rgb(a), _rgb(b))))  # type: ignore[arg-type]


def fit_accent(accent: str, bg: str, target: float = 4.5) -> str:
    """Keep the brand hue, move lightness away from the background until text in it is readable."""
    h, l, s = colorsys.rgb_to_hls(*_rgb(accent))
    step = -0.02 if _luminance(bg) > 0.4 else 0.02
    out = accent
    while contrast(out, bg) < target and 0.02 < l < 0.98:
        l += step
        out = _hex(colorsys.hls_to_rgb(h, l, s))
    return out


def _tone(hex_: str, lightness: float) -> str:
    h, _, s = colorsys.rgb_to_hls(*_rgb(hex_))
    return _hex(colorsys.hls_to_rgb(h, lightness, min(s, 0.6)))


def resolve_colors(palette: dict, accent: str = "") -> dict[str, str]:
    bg, ink, deep, pop = (palette[k] for k in ("bg", "ink", "deep", "pop"))
    if _HEX.match(accent or ""):  # a brand colour sets the dark and the pop tone too, so the page stays one family
        if palette["scheme"] == "light":
            deep = _tone(accent, 0.15)
        pop = fit_accent(_tone(accent, 0.8), deep, 7)
    acc = fit_accent(accent if _HEX.match(accent or "") else palette["accent"], bg)
    return {
        "scheme": palette["scheme"],
        "bg": bg,
        "surface": palette["surface"],
        "ink": ink,
        "muted": palette["muted"],
        "line": _mix(bg, ink, 0.16),
        "accent": acc,
        "accent_ink": max((bg, ink, "#FFFFFF", "#111111"), key=lambda c: contrast(c, acc)),
        "deep": deep,
        "on_deep": max((bg, ink, "#FFFFFF"), key=lambda c: contrast(c, deep)),
        "pop": pop,
        "pop_ink": max((deep, "#111111", "#FFFFFF"), key=lambda c: contrast(c, pop)),
        "img_filter": palette.get("img_filter", "none"),
    }


# ---- picking ----------------------------------------------------------------


def _pick(seed: str, axis: str, weights: dict[str, float], pin: str = "") -> str:
    if pin in weights:  # a pin beats the weights, but not the content rules that built this list
        return pin
    options = {k: w for k, w in weights.items() if w > 0}
    if not options:
        raise ValueError(f"no option left for {axis}")
    rng = random.Random(f"{seed}:{axis}")  # str seed: stable across runs and machines
    return rng.choices(list(options), list(options.values()))[0]


def _only(weights: dict[str, float], allowed: set[str]) -> dict[str, float]:
    return {k: w for k, w in weights.items() if k in allowed}


def rating_helps(b: Business) -> bool:
    return bool(b.rating and b.rating_source) and float(b.rating.replace(",", ".")) >= MIN_RATING and (
        not b.rating_count or int(b.rating_count) >= MIN_REVIEWS)


def with_examples(services: list[Service], industry: str, lang: str) -> list[Service]:
    """Fill a short menu up to MENU_ROWS with usual treatments for the trade ("name | what it is"), marked as examples."""
    names = load_industry(industry).get("examples", {})
    known = {w for s in services for w in re.findall(r"\w{4,}", s.name.lower())}
    extra = [n for n in names.get(lang) or names.get("en", []) if not known & set(re.findall(r"\w{4,}", n.split(" | ")[0].lower()))]
    return services + [Service(name=n, description=d, example=True) for n, _, d in (x.partition(" | ") for x in extra[: max(0, MENU_ROWS - len(services))])]


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "site"


def resolve_action(b) -> Optional[Action]:
    if b.booking_url:
        return Action(kind="url", href=b.booking_url)
    if b.whatsapp:
        return Action(kind="whatsapp", href=f"https://wa.me/{re.sub(r'[^0-9]', '', b.whatsapp)}")
    if b.handle:
        return Action(kind="instagram", href=f"https://ig.me/m/{b.handle}")
    if b.phone:
        return Action(kind="phone", href="tel:" + re.sub(r"[^0-9+]", "", b.phone))
    if b.email:
        return Action(kind="email", href=f"mailto:{b.email}")
    return None


def _wide_enough(img: Image, px: int) -> bool:
    return img.w == 0 or img.w >= px  # unknown size: trust the quality score


def _headline_size(text: str) -> str:
    longest = max((len(w) for w in text.split()), default=0)
    n = len(text)
    if n <= 10:
        return "xl"
    if n <= 22 and longest <= 11:
        return "lg"
    if n <= 44:
        return "md"
    return "sm"


# ---- compose ----------------------------------------------------------------

# a bio line about how to book ("DM to book") is wrong as a headline on a page with its own booking button
_HOW_TO_BOOK = re.compile(r"\b(dm|dms|book|booking|bookings|bestil|booke?|ring|call|whatsapp|link)\b", re.I)


def how_to_book(text: str) -> bool:
    return bool(_HOW_TO_BOOK.search(unicodedata.normalize("NFKC", text)))  # NFKC: 𝐃𝐌 -> DM


def pick_headline(tagline: str, name: str) -> str:
    return tagline if 0 < len(tagline) <= 60 and not how_to_book(tagline) else name


def site_texts(texts):
    """The bio line goes under the name and into the search snippet: not when it only says how to book."""
    return texts.model_copy(update={"tagline": ""}) if how_to_book(texts.tagline) else texts



def compose(
    profile: Profile,
    theme: str = "",
    mode: str = "demo",
    demo: Optional[Demo] = None,
    booking_endpoint: str = "",
) -> SiteSpec:
    b = profile.business
    theme = theme or load_industry(b.industry).get("theme", "atelier")  # a trade can have a look of its own
    th = load_json(f"themes/{theme}.json")
    ind = load_industry(b.industry).get("weights", {})
    seed = (b.handle or b.name).lower()
    pins = profile.design

    def weights(axis: str) -> dict[str, float]:
        trade = ind.get(axis)  # a trade that lists an axis gets only the options it lists
        return {k: w * (trade.get(k, 0) if trade else 1) for k, w in th["weights"][axis].items()}

    def pick(axis: str, allowed: Optional[set[str]] = None) -> str:
        w = weights(axis)
        return _pick(seed, axis, _only(w, allowed) if allowed is not None else w, pins.get(axis, ""))

    palette = pick("palette")
    voice = pick("voice")
    shape = pick("shape")

    # ---- images: who plays which role
    pool = sorted((i for i in profile.images if i.quality >= MIN_QUALITY), key=lambda i: -i.quality)
    used: set[str] = set()

    hero_ok = {"type"}
    if any(i.quality >= 0.5 and _wide_enough(i, 800) for i in pool):
        hero_ok.add("split")
    wide = [i for i in pool if i.quality >= 0.7 and i.ratio >= 1.2 and _wide_enough(i, 1400)]
    if wide:  # a portrait photo loses most of itself in a full-width opening
        hero_ok.add("cover")
    collage_pool = [i for i in pool if i.quality >= 0.6 and _wide_enough(i, 700)]
    if len(collage_pool) >= 3 and len(pool) >= 5:
        hero_ok.add("collage")
    if len(pool) >= 3 and "hero" not in pins:
        hero_ok.discard("type")  # enough photos: do not hide them behind a type-only opening
    hero = pick("hero", hero_ok)

    headline = pick_headline(profile.texts.tagline, b.name)
    hero_props: dict = {"headline": headline, "size": _headline_size(headline)}
    if hero == "cover":
        hero_props["image"] = wide[0].id
        used.add(wide[0].id)
    elif hero == "split":
        ok = [i for i in pool if i.quality >= 0.5 and _wide_enough(i, 800)]
        img = next((i for i in ok if i.ratio <= 1), ok[0])  # a portrait or square photo fills the tall slot best
        hero_props["image"] = img.id
        used.add(img.id)
    elif hero == "collage":
        main = next((i for i in collage_pool if i.ratio <= 1), collage_pool[0])
        rest = [i for i in collage_pool if i.id != main.id][:2]
        hero_props["images"] = [main.id] + [i.id for i in rest]
        used.update(hero_props["images"])

    about_img = None
    if profile.texts.about:
        free = [i for i in pool if i.id not in used]
        about_img = next((i for i in free if i.kind == "person"), None) or next(
            (i for i in free if i.kind == "interior"), None
        )
        if about_img:
            used.add(about_img.id)

    faces = []  # example barbers: stock photos only, an owner's own photo is not a portrait we can name
    if mode == "demo" and not profile.team and any("team" in a for a in th["arrangements"].values()):
        faces = [i for i in pool if i.kind == "person" and i.source == STOCK and i.id not in used][:TEAM]
        used.update(i.id for i in faces)

    free = [i for i in pool if i.id not in used]
    side = next((i for i in free if i.ratio < 1), None) if len(free) >= 6 else None  # photo beside the price list
    if side:
        used.add(side.id)
    gal = [i for i in free if i.id not in used][:MAX_GALLERY]
    n = len(gal)
    gal_ok: set[str] = set()
    if 2 <= n <= 3:
        gal_ok.add("duo")
    if n >= 3:
        gal_ok.add("strip")
    if n >= 4:
        gal_ok.add("grid")
    if n >= 5:
        gal_ok |= {"feature", "masonry"}
    gallery = pick("gallery", gal_ok) if gal_ok else ""
    if gallery == "duo":
        gal = gal[:2]
    elif gallery == "grid":
        gal = gal[: next(c for c in GRID_COUNTS if c <= n)]
    elif gallery == "feature":
        lead = next((i for i in gal if i.ratio > 1.15), gal[0])  # widest slot gets a landscape photo
        gal = [lead] + [i for i in gal if i.id != lead.id][:4]

    # ---- services
    sv = profile.services
    if mode == "demo":
        sv = with_examples(sv, b.industry, b.lang)
    priced = sum(1 for s in sv if s.price)
    services = ""
    if sv:
        if priced >= 4 and priced / len(sv) >= 0.6:
            services = _pick(seed, "services", {"menu": 2, "list": 1}, pins.get("services", ""))
        elif len(sv) >= 3 and not priced and not any(s.description for s in sv):
            services = "index"
        else:
            services = "list"

    reviews = [r for r in profile.reviews if r.text and r.author and r.source][:3]
    rated = rating_helps(b)
    contact = resolve_action(b)
    # Booking request form: shown in demos (as a preview that sends nothing) and on live
    # sites that have somewhere to send it. A business with its own booking system keeps it.
    form = not b.booking_url and (mode == "demo" or bool(booking_endpoint))
    action = Action(kind="form", href="#book") if form else contact
    has_visit = bool(b.address or profile.hours or b.phone or b.email)

    ticker_items = [s.name for s in sv if not s.example][:8]
    ticker_items = ticker_items if len(ticker_items) >= 4 else []
    ticker = bool(ticker_items) and pick("ticker") == "on"

    arr_ok = {"story"}
    if n >= 5:
        arr_ok.add("work")
    if services in ("menu", "list") and len(sv) >= 4:
        arr_ok.add("menu")
    if hero == "type" and gallery and "arrangement" not in pins:
        arrangement = "work" if "work" in arr_ok else "story"  # no hero photo: get photos up early
    else:
        arrangement = pick("arrangement", arr_ok)

    built: dict[str, Optional[Section]] = {
        "hero": Section(type="hero", variant=hero, props=hero_props),
        "ticker": Section(type="ticker", variant="line", props={"items": ticker_items}) if ticker else None,
        "intro": Section(type="intro", variant="statement") if profile.texts.intro else None,
        "services": Section(type="services", variant=services, props={"image": side.id} if side else {})
        if services
        else None,
        "team": Section(type="team", variant="cards", props={"images": [i.id for i in faces]})
        if mode == "demo" or profile.team
        else None,
        "gallery": Section(type="gallery", variant=gallery, props={"images": [i.id for i in gal]})
        if gallery
        else None,
        "about": Section(
            type="about",
            variant="portrait" if about_img else "text",
            props={"image": about_img.id, "flip": _pick(seed, "flip", {"yes": 1, "no": 1}) == "yes"}
            if about_img
            else {},
        )
        if profile.texts.about
        else None,
        "reviews": Section(type="reviews", variant="quotes") if reviews or rated else None,
        "visit": Section(type="visit", variant="card") if has_visit else None,
        "cta": Section(type="cta", variant="form" if form else "band", props={"tone": pick("cta_tone")})
        if action
        else None,
    }
    sections = [built[t] for t in th["arrangements"][arrangement] if built.get(t)]

    return SiteSpec(
        slug=slugify(b.handle or b.name),
        mode=mode,  # type: ignore[arg-type]
        sample=profile.sample,
        demo=demo or Demo(),
        business=b,
        texts=site_texts(profile.texts),
        services=sv,
        images=profile.images,
        reviews=reviews,
        hours=profile.hours,
        team=profile.team,
        action=action,
        alt_action=contact if form else None,
        booking_endpoint=booking_endpoint,
        design=Design(
            theme=theme,
            palette=palette,
            voice=voice,
            shape=shape,
            arrangement=arrangement,
            heads=pick("heads"),
            index=pick("index"),
            colors=resolve_colors(th["palettes"][palette], profile.accent),
        ),
        sections=sections,  # type: ignore[arg-type]
    )


# ---- before the owner said yes ----------------------------------------------

# Their bio texts and their clients' review quotes are theirs; their photos too. Until they say yes, a demo shows
# free Unsplash stock photos (Unsplash License: commercial use, no credit needed) plus facts only: name, city,
# services and prices, opening hours, Google rating.
NOT_WITHOUT_OK = {"intro", "about"}
STOCK = "stock:unsplash"


def stock_images(industry: str, seed: str = "", used: Optional[Counter] = None) -> list[Image]:
    """Example photos for the trade, served from Unsplash's own image CDN (nothing to store or upload).

    The order depends on the business; `used` counts the photos other demos open with (see opening_photo),
    and the least used ones come first, so an opening photo repeats only when the pool runs out.
    """
    stock = load_json("stock.json")
    photos = list(stock.get(industry) or stock["beauty"])
    random.Random(f"{seed}:stock").shuffle(photos)
    fit = sorted((x for x in photos if x.get("hero")), key=lambda x: (used or {}).get(x["id"], 0))  # stable
    # a few candidates of each shape may open the page; the rest mix into the gallery with the other photos
    tall = [x for x in fit if x["w"] <= x["h"]][:3]
    openers = tall + [x for x in fit if x["w"] > x["h"]][:1]
    photos = openers + [x for x in photos if x not in openers]
    base = "https://images.unsplash.com/photo-{}?q=75&auto=format&w="
    return [Image(id=x["id"], src=base.format(x["photo"]) + "800", src_template=base.format(x["photo"]) + "{w}",
                  w=x["w"], h=x["h"], alt=x["alt"], kind=x["kind"], quality=0.95 if x in openers else 0.65, source=STOCK,
                  credit=f"https://unsplash.com/photos/{x['id']}",
                  focal=(x.get("x", 0.5), x.get("y", 0.5)))  # where the face or the hands are, for wide crops
            for x in photos]


def opening_photo(sections: list[dict]) -> str:
    """The id of the photo the page opens with, or "". Takes the sections as stored in the database."""
    p = next((s["props"] for s in sections or [] if s["type"] == "hero"), {})
    return p.get("image") or next(iter(p.get("images", [])), "")


def photo_free(spec: SiteSpec) -> SiteSpec:
    """The demo with stock photos and without the owner's photos, texts, reviews, phone, address or email."""
    b = spec.business
    stock = spec.images if all(i.source == STOCK for i in spec.images) and spec.images else stock_images(
        b.industry, b.handle or b.name)
    swap = {i.id: stock[k % len(stock)].id for k, i in enumerate(spec.images)}  # same layout, example photos

    def props(p: dict) -> dict:
        p = {**p}
        if "image" in p:
            p["image"] = swap.get(p["image"], p["image"])
        if "images" in p:
            p["images"] = list(dict.fromkeys(swap.get(i, i) for i in p["images"]))
        return p

    b = b.model_copy(update={"address": "", "phone": "", "whatsapp": "", "email": ""})
    sections = []
    for s in spec.sections:
        if s.type in NOT_WITHOUT_OK or (s.type == "visit" and not spec.hours) or (s.type == "reviews" and not rating_helps(b)):
            continue
        s = s.model_copy(update={"props": props(s.props)})
        if s.type == "hero":  # their tagline is their text: the name replaces it
            s = s.model_copy(update={"props": {**s.props, "headline": b.name, "size": _headline_size(b.name)}})
        sections.append(s)
    private = ("phone", "email", "whatsapp")  # links that would show their number or address
    action = spec.action if spec.action and spec.action.kind not in private else resolve_action(b)
    alt = spec.alt_action if not spec.alt_action or spec.alt_action.kind not in private else resolve_action(b)
    return spec.model_copy(update={
        "business": b, "texts": Texts(), "reviews": [], "og_image": "", "sections": sections,
        "action": action, "alt_action": alt, "images": stock,
    })


def has_photos(spec: SiteSpec) -> bool:
    """True once the demo shows the owner's own photos, not stock."""
    return any(i.src and i.source != STOCK for i in spec.images)
