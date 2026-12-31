"""Site text, services and industry.

Default (free): plain Python. The industry comes from words and hashtags in the bio
and captions, services from the bio's list lines, and the texts from sentence
templates in design-system/copy/<lang>.json filled only with facts we hold (name,
city, services, Google rating), plus the business's own bio sentence when it has one.

Optional (paid, off unless asked for): one Claude call per business that also
reviews photos. Everything it returns is checked against the sources in plain
Python: a service must be named in the bio or captions, a price or number must
appear there too, and sentences with claims we cannot back up are dropped.
"""

from __future__ import annotations

import base64
import json
import random
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Optional

from rapidfuzz import fuzz

from salesagent.core.normalize import fold
from salesagent.sitegen.assets import Photo, thumbnail_jpeg
from salesagent.sitegen.compose import DS, load_json
from salesagent.sitegen.spec import Service, Texts

LANGUAGES = {"da": "Danish", "en": "English", "sv": "Swedish", "no": "Norwegian", "de": "German"}
MAX_CAPTIONS = 30
SERVICE_MATCH = 85

# words that make a claim we cannot check; kept only if the business itself uses them
CLAIMS = {
    "best", "award", "awarded", "award-winning", "leading", "number one", "#1", "certified", "guarantee",
    "guaranteed", "cheapest", "bedste", "prisvindende", "førende", "certificeret", "garanti", "billigste",
}

SERVICE_WORDS = {
    "nails": "manicure pedicure gel shellac negl nail biab acryl forlængelse forlaengelse lak polygel french "
             "opfyldning refill bio sculpture nailart neglekunst",
    "lashes_brows": "lash vipper vippe bryn brow lift lamination extension volume classic hybrid tint farvning "
                    "voks wax henna",
    "hair": "klip cut farve colour color balayage highlights hår har hair føn fon blow permanent keratin "
            "extensions",
    "barber": "klip cut fade skæg skaeg beard barber shave barbering",
    "beauty": "facial ansigt hud skin massage voks wax brow lash makeup peeling behandling",
}
# words that say what a studio mainly does (matched at word start, accents folded: "hår" would clash with "har")
INDUSTRY_WORDS = {
    "nails": "negl nail manicure pedicure shellac gel biab acryl polygel neglekunst",
    "lashes_brows": "vipper vippe lash bryn brow lamination",
    "hair": "hair frisor balayage highlights blowout haircut keratin ombre hairstyl hairsalon klipning",
    "barber": "barber fade skaeg beard shave herreklip herrefris",
    "beauty": "skonhed kosmetolog hudpleje skincare facial ansigtsbehandling hud skin peeling microneedling makeup",
}
MIXED_SHARE = 0.4  # second industry this strong compared with the first: the studio does both
COMMA_DECIMAL = {"da", "de", "sv", "no", "nl", "fr", "es", "it"}
NOT_A_SERVICE = re.compile(
    r"@|https?:|www\.|\d{6,}|\b(book|booking|link|dm|åben|aben|open|adresse|address|tlf|kontakt|contact|"
    r"tid|time|bestil|follow|følg|folg|ring|call|sms|whatsapp)\b",
    re.I,
)
# A bio line can name a trade word and still be a job title, a shop, a person, an address or a slogan.
NOT_A_TREATMENT = re.compile(
    r"\b(artists?|ambassad\w*|speciali\w*|\w*terapeut\w*|therapists?|kosmetolog\w*|\w*tekniker\w*|technicians?|"
    r"e[kx]spert\w*|salon|saloon|studio|boutique|butik|klinik|clinic|products?|produkter|since|siden|by|"
    r"effektiv\w*|målrette\w*|resultat\w*|results?)\b"
    r"|^\d+\w?\s|\b(road|street|avenue|lane)\b|(vej|gade|stræde|allé)\s+\d|\w\.\s?\w",
    re.I,
)
_ACRONYM = re.compile(r"\b(biab|cnd|gelx|hd|ipl|pmu|smp|led|bb)\b", re.I)
_EMOJI = re.compile(r"[^\w\s&'’+/.,()-]", re.UNICODE)
_NUM = re.compile(r"\d+(?:[.,]\d+)?")


