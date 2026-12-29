"""Put demo sites online, and take them down again when they expire.

Each site is one folder in a Cloudflare R2 bucket (`nora-hair/index.html`, `nora-hair/img/...`), uploaded
on its own, so publishing one demo never touches the others. The Worker in `worker/` serves the bucket on
the shared demo domain (`https://<domain>/nora-hair/`).
"""

from __future__ import annotations

import mimetypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from salesagent.core.config import Settings
from salesagent.core.events import log_event
from salesagent.core.models import Business as Lead
from salesagent.core.models import Site, utcnow

SKIP = {"spec.json"}  # build data, not part of the page
TYPES = {".html": "text/html; charset=utf-8", ".webp": "image/webp", ".jpg": "image/jpeg", ".css": "text/css",
         ".js": "text/javascript", ".svg": "image/svg+xml", ".ico": "image/x-icon"}


def make_r2(settings: Settings) -> Any:
    """S3 client for the R2 bucket, or None when the R2 keys are not set."""
    if not (settings.r2_account_id and settings.r2_access_key_id and settings.r2_secret_access_key):
        return None
    import boto3  # `uv sync --extra publish`

    return boto3.client(
        "s3", endpoint_url=f"https://{settings.r2_account_id}.r2.cloudflarestorage.com", region_name="auto",
        aws_access_key_id=settings.r2_access_key_id, aws_secret_access_key=settings.r2_secret_access_key,
    )


def _keys(s3: Any, bucket: str, slug: str) -> list[str]:
    keys = []
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=f"{slug}/"):
        keys += [o["Key"] for o in page.get("Contents", [])]
    return keys


def _delete(s3: Any, bucket: str, keys: list[str]) -> None:
    for i in range(0, len(keys), 1000):  # delete_objects takes at most 1000 keys
        s3.delete_objects(Bucket=bucket, Delete={"Objects": [{"Key": k} for k in keys[i:i + 1000]], "Quiet": True})


def upload_site(s3: Any, bucket: str, site_dir: Path, slug: str) -> int:
    """Upload the folder, then delete files a previous version left behind (old photos)."""
    sent = set()
    for path in sorted(p for p in site_dir.rglob("*") if p.is_file() and p.name not in SKIP):
        rel = path.relative_to(site_dir).as_posix()
        page = path.suffix == ".html"
        sent.add(f"{slug}/{rel}")
        s3.put_object(
            Bucket=bucket, Key=f"{slug}/{rel}", Body=path.read_bytes(),
            ContentType=TYPES.get(path.suffix) or mimetypes.guess_type(path.name)[0] or "application/octet-stream",
            # pages change on rebuild; image names never change for the same photo
            CacheControl="public, max-age=300" if page else "public, max-age=604800",
        )
    _delete(s3, bucket, [k for k in _keys(s3, bucket, slug) if k not in sent])
    return len(sent)


def remove_site(s3: Any, bucket: str, slug: str) -> int:
    keys = _keys(s3, bucket, slug)
    _delete(s3, bucket, keys)
    return len(keys)


@dataclass
class Published:
    handle: str
    url: str = ""
    files: int = 0
    error: str = ""


def publish_lead(session: Session, settings: Settings, s3: Any, out_dir: Path, lead: Optional[Lead],
                 handle: str = "") -> Published:
    """Upload the newest built version of one lead's demo. The site must be built with SITE_BASE_URL set."""
    base = settings.site_base_url.rstrip("/")
    r = Published(handle)
    site: Optional[Site] = lead and session.scalar(
        select(Site).where(Site.business_id == lead.id).order_by(Site.version.desc()))
    site_dir = out_dir / site.slug if site else None
    if not site or not (site_dir / "index.html").exists():
        r.error = "no built site here: run site-leads first"
    elif not base or (site.spec or {}).get("url") != f"{base}/{site.slug}/":
        r.error = "built without the current SITE_BASE_URL: link previews would break, rebuild it"
    else:
        r.files = upload_site(s3, settings.r2_bucket, site_dir, site.slug)
        r.url = f"{base}/{site.slug}/"
        for old in session.scalars(select(Site).where(
                Site.business_id == lead.id, Site.status == "published", Site.id != site.id)):
            old.status = "replaced"  # same address now shows the new version; only this row may expire it
        site.status, site.published_at = "published", utcnow()
        log_event(session, "site.published", lead.id, slug=site.slug, version=site.version, files=r.files)
        session.commit()
    return r


def publish_sites(session: Session, settings: Settings, s3: Any, out_dir: Path, handles: list[str]) -> list[Published]:
    names = [h.lstrip("@").lower() for h in handles]
    return [publish_lead(session, settings, s3, out_dir,
                         session.scalar(select(Lead).where(Lead.ig_username == h)), h) for h in names]


def expire_sites(session: Session, settings: Settings, s3: Any) -> list[str]:
    """Take down published demos past their expiry date (their photos are the business's, not ours)."""
    now = utcnow()
    gone = []
    for site in session.scalars(select(Site).where(Site.status == "published")):
        expires = site.expires_at
        if expires and expires.tzinfo is None:  # SQLite drops the time zone
            expires = expires.replace(tzinfo=now.tzinfo)
        if expires and expires <= now:
            remove_site(s3, settings.r2_bucket, site.slug)
            site.status = "expired"
            log_event(session, "site.expired", site.business_id, slug=site.slug, version=site.version)
            session.commit()
            gone.append(site.slug)
    return gone
