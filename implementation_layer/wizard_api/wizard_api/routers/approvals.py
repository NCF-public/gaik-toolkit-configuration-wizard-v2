"""The second person's way to approve a gate (services/gate_approval.py).

What they approve they read through the session's own routes, which serve an
approver the session that awaits them, read only (``wizard_api.ownership``).
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from wizard_api import audit
from wizard_api.db import get_db
from wizard_api.errors import api_error
from wizard_api.routers.sessions import decide_gates
from wizard_api.schemas.session import SessionUpdate
from wizard_api.services import gate_approval, org_settings, session_service, user_tiers
from wizard_api.services.user_tiers import named_user, requester_is_admin

router = APIRouter(prefix="/approvals", tags=["approvals"])


class Approval(BaseModel):
    #: In the body, not the path: no request span carries a session's id in its path.
    session_id: uuid.UUID
    gate: int = Field(ge=1, le=4)
    #: What the approver was shown (``approval.request.fingerprint`` of the session).
    fingerprint: str = Field(min_length=32, max_length=32)
    #: Why an admin approves without a second approver. Only for an override.
    reason: str | None = Field(default=None, max_length=gate_approval.MAX_REASON_CHARS)


@router.get("")
def list_waiting(
    user_id: str = Depends(named_user),
    admin: bool = Depends(requester_is_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """The sessions that await this user's approval, the longest waiting first."""
    rows = user_tiers.all_rows(db)
    return {
        "waiting": [
            {
                "id": str(session.id),
                "title": session_service.session_title(session),
                "gate": int(gate[-1]),
                "role": role,
                "maker": rows[session.user_id].email if session.user_id in rows else None,
                "asked_at": session.session_metadata[gate_approval.REQUEST_KEY].get("at"),
            }
            for session, gate, role in gate_approval.waiting_for(db, user_id, admin)
        ]
    }


@router.post("")
def approve(
    payload: Approval,
    user_id: str = Depends(named_user),
    admin: bool = Depends(requester_is_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Approve the gate that awaits it, as an approver or with an admin's override.

    Never as its maker, except for an admin's override of a gate nobody else
    could approve: that is what the written reason is for.
    """
    org_settings.refresh(db, force=True)
    session = session_service.get_session(db, payload.session_id)
    role = gate_approval.role_in(db, session, user_id, admin) if session is not None else None
    if session is None or role is None:
        # The same answer as for a session that is not there, as in ownership.
        raise HTTPException(status_code=404, detail="session not found")
    # Held until the approval is stored: what is compared is what is approved.
    session_service.lock_fresh(db, session)
    content = session_service.approved_content(session)
    request = gate_approval.pending_request(db, session, content)
    gate = f"gate_{payload.gate}"
    if request is None and session.user_id != user_id:
        db.rollback()
        raise HTTPException(status_code=404, detail="session not found")
    if request is None or request["gate"] != gate or request["fingerprint"] != payload.fingerprint:
        db.rollback()
        raise api_error(
            409, "approval_changed", "The session has changed since. Read it again.", gate=gate
        )
    reason = (payload.reason or "").strip()
    if role == "override" and len(reason) < gate_approval.MIN_REASON_CHARS:
        db.rollback()
        raise api_error(422, "reason_required", "Write why the gate is approved.", gate=gate)
    more = {"reason": reason} if role == "override" else {}
    if request.get("waiting"):
        more["waiting"] = request["waiting"]
    entry = gate_approval.history_entry(
        gate, "overridden" if role == "override" else "approved", user_id, **more
    )
    decide_gates(
        db,
        session,
        SessionUpdate(
            gate_statuses={gate: "approved"},
            # What the maker knowingly left undecided; the approver was shown it.
            accept_waiting_items=request.get("waiting"),
            metadata={
                gate_approval.REQUEST_KEY: None,
                gate_approval.HISTORY_KEY: gate_approval.with_history(session, entry),
                gate_approval.WAKE_KEY: payload.gate,
            },
        ),
        user_id,
        by_maker=False,
        content=content,
    )
    if role == "override":
        audit.write_org(
            audit.GATE_OVERRIDE, user_id, **{"gaik.gate": gate, "gaik.gate.reason": reason}
        )
    return {"approved": True}
