"""The first DM and the one follow-up for a lead, written from what we found about it.

No AI: the angle comes from the lead's signals (booking platform, DM or phone booking, link page...), and the
wording varies per lead (picked by its handle) so no two studios get the same message.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any, Optional

from salesagent.core.config import load_config
from salesagent.core.models import Business
from salesagent.core.normalize import host_of
from salesagent.sitegen.leads import clean_name

PLATFORM_NAMES = {"onlinebooq": "onlinebooq", "planway": "Planway", "fresha": "Fresha", "booksy": "Booksy",
                  "timma": "Timma", "bookla": "Bookla", "treatwell": "Treatwell", "simplybook": "SimplyBook",
                  "timely": "Timely"}

T = {
    "en": {
        "hello": ["Hi! I'm Henry from Salonside. I make websites for salons and beauty studios.",
                  "Hi, Henry here from Salonside. I build websites for salons and studios.",
                  "Hello! My name is Henry, and I make websites for beauty businesses."],
        "rating": "your {r} rating from {n} Google reviews",
        "booking": "When people google {name}, they see {rating}, but no website, only Instagram and "
                   "a booking page. A new client wants to see your work, prices and reviews before "
                   "they book, and right now that's spread across different apps. So I made a draft "
                   "website that puts it all in one place. The Book button goes straight to your "
                   "{platform}:",
        "booking_norating": "When people google {name}, they find Instagram and a booking page, but "
                            "no website. A new client wants to see your work, prices and reviews "
                            "before they book, and right now that's spread across different apps. So "
                            "I made a draft website that puts it all in one place. The Book button "
                            "goes straight to your {platform}:",
        "request": "Thanks for asking for a draft on salonside.dk! Here it is, made with your own "
                   "photos:",
        "dm": "I saw that bookings at {name} go through DMs.",
        "dm_rest": "anyone who writes in the evening has to wait for a reply, and some will book "
                   "somewhere else in the meantime. So I made a draft website for you, where clients "
                   "pick a service and a time and send their booking themselves, day or night. On the"
                   " finished site, those requests go straight to your email instead of your DMs:",
        "followers": "With {n} followers, that must be a lot of messages to answer by hand, and ",
        "phone": "I saw that bookings at {name} go by phone. When you're with a client you can't "
                 "answer, and not everyone calls back, some just book somewhere else. So I made a "
                 "draft website for you, where clients pick a service and a time and send their "
                 "booking themselves, day or night:",
        "link_in_bio": "Your Instagram links to a link page, so when people google {name}, there's no"
                       " real website that shows your work and prices. Clients who don't use "
                       "Instagram have nowhere to land. So I made a draft of what yours could look "
                       "like:",
        "free_builder": "I saw that your website is on a free builder address ({host}). Clients "
                        "notice that, and it looks less professional than a site on your own name. So"
                        " I made a draft of a new site. The finished one would be on your own "
                        "address:",
        "website": "Most clients look you up on their phone. So I looked at your website and made a "
                   "draft of how a new one could look there:",
        "no_site": "When people look for {name} online, they only find Instagram. Clients who don't "
                   "use Instagram, or just want to see your prices first, have nowhere to go. So I "
                   "made a draft website for you:",
        "founder": "If you like it, it's yours for {f} instead of {p}, because you'd be one of my "
                   "first {k} customers. After that, {m}/month covers hosting and any changes you "
                   "need.\n\nThe draft is only online for a few weeks. The photos are examples for now, since I "
                   "only use your own with your OK. Want me to add yours, or change anything else?",
        "price": "If you like it, it's yours for {p}, and {m}/month covers hosting and any changes "
                 "you need.\n\nThe draft is only online for a few weeks. The photos are examples for now, since "
                 "I only use your own with your OK. Want me to add yours, or change anything else?",
        "followup": "Hi again, just making sure you saw the draft: {url} If it's not interesting, no "
                    "worries, I won't write again.",
        "booking_only": "No problem! If you mainly want clients to book without having to message or "
                        "call you, I can set up just a booking page: your services, and a form where "
                        "clients pick a time whenever it suits them. The requests go straight to your"
                        " email. {o} once and {m}/month. If you want the full website later, what you"
                        " paid counts toward it.",
        "photos_ready": "Here's your draft with your own photos, as promised:",
        "more": "Anything else you'd like changed?",
    },
    "da": {
        "hello": ["Hej! Jeg hedder Henry fra Salonside. Jeg laver hjemmesider til saloner og klinikker.",
                  "Hej, det er Henry fra Salonside. Jeg laver hjemmesider til saloner og studier.",
                  "Hej! Henry her, fra Salonside. Jeg laver hjemmesider til skønhedsbranchen."],
        "rating": "din vurdering på {r} fra {n} anmeldelser på Google",
        "booking": "Når folk googler {name}, ser de {rating}, men ingen hjemmeside, kun Instagram og "
                   "en bookingside. En ny kunde vil gerne se dit arbejde, dine priser og anmeldelser,"
                   " før de booker, og lige nu ligger det spredt over flere apps. Så jeg har lavet et"
                   " udkast til en hjemmeside, der samler det hele ét sted. Book-knappen går direkte "
                   "til din {platform}:",
        "booking_norating": "Når folk googler {name}, finder de Instagram og en bookingside, men "
                            "ingen hjemmeside. En ny kunde vil gerne se dit arbejde, dine priser og "
                            "anmeldelser, før de booker, og lige nu ligger det spredt over flere "
                            "apps. Så jeg har lavet et udkast til en hjemmeside, der samler det hele "
                            "ét sted. Book-knappen går direkte til din {platform}:",
        "request": "Tak fordi du bad om et udkast på salonside.dk! Her er det, lavet med dine egne "
                   "billeder:",
        "dm": "Jeg kan se, at booking hos {name} foregår via DM.",
        "dm_rest": "dem, der skriver om aftenen, må vente på svar, og nogle booker et andet sted "
                   "imens. Så jeg har lavet et udkast til en hjemmeside til dig, hvor kunderne selv "
                   "vælger behandling og tid og sender bookingen, dag og nat. På den færdige side "
                   "lander forespørgslerne direkte i din mail i stedet for i dine DM'er:",
        "followers": "Med {n} følgere må det være mange beskeder at svare på i hånden, og ",
        "phone": "Jeg kan se, at man booker hos {name} via telefon. Når du står med en kunde, kan du "
                 "ikke tage den, og ikke alle ringer igen, nogle booker bare et andet sted. Så jeg "
                 "har lavet et udkast til en hjemmeside til dig, hvor kunderne selv vælger behandling"
                 " og tid og sender bookingen, dag og nat:",
        "link_in_bio": "Dit Instagram-link går til en linkside, så når folk googler {name}, er der "
                       "ingen rigtig hjemmeside, der viser dit arbejde og dine priser. Kunder, der "
                       "ikke bruger Instagram, har ingen steder at lande. Så jeg har lavet et udkast "
                       "til, hvordan din kunne se ud:",
        "free_builder": "Jeg kan se, at din hjemmeside ligger på en gratis adresse ({host}). Det "
                        "lægger kunderne mærke til, og det virker mindre professionelt end en side på"
                        " dit eget navn. Så jeg har lavet et udkast til en ny side. Den færdige side "
                        "kommer til at ligge på din egen adresse:",
        "website": "De fleste kunder finder dig på mobilen. Så jeg har kigget på din hjemmeside og "
                   "lavet et udkast til, hvordan en ny kunne se ud der:",
        "no_site": "Når folk leder efter {name} på nettet, finder de kun Instagram. Kunder, der ikke "
                   "bruger Instagram eller bare vil se dine priser først, har ingen steder at gå hen."
                   " Så jeg har lavet et udkast til en hjemmeside til dig:",
        "founder": "Kan du lide den, er den din for {f} i stedet for {p}, fordi du ville være en af "
                   "mine første {k} kunder. Derefter dækker {m}/md. drift og de ændringer, du har "
                   "brug for.\n\nUdkastet er kun online i nogle uger. Billederne er eksempler indtil videre,"
                   " for dine egne bruger jeg kun med dit ja. Skal jeg sætte dine på, eller vil du "
                   "have andet ændret?",
        "price": "Kan du lide den, er den din for {p}, og {m}/md. dækker drift og de ændringer, du "
                 "har brug for.\n\nUdkastet er kun online i nogle uger. Billederne er eksempler indtil "
                 "videre, for dine egne bruger jeg kun med dit ja. Skal jeg sætte dine på, eller vil "
                 "du have andet ændret?",
        "followup": "Hej igen, ville bare sikre mig, at du så udkastet: {url} Er det ikke "
                    "interessant, er det helt fint, så skriver jeg ikke igen.",
        "booking_only": "Helt i orden! Hvis du mest vil have, at kunderne kan booke uden at skrive "
                        "eller ringe til dig, kan jeg lave en bookingside alene: dine behandlinger og"
                        " en formular, hvor kunderne vælger en tid, når det passer dem. "
                        "Forespørgslerne lander direkte i din mail. {o} én gang og {m}/md. Vil du "
                        "have den fulde hjemmeside senere, trækkes det, du har betalt, fra prisen.",
        "photos_ready": "Her er dit udkast med dine egne billeder, som lovet:",
        "more": "Er der andet, du gerne vil have ændret?",
    },
}


@dataclass
class Message:
    text: str
    angle: str  # why this lead, one line for the DM list


def _pick(options: list[str], seed: str) -> str:
    return options[int(hashlib.sha256(seed.encode()).hexdigest(), 16) % len(options)]


def _num(n: float, lang: str, decimals: int = 0) -> str:
    s = f"{n:,.{decimals}f}"  # 6,600.0 -> da 6.600,0
    return s.translate(str.maketrans(",.", ".,")) if lang == "da" else s


def lead_lang(b: Business) -> str:
    """The lead's own language: the 'DM to book' phrase it wrote, else the search location's language."""
    dm = (b.signals or {}).get("dm_booking") or ""
    if dm[:3] in ("da:", "en:"):
        return dm[:2]
    return "da" if (b.language or "da") == "da" else "en"


def prices_for(b: Business, cfg: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Prices in the lead's own currency (by country, Denmark when unknown), or None if not set."""
    return (cfg.get("prices") or {}).get(b.country or "DK")


