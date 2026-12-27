"""Tickets for the calls that have no signed-in user (``wizard_api.user_token``).

A test run fetches its package, and ``session_admin`` deletes a session, for its
owner and without their sign-in. Whoever makes a ticket writes to the api's
database, so the service token alone makes none. A ticket is good for one method
and address, for one owner and for a short time.
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select

from wizard_api import db
from wizard_api.models import CallTicket

#: A run's pod can wait for its image or a place on a node before it fetches.
RUN_MINUTES = 30
OPERATOR_MINUTES = 5


def _digest(ticket: str) -> str:
    return hashlib.sha256(ticket.encode()).hexdigest()


def issue(owner: str, method: str, path: str, minutes: int) -> str:
    ticket = secrets.token_urlsafe(32)
    now = datetime.now(UTC)
    with db.SessionLocal() as session:
        session.execute(delete(CallTicket).where(CallTicket.expires_at < now))
        session.add(
            CallTicket(
                digest=_digest(ticket),
                owner_id=owner,
                method=method,
                path=path,
                expires_at=now + timedelta(minutes=minutes),
            )
        )
        session.commit()
    return ticket


def valid(ticket: str, owner: str, method: str, path: str) -> bool:
    """Good for this call; it stays good until it expires, so a fetch may be tried again."""
    with db.SessionLocal() as session:
        found = session.scalar(
            select(CallTicket.digest).where(
                CallTicket.digest == _digest(ticket),
                CallTicket.owner_id == owner,
                CallTicket.method == method,
                CallTicket.path == path,
                CallTicket.expires_at > datetime.now(UTC),
            )
        )
    return found is not None
