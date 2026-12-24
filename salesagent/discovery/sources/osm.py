"""OpenStreetMap via Nominatim (find the city) + Overpass (find shops). Free, no key.

Usage policies: Nominatim max 1 request/second with an identifying User-Agent;
Overpass is a shared public service, so queries are kept small (one city at a time).
"""

from __future__ import annotations

import time
from typing import Any, Iterator, Optional

import httpx

from salesagent.core.config import find_location, load_config
from salesagent.discovery.base import Candidate, SearchArea, SourceUnavailable

NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
# Main public server first, then community mirrors (same API). The public ones get overloaded.
OVERPASS_URLS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
]
BUSY = {429, 502, 503, 504}
RETRY_PAUSE = 5.0  # seconds between attempts


class OSMSource:
    name = "osm"

    def __init__(self, http: httpx.Client):
        self.http = http
        self._area_cache: dict[tuple[str, str], tuple[str, str]] = {}

    # --- city -> Overpass filter ---------------------------------------------------
    def area_filter(self, area: SearchArea) -> tuple[str, str]:
        """Return (setup statement, filter) for Overpass.

        Uses the city's boundary when OpenStreetMap has one; otherwise a radius around
        the city centre (radius_km in settings.yaml, default 8 km).
        """
        key = (area.city.lower(), area.country.lower())
        if key in self._area_cache:
            return self._area_cache[key]
        resp = self.http.get(
            NOMINATIM_URL,
            params={"q": area.city, "countrycodes": area.country.lower(), "format": "jsonv2", "limit": 10},
        )
        resp.raise_for_status()
        time.sleep(1.0)  # Nominatim policy
        hits = resp.json()
        if not hits:
            raise SourceUnavailable(f"OSM: city not found: {area.city}, {area.country}")
        rel = next((h for h in hits if h.get("osm_type") == "relation"), None)
        if rel:
            result = (f"area(id:{3_600_000_000 + int(rel['osm_id'])})->.a;", "(area.a)")
        else:
            loc = find_location(area.city) or {}
            radius = int(float(loc.get("radius_km", 8)) * 1000)
            h = hits[0]
            result = ("", f"(around:{radius},{float(h['lat'])},{float(h['lon'])})")
        self._area_cache[key] = result
        return result

    # --- search --------------------------------------------------------------------

    def _overpass(self, query: str) -> dict[str, Any]:
        """Main server twice (busy spells are short), then each mirror once."""
        errors: list[str] = []
        for i, url in enumerate([OVERPASS_URLS[0], *OVERPASS_URLS]):
            if i:
                time.sleep(RETRY_PAUSE)
            try:
                resp = self.http.post(url, data={"data": query}, timeout=120)
                if resp.status_code in BUSY:
                    errors.append(f"{httpx.URL(url).host}: {resp.status_code}")
                    continue
                resp.raise_for_status()
                return resp.json()  # overloaded servers sometimes answer 200 with an HTML page
            except (httpx.TransportError, ValueError) as e:
                errors.append(f"{httpx.URL(url).host}: {type(e).__name__}")
        raise SourceUnavailable("OSM Overpass busy on all servers (" + ", ".join(errors) + "), try later")
    def build_query(self, category: str, setup: str, flt: str) -> str:
        specs = load_config("settings")["categories"][category].get("osm", [])
        if not specs:
            raise SourceUnavailable(f"OSM: no tags configured for category {category}")
        parts = []
        for spec in specs:
            tags = "".join(f'["{k}"="{v}"]' for k, v in spec.items())
            parts.append(f"  nwr{tags}{flt};")
        body = "\n".join(parts)
        head = f"[out:json][timeout:90];\n{setup}\n" if setup else "[out:json][timeout:90];\n"
        return f"{head}(\n{body}\n);\nout center tags;"

    def search(self, category: str, area: SearchArea, limit: int) -> Iterator[Candidate]:
        query = self.build_query(category, *self.area_filter(area))
        count = 0
        for el in self._overpass(query).get("elements", []):
            cand = parse_element(el, category, area)
            if cand is None:
                continue
            yield cand
            count += 1
            if count >= limit:
                return


def _first(tags: dict[str, Any], *keys: str) -> Optional[str]:
    for k in keys:
        v = tags.get(k)
        if v:
            return str(v).split(";")[0].strip()
    return None


def parse_element(el: dict[str, Any], category: str, area: SearchArea) -> Optional[Candidate]:
    tags = el.get("tags") or {}
    name = tags.get("name")
    if not name:
        return None
    lat = el.get("lat") or (el.get("center") or {}).get("lat")
    lon = el.get("lon") or (el.get("center") or {}).get("lon")
    street = " ".join(x for x in [tags.get("addr:street"), tags.get("addr:housenumber")] if x)
    city_part = " ".join(x for x in [tags.get("addr:postcode"), tags.get("addr:city")] if x)
    address = ", ".join(x for x in [street, city_part] if x) or None
    return Candidate(
        source="osm",
        source_id=f"{el.get('type')}/{el.get('id')}",
        name=name,
        category=category,
        city=tags.get("addr:city") or area.city,
        country=area.country,
        language=area.language,
        address=address,
        lat=lat,
        lon=lon,
        phone=_first(tags, "phone", "contact:phone", "contact:mobile"),
        website=_first(tags, "website", "contact:website", "url"),
        instagram=_first(tags, "contact:instagram", "instagram"),
        email=_first(tags, "email", "contact:email"),
        opening_hours=tags.get("opening_hours"),
        raw=el,
    )
