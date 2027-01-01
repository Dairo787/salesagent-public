"""render(): SiteSpec -> one self-contained HTML page (CSS and JS inline).

Templates hold no business content. Each section is its own template plus its own
CSS file, and only the CSS of sections that are on the page is shipped.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from urllib.parse import quote_plus

from jinja2 import Environment, FileSystemLoader, StrictUndefined
from markupsafe import Markup

from salesagent.sitegen.compose import DS, STOCK, TEAM, load_industry, load_json, rating_helps, resolve_colors
from salesagent.sitegen.spec import Image, SiteSpec

SRCSET_WIDTHS = (480, 800, 1200, 1600, 2000)
HEADED = {"services", "team", "gallery", "about", "visit"}  # sections that show a numbered heading
NAV = ("services", "team", "gallery", "about", "visit")
ROMAN = ["I", "II", "III", "IV", "V", "VI", "VII", "VIII"]


def srcset(image: Image) -> str:
    if not image.src_template:
        return ""
    widths = [w for w in SRCSET_WIDTHS if not image.w or w < image.w]
    if image.w and image.w not in widths:
        widths.append(image.w)  # the full-size original (e.g. 1080 px from Instagram)
    widths = widths or [SRCSET_WIDTHS[0]]
    return ", ".join(f"{image.src_template.replace('{w}', str(w))} {w}w" for w in widths)


def _translator(spec: SiteSpec):
    lang = spec.business.lang
    packs = [
        load_industry(spec.business.industry).get("vocab", {}).get(lang, {}),
        load_json(f"i18n/{lang}.json") if (DS / "i18n" / f"{lang}.json").exists() else {},
        load_json("i18n/en.json"),
    ]

    def t(key: str, **kw) -> str:
        for pack in packs:
            if key in pack:
                return pack[key].format(**kw) if kw else pack[key]
        raise KeyError(key)

    def day(code: str) -> str:
        return next(p["days"][code] for p in packs if "days" in p)

    def long_date(iso: str) -> str:  # "2027-01-28" -> "28 January 2027"
        y, m, d = iso.split("-")
        return next(p["date"].format(d=int(d), month=p["months"][int(m) - 1], y=y) for p in packs if "months" in p)

    return t, day, long_date


_env = Environment(
    loader=FileSystemLoader(DS),
    autoescape=True,
    undefined=StrictUndefined,
    trim_blocks=True,
    lstrip_blocks=True,
)
_env.filters["srcset"] = srcset
_env.filters["paras"] = lambda text: [p.strip() for p in text.split("\n\n") if p.strip()]
_env.filters["urlq"] = quote_plus


def grouped(services: list) -> list[tuple[str, list]]:
    """Services by group, in the order they were given."""
    out: list[tuple[str, list]] = []
    for s in services:
        if out and out[-1][0] == s.group:
            out[-1][1].append(s)
        else:
            out.append((s.group, [s]))
    return out


def fit(text: str) -> float:
    """Largest font size (in vw) at which the longest word still fits a phone screen."""
    longest = max((len(w) for w in text.split()), default=1)
    return round(150 / max(longest, 4), 2)


def open_hours(hours: list) -> str:
    """Opening hours as JSON for the booking form, e.g. {"tue": ["10:00", "18:00"]}."""
    return json.dumps({h.day: [h.open, h.close] for h in hours if not h.closed and h.open and h.close})


def star_fill(rating: str) -> float:
    """How far to fill the five stars, in the drawing's 0..100 units: 4.3 -> 86."""
    return round(min(5.0, float(rating.replace(",", ".") or 0)) * 20, 1)


_env.filters["grouped"] = grouped
_env.filters["open_hours"] = open_hours
_env.globals["fit"] = fit


def render(spec: SiteSpec) -> str:
    b = spec.business
    th = load_json(f"themes/{spec.design.theme}.json")
    t, day, long_date = _translator(spec)

    numbers: dict[int, str] = {}
    count = 0
    for i, s in enumerate(spec.sections):
        if s.type in HEADED:
            count += 1
            numbers[i] = {"num": f"{count:02d}", "roman": ROMAN[count - 1], "none": ""}[spec.design.index]

    types = list(dict.fromkeys(s.type for s in spec.sections))
    css = "\n".join(
        (DS / rel).read_text(encoding="utf-8")
        for rel in ["base.css", *[f"sections/{x}.css" for x in types], f"themes/{spec.design.theme}.css"]
        if (DS / rel).exists()
    )
    stock = any(i.source == STOCK for i in spec.images)
    present = {s.type for s in spec.sections}
    return _env.get_template("base.html.j2").render(
        spec=spec,
        b=b,
        d=spec.design,
        c={**resolve_colors(th["palettes"][spec.design.palette]), **spec.design.colors},  # older specs lack newer roles
        rated=rating_helps(b),
        stock=stock,
        team_names=(spec.team or [t("team.example", n=n + 1) for n in range(TEAM)]) if "team" in present else [],
        # "Recent work" would claim the example photos as theirs
        gallery_title=t("gallery.stock" if stock else "gallery.title"),
        star_fill=star_fill(b.rating),
        voice=th["voices"][spec.design.voice],
        shape=th["shapes"][spec.design.shape],
        sections=list(enumerate(spec.sections)),
        numbers=numbers,
        nav=[x for x in NAV if x in present],
        t=t,
        day=day,
        long_date=long_date,
        css=Markup(css),
        js=Markup((DS / "site.js").read_text(encoding="utf-8")),
        year=date.today().year,
    )


def build(spec: SiteSpec, out_dir: Path) -> Path:
    """Write <out_dir>/<slug>/index.html and the spec that produced it."""
    site = out_dir / spec.slug
    site.mkdir(parents=True, exist_ok=True)
    (site / "index.html").write_text(render(spec), encoding="utf-8")
    (site / "spec.json").write_text(spec.model_dump_json(indent=2), encoding="utf-8")
    return site
