"""What a business says about itself on its own website: business mailbox, company number, and what a new website
would improve.

Only the business's own pages are read: the homepage, up to three contact/legal pages and, when there is a mailbox, up
to three pages about treatments, prices and booking. Every sign is something a visitor can check. Taste ("looks
unprofessional") is not judged: code cannot do that reliably.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Optional
from urllib.parse import urljoin, urlparse

import httpx

from salesagent.core.normalize import classify_url, fold, host_of
from salesagent.enrich.website import _ANY_URL, Page, fetch_page

MAX_TEXT = 400_000  # regexes run over at most this much of a page
THIN = 400          # fewer visible characters than this: the page is drawn by scripts, so nothing may be called missing
PHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.5 Mobile/15E148 Safari/604.1"
_EMAIL = re.compile(r"(?<![\w.%+-])([a-z0-9][a-z0-9._%+-]{0,63}@[a-z0-9-]{1,63}(?:\.[a-z0-9-]{1,63}){1,3})(?![\w-])", re.I)
_CF_EMAIL = re.compile(r'data-cfemail="((?:[0-9a-f]{2}){4,80})"', re.I)
_CODE = re.compile(r"<(script|style|svg|noscript)\b.*?</\1>", re.I | re.S)
_TAG = re.compile(r"<[^<>]{1,2000}>")
_LINK = re.compile(r"""<a\b[^<>]{0,1500}?\bhref=["']([^"'<>]{1,400})["'][^<>]{0,1500}>(.{0,600}?)</a>""", re.I | re.S)
_LEGAL_PAGE = re.compile(r"contact|about|privacy|terms|legal", re.I)
_MENU_PAGE = re.compile(r"pric|treatment|service|menu|tariff|what we do", re.I)
_BOOK = re.compile(r"\bbook(ing|ings)?\b|\bappointments?\b|\breserve\b", re.I)
# "Company No. 01234567", "Registered in England and Wales: 1234567", "Reg no SC123456"
_COMPANY_NO = re.compile(r"(?:company|registered|registration|reg\.?|co\.)\s[^0-9]{0,60}?\b((?:SC|NI|OC|SO|NC)\d{6}|\d{7,8})\b", re.I)
_POSTCODE = re.compile(r"\b[A-Z]{1,2}\d[A-Z\d]?\s?\d[A-Z]{2}\b")
_BOOK_WORDS = re.compile(r"\bbook (?:now|online|here|in|your|with|an?)\b|online booking", re.I)
# booking plugins and widgets that run on the business's own address
_BOOK_TOOL = re.compile(r"bookly|ameliabooking|booknetic|bookings?-(?:widget|calendar|app)|wixapps\.net/bookings|book-online|"
                        r"appointment-(?:booking|hour)|booking-?(?:system|engine|calendar)|type=[\"']?(?:date|datetime-local)\b", re.I)
_VIEWPORT = re.compile(r"<meta\b[^<>]{0,300}\bname=[\"']?viewport\b[^<>]{0,300}>", re.I)
_FIXED = re.compile(r"\bwidth\s*=\s*[\"']?\d{3,4}\b", re.I)
_OLD_BUILD = re.compile(r"<frameset\b|<marquee\b|\.swf\b|"
                        r"<meta\b[^<>]{0,80}generator[^<>]{0,80}(?:frontpage|dreamweaver|golive|joomla! 1\.|wordpress [1-4]\.)", re.I)
_FONT = re.compile(r"<font\b", re.I)
_YEAR = re.compile(r"(?:©|\(c\)|copyright)[^\d]{0,60}(\d{4})(?!\s*[-–—](?!\s*\d))(?:\s*(?:-|–|—|to)\s*(\d{4}))?", re.I)  # "2010 - " may be finished by a script
_PRICE = re.compile(r"£\s?\d|\bGBP\b|\b\d{1,3}\.(?:00|50|95|99)\b")
_PARKED = re.compile(r"domain (?:name )?(?:is|may be) (?:for sale|parked|available)|buy this domain|parked free|account (?:has been )?suspended|"
                     r"website (?:is )?coming soon|under construction|index of /", re.I)
# shared mailboxes; anything else could be one person's own address, which we leave alone
ROLE = {"info", "hello", "hi", "contact", "contactus", "enquiries", "enquiry", "inquiries", "inquiry", "booking", "bookings",
        "book", "appointments", "reception", "salon", "studio", "office", "admin", "mail", "email", "team", "shop", "barbers"}

# What a new website would improve, most important first. One strong sign is enough; a weak one needs a second.
# Missing online booking alone is therefore no reason to write to anybody.
STRONG = ("mobile", "insecure", "old_build")
WEAK = ("no_booking", "booking_by_hand", "broken_link", "old_year", "no_prices")


@dataclass
class Contact:
    url: str
    emails: list[str] = field(default_factory=list)          # shared mailboxes on the business's own domain
    company_numbers: list[str] = field(default_factory=list)
    postcode: str = ""                                        # when the pages show exactly one
    text: str = ""                                            # what the pages say, to look for the company's name
    booking_url: str = ""                                     # their page on a booking platform (set by booking_way)
    home: Optional[Page] = None
    pages: list[Page] = field(default_factory=list)           # everything read, homepage first
    links: list[tuple[str, str]] = field(default_factory=list)  # homepage links: address, words


def business_mailbox(email: str, site_host: str, name: str) -> bool:
    """A shared address on the business's own domain (info@, or the salon's name): never a person's, never free mail."""
    local, _, domain = email.lower().partition("@")
    site_host = site_host.lower()
    if not (domain == site_host or site_host.endswith("." + domain)) or classify_url(domain) != "website":
        return False
    plain = re.sub(r"[^a-z]", "", local)
    brand = re.sub(r"[^a-z]", "", fold(name).lower())
    label = re.sub(r"[^a-z]", "", domain.split(".")[0])
    return plain in ROLE or (len(plain) >= 5 and plain in (brand, label))


