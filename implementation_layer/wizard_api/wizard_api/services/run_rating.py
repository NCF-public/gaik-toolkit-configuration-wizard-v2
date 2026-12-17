"""A user's thumbs up or down on a PoC test run result, with an optional comment (M4).

A rating is kept on the session (``session_metadata["ratings"]``), which is stored
encrypted at rest like the rest of the metadata (``data_crypto``). A session keeps
one rating per run: a new rating of the same run replaces the old one. The list is
capped at ``MAX_RATINGS``, the oldest going first.

The comment is the user's own words. It is never written to a log line, an audit
record or an exception message.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session

from wizard_api import telemetry
from wizard_api.schemas.session import SessionUpdate
from wizard_api.services import session_service
from wizard_api.services.contact_details import remove_contact_details
from wizard_api.session_state import RECORDING_STORED

logger = logging.getLogger(__name__)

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


def span_attributes(session: Any, entry: dict[str, Any]) -> dict[str, Any] | None:
    """What a ``wizard.rating`` span says of ``entry``; None for a session whose
    user did not allow storing."""
    recording = getattr(session, "aiops_recording", None) or ""
    if recording != RECORDING_STORED:
        return None
    attributes: dict[str, Any] = {
        "gaik.session.id": str(session.id),
        telemetry.RATING_VALUE: entry["rating"],
        telemetry.RATING_RUN_ID: telemetry.run_ref(entry["run_id"]),
    }
    notice = getattr(session, "aiops_notice_version", None) or 0
    if entry.get("comment") and telemetry.text_recorded(recording, notice):
        attributes[telemetry.RATING_COMMENT] = entry["comment"]
    return attributes


def record_span(session: Any, entry: dict[str, Any]) -> None:
    """Send the rating as one ``wizard.rating`` span, filed under its session like a
    ``wizard.file`` span. A failure is logged without the comment and never fails
    the rating, which is stored already."""
    try:
        attributes = span_attributes(session, entry)
        if attributes is None:
            return
        # As for a file's span: the guard exports a span only for a session it
        # knows as stored.
        telemetry.recording.allow(attributes["gaik.session.id"])
        with telemetry.tracer.start_as_current_span(telemetry.RATING_SPAN) as span:
            span.set_attributes(attributes)
            telemetry.name_blueprint_version(entry.get("blueprint_version"), span=span)
    except Exception as exc:  # noqa: BLE001
        # The kind of failure only: its text could quote the attributes.
        logger.warning("A run rating was not sent to AIOps (%s)", type(exc).__name__)
