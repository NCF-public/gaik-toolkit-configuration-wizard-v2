"""A user's thumbs up or down on a PoC test run result, with an optional comment (M4).

A rating is kept on the session (``session_metadata["ratings"]``), which is stored
encrypted at rest like the rest of the metadata (``data_crypto``). A session keeps
one rating per run: a new rating of the same run replaces the old one. The list is
capped at ``MAX_RATINGS``, the oldest going first.

The comment is the user's own words. It is never written to a log line, an audit
record or an exception message.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session

from wizard_api.schemas.session import SessionUpdate
from wizard_api.services import session_service
from wizard_api.services.contact_details import remove_contact_details

#: Session metadata key the ratings are kept under (server-owned: a PATCH cannot set it).
RATINGS_KEY = "ratings"
#: The most ratings one session keeps; the oldest go first.
MAX_RATINGS = 100
#: The longest comment accepted, in characters.
COMMENT_MAX_CHARS = 1000
#: The two answers a rating can have.
VALUES = ("up", "down")


def ratings(session: Any) -> list[dict[str, Any]]:
    """The session's ratings, oldest first."""
    kept = (session.session_metadata or {}).get(RATINGS_KEY)
    return [dict(item) for item in kept if isinstance(item, dict)] if isinstance(kept, list) else []


def cleaned_comment(comment: str | None) -> str | None:
    """The comment as it is kept and sent: phone numbers, e-mail addresses and
    identity codes removed (``remove_contact_details``); None when it is blank."""
    text = (comment or "").strip()
    return remove_contact_details(text) if text else None


def store(
    db: Session,
    session: Any,
    *,
    run_id: str,
    rating: str,
    comment: str | None,
    blueprint_version: int | None,
) -> dict[str, Any]:
    """Keep a rating of ``run_id``, in place of an earlier rating of the same run.

    ``comment`` is cleaned here (``cleaned_comment``), before anything keeps it."""
    if rating not in VALUES:
        raise ValueError("a rating is up or down")
    entry = {
        "run_id": run_id,
        "rating": rating,
        "comment": cleaned_comment(comment),
        "blueprint_version": blueprint_version,
        "rated_at": datetime.now(UTC).isoformat(),
    }
    # Read again under a row lock: a chat turn may have written the metadata since.
    session_service.lock_fresh(db, session)
    kept = [item for item in ratings(session) if item.get("run_id") != run_id]
    kept.append(entry)
    session_service.update_session(
        db, session, SessionUpdate(metadata={RATINGS_KEY: kept[-MAX_RATINGS:]})
    )
    return entry
