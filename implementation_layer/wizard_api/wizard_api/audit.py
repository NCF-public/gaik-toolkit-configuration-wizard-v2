"""Audit records for what the API decides itself: gate decisions, input files, imports.

The web app writes its audit trail with ``solution_wizard_v2/lib/audit.ts``:
one record per action the user took through it (``poc.input.upload``,
``case.input.upload`` and the rest), with the actor as the web app's ``u_``
pseudonym. The API writes its own records for what it decides: a gate's status
changed (``gate.approve``, ``gate.reject``, ``gate.reopen``), an input file
passed its checks and was stored (``poc.input.stored``, ``case.input.stored``),
and a session was imported by an operator (``session.import``). A user's upload
therefore leaves two records, one per layer, with the same trace id: the web
app's says the request was made and relayed, the API's that the file was
stored, or why it was refused. The names are listed in ``lib/audit.ts`` too.

Each record is one line on the ``wizard_api.audit`` logger at INFO, whatever
``WIZARD_LOG_LEVEL`` is: the message is ``audit.<event>`` and every field is a
log attribute. With a collector configured, ``telemetry._setup_logs`` exports
these records at INFO whatever ``WIZARD_OTEL_LOG_LEVEL`` is; the collector's
privacy step turns ``enduser.id`` and ``gaik.session.id`` into keyed hashes.
``gaik.trace_id`` (the web app's random ``x-trace-id``, which ties the web
app's record of a request to the API's) is stored unhashed: it names no one.

Who: ``enduser.id`` is the requesting user's owner id (``X-Wizard-User-Id``,
an ``o_`` id), never an e-mail address or another value. A call with the
service token and no user names no one and says ``gaik.audit.caller:
service``. An action the agent or the API takes in a user's session (a gate
reopened by the agent or by a change in the chat) or an operator's import
names no actor either: it says who acted (``agent``, ``system`` or
``operator``), and the pseudonymised session id ties it to the session's
owner. A session removed by ``session_admin`` is the operator's act, or with
``purge`` the retention schedule's (``system``), though its request carries the
owner's id. A record carries identifiers, statuses, counts,
the file's kind and the refusal's code, never a file name, free text the user
wrote or anything read from a file.

Besides those, the API records the account's use (``write_account``): a session
started or removed (``session.create``, ``session.delete``), what a turn cost
with the totals it brought (``usage.cost``), a usage limit that stopped a turn
(``usage.cap_reached``, ``usage.budget_stop``), a request for someone else's
session (``authz.denied``), a request without a valid service token
(``auth.token_rejected``) and an operator's command
(``operator.session_admin``, ``operator.upload_review``). These are written
for every session and for requests that have none, and they name the session
only where its user was told, as below.

Which sessions: only one whose user answered a storing question that named
these records (notice version 3 on, ``session_state.audit_records_were_named``),
with either answer. A session that answered an earlier notice was told that
nothing with its id is kept unless allowed, and a session nobody has asked was
told nothing: neither is named in a record. The operator's ``session.import``
is the one record written regardless: it is the operator's act, names no user,
and the copy it names did not exist before.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException

from wizard_api.errors import current_trace_id
from wizard_api.owner_id import is_owner_id
from wizard_api.session_state import audit_records_were_named

if TYPE_CHECKING:
    from wizard_api.models import WizardSession

logger = logging.getLogger(__name__)
# Audit records are written at INFO even where the API's other lines are not.
logger.setLevel(logging.INFO)

GATE_APPROVE = "gate.approve"
GATE_REJECT = "gate.reject"
GATE_REOPEN = "gate.reopen"
POC_INPUT_STORED = "poc.input.stored"
CASE_INPUT_STORED = "case.input.stored"
SESSION_IMPORT = "session.import"
# Records of the account's use: who started or removed a session, what was
# spent, what a limit stopped, and what was refused before any session is known.
SESSION_CREATE = "session.create"
SESSION_DELETE = "session.delete"
USAGE_COST = "usage.cost"
USAGE_CAP_REACHED = "usage.cap_reached"
USAGE_BUDGET_STOP = "usage.budget_stop"
AUTHZ_DENIED = "authz.denied"
TOKEN_REJECTED = "auth.token_rejected"
OPERATOR_COMMAND = "operator.session_admin"
OPERATOR_UPLOAD_REVIEW = "operator.upload_review"
#: The maker sent a gate to the organisation's approvers.
GATE_REQUEST = "gate.request"
#: An approver opened the session that awaits their approval.
APPROVAL_READ = "approval.read"
#: Written without a session (``write_org``): what an admin or a user changed.
GATE_OVERRIDE = "gate.override"
SETTINGS_CHANGE = "settings.change"
USER_INVITE = "user.invite"
USER_CHANGE = "user.change"
USER_REMOVE = "user.remove"
UPLOAD_REVIEW = "upload.review"


@dataclass(frozen=True)
class Caller:
    """Who an audit record says acted.

    ``kind``: "user" (a request naming its user), "service" (the service token
    without a user), "agent", "system" (the API itself), "operator" (an
    operator command) or "unknown" (a request without a valid service token).
    ``actor`` is the acting user's owner id, set for "user" only."""

    kind: str
    actor: str | None = None


