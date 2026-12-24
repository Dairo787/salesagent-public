"""Instagram Graph API, Business Discovery: public data of other business/creator accounts.

Requires your own Instagram professional account linked to a Facebook Page and a
Meta app ("Instagram API with Facebook Login"). Personal accounts are not visible.
Media URLs returned here expire: later phases download images right away.
"""

from __future__ import annotations

import json
from typing import Any, Optional

import httpx

GRAPH = "https://graph.facebook.com"
MEDIA_LIMIT = 30
PROFILE_FIELDS = (
    "username,name,biography,website,followers_count,follows_count,media_count,profile_picture_url,id,"
    f"media.limit({MEDIA_LIMIT}){{id,caption,media_type,media_url,thumbnail_url,permalink,timestamp,like_count,comments_count}}"
)
RATE_LIMIT_CODES = {4, 17, 32, 613, 80002}
AUTH_CODES = {190, 102, 10} | set(range(200, 300))  # 10 / 2xx = missing permission
USAGE_STOP_PCT = 90


class InstagramError(RuntimeError):
    pass


class RateLimited(InstagramError):
    """Stop the batch; resume on the next run."""


class AuthError(InstagramError):
    """Token missing, expired or lacking permissions."""


class InstagramClient:
    def __init__(self, http: httpx.Client, access_token: Optional[str], ig_user_id: Optional[str], version: str):
        self.http = http
        self.token = access_token
        self.ig_user_id = ig_user_id
        self.version = version

    @property
    def configured(self) -> bool:
        return bool(self.token and self.ig_user_id)

    def business_discovery(self, username: str) -> Optional[dict[str, Any]]:
        """Profile + recent media for `username`, or None if no business/creator account by that name."""
        if not self.configured:
            raise AuthError("META_ACCESS_TOKEN / META_IG_USER_ID not set")
        resp = self.http.get(
            f"{GRAPH}/{self.version}/{self.ig_user_id}",
            params={
                "fields": f"business_discovery.username({username}){{{PROFILE_FIELDS}}}",
                "access_token": self.token,
            },
        )
        check_usage_headers(resp.headers)
        data = resp.json() if resp.content else {}
        if resp.status_code == 200:
            return data.get("business_discovery")
        err = (data or {}).get("error") or {}
        code = err.get("code")
        if code in RATE_LIMIT_CODES or resp.status_code == 429:
            raise RateLimited(err.get("message") or "rate limited")
        if code in AUTH_CODES or resp.status_code in (401, 403) and code not in (None, 100, 110):
            raise AuthError(err.get("message") or f"HTTP {resp.status_code}")
        if resp.status_code >= 500:
            raise InstagramError(f"Graph API {resp.status_code}: {err.get('message')}")
        # 400 with code 100/110 etc.: username not found or not a professional account.
        return None


def check_usage_headers(headers: httpx.Headers) -> None:
    """Meta reports usage in percent; stop before being throttled."""
    for name in ("x-app-usage", "x-business-use-case-usage", "x-ad-account-usage"):
        raw = headers.get(name)
        if not raw:
            continue
        try:
            payload = json.loads(raw)
        except ValueError:
            continue
        for value in _usage_values(payload):
            if value >= USAGE_STOP_PCT:
                raise RateLimited(f"{name} at {value}%")


def _usage_values(payload: Any) -> list[float]:
    out: list[float] = []
    if isinstance(payload, dict):
        for k, v in payload.items():
            if k in {"call_count", "total_cputime", "total_time", "acc_id_util_pct"} and isinstance(v, (int, float)):
                out.append(float(v))
            else:
                out.extend(_usage_values(v))
    elif isinstance(payload, list):
        for item in payload:
            out.extend(_usage_values(item))
    return out


def split_profile(bd: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Separate profile fields from the media list."""
    profile = {k: v for k, v in bd.items() if k != "media"}
    media = ((bd.get("media") or {}).get("data")) or []
    return profile, media
