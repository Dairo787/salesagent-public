"""Deterministic normalization: handles, phones, URLs, names, distances."""

from __future__ import annotations

import math
import re
import unicodedata
from typing import Optional
from urllib.parse import urlparse

import phonenumbers

from salesagent.core.config import load_config

_HANDLE_RE = re.compile(r"^[a-z0-9._]{1,30}$")
_IG_RESERVED = {"p", "reel", "reels", "explore", "stories", "accounts", "tv", "direct", "about", "developer", "legal"}
_URL_RE = re.compile(r"(?<![@\w.])(https?://[^\s<>\"']+|(?:www\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}(?:/[^\s<>\"']*)?)", re.I)


def normalize_handle(raw: Optional[str]) -> Optional[str]:
    """'@Luna.Nails', 'instagram.com/luna.nails/?igsh=x' -> 'luna.nails'."""
    if not raw:
        return None
    s = raw.strip()
    if "instagram.com" in s.lower() or "instagr.am" in s.lower():
        return handle_from_instagram_url(s)
    s = s.lstrip("@").strip().strip("/").lower()
    if not _HANDLE_RE.match(s) or s in _IG_RESERVED:
        return None
    return s


def handle_from_instagram_url(url: str) -> Optional[str]:
    if not url.lower().startswith(("http://", "https://")):
        url = "https://" + url
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if not (host.endswith("instagram.com") or host.endswith("instagr.am")):
        return None
    parts = [p for p in parsed.path.split("/") if p]
    if not parts:
        return None
    handle = parts[0].lower()
    if handle in _IG_RESERVED or not _HANDLE_RE.match(handle):
        return None
    return handle


def normalize_phone(raw: Optional[str], country: Optional[str]) -> Optional[str]:
    """Return E.164 (+4512345678) or None."""
    if not raw:
        return None
    try:
        num = phonenumbers.parse(str(raw), (country or "").upper() or None)
    except phonenumbers.NumberParseException:
        return None
    if not phonenumbers.is_possible_number(num):
        return None
    return phonenumbers.format_number(num, phonenumbers.PhoneNumberFormat.E164)


def host_of(url: Optional[str]) -> Optional[str]:
    if not url:
        return None
    u = url.strip()
    if not u.lower().startswith(("http://", "https://")):
        u = "https://" + u
    host = (urlparse(u).hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    return host or None


def _matches(host: str, domains: list[str]) -> bool:
    return any(host == d or host.endswith("." + d) for d in domains)


def classify_url(url: Optional[str]) -> Optional[str]:
    """Return 'instagram' | 'social' | 'link_in_bio' | 'booking:<platform>' | 'free_builder' | 'website'."""
    host = host_of(url)
    if not host or "." not in host:
        return None
    cfg = load_config("domains")
    if _matches(host, ["instagram.com", "instagr.am", "ig.me"]):
        return "instagram"
    if _matches(host, cfg.get("social", [])):
        return "social"
    if _matches(host, cfg.get("link_in_bio", [])):
        return "link_in_bio"
    for platform, domains in (cfg.get("booking") or {}).items():
        if _matches(host, domains):
            return f"booking:{platform}"
    if _matches(host, cfg.get("free_site_builders", [])):
        return "free_builder"
    return "website"


def find_urls(text: Optional[str]) -> list[str]:
    if not text:
        return []
    out = []
    for m in _URL_RE.finditer(text):
        u = m.group(0).rstrip(".,);!?")
        if "@" in u:  # part of an email address
            continue
        if host_of(u) and "." in (host_of(u) or ""):
            out.append(u)
    return out


_NO_DECOMP = str.maketrans({"ø": "o", "æ": "ae", "ß": "ss", "œ": "oe", "ł": "l", "đ": "d", "ð": "d", "þ": "th"})


def fold(text: str) -> str:
    """Lowercase, strip accents, collapse whitespace."""
    # NFKD keeps å/é but drops letters with no decomposition (ø, æ, ß): map those first.
    t = unicodedata.normalize("NFKD", text.lower().translate(_NO_DECOMP))
    t = "".join(c for c in t if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", t).strip().lower()


def name_key(name: str) -> str:
    """Comparable business name: folded, punctuation removed."""
    return re.sub(r"[^a-z0-9 ]+", "", fold(name)).strip()


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))