def owner_or_none(value: str | None) -> str | None:
    """``value`` if it is an owner id (``o_`` + 32 hex), else None."""
    value = (value or "").strip()
    return value if is_owner_id(value) else None


def from_request(requester: str | None) -> Caller:
    """The caller of a request, from its ``X-Wizard-User-Id`` (None when absent)."""
    if requester is None:
        return Caller("service")
    return Caller("user", actor=owner_or_none(requester))


def deleted_by(requester: str | None, reason: str) -> Caller:
    """Who removed a session, from the delete request's user and reason.

    The web app deletes on its user's word and names no reason ("owner"). Every
    other reason comes from ``session_admin``, which calls with the service
    token and the session owner's id so the request passes the owner check:
    ``delete`` is an operator's act, and ``purge`` ("retention") is the
    retention schedule's. Neither is the owner's, so neither names them; the
    pseudonymised session id still ties the record to the session."""
    if reason == "retention":
        return Caller("system")
    if reason != "owner":
        return Caller("operator")
    return from_request(requester)


def refusal(exc: HTTPException) -> tuple[str, str]:
    """The outcome and the stable code of a refused request; never its message."""
    detail = exc.detail
    code = detail.get("error") if isinstance(detail, dict) else None
    if not isinstance(code, str):
        code = f"http_{exc.status_code}"
    return ("error" if exc.status_code >= 500 else "denied"), code


def _gate_event(after: str) -> str:
    return {"approved": GATE_APPROVE, "rejected": GATE_REJECT}.get(after, GATE_REOPEN)


@dataclass(frozen=True)
class SessionRef:
    """What a record needs of a session, read while the row can still be read.

    For a record written after the session's row is gone or expired: a removed
    session, or a commit in between."""

    id: Any
    aiops_recording: str | None
    aiops_notice_version: int | None


def ref(session: Any) -> SessionRef | None:
    """A ``SessionRef`` of ``session``, or None for None."""
    if session is None:
        return None
    return SessionRef(
        session.id,
        getattr(session, "aiops_recording", None),
        getattr(session, "aiops_notice_version", None),
    )


def _told(session: Any) -> bool:
    return audit_records_were_named(
        getattr(session, "aiops_recording", None),
        getattr(session, "aiops_notice_version", None),
    )


def _emit(
    event: str,
    session_id: Any,
    caller: Caller,
    outcome: str,
    code: str | None,
    fields: dict[str, Any],
) -> None:
    attributes: dict[str, Any] = {
        # The collection sink files a record as audit, with the audit table's
        # retention and its append-only guard, only when it carries this
        # class and a name (gaik-aiops/shared/collection/sink).
        "gaik.event.class": "audit",
        "event.name": event,
        "gaik.audit.event": event,
        "gaik.audit.outcome": outcome,
        "gaik.audit.caller": caller.kind,
        "gaik.audit.code": code,
        "gaik.trace_id": current_trace_id(),
        "gaik.session.id": None if session_id is None else str(session_id),
        "enduser.id": caller.actor,
        **fields,
    }
    extra = {key: value for key, value in attributes.items() if value is not None}
    logger.info("audit.%s", event, extra=extra)


