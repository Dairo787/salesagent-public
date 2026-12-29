"""Database tables. Works on SQLite (local) and Postgres (production)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import JSON, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint, Index
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from salesagent.core import status as st


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    type_annotation_map = {dict[str, Any]: JSON, list[Any]: JSON}


class Business(Base):
    """One real business. Summary columns are derived from `facts`."""

    __tablename__ = "businesses"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    category: Mapped[Optional[str]] = mapped_column(String(50), index=True)
    city: Mapped[Optional[str]] = mapped_column(String(120), index=True)
    country: Mapped[Optional[str]] = mapped_column(String(2))
    language: Mapped[Optional[str]] = mapped_column(String(8))
    lat: Mapped[Optional[float]] = mapped_column(Float)
    lon: Mapped[Optional[float]] = mapped_column(Float)
    ig_username: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    phone: Mapped[Optional[str]] = mapped_column(String(32))
    website: Mapped[Optional[str]] = mapped_column(Text)

    status: Mapped[str] = mapped_column(String(32), default=st.DISCOVERED, index=True)
    score: Mapped[Optional[int]] = mapped_column(Integer, index=True)
    score_reasons: Mapped[Optional[list[Any]]] = mapped_column(JSON)
    disqualifiers: Mapped[Optional[list[Any]]] = mapped_column(JSON)
    signals: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON)
    scoring_version: Mapped[Optional[str]] = mapped_column(String(32))

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    enriched_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    qualified_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))

    identities: Mapped[list["Identity"]] = relationship(back_populates="business", cascade="all, delete-orphan")
    facts: Mapped[list["Fact"]] = relationship(back_populates="business", cascade="all, delete-orphan")

    def fact(self, field: str, source: Optional[str] = None) -> Any:
        for f in self.facts:
            if f.field == field and (source is None or f.source == source):
                return f.value
        return None

    def facts_for(self, field: str) -> list["Fact"]:
        return [f for f in self.facts if f.field == field]


class Identity(Base):
    """Unique keys that point at a business: the backbone of duplicate prevention."""

    __tablename__ = "identities"
    __table_args__ = (UniqueConstraint("kind", "value", name="uq_identity_kind_value"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    business_id: Mapped[int] = mapped_column(ForeignKey("businesses.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(32))   # ig_username, ig_id, google_place_id, osm_id, phone, domain
    value: Mapped[str] = mapped_column(String(255))

    business: Mapped[Business] = relationship(back_populates="identities")


class Fact(Base):
    """One piece of information with its source (provenance). Latest value per source wins."""

    __tablename__ = "facts"
    __table_args__ = (UniqueConstraint("business_id", "field", "source", name="uq_fact_field_source"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    business_id: Mapped[int] = mapped_column(ForeignKey("businesses.id", ondelete="CASCADE"), index=True)
    field: Mapped[str] = mapped_column(String(64))
    value: Mapped[Any] = mapped_column(JSON)
    source: Mapped[str] = mapped_column(String(32))       # google_places, osm, instagram, manual
    source_ref: Mapped[Optional[str]] = mapped_column(String(255))
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    business: Mapped[Business] = relationship(back_populates="facts")


class SourceSnapshot(Base):
    """Raw response per fetch, so everything can be re-processed and audited."""

    __tablename__ = "source_snapshots"

    id: Mapped[int] = mapped_column(primary_key=True)
    business_id: Mapped[Optional[int]] = mapped_column(ForeignKey("businesses.id", ondelete="CASCADE"), index=True)
    source: Mapped[str] = mapped_column(String(32))
    source_ref: Mapped[Optional[str]] = mapped_column(String(255))
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    payload: Mapped[Any] = mapped_column(JSON)


class Event(Base):
    """Append-only log of everything the system does."""

    __tablename__ = "events"
    __table_args__ = (Index("ix_events_kind_ts", "kind", "ts"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    business_id: Mapped[Optional[int]] = mapped_column(ForeignKey("businesses.id", ondelete="SET NULL"), index=True)
    kind: Mapped[str] = mapped_column(String(64))
    data: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON)


class Site(Base):
    """One generated version of a business's site. A new build adds a version."""

    __tablename__ = "sites"
    __table_args__ = (UniqueConstraint("business_id", "version"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    business_id: Mapped[int] = mapped_column(ForeignKey("businesses.id", ondelete="CASCADE"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    slug: Mapped[str] = mapped_column(String(96), index=True)
    status: Mapped[str] = mapped_column(String(32), default="built")  # built, published, replaced, expired
    spec: Mapped[dict[str, Any]] = mapped_column(JSON)
    notes: Mapped[Optional[list[Any]]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    published_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))


class Email(Base):
    """One outreach email. A business gets one first email and at most one follow-up, ever."""

    __tablename__ = "emails"
    __table_args__ = (UniqueConstraint("business_id", "kind", name="uq_email_business_kind"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    business_id: Mapped[int] = mapped_column(ForeignKey("businesses.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16))         # first, followup
    to_addr: Mapped[str] = mapped_column(String(255), index=True)
    token: Mapped[str] = mapped_column(String(32), unique=True)  # in the Message-ID and the links
    subject: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(16))       # sending, sent, retry, bounced, failed
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    clicked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    replied_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    outcome: Mapped[Optional[str]] = mapped_column(String(32))  # bounce, blocked, complaint, stop, positive, reply


class Suppression(Base):
    """Addresses never to write to again. Kept when everything else about the business is deleted."""

    __tablename__ = "suppressions"

    address: Mapped[str] = mapped_column(String(255), primary_key=True)
    reason: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