def _cf_email(code: str) -> str:
    """Cloudflare hides addresses from simple readers; every browser shows them."""
    data = bytes.fromhex(code)
    return bytes(b ^ data[0] for b in data[1:]).decode("utf-8", errors="replace")


def _text(page: str) -> str:
    return " ".join(html.unescape(_TAG.sub(" ", _CODE.sub(" ", page[:MAX_TEXT]))).split())


def _own(links: list[tuple[str, str]], host: str, what: re.Pattern[str], limit: int) -> list[str]:
    hits = [u.split("#")[0] for u, words in links if u.startswith("http") and host_of(u) == host
            and (what.search(urlparse(u).path) or what.search(words))]
    return [u for u in dict.fromkeys(hits) if not re.search(r"\.(pdf|jpe?g|png|docx?)$", u, re.I)][:limit]


def read_contact(http: httpx.Client, url: str, name: str) -> Optional[Contact]:
    """None when the website cannot be read."""
    url = url if url.lower().startswith(("http://", "https://")) else "https://" + url
    home = fetch_page(http, url)
    if home is None and url.lower().startswith("https://"):
        home = fetch_page(http, "http://" + url[8:])
    if home is None or home.status != 200 or not home.html:
        return None
    home.html = home.html[:MAX_TEXT]
    host = host_of(home.url) or ""
    if _PARKED.search(_text(home.html)[:3000]):
        return None
    links = [(urljoin(home.url, html.unescape(u).strip()), _text(words)) for u, words in _LINK.findall(home.html)]
    c = Contact(url=url, home=home, pages=[home], links=links)
    _read(http, c, _own(links, host, _LEGAL_PAGE, 3))
    good = [p.html for p in c.pages if p.status == 200]
    c.text = " ".join(_text(p) for p in good)
    raw = html.unescape(" ".join(good))
    raw += " " + " ".join(_cf_email(x) for x in _CF_EMAIL.findall(raw))
    emails = [e.lower().strip(".") for e in _EMAIL.findall(raw)]
    # the listed address may forward to a new one: the mailbox must be on the website people end up on, or were sent to
    c.emails = [e for e in dict.fromkeys(emails) if any(business_mailbox(e, h, name) for h in {host, host_of(url) or ""})]
    c.company_numbers = [n.upper().zfill(8) for n in dict.fromkeys(_COMPANY_NO.findall(c.text))][:3]
    codes = {re.sub(r"\s", "", x) for x in _POSTCODE.findall(c.text)}
    c.postcode = codes.pop() if len(codes) == 1 else ""
    return c


def _read(http: httpx.Client, c: Contact, urls: list[str]) -> None:
    seen = {p.url.rstrip("/") for p in c.pages}
    for u in urls:
        if u.rstrip("/") in seen:
            continue
        seen.add(u.rstrip("/"))
        page = fetch_page(http, u)
        if page:
            page.html = page.html[:MAX_TEXT]
            if page.status in (404, 410):
                page.url = u
            c.pages.append(page)


