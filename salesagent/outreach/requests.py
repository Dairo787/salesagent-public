"""Demo requests from the form on salonside.dk.

The Worker stores each request as requests/<time>-<handle>.json in the R2 bucket. `take_requests` turns them into
leads marked with a `demo_request` fact, so they are enriched first, always qualify, get their demo built first and
go to the top of the morning DM list. They asked for it, so the DM is a reply, not cold outreach.
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy.orm import Session

from salesagent.core import status as st
from salesagent.core.config import Settings
from salesagent.core.events import log_event
from salesagent.discovery.sources.manual import candidate_from_handle
from salesagent.discovery.store import set_fact, upsert_candidate

PREFIX = "requests/"
REQUESTED = "demo.requested"


def take_requests(session: Session, settings: Settings, s3: Any) -> int:
    """Add the waiting form requests as leads, then delete them from the bucket. Returns how many were added."""
    added = 0
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=settings.r2_bucket, Prefix=PREFIX):
        for obj in page.get("Contents", []):
            try:
                data = json.loads(s3.get_object(Bucket=settings.r2_bucket, Key=obj["Key"])["Body"].read())
            except ValueError:
                data = {}
            # Danish page: Danish salon. English page: the UK, the one English-speaking market we sell to.
            # A lead we already know keeps its own country.
            en = data.get("lang") == "en"
            cand = candidate_from_handle(str(data.get("instagram") or ""), name=data.get("name") or None,
                                         country="GB" if en else "DK")
            if cand:
                cand.language = "en" if en else "da"
                b, _ = upsert_candidate(session, cand)
                set_fact(session, b, "demo_request", {"email": data.get("email") or None, "at": data.get("at")},
                         "form", None)
                if b.status == st.REJECTED:
                    b.status = st.ENRICHED  # score again: a request always qualifies
                log_event(session, REQUESTED, b.id)
                added += 1
            session.commit()
            s3.delete_object(Bucket=settings.r2_bucket, Key=obj["Key"])  # only after the commit: nothing is lost
    return added
