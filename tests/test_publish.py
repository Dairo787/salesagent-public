from datetime import timedelta

from salesagent.core.config import Settings
from salesagent.core.models import Business as Lead
from salesagent.core.models import Event, Site, utcnow
from salesagent.sitegen.publish import expire_sites, publish_sites, upload_site


class FakeR2:
    """Just enough of the S3 client: put, list (one page), delete."""

    def __init__(self):
        self.objects = {}

    def put_object(self, Bucket, Key, Body, ContentType, CacheControl):
        self.objects[Key] = ContentType

    def get_paginator(self, _name):
        return self

    def paginate(self, Bucket, Prefix):
        return [{"Contents": [{"Key": k} for k in self.objects if k.startswith(Prefix)]}]

    def delete_objects(self, Bucket, Delete):
        for o in Delete["Objects"]:
            self.objects.pop(o["Key"], None)


def _site_dir(tmp_path, slug, photos=("a-480.webp",)):
    d = tmp_path / slug
    (d / "img").mkdir(parents=True)
    (d / "index.html").write_text("<html>")
    (d / "spec.json").write_text("{}")
    for p in photos:
        (d / "img" / p).write_bytes(b"x")
    return d


def test_upload_sends_page_and_photos_and_drops_old_files(tmp_path):
    r2 = FakeR2()
    r2.objects["lana-hair/img/old-480.webp"] = "image/webp"
    r2.objects["lana-hairdresser/index.html"] = "text/html"  # another demo whose name starts the same
    assert upload_site(r2, "demos", _site_dir(tmp_path, "lana-hair"), "lana-hair") == 2
    assert r2.objects == {"lana-hair/index.html": "text/html; charset=utf-8", "lana-hair/img/a-480.webp": "image/webp",
                          "lana-hairdresser/index.html": "text/html"}  # spec.json stays private


def test_publish_and_expire(session, tmp_path):
    settings = Settings(site_base_url="https://demo.test/")
    lead = Lead(name="Lana Hair", ig_username="lana")
    session.add(lead)
    session.flush()
    old = Site(business_id=lead.id, version=1, slug="lana-hair", status="published", spec={},
               expires_at=utcnow() - timedelta(days=1))
    new = Site(business_id=lead.id, version=2, slug="lana-hair", spec={"url": "https://demo.test/lana-hair/"},
               expires_at=utcnow() + timedelta(days=30))
    session.add_all([old, new])
    session.commit()
    _site_dir(tmp_path, "lana-hair")
    r2 = FakeR2()

    [r, missing] = publish_sites(session, settings, r2, tmp_path, ["@Lana", "nobody"])
    assert r.url == "https://demo.test/lana-hair/" and r.files == 2 and missing.error
    assert new.status == "published" and new.published_at and old.status == "replaced"
    assert expire_sites(session, settings, r2) == []  # the old row no longer controls the address

    new.expires_at = utcnow() - timedelta(minutes=1)
    session.commit()
    assert expire_sites(session, settings, r2) == ["lana-hair"]
    assert r2.objects == {} and new.status == "expired"
    assert {e.kind for e in session.query(Event)} == {"site.published", "site.expired"}


def test_publish_refuses_a_site_built_for_another_address(session, tmp_path):
    lead = Lead(name="Lana Hair", ig_username="lana")
    session.add(lead)
    session.flush()
    session.add(Site(business_id=lead.id, version=1, slug="lana-hair", spec={"url": ""}))
    session.commit()
    _site_dir(tmp_path, "lana-hair")
    r2 = FakeR2()
    [r] = publish_sites(session, Settings(site_base_url="https://demo.test"), r2, tmp_path, ["lana"])
    assert "rebuild" in r.error and r2.objects == {}


def test_site_owner_stores_and_removes_the_booking_address(monkeypatch):
    import json

    from typer.testing import CliRunner

    from salesagent import cli
    from salesagent.core.config import Settings
    from salesagent.sitegen import publish

    store: dict[str, bytes] = {}

    class R2:
        def put_object(self, Bucket, Key, Body, ContentType):
            store[Key] = Body

        def delete_object(self, Bucket, Key):
            store.pop(Key, None)

    monkeypatch.setattr(cli, "get_settings", lambda: Settings(site_base_url="https://salonside.dk", r2_bucket="demos"))
    monkeypatch.setattr(publish, "make_r2", lambda settings: R2())
    run = lambda *a: CliRunner().invoke(cli.app, ["site-owner", *a])  # noqa: E731
    r = run("polished-by-nora", "nora@example.com", "--lang", "en")
    assert r.exit_code == 0 and "Saved." in r.output
    assert json.loads(store["owners/polished-by-nora.json"]) == {"email": "nora@example.com", "lang": "en"}
    assert run("polished-by-nora", "not-an-email").exit_code == 1
    assert run("Bad Slug", "nora@example.com").exit_code == 1
    assert run("polished-by-nora", "--remove").exit_code == 0 and not store