def angle_of(s: dict[str, Any]) -> str:
    kind, platforms = s.get("website_kind"), s.get("booking_platforms") or []
    if platforms and kind in (None, "link_in_bio"):
        return "booking"
    if kind == "free_builder":
        return "free_builder"
    if s.get("dm_booking"):
        return "dm"
    if s.get("phone_booking"):
        return "phone"
    if kind == "link_in_bio":
        return "link_in_bio"
    return "website" if kind == "website" else "no_site"


def first_dm(b: Business, url: str, cfg: Optional[dict[str, Any]] = None, lang: Optional[str] = None) -> Message:
    cfg = cfg or load_config("settings").get("outreach", {})
    s, lang = b.signals or {}, lang or lead_lang(b)
    t, seed = T[lang], b.ig_username or b.name
    name = clean_name(b.fact("name", "google_places") or b.name)
    angle = angle_of(s)
    platforms = s.get("booking_platforms") or []
    platform = PLATFORM_NAMES.get(platforms[0], platforms[0]) if platforms else ""
    rating, count = s.get("rating"), s.get("rating_count") or 0
    has_rating = bool(rating) and count >= 10
    followers = s.get("followers") or 0
    host = next((host_of(u) for u, k in (s.get("website_urls") or {}).items() if k == "free_builder"), "")

    if b.fact("photo_ok") is not None:  # they said yes to their photos: the conversation is already going
        return Message(text="\n\n".join([t["photos_ready"], url, t["more"]]), angle="said yes to their own photos")

    request = b.fact("demo_request", "form")
    if request is not None:  # they asked on the form: a reply, not a pitch
        body = t["request"]
    elif angle == "booking":
        body = t["booking" if has_rating else "booking_norating"].format(
            name=name, platform=platform,
            rating=t["rating"].format(r=_num(float(rating or 0), lang, 1), n=count) if has_rating else "")
    elif angle == "dm":
        many = t["followers"].format(n=_num(round(followers, -2), lang)) if followers >= 1000 else ""
        rest = t["dm_rest"] if many else t["dm_rest"][0].upper() + t["dm_rest"][1:]
        body = f'{t["dm"].format(name=name)} {many}{rest}'
    else:
        body = t[angle].format(name=name, host=host)

    pr = prices_for(b, cfg)
    if pr is None:
        raise ValueError(f"no prices for country {b.country!r} in outreach.prices")
    money = lambda n: pr["format"].format(_num(n, lang))  # noqa: E731
    p, m = money(pr["once"]), money(pr["monthly"])
    founder = pr.get("founder") or 0
    price = (t["founder"].format(f=money(founder), p=p, m=m, k=cfg.get("founder_spots", 5)) if founder
             else t["price"].format(p=p, m=m))
    text = "\n\n".join([_pick(t["hello"], seed + "h"), body, url, price])

    why = {"booking": f"books via {platform}, no website", "dm": "books by DM, no booking system",
           "phone": "books by phone", "link_in_bio": "only a link page", "free_builder": f"free site on {host}",
           "website": "own website without booking", "no_site": "no website"}[angle]
    extra = [f"{_num(float(rating), 'en', 1)} from {count} reviews" if has_rating else "",
             f"{_num(followers, 'en')} followers" if followers else ""]
    if request is not None:
        why, extra = "asked for a demo on the website", [(request or {}).get("email") or ""]
    return Message(text=text, angle=" · ".join([why, *[x for x in extra if x]]))


def booking_offer(b: Business, cfg: Optional[dict[str, Any]] = None, lang: Optional[str] = None) -> Optional[str]:
    """Reply for when the website is too expensive: the booking page alone. Only for leads that book by DM or
    phone (no booking system yet) and only where that price is set."""
    cfg = cfg or load_config("settings").get("outreach", {})
    pr, lang = prices_for(b, cfg), lang or lead_lang(b)
    if angle_of(b.signals or {}) not in ("dm", "phone") or not pr or not pr.get("booking_once"):
        return None
    money = lambda n: pr["format"].format(_num(n, lang))  # noqa: E731
    return T[lang]["booking_only"].format(o=money(pr["booking_once"]), m=money(pr["booking_monthly"]))


def follow_up(b: Business, url: str, lang: Optional[str] = None) -> str:
    return T[lang or lead_lang(b)]["followup"].format(url=url)