@dataclass
class Sources:
    name: str
    industry: str
    lang: str
    city: str = ""
    seed: str = ""  # picks the same sentence variants for the same business every time
    bio: str = ""
    captions: list[str] = field(default_factory=list)
    facts: dict[str, Any] = field(default_factory=dict)  # address, rating, hours ... from Google
    full_name: str = ""  # as on Google: the short name can lose the trade ("Nora Hair | Makeup | Lashes")
    google_type: str = ""  # Google's own type of business ("barber_shop"); industry is only what we searched for

    def text(self) -> str:
        return "\n".join([self.name, self.bio, *self.captions, json.dumps(self.facts, ensure_ascii=False)])


@dataclass
class Content:
    texts: Texts
    services: list[Service]
    industry: str = ""  # the AI's reading of the photos; "" keeps the category from discovery
    used_ai: bool = False
    notes: list[str] = field(default_factory=list)


# ---- checks -------------------------------------------------------------------


def _numbers(text: str) -> set[str]:
    return {n.replace(",", ".") for n in _NUM.findall(text)}


def backed(text: str, sources: str) -> bool:
    """True if every number and every claim word in `text` also appears in the sources."""
    src_nums, src_fold = _numbers(sources), fold(sources)
    if not _numbers(text) <= src_nums:
        return False
    low = fold(text)
    return not any(re.search(rf"(?<!\w){re.escape(fold(w))}(?!\w)", low) and fold(w) not in src_fold for w in CLAIMS)


def clean_text(text: str, sources: str, limit: int) -> str:
    """Keep only sentences the sources back up; drop the text if it runs past `limit`."""
    paras = []
    for para in (text or "").split("\n\n"):
        sentences = re.split(r"(?<=[.!?])\s+", para.strip())
        kept = [s for s in sentences if s and backed(s, sources)]
        if kept:
            paras.append(" ".join(kept))
    out = "\n\n".join(paras).strip()
    return out if len(out) <= limit else ""


def check_services(services: list[Service], sources: str) -> list[Service]:
    src = fold(sources)
    out, seen = [], set()
    for s in services:
        name = s.name.strip()
        key = fold(name)
        if not name or key in seen or len(name) > 48 or fuzz.partial_ratio(key, src) < SERVICE_MATCH:
            continue
        seen.add(key)
        out.append(Service(
            name=name,
            price=s.price if s.price and backed(s.price, sources) else "",
            duration=s.duration if s.duration and backed(s.duration, sources) else "",
            description=s.description if s.description and len(s.description) <= 120 and backed(s.description, sources) else "",
            group=s.group if len(s.group) <= 30 else "",
        ))
    return out[:16]


def treatment_name(line: str) -> str:
    """A bio line as a menu row in plain letters and calm capitals, or "" when it is not a treatment."""
    name = re.sub(r"\s*&\s*", " & ", unicodedata.normalize("NFKC", line)).strip()
    if NOT_A_TREATMENT.search(name):
        return ""
    if len(name) > 4 and name.isupper():
        name = _ACRONYM.sub(lambda m: m[0].upper(), name.capitalize())
    return name[:1].upper() + name[1:]


def services_from_bio(bio: str, industry: str) -> list[Service]:
    """Service names from list-like bio lines ("🌷 •Manicure med shellac"), no prices."""
    words = " ".join(SERVICE_WORDS.values()).split()  # studios often do more than their Google category says
    out = []
    for raw in re.split(r"[\n•|·]", bio or ""):
        line = _EMOJI.sub(" ", raw)
        line = re.sub(r"\s+", " ", line).strip(" -–—.,/")
        low = fold(line)
        if (3 <= len(line) <= 40 and len(line.split()) < 5 and not NOT_A_SERVICE.search(line)
                and any(w in low for w in words)  # 5+ words is a sentence about the studio, not a service
                and (name := treatment_name(line))):
            out.append(Service(name=name))
    return check_services(out, bio) if len(out) >= 2 else []