def write_account(
    event: str,
    session: Any,
    caller: Caller,
    *,
    outcome: str = "success",
    code: str | None = None,
    **fields: Any,
) -> None:
    """Write one record of the account's use; it names ``session`` only where its user was told.

    For what is recorded of every session and of requests that have none: a
    session started or removed, money spent, a limit reached, a request
    refused. A session whose user answered the notice that names these records
    is named by its id; any other session, and ``None``, leaves the id out, so
    the record says who and what but not in which session.

    Like ``write``, it never fails the action it records."""
    try:
        session_id = session.id if session is not None and _told(session) else None
        _emit(event, session_id, caller, outcome, code, fields)
    except Exception:  # noqa: BLE001 - see the docstring
        logger.warning("an audit record for %s could not be written", event, exc_info=True)


def write(
    event: str,
    session: Any,
    caller: Caller,
    *,
    outcome: str = "success",
    code: str | None = None,
    whatever_was_answered: bool = False,
    **fields: Any,
) -> None:
    """Write one audit record of ``session``.

    ``fields`` are attribute names to values; None is left out.

    Nothing is written for a session whose user was not told of these records
    (see the module's text), unless ``whatever_was_answered``: the operator's
    import only.

    An audit record that cannot be written is a warning: the action it records
    has already happened, and the caller must not see it fail for this."""
    try:
        if not whatever_was_answered and not _told(session):
            return
        _emit(event, session.id, caller, outcome, code, fields)
    except Exception:  # noqa: BLE001 - see the docstring
        logger.warning("an audit record for %s could not be written", event, exc_info=True)


def write_org(event: str, actor: str | None, *, outcome: str = "success", **fields: Any) -> None:
    """Write one audit record of a change to the organisation's settings or users.

    It is about what ``actor`` did as an admin, or to their own settings, and
    names no session. Keys are said to have been set or removed, never shown.
    Free text in it is only the reason an admin writes for an override, of which
    the form says that it goes to the audit log."""
    try:
        attributes = {
            "gaik.event.class": "audit",
            "event.name": event,
            "gaik.audit.event": event,
            "gaik.audit.outcome": outcome,
            "gaik.audit.caller": "user",
            "gaik.trace_id": current_trace_id(),
            "enduser.id": owner_or_none(actor),
            **fields,
        }
        extra = {key: value for key, value in attributes.items() if value is not None}
        logger.info("audit.%s", event, extra=extra)
    except Exception:  # noqa: BLE001 - as in write
        logger.warning("an audit record for %s could not be written", event, exc_info=True)


def gate_changed(
    session: Any, caller: Caller, gate: str, before: str, after: str, **fields: Any
) -> None:
    """``gate`` went from ``before`` to ``after``: approved, rejected or reopened."""
    write(
        _gate_event(after),
        session,
        caller,
        **{"gaik.gate": gate, "gaik.gate.from": before, "gaik.gate.to": after, **fields},
    )


def gate_refused(session: Any, caller: Caller, gate: str, after: str, exc: HTTPException) -> None:
    """A request to set ``gate`` to ``after`` was refused; the record has its code."""
    outcome, code = refusal(exc)
    write(
        _gate_event(after),
        session,
        caller,
        outcome=outcome,
        code=code,
        **{"gaik.gate": gate, "gaik.gate.to": after},
    )


def input_stored(
    event: str,
    session: WizardSession,
    caller: Caller,
    *,
    kind: str,
    size: int,
    case_id: str | None = None,
    source: str = "upload",
) -> None:
    """An input file passed its checks and was stored, for the PoC or for a case.

    ``kind`` is what its bytes were found to be (pdf, audio, ...), ``size`` the
    bytes stored, ``source`` "upload" or "poc" (a PoC test file chosen for a case)."""
    write(
        event,
        session,
        caller,
        **{
            "gaik.step": session.step,
            "gaik.case.id": case_id,
            "gaik.input.kind": kind,
            "gaik.input.bytes": size,
            "gaik.input.source": source,
        },
    )


@contextmanager
def refusals(
    event: str,
    session: WizardSession,
    caller: Caller,
    *,
    source: str = "upload",
) -> Iterator[None]:
    """Write ``event`` with the outcome and code when the block refuses with an HTTPException.

    Without the case: a refused request's case id is the caller's text, not
    yet known to name a case."""
    # Read before the block: the session can be removed while it runs.
    step = session.step
    try:
        yield
    except HTTPException as exc:
        outcome, code = refusal(exc)
        write(
            event,
            session,
            caller,
            outcome=outcome,
            code=code,
            **{"gaik.step": step, "gaik.input.source": source},
        )
        raise
