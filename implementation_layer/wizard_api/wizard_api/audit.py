"""Audit lines for what the API decides itself: gate approvals, reopenings, input files.

The web app writes the audit trail (``solution_wizard_v2/lib/audit.ts``): one
line per action, tagged ``type: "audit"``, with the event, the trace id, who did
it, what it was done to and the outcome. A gate approved, a gate reopened by
the agent or by a change in the chat, and an input file that passed the API's
own checks are decided here, so the API writes the same record for them on its
own ``wizard_api`` loggers: the pod prints it, and the collector receives it
like the API's other log lines.

Who is the session's owner id (``owner_id``), the id ``X-Wizard-User-Id``
carries and the ownership check compares, never an e-mail address: a session
saved before owner ids still has an address as its owner, and its lines name
no one. A line carries identifiers, counts and the file's kind only, never a
file name or anything read from a file.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any

from wizard_api.owner_id import is_address

logger = logging.getLogger("wizard_api.audit")

GATE_APPROVE = "gate.approve"
GATE_REOPEN = "gate.reopen"
#: The web app's names for the same uploads (``lib/audit.ts``).
POC_INPUT_UPLOAD = "poc.input.upload"
CASE_INPUT_UPLOAD = "case.input.upload"


def actor(user_id: str | None) -> str | None:
    """The id an audit line names for ``user_id``; None for an address or no one."""
    value = (user_id or "").strip()
    if not value or is_address(value):
        return None
    return value


def _trace_id() -> str:
    from wizard_api.errors import current_trace_id

    return current_trace_id()


def _write(event: str, session: Any, **fields: Any) -> None:
    record = {
        "type": "audit",
        "event": event,
        "at": datetime.now(UTC).isoformat(),
        "traceId": _trace_id(),
        "actor": actor(getattr(session, "user_id", None)),
        "resource": {"type": "session", "id": str(session.id)},
        "outcome": "success",
        **fields,
    }
    logger.info("audit.%s %s", event, json.dumps(record, sort_keys=True))


def gate_approved(session: Any, gate: str) -> None:
    """``gate`` (``gate_1`` .. ``gate_4``) is approved now and was not before."""
    _write(GATE_APPROVE, session, gate=gate)


def gate_reopened(session: Any, gate: str, by: str, pending: list[str]) -> None:
    """``gate``'s approval was taken back, with ``pending`` the gates that lost theirs.

    ``by`` is who started it: "user" (the panel), "agent" (its tool) or
    "change" (a chat turn changed what was approved). The reason given is free
    text and stays out of the line; the session keeps it.
    """
    _write(GATE_REOPEN, session, gate=gate, by=by, gates=list(pending))


def input_uploaded(
    session: Any,
    event: str,
    *,
    kind: str | None,
    size: int,
    case_id: str | None = None,
    source: str = "upload",
) -> None:
    """An input file was stored: for the PoC's test run, or for a case.

    ``kind`` is what the file was found to be from its bytes (pdf, audio, ...),
    ``size`` the bytes stored. ``source`` is "upload", or "poc" for a PoC test
    file the user chose for a case.
    """
    fields: dict[str, Any] = {"step": getattr(session, "step", None), "kind": kind, "bytes": size}
    if case_id is not None:
        fields["case"] = case_id
    _write(event, session, source=source, **fields)
