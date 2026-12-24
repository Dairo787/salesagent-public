"""Find the Instagram username of a business found on a map.

Guesses a few likely usernames from the business name and accepts one only if the
account's name is similar AND something else matches in its name/bio/website (city or a
local alias, postcode from the map address, phone number, or the same website). Unmatched businesses go to the manual "needs_handle" queue.
"""

from __future__ import annotations

import re
from typing import Any, Callable, Optional

from rapidfuzz import fuzz

from salesagent.core.normalize import fold, host_of, name_key, normalize_phone

# Local spellings people use in bios, keyed by folded city name.
CITY_ALIASES = {
    "copenhagen": ["kobenhavn", "kbh", "cph"],
    "kobenhavn": ["copenhagen", "kbh", "cph"],
    "aarhus": ["arhus"],
    "london": ["ldn"],
    "manchester": ["mcr"],
}
_UK_POSTCODE = re.compile(r"\b[a-z]{1,2}\d[a-z\d]? ?\d[a-z]{2}\b")


def _place_markers(city: Optional[str], address: Optional[str]) -> tuple[set[str], set[str]]:
    """(place names, postcodes) that would show up in a local account's profile."""
    names: set[str] = set()
    codes: set[str] = set()
    if city:
        c = fold(city)
        names |= {c, *CITY_ALIASES.get(c, [])}
    if address:
        a = fold(address)
        for m in re.finditer(r"\b(\d{4,5})\s+([^\d,]+)", a):  # "2300 kobenhavn s"
            codes.add(m.group(1))
            locality = m.group(2).strip()
            names |= {locality, *CITY_ALIASES.get(locality, [])}
        codes |= {m.group(0).replace(" ", "") for m in _UK_POSTCODE.finditer(a)}
    return {n for n in names if len(n) >= 3}, codes


_STOPWORDS = {"the", "and", "og", "by", "v", "ved", "aps", "ivs", "ltd", "limited", "studio", "salon"}


def guess_handles(name: str, city: Optional[str], max_guesses: int) -> list[str]:
    words = [w for w in name_key(name).split() if w]
    core = [w for w in words if w not in _STOPWORDS] or words
    if not core:
        return []
    joined_all = "".join(words)
    joined_core = "".join(core)
    city_tag = {"copenhagen": "cph", "kobenhavn": "cph", "aarhus": "aarhus", "london": "london"}.get(
        name_key(city or ""), name_key(city or "").replace(" ", "")
    )
    raw = [
        joined_all,
        ".".join(words),
        "_".join(words),
        joined_core,
        f"{joined_core}{city_tag}" if city_tag else "",
        f"{joined_core}.{city_tag}" if city_tag else "",
    ]
    out: list[str] = []
    for h in raw:
        h = h[:30]
        if h and re.fullmatch(r"[a-z0-9._]+", h) and h not in out:
            out.append(h)
    return out[:max_guesses]


def is_same_business(
    profile: dict[str, Any],
    name: str,
    city: Optional[str],
    phone_e164: Optional[str],
    website: Optional[str],
    country: Optional[str],
    min_similarity: int,
    address: Optional[str] = None,
) -> tuple[bool, str]:
    ig_name = profile.get("name") or profile.get("username") or ""
    sim = max(
        fuzz.token_sort_ratio(name_key(name), name_key(ig_name)),
        fuzz.ratio(name_key(name).replace(" ", ""), (profile.get("username") or "").replace(".", "").replace("_", "")),
    )
    if sim < min_similarity:
        return False, f"name similarity {sim:.0f} < {min_similarity}"
    bio = fold(" ".join(str(profile.get(k) or "") for k in ("name", "biography", "website")))
    names, codes = _place_markers(city, address)
    for n in names:
        if re.search(rf"(?<![a-z]){re.escape(n)}(?![a-z])", bio):
            return True, f"name {sim:.0f} + '{n}' in profile"
    compact = bio.replace(" ", "")
    for code in codes:
        if re.search(rf"(?<!\d){code}(?!\d)", bio) or (not code.isdigit() and code in compact):
            return True, f"name {sim:.0f} + postcode {code} in profile"
    if phone_e164:
        digits_bio = re.sub(r"\D", "", bio)
        local = phone_e164.lstrip("+")
        if local[-8:] and local[-8:] in digits_bio:
            return True, f"name {sim:.0f} + phone in bio"
    if website and profile.get("website") and host_of(website) == host_of(profile["website"]):
        return True, f"name {sim:.0f} + same website"
    return False, f"name {sim:.0f} but no second match"


def resolve_handle(
    lookup: Callable[[str], Optional[dict[str, Any]]],
    name: str,
    city: Optional[str],
    phone: Optional[str],
    website: Optional[str],
    country: Optional[str],
    max_guesses: int,
    min_similarity: int,
    address: Optional[str] = None,
) -> tuple[Optional[str], Optional[dict[str, Any]], list[str]]:
    """Returns (handle, business_discovery_payload, log lines)."""
    log: list[str] = []
    phone_e164 = normalize_phone(phone, country) if phone else None
    for guess in guess_handles(name, city, max_guesses):
        bd = lookup(guess)
        if not bd:
            log.append(f"{guess}: not found")
            continue
        ok, why = is_same_business(bd, name, city, phone_e164, website, country, min_similarity, address)
        log.append(f"{guess}: {why}")
        if ok:
            return guess, bd, log
    return None, None, log
