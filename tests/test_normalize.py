from salesagent.core.normalize import classify_url, find_urls, normalize_handle, normalize_phone


def test_handles():
    assert normalize_handle("@Luna.Nails") == "luna.nails"
    assert normalize_handle("https://www.instagram.com/luna.nails/?igsh=abc") == "luna.nails"
    assert normalize_handle("instagram.com/luna_nails") == "luna_nails"
    assert normalize_handle("https://instagram.com/p/Cx123/") is None
    assert normalize_handle("not a handle!") is None


def test_phones():
    assert normalize_phone("12 34 56 78", "DK") == "+4512345678"
    assert normalize_phone("+45 12345678", None) == "+4512345678"
    assert normalize_phone("020 7946 0958", "GB") == "+442079460958"
    assert normalize_phone("abc", "DK") is None


def test_classify_url():
    assert classify_url("https://www.instagram.com/x") == "instagram"
    assert classify_url("linktr.ee/lunanails") == "link_in_bio"
    assert classify_url("https://www.fresha.com/a/luna-nails") == "booking:fresha"
    assert classify_url("https://luna.wixsite.com/nails") == "free_builder"
    assert classify_url("https://lunanails.dk") == "website"
    assert classify_url("") is None


def test_find_urls_in_bio():
    bio = "💅 Gel & BIAB\nBook: booksy.com/en-dk/123 or mail hej@luna.dk\nlinktr.ee/luna"
    urls = find_urls(bio)
    assert "booksy.com/en-dk/123" in urls
    assert "linktr.ee/luna" in urls
    assert not any("luna.dk" == u for u in urls)


def test_neon_url_gets_psycopg_driver():
    from salesagent.core.config import Settings
    url = Settings(database_url="postgresql://u:p@ep-x.eu-central-1.aws.neon.tech/neondb?sslmode=require").db_url
    assert url == "postgresql+psycopg://u:p@ep-x.eu-central-1.aws.neon.tech/neondb?sslmode=require"
