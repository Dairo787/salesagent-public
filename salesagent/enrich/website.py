"""Find a business's Instagram username from its own website (no Meta API quota used).

A link on the business's own homepage is trusted without the name/city check that
guessed usernames need.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from typing import Optional

import httpx

from salesagent.core.normalize import classify_url, handle_from_instagram_url

MAX_BYTES = 1_500_000
_IG_LINK = re.compile(r"(?:instagram\.com|instagr\.am)/([A-Za-z0-9._]+)", re.I)
# Site builders / booking platforms put their own account in templates and footers.
_PLATFORM_HANDLES = {
    "squarespace", "wix", "wixcom", "shopify", "wordpress", "wordpressdotcom", "godaddy", "weebly", "webflow",
    "jimdo", "one.com", "simplesite", "strikingly", "linktree", "fresha", "fresha.app", "booksy", "booksy.biz",
    "treatwell", "planway", "planway.dk", "bookla", "onlinebooq", "timma", "vagaro", "setmore", "instagram",
}
_ANY_URL = re.compile(r"https?://[^\s\"'<>)]+", re.I)
# Facebook & co. block bots; nothing useful to read there.
_SKIP = {"social"}


@dataclass
class Page:
    status: int
    url: str   # where it ended up after redirects
    html: str  # the first MAX_BYTES, empty when the answer is not a web page


def fetch_page(http: httpx.Client, url: str, **headers: str) -> Optional[Page]:
    """None when nothing answers."""
    if not url.lower().startswith(("http://", "https://")):
        url = "https://" + url
    try:
        with http.stream("GET", url, headers=headers) as resp:
            if "html" not in resp.headers.get("content-type", "html"):
                return Page(resp.status_code, str(resp.url), "")
            body = b""
            for chunk in resp.iter_bytes():
                body += chunk
                if len(body) > MAX_BYTES:
                    break
            return Page(resp.status_code, str(resp.url), body.decode("utf-8", errors="replace"))
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, UnicodeError):
        return None


def _fetch_html(http: httpx.Client, url: str) -> Optional[str]:
    """The page's HTML, or None when it can't be read."""
    page = fetch_page(http, url)
    return page.html if page and page.status == 200 and page.html else None


def booking_from_website(http: httpx.Client, url: Optional[str]) -> Optional[list[str]]:
    """Booking platforms linked or embedded on the business's own homepage; None if the page can't be read."""
    if not url or classify_url(url) not in ("website", "free_builder"):
        return []
    text = _fetch_html(http, url)
    if text is None:
        return None
    kinds = (classify_url(u) for u in _ANY_URL.findall(text))
    return sorted({k.split(":", 1)[1] for k in kinds if k and k.startswith("booking:")})


def instagram_from_website(http: httpx.Client, url: Optional[str]) -> Optional[str]:
    """Username linked from `url` (homepage, link-in-bio or booking page), or None."""
    if not url:
        return None
    kind = classify_url(url)
    if kind == "instagram":
        return handle_from_instagram_url(url)
    if kind is None or kind in _SKIP:
        return None
    text = _fetch_html(http, url)
    if text is None:
        return None
    found = (handle_from_instagram_url("https://instagram.com/" + m.group(1)) for m in _IG_LINK.finditer(text))
    handles = [h for h in found if h and h not in _PLATFORM_HANDLES]
    if not handles:
        return None
    # Most-linked account wins (footer/header links repeat; embedded posts by others rarely do).
    return Counter(handles).most_common(1)[0][0]
