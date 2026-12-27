"""Who may approve a gate, and the second person's way to do it.

``config.gate_approval`` says it for the organisation: ``self`` (the maker
approves, as before), ``second`` (a second person approves every gate) or
``poc`` (a second person approves Gate 3 alone). In phase 1 only a session's
maker edits it, so the maker is always the one who last edited a gate's content
and never approves a gate that needs a second person.

The maker sends such a gate for approval (``request``). Until it is decided, or
its content changes, the organisation's approvers see the session, read only
(``may_read``), and one of them approves it. Where no approver could, an admin
may with an override and a written reason, which goes to the audit log and the
session's history.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from wizard_api import config
from wizard_api.models import WizardSession, WizardUser
from wizard_api.services import org_settings
from wizard_api.session_state import GATE_KEY_TO_STEP, GATE_KEYS, GATE_STEP_TO_KEY

REQUEST_KEY = "approval_request"
HISTORY_KEY = "approval_history"
WAKE_KEY = "approval_wake"
MAX_HISTORY = 50
MIN_REASON_CHARS = 5
MAX_REASON_CHARS = 500

#: The reads of a session an approver is served, by route. Everything else of
#: another user's session is refused: every write, the live chat, the export.
READ_ROUTES = frozenset(
    {
        "/sessions/{session_id}",
        "/sessions/{session_id}/bpmn",
        "/sessions/{session_id}/bpmn/mapping",
        "/sessions/{session_id}/blueprint/full",
        "/sessions/{session_id}/poc/files",
        "/sessions/{session_id}/poc/file",
        "/sessions/{session_id}/poc/changes",
        "/sessions/{session_id}/poc/input",
        "/sessions/{session_id}/solution/file",
        "/sessions/{session_id}/refinements",
        "/sessions/{session_id}/runs/{run_id}/output",
        "/sessions/{session_id}/runs/{run_id}/files/{name}",
    }
)


def needs_second(gate_key: str) -> bool:
    mode = config.gate_approval()
    return mode == "second" or (mode == "poc" and gate_key == "gate_3")


def approvers_for(db: Session, maker: str) -> list[str]:
    """The users who may approve ``maker``'s gates: every approver but the maker."""
    return list(
        db.scalars(
            select(WizardUser.owner_id).where(
                WizardUser.approver.is_(True), WizardUser.owner_id != maker
            )
        )
    )


def fingerprint(db: Session, session: WizardSession, content: dict[str, Any] | None = None) -> str:
    """What the gate's decision is about: the conversation, the blueprint and the package.

    An approval names the one its approver saw, so a change made meanwhile is
    never approved unseen. ``content`` is ``approved_content`` when the caller has
    just read it.
    """
    from wizard_api.services import artifact_sync, blueprint_service, session_service

    metadata = session.session_metadata or {}
    messages = metadata.get("messages")
    seen = {
        "step": session.step,
        "version": session.active_version,
        "draft": blueprint_service.get_active_draft(db, session),
        # The agent's own file too: at Gate 1 the requirements are read from it.
        "file": artifact_sync.read_draft_blueprint(session.output_dir),
        "content": content or session_service.approved_content(session),
        "messages": len(messages) if isinstance(messages, list) else 0,
        "run": metadata.get("last_successful_run"),
        "edits": (metadata.get(session_service.USER_EDITS_KEY) or [])[-1:],
    }
    raw = json.dumps(seen, sort_keys=True, default=str, ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def pending_request(
    db: Session, session: WizardSession, content: dict[str, Any] | None = None
) -> dict[str, Any] | None:
    """The gate sent for approval, while it still waits for it; None otherwise."""
    asked = (session.session_metadata or {}).get(REQUEST_KEY)
    if not isinstance(asked, dict):
        return None
    gate = asked.get("gate")
    if gate not in GATE_KEYS or not needs_second(gate):
        return None
    if session.gate_statuses.get(gate) == "approved" or session.step != GATE_KEY_TO_STEP[gate]:
        return None
    from wizard_api.services import agent_service

    if agent_service.is_busy(str(session.id)):
        return None
    return asked if asked.get("fingerprint") == fingerprint(db, session, content) else None


def role_in(db: Session, session: WizardSession, owner_id: str, admin: bool) -> str | None:
    """As what ``owner_id`` may decide the session's gates: ``approver``, ``override`` or None."""
    able = approvers_for(db, session.user_id)
    if owner_id in able:
        return "approver"
    return "override" if admin and not able else None


def may_read(
    db: Session, session: WizardSession, owner_id: str, admin: bool, method: str, route: str | None
) -> bool:
    """Whether another user than the maker is served this read of the session."""
    if method not in ("GET", "HEAD") or route not in READ_ROUTES:
        return False
    org_settings.refresh(db)
    if config.gate_approval() == "self" or role_in(db, session, owner_id, admin) is None:
        return False
    return pending_request(db, session) is not None


def waiting_for(db: Session, owner_id: str, admin: bool) -> list[tuple[WizardSession, str, str]]:
    """The sessions that await ``owner_id``'s decision, as (session, gate, role), oldest first."""
    org_settings.refresh(db)
    if config.gate_approval() == "self":
        return []
    approvers = set(db.scalars(select(WizardUser.owner_id).where(WizardUser.approver.is_(True))))
    if owner_id not in approvers and not admin:
        return []
    candidates = db.scalars(
        select(WizardSession)
        .where(WizardSession.step.in_(list(GATE_STEP_TO_KEY)), WizardSession.user_id != owner_id)
        .order_by(WizardSession.updated_at)
    )
    found = []
    for session in candidates:
        able = approvers - {session.user_id}
        role = "approver" if owner_id in able else "override" if admin and not able else None
        if role and (asked := pending_request(db, session)) is not None:
            found.append((session, asked["gate"], role))
    return found


def history_entry(gate: str, action: str, by: str | None, **more: Any) -> dict[str, Any]:
    return {"gate": gate, "action": action, "by": by, "at": datetime.now(UTC).isoformat(), **more}


def with_history(session: WizardSession, entry: dict[str, Any]) -> list[dict[str, Any]]:
    kept = (session.session_metadata or {}).get(HISTORY_KEY)
    return [*(kept if isinstance(kept, list) else []), entry][-MAX_HISTORY:]


def view(db: Session, session: WizardSession) -> dict[str, Any]:
    """What the session's page shows of its approvals, with the names of who decided."""
    from wizard_api.services import owner_accounts, user_tiers

    org_settings.refresh(db)
    metadata = session.session_metadata or {}
    history = [e for e in metadata.get(HISTORY_KEY) or [] if isinstance(e, dict)]
    needed = [key for key in GATE_KEYS if needs_second(key)]
    if not needed and not history:
        return {"mode": config.gate_approval()}
    names = {
        owner: row.email
        if (row := user_tiers.user_row(db, owner_accounts.current_id(db, owner))) is not None
        else None
        for owner in {e.get("by") for e in history} | {session.user_id}
        if owner
    }
    request = pending_request(db, session) if needed else None
    wake = metadata.get(WAKE_KEY)
    return {
        "mode": config.gate_approval(),
        "needs_second": needed,
        "approvers": len(approvers_for(db, session.user_id)),
        "request": request,
        "maker_name": names.get(session.user_id),
        "history": [{**e, "by_name": names.get(e.get("by"))} for e in history],
        "wake": wake if isinstance(wake, int) else None,
    }
