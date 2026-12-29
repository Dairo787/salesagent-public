"""Settings (secrets from environment / .env) and YAML config files."""

from __future__ import annotations

import hashlib
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

import yaml
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = ""
    config_dir: Path = ROOT / "config"

    google_places_api_key: Optional[str] = None
    google_places_monthly_cap: int = 900

    meta_access_token: Optional[str] = None
    meta_ig_user_id: Optional[str] = None
    meta_graph_version: str = "v23.0"

    anthropic_api_key: Optional[str] = None  # unset: the SDK also finds an `ant auth login` profile
    ai_model: str = "claude-opus-5-5"
    ai_monthly_cap: int = 300  # site-content calls per month
    site_base_url: str = ""  # where demos are published, e.g. https://example.dk (link previews need it)
    r2_account_id: str = ""  # Cloudflare account id; demos live in an R2 bucket (see worker/README.md)
    r2_access_key_id: Optional[str] = None
    r2_secret_access_key: Optional[str] = None
    r2_bucket: str = "demos"
    demo_days: int = 30  # how long a demo stays online

    # Email outreach (docs/EMAIL_OUTREACH.md). Mode: off, test (everything except sending) or live.
    email_mode: str = "test"
    companies_house_api_key: Optional[str] = None
    mail_smtp_host: str = ""
    mail_smtp_port: int = 465
    mail_imap_host: str = ""
    mail_user: str = ""  # the mailbox that sends; also the From address
    mail_password: Optional[str] = None
    mail_dkim_selector: str = ""  # from the mail provider, e.g. "google"
    mail_sender_name: str = ""  # who signs the email
    mail_legal_name: str = ""  # the business behind it, with the CVR number if there is one
    mail_postal_address: str = ""
    mail_test_to: str = ""  # the owner's own address, for the test email

    http_user_agent: str = "salesagent/0.1 (lead research tool)"
    http_timeout: float = 30.0

    @property
    def db_url(self) -> str:
        if self.database_url:
            # Neon/Heroku hand out postgres(ql)://; SQLAlchemy needs the installed psycopg 3 driver named.
            for prefix in ("postgresql://", "postgres://"):
                if self.database_url.startswith(prefix):
                    return "postgresql+psycopg://" + self.database_url[len(prefix):]
            return self.database_url
        (ROOT / "data").mkdir(exist_ok=True)
        return f"sqlite:///{ROOT / 'data' / 'salesagent.db'}"


@lru_cache
def get_settings() -> Settings:
    return Settings()


@lru_cache
def load_config(name: str) -> dict[str, Any]:
    """Load config/<name>.yaml."""
    path = get_settings().config_dir / f"{name}.yaml"
    with path.open(encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def config_fingerprint(name: str) -> str:
    """Short hash of a config file, stored with results it produced."""
    path = get_settings().config_dir / f"{name}.yaml"
    return hashlib.sha256(path.read_bytes()).hexdigest()[:10]


def find_location(city: str) -> Optional[dict[str, Any]]:
    for loc in load_config("settings").get("locations", []):
        if loc["city"].lower() == city.lower():
            return loc
    return None
