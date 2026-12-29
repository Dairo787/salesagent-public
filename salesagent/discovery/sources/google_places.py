"""Google Places API (New) Text Search.

One request returns up to 20 places with website, phone, hours and rating
(Text Search "Enterprise" SKU). A hard monthly counter keeps usage under the
free allowance (1,000 Enterprise requests/month at the time of writing; the
default cap is 900). Reviews are NOT requested: they are a pricier SKU.
"""

from __future__ import annotations

from typing import Any, Callable, Iterator, Optional

import httpx

from salesagent.core.config import load_config
from salesagent.discovery.base import Candidate, SearchArea, SourceUnavailable

SEARCH_URL = "https://places.googleapis.com/v1/places:searchText"
FIELD_MASK = ",".join(
    [
        "places.id",
        "places.displayName",
        "places.formattedAddress",
        "places.addressComponents",
        "places.location",
        "places.types",
        "places.primaryType",
        "places.businessStatus",
        "places.googleMapsUri",
        "places.websiteUri",
        "places.internationalPhoneNumber",
        "places.regularOpeningHours",
        "places.rating",
        "places.userRatingCount",
        "nextPageToken",
    ]
)


class GooglePlacesSource:
    name = "google_places"

    def __init__(self, http: httpx.Client, api_key: Optional[str], budget: Callable[[], bool], on_call: Callable[[], None]):
        """budget() -> True while another request is allowed; on_call() records one request."""
        self.http = http
        self.api_key = api_key
        self.budget = budget
        self.on_call = on_call

    def search(self, category: str, area: SearchArea, limit: int) -> Iterator[Candidate]:
        if not self.api_key:
            raise SourceUnavailable("Google Places: GOOGLE_PLACES_API_KEY not set")
        queries: dict[str, str] = load_config("settings")["categories"][category].get("queries", {})
        text = queries.get(area.language) or queries.get("en")
        if not text:
            raise SourceUnavailable(f"Google Places: no query configured for {category}")
        yield from self._ask(f"{text} {area.city}", category, area, limit)

    def look_up(self, name: str, address: str, category: str, area: SearchArea) -> Iterator[Candidate]:
        """The first few hits for one business we already know: for its rating, opening hours and address."""
        if self.api_key and self.budget():
            yield from self._ask(f"{name}, {address}", category, area, 5)

    def _ask(self, text: str, category: str, area: SearchArea, limit: int) -> Iterator[Candidate]:
        body: dict[str, Any] = {
            "textQuery": text,
            "pageSize": 20,
            "languageCode": area.language,
            "regionCode": area.country.lower(),
        }
        headers = {"X-Goog-Api-Key": self.api_key or "", "X-Goog-FieldMask": FIELD_MASK}
        count = 0
        while count < limit:
            if not self.budget():
                raise SourceUnavailable("Google Places: monthly request cap reached (free allowance protected)")
            resp = self.http.post(SEARCH_URL, json=body, headers=headers)
            self.on_call()
            if resp.status_code == 403:
                raise SourceUnavailable(f"Google Places: access denied ({resp.text[:200]})")
            resp.raise_for_status()
            data = resp.json()
            for place in data.get("places", []):
                yield parse_place(place, category, area)
                count += 1
                if count >= limit:
                    return
            token = data.get("nextPageToken")
            if not token:
                return
            body = {**body, "pageToken": token}


def _component(place: dict[str, Any], kind: str) -> Optional[str]:
    for c in place.get("addressComponents", []) or []:
        if kind in (c.get("types") or []):
            return c.get("longText")
    return None


def parse_place(place: dict[str, Any], category: str, area: SearchArea) -> Candidate:
    loc = place.get("location") or {}
    return Candidate(
        source="google_places",
        source_id=place["id"],
        name=(place.get("displayName") or {}).get("text") or "",
        category=category,
        city=_component(place, "postal_town") or _component(place, "locality") or area.city,
        country=area.country,
        language=area.language,
        address=place.get("formattedAddress"),
        lat=loc.get("latitude"),
        lon=loc.get("longitude"),
        phone=place.get("internationalPhoneNumber"),
        website=place.get("websiteUri"),
        opening_hours=(place.get("regularOpeningHours") or {}).get("weekdayDescriptions"),
        rating=place.get("rating"),
        rating_count=place.get("userRatingCount"),
        business_status=place.get("businessStatus"),
        maps_url=place.get("googleMapsUri"),
        raw=place,
    )