# ---- plain Python ---------------------------------------------------------------


def format_rating(value: Any, lang: str) -> str:
    text = f"{float(value):.1f}" if value else ""
    return text.replace(".", ",") if lang in COMMA_DECIMAL else text


def detect_industry(src: Sources) -> str:
    """The trade in the name ("Nora Hair"), else the most mentioned in bio (counts triple) and captions.

    Hair and barber count as one trade first; _hair_or_barber then tells them apart.
    """
    named = {ind for ind, words in INDUSTRY_WORDS.items()
             if re.search(rf"(?<![a-z0-9])({'|'.join(map(re.escape, words.split()))})", fold(src.full_name or src.name))}
    text = " ".join([fold(src.bio)] * 3 + [fold(" ".join(src.captions))]).replace("skin fade", "fade")
    scores = {ind: sum(len(re.findall(rf"(?<![a-z0-9]){re.escape(w)}", text)) for w in words.split())
              for ind, words in INDUSTRY_WORDS.items()}
    hair = _hair_or_barber(src, named, scores)
    other = "barber" if hair == "hair" else "hair"
    if named <= {"hair", "barber"} and (named or src.google_type in ("barber_shop", "hair_salon")):
        return hair
    if len(named) == 1:
        return named.pop()
    scores[hair] += scores.pop(other)
    prior = hair if src.industry == other else src.industry
    if prior in scores:
        scores[prior] += 2  # small prior for the category Google or OSM gave
    ranked = sorted(scores, key=lambda k: -scores[k])
    best, second = ranked[0], ranked[1]
    if scores[second] >= MIXED_SHARE * scores[best] > 0:  # e.g. hair + makeup + lashes: a beauty salon, not one speciality
        return "beauty"
    return best if scores[best] > scores.get(prior, 0) else prior


def _hair_or_barber(src: Sources, named: set[str], scores: dict[str, int]) -> str:
    """A barbershop must never get a women's hair salon page, or the other way round."""
    if src.google_type == "barber_shop" or (not src.google_type and src.industry == "barber"):
        return "barber"
    if named & {"hair", "barber"} == {"barber"}:
        return "barber"
    return "barber" if scores["barber"] > scores["hair"] else "hair"


def bio_sentence(bio: str) -> str:
    """The business's own describing line from the bio, if there is one (5+ words, not contact or booking)."""
    best = ""
    for raw in re.split(r"[\n•|]", bio or ""):
        line = re.sub(r"\s+", " ", _EMOJI.sub(" ", raw)).strip(" -–—.,/")
        words = [w for w in line.split() if re.search(r"[^\W\d_]", w)]  # words with letters, not phone digits
        if len(words) >= 5 and not NOT_A_SERVICE.search(line) and len(line) > len(best):
            best = line
    if best and best[-1] not in ".!?":
        best += "."
    return best[0].upper() + best[1:] if best else ""


def _service_list(services: list[Service], word_and: str) -> str:
    names = []
    for s in services[:4]:
        n = s.name
        # lowercase mid-sentence unless it is a brand or acronym ("CND Shellac", "Bio Sculpture Gel")
        names.append(n[0].lower() + n[1:] if n[1:] == n[1:].lower() else n)
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} {word_and} {names[-1]}" if names else ""