def booking_way(c: Contact) -> str:
    """online, by_hand (the Book button is a phone number, an email or the contact page), none, or unclear."""
    good = [p for p in c.pages if p.status == 200]
    raw = html.unescape(" ".join(p.html for p in good))
    host = host_of(c.home.url)
    c.booking_url = next((u for u in _ANY_URL.findall(raw) if (classify_url(u) or "").startswith("booking:")), "")
    if c.booking_url or _BOOK_TOOL.search(raw):
        return "online"
    asks = [u for u, words in c.links if _BOOK.search(words) and len(words) < 60]
    if any(u.startswith("http") and host_of(u) != host and (classify_url(u) or "website") in ("website", "free_builder")
           for u in asks):
        return "online"  # a booking system we do not know by name
    if re.search(r"online booking|book\w* (?:or buy )?online", c.text, re.I):
        return "unclear"
    hand = [u for u in asks if u.startswith(("tel:", "mailto:")) or "wa.me" in u or "whatsapp" in u
            or re.search(r"/contact|/enquir", urlparse(u).path, re.I)]
    if asks and len(hand) == len(asks):
        return "by_hand"
    return "unclear" if asks or _BOOK_WORDS.search(c.text) else "none"


def _insecure(http: httpx.Client, url: str) -> bool:
    """It opens without https, and has no working https either: browsers write "Not secure" next to the address."""
    if not url.startswith("http://"):
        return False
    try:
        http.get("https://" + url[7:])
        return False
    except httpx.ConnectError as e:
        return "local issuer" not in str(e)  # a missing link in the certificate chain: browsers repair that, we don't
    except (httpx.HTTPError, httpx.InvalidURL, ValueError):
        return False


def _fits_a_phone(page: str) -> bool:
    m = _VIEWPORT.search(page)
    return bool(m) and not _FIXED.search(m.group().split("content", 1)[-1])


def signs(http: httpx.Client, c: Contact, today: Optional[date] = None) -> dict[str, str]:
    """What a new website would improve, with the detail to name. Reads a few more pages. Unsure means not listed."""
    host = host_of(c.home.url) or ""
    _read(http, c, [*_own(c.links, host, _MENU_PAGE, 2), *_own(c.links, host, _BOOK, 1)])
    good = [p for p in c.pages if p.status == 200]
    text = " ".join(_text(p.html) for p in good)
    out: dict[str, str] = {}
    if not _fits_a_phone(c.home.html):
        phone = fetch_page(http, c.url if c.home.url.startswith("https") else c.home.url, **{"User-Agent": PHONE})
        # some sites give phones a page of their own
        if phone and phone.status == 200 and len(phone.html) > 200 and not _fits_a_phone(phone.html):
            out["mobile"] = ""
    if _insecure(http, c.home.url):
        out["insecure"] = ""
    if _OLD_BUILD.search(c.home.html) or len(_FONT.findall(c.home.html)) >= 5:
        out["old_build"] = ""
    if len(_text(c.home.html)) >= THIN:
        way = booking_way(c)
        if way == "none":
            out["no_booking"] = ""
        elif way == "by_hand":
            out["booking_by_hand"] = ""
        menu = _own(c.links, host, _MENU_PAGE, 9)
        pictures = re.search(r"(?:src|href)=[\"'][^\"']{0,300}(?:pric|menu|treatment|tariff)[^\"']{0,100}\.(?:pdf|jpe?g|png|webp)",
                             " ".join(p.html for p in good), re.I)
        # only when every page that could show them was read; a booking platform shows prices itself
        if way != "online" and len(menu) <= 2 and not pictures and not _PRICE.search(text):
            out["no_prices"] = ""
    gone = next((p for p in c.pages if p.status in (404, 410) and "{" not in p.url and "%7B" not in p.url), None)
    if gone:
        out["broken_link"] = urlparse(gone.url).path
    years = [int(y) for pair in _YEAR.findall(_text(c.home.html)) for y in pair if y]
    if years and 2000 <= max(years) <= (today or date.today()).year - 3:
        out["old_year"] = str(max(years))
    return {k: out[k] for k in (*STRONG, *WEAK) if k in out}


def needs_website(found: dict[str, str]) -> bool:
    return any(k in STRONG for k in found) or len(found) >= 2
