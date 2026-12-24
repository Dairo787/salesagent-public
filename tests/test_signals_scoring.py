from datetime import datetime, timedelta, timezone

import pytest

from salesagent.core.models import Business, Fact
from salesagent.qualify.scoring import score_signals
from salesagent.qualify.signals import compute_signals, infer_category, match_dm_booking

NOW = datetime(2026, 12, 11, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    "text",
    [
        "DM to book 💅",
        "Bookings via DM only",
        "Appointments through DM",
        "Skriv en DM for at booke tid",
        "Bestil tid via besked",
        "Reservas por DM",
        "Termine nur per DM",
        "RDV par DM",
    ],
)
def test_dm_booking_phrases(text):
    assert match_dm_booking(text)


@pytest.mark.parametrize("text", ["Book online at our website", "Open Monday to Friday", "Dmitri's barbershop"])
def test_dm_booking_negatives(text):
    assert match_dm_booking(text) is None


def test_infer_category():
    assert infer_category("Gel nails & BIAB in Copenhagen") == "nails"
    assert infer_category("Lash extensions and brow lamination") == "lashes_brows"


def _media(n, days_ago_start=2, likes=40):
    return [
        {
            "id": str(i),
            "media_type": "IMAGE" if i % 4 else "CAROUSEL_ALBUM",
            "caption": "New set 💅",
            "timestamp": (NOW - timedelta(days=days_ago_start + i * 3)).strftime("%Y-%m-%dT%H:%M:%S%z"),
            "like_count": likes,
            "comments_count": 3,
        }
        for i in range(n)
    ]


def _business(bio, website=None, media=None, followers=1500, places_website=None):
    b = Business(name="Luna Nails", category="nails", city="Copenhagen", country="DK", phone="+4512345678")
    profile = {"username": "luna.nails", "biography": bio, "followers_count": followers, "media_count": 120}
    if website:
        profile["website"] = website
    b.facts = [
        Fact(field="ig_profile", value=profile, source="instagram"),
        Fact(field="ig_media", value=media if media is not None else _media(20), source="instagram"),
    ]
    if places_website:
        b.facts.append(Fact(field="website", value=places_website, source="google_places"))
    return b


def test_ideal_lead_qualifies():
    s = compute_signals(_business("Gel nails Copenhagen 💅 DM to book"), now=NOW)
    r = score_signals(s)
    assert s["website_kind"] is None and s["dm_booking"]
    assert r.qualified and r.score == 100, r.reasons


def test_real_website_scores_lower():
    s = compute_signals(_business("Gel nails", places_website="https://lunanails.dk"), now=NOW)
    r = score_signals(s)
    assert s["website_kind"] == "website"
    assert r.score <= 60


def test_booking_platform_detected_from_bio():
    s = compute_signals(_business("Book: fresha.com/a/luna"), now=NOW)
    assert s["booking_platforms"] == ["fresha"]


def test_website_with_online_booking_is_disqualified():
    b = _business("DM to book", places_website="https://lunanails.dk")
    b.facts.append(Fact(field="website_booking", value=["planway"], source="website"))
    s = compute_signals(b, now=NOW)
    r = score_signals(s)
    assert s["booking_platforms"] == ["planway"]
    assert not r.qualified and any("already takes bookings" in d for d in r.disqualifiers)


def test_inactive_is_disqualified():
    s = compute_signals(_business("DM to book", media=_media(10, days_ago_start=200)), now=NOW)
    r = score_signals(s)
    assert not r.qualified
    assert any("inactive" in d for d in r.disqualifiers)


def test_chain_is_disqualified():
    s = compute_signals(_business("DM to book"), chain_count=4, now=NOW)
    assert not score_signals(s).qualified