def python_texts(src: Sources, industry: str, services: list[Service]) -> Texts:
    path = DS / "copy" / f"{src.lang}.json"
    copy = load_json(f"copy/{src.lang}.json") if path.exists() else load_json("copy/en.json")
    rnd = random.Random(f"{(src.seed or src.name).lower()}:copy")
    slots = {
        "name": src.name, "city": src.city, "noun": copy["noun"].get(industry, copy["noun"]["generic"]),
        "services": _service_list(services, copy["and"]),
        "rating": format_rating(src.facts.get("rating"), src.lang), "count": str(src.facts.get("rating_count") or ""),
    }
    rating_ok = float(src.facts.get("rating") or 0) >= 4.5 and int(src.facts.get("rating_count") or 0) >= 10

    def say(key: str, needs: tuple[str, ...]) -> str:
        return rnd.choice(copy[key]).format(**slots) if all(slots[n] for n in needs) else ""

    own = bio_sentence(src.bio)
    tagline = own.rstrip(".") if len(own) <= 61 else ""
    first = " ".join(x for x in [own if not tagline and own else "", say("lead", ("name", "city")),
                                 say("services", ("services",))] if x)
    second = say("rating", ("rating", "count")) if rating_ok else ""
    return Texts(tagline=tagline, intro="\n\n".join(x for x in (first, second) if x))


def python_content(src: Sources, note: str = "") -> Content:
    industry = detect_industry(src)
    services = services_from_bio(src.bio, industry)
    return Content(texts=python_texts(src, industry, services), services=services,
                   industry=industry if industry != src.industry else "", notes=[note] if note else [])


# ---- AI (optional, paid) --------------------------------------------------------

SYSTEM = """You write the content for a one-page website for a small appointment-based business \
(nail, lash, brow, hair, barber or beauty studio), using only what the business itself has published.

Rules:
- Use only facts found in the sources. Never invent prices, durations, years, awards, certifications, \
team members, products, reviews or promises. If something is not in the sources, leave it out.
- A service goes in the list only if the bio or a caption names it. Copy prices and durations exactly \
as written there, or leave them empty.
- Write in the requested language, in a warm, calm, specific voice. No clichés ("look and feel your best", \
"pamper yourself", "we are passionate"), no exclamation marks, no emojis, no hashtags.
- tagline: at most 60 characters, a short line that would sit under the studio name. Empty if nothing \
specific can be said.
- intro: one or two short paragraphs, at most 320 characters in total, about what the studio does and \
for whom, based on the sources.
- about: at most 450 characters, only if the sources say something about the people, the place or the \
approach. Otherwise empty.
- Separate paragraphs with a blank line.
- industry: what the studio mainly does, judged from the photos and the bio (Google's category is often wrong).

Photos: each is numbered. Judge it as a photo on a premium studio website.
- use: false for photos with text overlays, flyers, price lists, screenshots, memes, collages, \
product-only adverts, or photos that are blurry, dark or badly cropped.
- quality: 0 to 1 (sharpness, light, composition, how well it shows the work).
- kind: work (the result: nails, lashes, hair), person (a stylist or client portrait), interior \
(the studio), detail (tools, products, close-ups that are not the result).
- alt: a short description in the requested language.
- focal_x, focal_y: 0 to 1, the point that must stay visible when the photo is cropped."""

SCHEMA = {
    "type": "object",
    "properties": {
        "industry": {"type": "string", "enum": list(SERVICE_WORDS)},
        "tagline": {"type": "string"},
        "intro": {"type": "string"},
        "about": {"type": "string"},
        "services": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "price": {"type": "string"},
                    "duration": {"type": "string"},
                    "description": {"type": "string"},
                    "group": {"type": "string"},
                },
                "required": ["name", "price", "duration", "description", "group"],
                "additionalProperties": False,
            },
        },
        "photos": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "index": {"type": "integer"},
                    "use": {"type": "boolean"},
                    "quality": {"type": "number"},
                    "kind": {"type": "string", "enum": ["work", "person", "interior", "detail"]},
                    "alt": {"type": "string"},
                    "focal_x": {"type": "number"},
                    "focal_y": {"type": "number"},
                },
                "required": ["index", "use", "quality", "kind", "alt", "focal_x", "focal_y"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["industry", "tagline", "intro", "about", "services", "photos"],
    "additionalProperties": False,
}


