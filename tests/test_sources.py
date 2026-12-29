import json

import httpx
import pytest

from salesagent.discovery.base import SearchArea, SourceUnavailable
from salesagent.discovery.sources.google_places import GooglePlacesSource
from salesagent.discovery.sources.osm import OSMSource, parse_element
from salesagent.core.normalize import name_key
from salesagent.enrich.handles import guess_handles, is_same_business, resolve_handle
from salesagent.enrich.instagram import InstagramClient, AuthError, RateLimited

AREA = SearchArea(city="Copenhagen", country="DK", language="da")


def test_osm_parse_element():
    el = {"type": "node", "id": 42, "lat": 55.67, "lon": 12.56,
          "tags": {"name": "Luna Nails", "shop": "beauty", "beauty": "nails", "phone": "+45 12345678",
                   "contact:instagram": "https://instagram.com/luna.nails", "addr:street": "Vesterbrogade",
                   "addr:housenumber": "10", "addr:postcode": "1620", "addr:city": "København V"}}
    c = parse_element(el, "nails", AREA)
    assert c.source_id == "node/42" and c.instagram.endswith("luna.nails")
    assert c.address == "Vesterbrogade 10, 1620 København V"
    assert parse_element({"type": "node", "id": 1, "tags": {}}, "nails", AREA) is None


def _osm(handler, monkeypatch):
    monkeypatch.setattr("salesagent.discovery.sources.osm.RETRY_PAUSE", 0)
    src = OSMSource(httpx.Client(transport=httpx.MockTransport(handler)))
    src._area_cache[("copenhagen", "dk")] = ("", "(around:8000,55.6,12.5)")
    return src


def test_osm_falls_back_to_mirror(monkeypatch):
    hosts = []
    el = {"type": "node", "id": 1, "lat": 55.6, "lon": 12.5, "tags": {"name": "Luna Nails", "shop": "beauty"}}

    def handler(request):
        hosts.append(request.url.host)
        if request.url.host == "overpass-api.de":
            return httpx.Response(502)
        if request.url.host == "overpass.kumi.systems":
            return httpx.Response(200, text="<html>busy</html>")
        return httpx.Response(200, json={"elements": [el]})

    found = list(_osm(handler, monkeypatch).search("nails", AREA, 10))
    assert hosts == ["overpass-api.de", "overpass-api.de", "overpass.kumi.systems", "overpass.private.coffee"]
    assert [c.name for c in found] == ["Luna Nails"]


def test_osm_all_servers_busy(monkeypatch):
    def handler(request):
        raise httpx.ConnectTimeout("slow")

    with pytest.raises(SourceUnavailable, match="all servers"):
        list(_osm(handler, monkeypatch).search("nails", AREA, 10))


def test_osm_query_uses_category_tags():
    q = OSMSource(httpx.Client()).build_query("nails", "area(id:3600000001)->.a;", "(area.a)")
    assert '["shop"="beauty"]["beauty"="nails"](area.a)' in q and "area(id:3600000001)" in q
    q2 = OSMSource(httpx.Client()).build_query("nails", "", "(around:8000,55.6,12.5)")
    assert '["beauty"="nails"](around:8000,55.6,12.5);' in q2 and "area(" not in q2


def test_osm_country_slice_skips_chains_and_repeats_itself(monkeypatch):
    def shop(n, site, **tags):
        return {"type": "node", "id": n, "lat": 51.0, "lon": 0.1, "tags": {"name": f"Shop {n}", "shop": "hairdresser", "website": site, **tags}}

    els = [shop(1, "https://a.test"), shop(2, "https://b.test", hairdresser="barber"), shop(3, "https://c.test", **{"addr:city": "Leeds"}),
           *[shop(n, f"https://chain.test/{n}") for n in (11, 13, 15)]]
    asked = []

    def handler(request):
        asked.append(request.content)
        return httpx.Response(200, json={"elements": els})

    src = _osm(handler, monkeypatch)
    odd = list(src.websites("GB", "en", 1, 2))
    assert [(c.source_id, c.city) for c in odd] == [("node/1", ""), ("node/3", "Leeds")]
    assert [(c.source_id, c.category) for c in src.websites("GB", "en", 0, 2)] == [("node/2", "barber")]
    assert b"GB" in asked[0] and b"hairdresser" in asked[0]


def _places_payload():
    return {"places": [{"id": "abc", "displayName": {"text": "Luna Nails"}, "formattedAddress": "Vesterbrogade 10",
                        "location": {"latitude": 55.6, "longitude": 12.5}, "websiteUri": "https://instagram.com/luna.nails",
                        "internationalPhoneNumber": "+45 12 34 56 78", "businessStatus": "OPERATIONAL",
                        "regularOpeningHours": {"weekdayDescriptions": ["Monday: 10-18"]}}]}


def test_google_places_parse_and_budget():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["X-Goog-Api-Key"] == "k"
        assert "places.websiteUri" in request.headers["X-Goog-FieldMask"]
        assert json.loads(request.content)["textQuery"] == "neglesalon Copenhagen"
        return httpx.Response(200, json=_places_payload())

    src = GooglePlacesSource(httpx.Client(transport=httpx.MockTransport(handler)), "k",
                             budget=lambda: len(calls) < 5, on_call=lambda: calls.append(1))
    out = list(src.search("nails", AREA, 60))
    assert len(out) == 1 and out[0].opening_hours == ["Monday: 10-18"] and calls == [1]


