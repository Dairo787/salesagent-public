"""Common shape every discovery source returns, and the source interface."""

from __future__ import annotations

from typing import Any, Iterator, Optional, Protocol

from pydantic import BaseModel, Field


class Candidate(BaseModel):
    """A business as one source sees it. Fields left None are unknown, never guessed."""

    source: str                      # google_places | osm | manual
    source_id: str                   # id inside that source
    name: str
    category: Optional[str] = None
    city: Optional[str] = None
    country: Optional[str] = None
    language: Optional[str] = None
    address: Optional[str] = None
    lat: Optional[float] = None
    lon: Optional[float] = None
    phone: Optional[str] = None
    website: Optional[str] = None
    instagram: Optional[str] = None
    email: Optional[str] = None
    opening_hours: Optional[Any] = None
    rating: Optional[float] = None
    rating_count: Optional[int] = None
    business_status: Optional[str] = None
    maps_url: Optional[str] = None
    raw: dict[str, Any] = Field(default_factory=dict)


class SearchArea(BaseModel):
    city: str
    country: str
    language: str = "en"


class DiscoverySource(Protocol):
    name: str

    def search(self, category: str, area: SearchArea, limit: int) -> Iterator[Candidate]:
        """Yield candidates for one category in one area."""
        ...


class SourceUnavailable(RuntimeError):
    """Source cannot run (missing key, budget cap reached, service down)."""