def make_client(api_key: Optional[str]):
    """Anthropic client, or None when no credentials are available."""
    try:
        import anthropic

        return anthropic.Anthropic(api_key=api_key) if api_key else anthropic.Anthropic()
    except Exception:  # missing credentials raise at construction
        return None


def _request(src: Sources, photos: list[Photo]) -> list[dict]:
    content: list[dict] = []
    for i, p in enumerate(photos):
        content.append({"type": "text", "text": f"Photo {i}:"})
        content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                    "data": base64.standard_b64encode(thumbnail_jpeg(p)).decode()}})
    sources = {
        "business_name": src.name,
        "industry": src.industry,
        "city": src.city,
        "language": LANGUAGES.get(src.lang, src.lang),
        "instagram_bio": src.bio,
        "instagram_captions": [c[:300] for c in src.captions[:MAX_CAPTIONS]],
        "google_facts": src.facts,
    }
    content.append({"type": "text", "text": "Sources:\n" + json.dumps(sources, ensure_ascii=False, indent=1)})
    return [{"role": "user", "content": content}]


def ask_ai(client, model: str, src: Sources, photos: list[Photo]) -> Optional[dict]:
    """One structured call; None on refusal or error (the caller falls back)."""
    import anthropic

    try:
        response = client.beta.messages.create(
            model=model,
            max_tokens=16000,
            system=SYSTEM,
            messages=_request(src, photos),
            output_config={"effort": "medium", "format": {"type": "json_schema", "schema": SCHEMA}},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
    except anthropic.RateLimitError:
        return None
    except anthropic.APIStatusError:
        return None
    except anthropic.APIConnectionError:
        return None
    if response.stop_reason != "end_turn":  # refusal or cut off
        return None
    text = next((b.text for b in response.content if b.type == "text"), "")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


def apply_photo_review(photos: list[Photo], review: list[dict]) -> None:
    for r in review:
        i = r.get("index")
        if not isinstance(i, int) or not 0 <= i < len(photos):
            continue
        p = photos[i]
        res = min(min(p.w, p.h) / 1080, 1.0) if p.w else 0.5
        p.rejected = p.rejected or not r.get("use", True)  # OCR rejections stand
        # the AI judges composition; resolution still caps how large the photo may be shown
        p.quality = round(min(max(0.0, min(float(r.get("quality", p.quality)), 1.0)), 0.4 + 0.6 * res), 3)
        p.kind = r.get("kind") if r.get("kind") in ("work", "person", "interior", "detail") else p.kind
        p.alt = (r.get("alt") or p.alt)[:140]
        fx, fy = float(r.get("focal_x", 0.5)), float(r.get("focal_y", 0.5))
        p.focal = (min(max(fx, 0.0), 1.0), min(max(fy, 0.0), 1.0))


def write_content(src: Sources, photos: list[Photo], client=None, model: str = "") -> Content:
    sources = src.text()
    data = ask_ai(client, model, src, photos) if client and photos is not None else None
    if not data:
        return python_content(src, "AI call failed: texts from templates" if client else "")
    apply_photo_review(photos, data.get("photos") or [])
    services = check_services([Service(**s) for s in data.get("services") or []], sources)
    texts = Texts(
        tagline=clean_text(data.get("tagline", ""), sources, 70),
        intro=clean_text(data.get("intro", ""), sources, 420),
        about=clean_text(data.get("about", ""), sources, 600),
    )
    dropped = len(data.get("services") or []) - len(services)
    notes = [f"{dropped} AI services dropped (not in sources)"] if dropped else []
    industry = data.get("industry") if data.get("industry") in SERVICE_WORDS else ""
    return Content(texts=texts, services=services or services_from_bio(src.bio, src.industry), industry=industry,
                   used_ai=True, notes=notes)