def test_google_places_cap_stops():
    src = GooglePlacesSource(httpx.Client(), "k", budget=lambda: False, on_call=lambda: None)
    with pytest.raises(SourceUnavailable):
        list(src.search("nails", AREA, 60))


def test_google_places_requires_key():
    with pytest.raises(SourceUnavailable):
        list(GooglePlacesSource(httpx.Client(), None, lambda: True, lambda: None).search("nails", AREA, 5))


def _ig(handler):
    return InstagramClient(httpx.Client(transport=httpx.MockTransport(handler)), "tok", "123", "v23.0")


def test_instagram_found_and_not_found():
    def handler(request):
        if "luna.nails" in str(request.url):
            return httpx.Response(200, json={"business_discovery": {"username": "luna.nails", "id": "9"}})
        return httpx.Response(400, json={"error": {"code": 110, "message": "Invalid user id"}})

    ig = _ig(handler)
    assert ig.business_discovery("luna.nails")["id"] == "9"
    assert ig.business_discovery("nobody.here") is None


def test_instagram_missing_permission_raises():
    def handler(request):
        return httpx.Response(400, json={"error": {"code": 10, "message": "Application does not have permission for this action"}})

    with pytest.raises(AuthError):
        _ig(handler).business_discovery("x")


def test_instagram_rate_limit_header_stops():
    def handler(request):
        return httpx.Response(200, json={"business_discovery": {}},
                              headers={"x-app-usage": json.dumps({"call_count": 95})})

    with pytest.raises(RateLimited):
        _ig(handler).business_discovery("x")


def test_guess_handles():
    g = guess_handles("Luna Nails", "Copenhagen", 6)
    assert g[:3] == ["lunanails", "luna.nails", "luna_nails"]
    assert "lunanailscph" in g


def test_resolve_handle_needs_second_match():
    profiles = {"lunanails": {"username": "lunanails", "name": "Luna Nails", "biography": "Nails in Paris"},
                "luna.nails": {"username": "luna.nails", "name": "Luna Nails", "biography": "Gel nails · København"}}
    handle, bd, log = resolve_handle(profiles.get, "Luna Nails", "København", None, None, "DK", 4, 85)
    assert handle == "luna.nails", log


def test_fold_danish_letters():
    assert name_key("Frisør Ærø") == "frisor aero"


def test_second_match_uses_profile_name_alias_and_postcode():
    nailbar = {"username": "nailbar", "name": "NailBar Copenhagen", "biography": "Best nails. Eksempelgade 17B,1264"}
    assert is_same_business(nailbar, "Nail Bar", "København", None, None, "DK", 85)[0]
    cph = {"username": "glowupcph", "name": "Glow Up Cph", "biography": "Negletekniker"}
    assert is_same_business(cph, "Glow Up Cph", "Copenhagen", None, None, "DK", 85)[0]
    valby = {"username": "beautybar", "name": None, "biography": "salon ejer · 2500 Valby"}
    assert is_same_business(valby, "Beautybar", None, None, None, "DK", 85, address="Vigerslev Allé 1, 2500 Valby")[0]
    abroad = {"username": "salonvivian", "name": "Vivian Salon", "biography": "Akun jarang dibuka"}
    assert not is_same_business(abroad, "Salon Ottilia", "Copenhagen", None, None, "DK", 85, address="Gade 1, 2300 København")[0]
    year = {"username": "nailbar", "name": "Nail Bar", "biography": "Est. 20155"}
    assert not is_same_business(year, "Nail Bar", None, None, None, "DK", 85, address="Gade 1, 2015 Kbh")[0]


def test_booking_from_website():
    from salesagent.enrich.website import booking_from_website

    def handler(request):
        if request.url.host == "down.dk":
            raise httpx.ConnectError("boom")
        html = ('<a href="https://booking.planway.com/luna">Book tid</a>'
                '<img src="https://scaled-images.timma.fi/x.jpg"> <a href="https://facebook.com/luna">fb</a>')
        return httpx.Response(200, html=html)

    http = httpx.Client(transport=httpx.MockTransport(handler))
    assert booking_from_website(http, "lunanails.dk") == ["planway", "timma"]
    assert booking_from_website(http, "https://down.dk") is None  # unreadable: check again next time
    assert booking_from_website(http, "https://instagram.com/luna") == []  # not a website: nothing to read


def test_instagram_from_website():
    from salesagent.enrich.website import instagram_from_website

    def handler(request):
        if request.url.host == "down.dk":
            raise httpx.ConnectError("boom")
        html = ('<a href="https://instagram.com/p/abc">post</a> <a href="https://www.instagram.com/glow.studio/">'
                '<a href="https://instagram.com/glow.studio">  <a href="https://instagram.com/someone.else">'
                + '<a href="https://instagram.com/squarespace">' * 3)
        return httpx.Response(200, html=html)

    http = httpx.Client(transport=httpx.MockTransport(handler))
    assert instagram_from_website(http, "glowstudio.dk") == "glow.studio"
    assert instagram_from_website(http, "https://instagram.com/luna.nails") == "luna.nails"
    assert instagram_from_website(http, "https://down.dk") is None
    assert instagram_from_website(http, "https://facebook.com/glow") is None
