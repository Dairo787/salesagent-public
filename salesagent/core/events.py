"""Audit log helpers and API usage counters."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from salesagent.core.models import Event


def log_event(session: Session, kind: str, business_id: Optional[int] = None, /, **data: Any) -> Event:
    ev = Event(kind=kind, business_id=business_id, data=data or None)
    session.add(ev)
    return ev


def count_events_this_month(session: Session, kind: str) -> int:
    now = datetime.now(timezone.utc)
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return session.scalar(select(func.count(Event.id)).where(Event.kind == kind, Event.ts >= start)) or 0
