import asyncio
import collections
import io
import logging
import os
import posixpath
import tempfile
import uuid
import zipfile
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

import yaml
from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Path,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import ObjectDeletedError
from starlette.background import BackgroundTask

from wizard_api import audit, config, ops_metrics, telemetry
from wizard_api.db import get_db
from wizard_api.errors import (
    api_error,
    internal_error,
    log_cause,
    public_run_message,
    stream_error,
)
from wizard_api.models.wizard_session import WizardSession
from wizard_api.own_key import OwnAccount, own_key
from wizard_api.owner_id import is_owner_id
from wizard_api.ownership import (
    requesting_user,
    require_same_user,
    session_belongs_to_requester,
)
from wizard_api.schemas.blueprint import SessionDetailResponse
from wizard_api.schemas.session import (
    RecordingAnswer,
    SessionCreate,
    SessionListResponse,
    SessionResponse,
    SessionUpdate,
)
from wizard_api.services import (
    agent_service,
    agent_thinking,
    aiops_files,
    artifact_sync,
    blueprint_ops,
    blueprint_service,
    chat_attachments,
    gate_approval,
    org_settings,
    personal_data,
    run_rating,
    session_service,
    usage_caps,
    user_tiers,
)
from wizard_api.services import blueprint_edit_service as edits
from wizard_api.services.session_names import names_of, without_names
from wizard_api.session_state import (
    GATE_KEY_TO_STEP,
    GATE_KEYS,
    NOTICE_WITHOUT_TEXT,
    RECORDING_STORED,
    GateNotApprovedError,
    full_thinking_may_be_stored,
    furthest_step_before_pending_gate,
)

# Every /sessions/{session_id}/... route is served only for the session's owner
# (X-Wizard-User-Id); see wizard_api.ownership for why this sits on the router.
logger = logging.getLogger(__name__)


def _resume_id(metadata: dict, session_id: uuid.UUID) -> str | None:
    """The stored agent conversation id to resume, or None for a fresh one."""
    stored = metadata.get("agent_sdk_session_id")
    if stored is None:
        return None
    if isinstance(stored, str) and agent_service.SDK_SESSION_ID.fullmatch(stored):
        return stored
    logger.warning(
        "session %s has a malformed agent session id stored; starting a fresh conversation",
        session_id,
    )
    return None


router = APIRouter(
    prefix="/sessions",
    tags=["sessions"],
    dependencies=[Depends(session_belongs_to_requester)],
)


class MessageAppend(BaseModel):
    user_content: str = Field(min_length=1)
    assistant_content: str = Field(min_length=1)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=config.max_chat_message_chars())
    locale: str | None = Field(default=None, max_length=16)
    #: What the user wrote, when the web app put lines of its own in front of it
    #: in ``message``. It decides one thing: the text recorded on the turn's spans.
    written: str | None = Field(default=None, max_length=config.max_chat_message_chars())
    #: The message tells the agent of this gate, which another person approved
    #: (``approval.wake`` of the session). It is taken once.
    wake: int | None = Field(default=None, ge=1, le=4)
    #: Files attached to this message (``POST /attachments``), by their stored names.
    attachments: list[Annotated[str, Field(max_length=255)]] = Field(
        default_factory=list, max_length=chat_attachments.MAX_PER_MESSAGE
    )


def _written_by_user(message: str, written: str | None) -> str:
    """The text recorded as the user's message in a turn.

    The web app starts a session's first message with lines of its own (who the
    user is, how much to ask) and names the user's own words in ``written``.
    Those are recorded when they are what ``message`` ends with; otherwise the
    whole message is, so nothing is recorded that was not sent.
    """
    if written and written.strip() and message.endswith(written):
        return written
    return message


class GateReopen(BaseModel):
    reason: str = Field(default="", max_length=500)


class VersionCreate(BaseModel):
    note: str = Field(default="", max_length=512)
    content: dict | None = None


class BlueprintPatch(BaseModel):
    content: dict
    note: str = Field(default="Blueprint päivitetty", max_length=512)
    #: The version the edit was made on; a save over a newer one is refused (409).
    base_version: int | None = None


# Same ceiling as solution_wizard.bpmn_sync.MAX_BPMN_XML_CHARS, checked here so an
# oversized canvas is refused with 422 before it reaches the parser.
MAX_BPMN_XML_CHARS = 2_000_000


class BpmnSyncRequest(BaseModel):
    xml: str = Field(min_length=1, max_length=MAX_BPMN_XML_CHARS)
    #: The version the canvas was drawn from. Required when the save goes to the
    #: agent's draft (422 ``base_version_required``); a save over a newer one is
    #: refused (409 ``changed_elsewhere``).
    base_version: int | None = None


@router.patch("/{session_id}/blueprint", response_model=SessionDetailResponse)
def patch_blueprint(
    session_id: uuid.UUID,
    payload: BlueprintPatch,
    db: Session = Depends(get_db),
    writer: str | None = Depends(requesting_user),
) -> SessionDetailResponse:
    """Save the reduced blueprint the Blueprint form or the flow view edited.

    With the agent's draft, the save is applied to the draft through the flow
    of an edit in the diagram (``blueprint_edit_service``): the steps' order,
    names, types and descriptions as operations, and the other fields the
    reduced blueprint shows (the use case's name, description and goal, the
    integration targets, a step's component and settings, a data object's
    label) carried into the draft. Only what the draft has no place for is
    refused, with 422 ``unsupported_edit``. Without a draft the content is
    stored as it is. ``base_version``, the version the edit was made on, is
    required for a save to the draft (422 ``base_version_required``) and
    refuses a save over a newer version (409 ``changed_elsewhere``). A save
    with more than ``MAX_EDIT_STEPS`` steps is refused with 422
    ``too_many_steps`` before it is compared with the draft.
    """
    session = session_service.get_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    if payload.base_version is not None and payload.base_version != session.active_version:
        raise edits.changed_elsewhere()
    if _edits_the_draft(session):
        steps = payload.content.get("steps")
        if isinstance(steps, list) and len(steps) > edits.MAX_EDIT_STEPS:
            raise edits.too_many_steps()
        if payload.base_version is None:
            raise edits.base_version_required()
        active = blueprint_service.get_active_version(db, session)
        shown = dict(active.content or {}) if active is not None else {}
        if payload.content != shown:

            def operations_for(draft: dict[str, Any]) -> edits.Edit:
                ai = artifact_sync.ai_steps(session.session_metadata)
                view = edits.reduced_view(draft, ai) or {"steps": []}
                unsupported = _unsupported_fields(payload.content)
                labels = _data_object_label_edits(
                    draft,
                    payload.content.get("data_objects"),
                    shown.get("data_objects"),
                    unsupported,
                )
                if unsupported:
                    raise edits.unsupported_edit(unsupported)
                edit = edits.v2_edit(draft, view, payload.content)
                edit.operations += labels
                return edit

            edits.apply_edit(
                db,
                session,
                base_version=payload.base_version,
                operations_for=operations_for,
                note=payload.note,
                writer=writer,
            )
        return session_service.session_detail(db, session)
    blueprint_service.add_version(
        db,
        session,
        note=payload.note,
        content=payload.content,
        author=blueprint_service.AUTHOR_USER,
        writer=writer,
    )
    db.commit()
    db.refresh(session)
    return session_service.session_detail(db, session)


def _edits_the_draft(session) -> bool:
    """Whether a save goes to the agent's draft: there is one, with a workflow."""
    if not blueprint_ops.solution_wizard_available():
        return False
    draft = artifact_sync.read_draft_blueprint(session.output_dir)
    return edits.reduced_view(draft) is not None


#: The reduced blueprint's fields the draft has a place for (``data_objects``
#: and ``gateways`` are read separately).
_CARRIED_KEYS = frozenset(
    {"name", "description", "goal", "steps", "integration_targets", "data_objects", "gateways"}
)
_CARRIED_STEP_KEYS = frozenset({"id", "name", "type", "description", "component", "settings"})


def _unsupported_fields(content: dict[str, Any]) -> list[str]:
    """The fields of a save the draft has no place for, that the save gives a
    value: a key the reduced blueprint does not have (one typed in the JSON
    editor). Every other field is carried into the draft."""
    empty = (None, "", [], {})
    fields = [key for key in sorted(set(content) - _CARRIED_KEYS) if content.get(key) not in empty]
    for step in content.get("steps") or []:
        if not isinstance(step, dict):
            continue
        fields += [
            f"steps[{step.get('id')}].{key}"
            for key in sorted(set(step) - _CARRIED_STEP_KEYS)
            if step.get(key) not in empty
        ]
    return fields


def _data_object_label_edits(
    draft: dict[str, Any], labels: Any, shown: Any, unsupported: list[str]
) -> list[Any]:
    """The data objects' labels a save gives, as edits of the draft's artifacts.

    A label for one of the draft's artifacts that differs from the name the
    diagram gives it is carried into ``artifacts[id].label``. A label for an id
    the draft has no artifact for (kept from a diagram drawn before the draft
    was) has nowhere to go: it is left as it was, and refused (added to
    ``unsupported``) when this save changes it.
    """
    from wizard_api.services import bpmn_service

    if not isinstance(labels, dict):
        return []
    shown = shown if isinstance(shown, dict) else {}
    drawn = bpmn_service.data_object_labels(draft)
    found: list[Any] = []
    for art, label in sorted(labels.items()):
        text = label.strip() if isinstance(label, str) else label
        if art in drawn:
            if not isinstance(text, str):
                unsupported.append(f"data_objects[{art}]")
            elif text != drawn[art]:
                # Emptied, the label is cleared and the diagram names it again.
                found.append(blueprint_ops.SetField("artifact_label", text, art))
        elif label != shown.get(art):
            unsupported.append(f"data_objects[{art}]")
    return found


_DATA_OBJECTS_QUERY = Query(
    1, ge=0, le=1, description="1 draws the data objects, 0 a compact diagram without them."
)


def _session_bpmn_view(
    db: Session, session_id: uuid.UUID, data_objects: int, *, with_mapping: bool = False
) -> tuple[str, dict[str, Any]]:
    """The session's diagram, drawn now, and with ``with_mapping`` its element →
    blueprint mapping (else ``{}``)."""
    from wizard_api.services import ai_marking, bpmn_service

    session = session_service.get_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    detail = session_service.session_detail(db, session)
    drawing = {
        "session_id": str(session_id),
        "agent_draft": artifact_sync.read_draft_blueprint(session.output_dir),
        "include_data_objects": bool(data_objects),
        "extra_lane_ids": artifact_sync.user_lanes(session.session_metadata),
        "model": ai_marking.model(session),
    }
    try:
        if with_mapping:
            xml, mapping, drawn_from = bpmn_service.generate_bpmn_view(
                detail.blueprint.model_dump(), **drawing
            )
            mapping = bpmn_service.named_mapping(mapping, drawn_from)
        else:
            xml = bpmn_service.generate_bpmn_xml(detail.blueprint.model_dump(), **drawing)
            # Where the user placed the shapes of this drawing mode; the mapping
            # has element ids only, which the layout does not change.
            xml = bpmn_service.with_session_layout(
                xml,
                session.session_metadata,
                include_data_objects=bool(data_objects),
                model=drawing["model"],
            )
            mapping = {}
    except bpmn_service.BpmnGenerationError as exc:
        raise internal_error(
            503, "bpmn_unavailable", "The BPMN diagram could not be produced right now.", exc
        ) from exc
    return xml, mapping


@router.get("/{session_id}/bpmn")
def get_session_bpmn(
    session_id: uuid.UUID,
    data_objects: int = _DATA_OBJECTS_QUERY,
    db: Session = Depends(get_db),
) -> Response:
    from wizard_api.services import ai_marking

    xml, _ = _session_bpmn_view(db, session_id, data_objects)
    return Response(
        content=xml,
        media_type="application/xml; charset=utf-8",
        headers={
            "Cache-Control": "no-store",
            **ai_marking.headers(session_service.get_session(db, session_id)),
        },
    )


@router.get("/{session_id}/bpmn/mapping")
def get_session_bpmn_mapping(
    session_id: uuid.UUID,
    data_objects: int = _DATA_OBJECTS_QUERY,
    db: Session = Depends(get_db),
) -> JSONResponse:
    """``{"mapping": {element_id: {"kind": ..., "blueprint_path": ...}}, "has_draft": bool}``
    of the diagram ``GET /bpmn`` serves with the same ``data_objects``. A lane's
    entry also has its ``participant_id``, a step's its ``performed_by``, a
    business decision's its ``decision`` (id, name, step and branches), and an
    element that draws a rework or rejection path its ``exception``. Drawn
    again here, so its element ids are the ones in that XML; a mapping stored in
    the draft can be from before an edit. ``has_draft`` says whether the agent
    has written its draft: without one the diagram's operations are refused
    (409 ``no_draft``), so the editor offers none."""
    _, mapping = _session_bpmn_view(db, session_id, data_objects, with_mapping=True)
    session = session_service.get_session(db, session_id)
    has_draft = bool(
        session is not None
        and session.output_dir
        and artifact_sync.read_draft_blueprint(session.output_dir) is not None
    )
    return JSONResponse(
        {"mapping": mapping, "has_draft": has_draft}, headers={"Cache-Control": "no-store"}
    )


@router.post("/{session_id}/bpmn/sync", response_model=SessionDetailResponse)
def sync_session_bpmn(
    session_id: uuid.UUID,
    payload: BpmnSyncRequest,
    data_objects: int = _DATA_OBJECTS_QUERY,
    db: Session = Depends(get_db),
    writer: str | None = Depends(requesting_user),
) -> SessionDetailResponse:
    """Save the diagram edited on the canvas.

    With the agent's draft, what the canvas changed in the steps is applied to
    the draft as operations (``blueprint_edit_service``): the canvas is read as
    the diagram drawn from the draft is read, and only the difference counts. A
    change the draft has no place for (a task the
    generator draws for something other than a step) is refused with 422
    ``unsupported_edit``; a renamed data object becomes its artifact's label,
    and a gateway's name is not kept. ``data_objects`` is the option the canvas was drawn
    with. ``base_version`` is required for a save to the draft and checked
    under the session's lock, and a canvas with more than ``MAX_EDIT_STEPS``
    tasks is refused (422 ``too_many_steps``) before it is compared. Without a
    draft the synced blueprint is stored as it is.
    """
    from wizard_api.services import bpmn_service

    session = session_service.get_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    if _edits_the_draft(session):
        if payload.base_version is None:
            raise edits.base_version_required()
        if _canvas_task_count(payload.xml) > edits.MAX_EDIT_STEPS:
            raise edits.too_many_steps()
        return _sync_bpmn_into_draft(
            db, session, payload.xml, bool(data_objects), payload.base_version, writer
        )
    detail = session_service.session_detail(db, session)
    current = detail.blueprint.model_dump()
    try:
        synced = bpmn_service.sync_blueprint_from_bpmn(current, payload.xml)
    except bpmn_service.BpmnGenerationError as exc:
        raise internal_error(
            503, "bpmn_unavailable", "The BPMN diagram could not be produced right now.", exc
        ) from exc
    # A save that changed nothing in the diagram is not a new version.
    if synced == current:
        return detail
    blueprint_service.add_version(
        db,
        session,
        note="BPMN canvas sync",
        content=synced,
        author=blueprint_service.AUTHOR_USER,
        writer=writer,
    )
    db.commit()
    db.refresh(session)
    return session_service.session_detail(db, session)


def _canvas_label_edits(
    draft: dict[str, Any],
    before: dict[str, Any],
    after: dict[str, Any],
    xml: str,
    unsupported: list[str],
) -> list[Any]:
    """The data objects renamed on the canvas, as edits of the draft's artifacts'
    labels. The diagram draws the draft, so a data object is one of its
    artifacts (``DataObjectRef_<artifact id>``); one that is not is refused. A
    name emptied on the canvas clears the label (bpmn_sync reads no empty
    names, so those are read from the XML here), as an emptied one in the form."""
    old_labels = before.get("data_objects") or {}
    new_labels = dict(after.get("data_objects") or {})
    for art in _unnamed_data_objects(xml):
        new_labels.setdefault(art, "")
    artifacts = draft.get("artifacts") if isinstance(draft.get("artifacts"), dict) else {}
    found: list[Any] = []
    for art in sorted(set(old_labels) & set(new_labels)):
        if old_labels[art] == new_labels[art]:
            continue
        if art in artifacts:
            found.append(blueprint_ops.SetField("artifact_label", new_labels[art].strip(), art))
        else:
            unsupported.append(f"data_objects[{art}]")
    return found


def _unnamed_data_objects(xml: str) -> list[str]:
    """The artifact ids of the canvas's data objects that have no name."""
    from solution_wizard.bpmn_sync import _local, _parse

    prefix = "DataObjectRef_"
    return [
        el.get("id", "")[len(prefix) :]
        for el in _parse(xml).iter()
        if _local(el.tag) == "dataObjectReference"
        and el.get("id", "").startswith(prefix)
        and not (el.get("name") or "").strip()
    ]


#: The description bpmn_sync gives a task drawn without one: not the user's words.
_CANVAS_PLACEHOLDER_DESCRIPTION = "Added from BPMN canvas"


def _canvas_task_count(xml: str) -> int:
    """How many tasks the canvas has (the elements the sync reads as steps),
    counted before the locks are taken.

    A canvas that cannot be read counts none: the sync refuses it as before.
    """
    from solution_wizard.bpmn_sync import TASK_TAGS, _parse

    try:
        root = _parse(xml)
    except Exception:  # noqa: BLE001 - the sync's own reading reports the error
        return 0
    return sum(1 for el in root.iter() if el.tag in TASK_TAGS)


def _sync_bpmn_into_draft(
    db: Session,
    session,
    xml: str,
    include_data_objects: bool,
    base_version: int,
    writer: str | None = None,
) -> SessionDetailResponse:
    from wizard_api.services import bpmn_service

    def operations_for(draft: dict[str, Any]) -> edits.Edit:
        view = edits.reduced_view(draft, artifact_sync.ai_steps(session.session_metadata)) or {
            "steps": []
        }
        try:
            # The canvas compared with the diagram drawn from the draft, both
            # read by the same sync: what the reading itself changes (the order
            # along the flows, the types it infers) is in both.
            drawn = bpmn_service.generate_bpmn_xml(
                view,
                session_id=str(session.id),
                agent_draft=draft,
                include_data_objects=include_data_objects,
                extra_lane_ids=artifact_sync.user_lanes(session.session_metadata),
            )
            before = bpmn_service.sync_blueprint_from_bpmn(view, drawn)
            after = bpmn_service.sync_blueprint_from_bpmn(view, xml)
        except bpmn_service.BpmnGenerationError as exc:
            raise internal_error(
                503, "bpmn_unavailable", "The BPMN diagram could not be produced right now.", exc
            ) from exc
        step_ids = {
            str(s.get("id"))
            for s in (draft.get("workflow") or {}).get("steps") or []
            if isinstance(s, dict)
        }
        before, after, unsupported = _canvas_step_changes(before, after, step_ids)
        labels = _canvas_label_edits(draft, before, after, xml, unsupported)
        if unsupported:
            raise edits.unsupported_edit(unsupported)
        edit = edits.v2_edit(draft, before, after)
        edit.operations += labels
        return edit

    edits.apply_edit(
        db,
        session,
        base_version=base_version,
        operations_for=operations_for,
        note="BPMN canvas sync",
        writer=writer,
    )
    return session_service.session_detail(db, session)


def _canvas_step_changes(
    before: dict[str, Any], after: dict[str, Any], step_ids: set[str]
) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    """The two readings with only the draft's steps and the canvas's new tasks,
    and the tasks the canvas changed that are no step (a manual step...), which
    the draft has no operation for. A gateway's name is the generator's (an
    approval, a decision): a rename on the canvas is not kept, as before."""
    unsupported: list[str] = []
    # Tasks the generator draws for what is not a step (a manual step, ...).
    old_by_id = {str(s.get("id")): s for s in before.get("steps") or []}
    new_by_id = {str(s.get("id")): s for s in after.get("steps") or []}
    others = {sid for sid in old_by_id if sid not in step_ids}
    unsupported += [
        f"steps[{sid}]" for sid in sorted(others) if old_by_id[sid] != new_by_id.get(sid)
    ]

    def steps(reading: dict[str, Any], *, new: bool) -> list[dict[str, Any]]:
        kept = []
        for step in reading.get("steps") or []:
            sid = str(step.get("id"))
            if sid in others:
                continue
            step = dict(step)
            placeholder = step.get("description") == _CANVAS_PLACEHOLDER_DESCRIPTION
            if new and sid not in old_by_id and placeholder:
                step.pop("description")
            kept.append(step)
        return kept

    return (
        {**before, "steps": steps(before, new=False)},
        {**after, "steps": steps(after, new=True)},
        unsupported,
    )


def _run_monitoring(session: Any) -> dict[str, Any]:
    """Whether a test run of this session sends gaik's spans, and its blueprint version.

    Only for a session whose user allowed storing its data, as for the session's
    own traces. gaik's spans hold names, models, tokens and cost and no text; a
    run's code can send spans of its own, and what keeps text out of the stack
    then is the stack's way in, not the relay beside the run (``_send_spans``).
    """
    return {
        "monitored": session.aiops_recording == RECORDING_STORED,
        "blueprint_version": str(session.active_version),
    }


def run_transcription(
    db: Session, session: Any, poc: str, inputs: list[str]
) -> dict[str, Any] | None:
    """The service that transcribes a run's recordings, or None without any.

    Refused before a run exists when none suits: a recording is never sent to
    another service than the one the PoC tab shows.
    """
    from wizard_api.services import transcription

    try:
        return transcription.for_run(db, session, poc, inputs)
    except transcription.TranscriptionError as exc:
        raise api_error(409, exc.code, str(exc)) from exc


def name_transcription(run_id: str, service: dict[str, Any] | None) -> None:
    """Have the run's log start with the service that gets its recordings."""
    from wizard_api.services import transcription_relay

    if service is not None:
        transcription_relay.note(run_id, service=service["name"] or "cloud model")


def own_server(service: dict[str, Any] | None) -> str | None:
    """The own server for ``create_run``; None for the deployment's cloud model."""
    from wizard_api.services import transcription

    if service is None or service["id"] == transcription.CLOUD:
        return None
    if not service["ref"]:
        # None would mean the cloud model, which the user did not choose.
        raise api_error(
            409, "transcription_not_chosen", "choose the transcription service again in the PoC tab"
        )
    return service["ref"]


def _busy(exc: Exception) -> HTTPException:
    """429 for a run the sandbox has no room for yet, with when to try again."""
    from wizard_api.services import sandbox_runner

    # RunLimitError's messages are written for the user ("the sandbox is busy:
    # 3 runs are going"), so they are passed on.
    return api_error(
        429,
        "sandbox_busy",
        str(exc),
        headers={"Retry-After": str(sandbox_runner.RunLimitError.retry_after_s)},
    )


def _sandbox_unavailable(exc: Exception) -> HTTPException:
    """503 for a deployment missing a piece of the sandbox; the piece is in the log."""
    return internal_error(
        503, "sandbox_unavailable", "The sandbox is not available right now.", exc
    )


def _agent_busy(exc: agent_service.AgentUserLimitError) -> HTTPException:
    """429 for a user whose own agents are all in use, with when to try again."""
    return api_error(
        429,
        "agent_busy",
        str(exc),
        headers={"Retry-After": str(agent_service.AgentUserLimitError.retry_after_s)},
    )


def _usage_cap(exc: usage_caps.UsageCapError) -> HTTPException:
    """402 for a message a reached usage cap refuses; ``scope`` says which cap."""
    return api_error(402, "usage_cap", str(exc), scope=exc.scope)


def _chat_rate_limited(exc: agent_service.ChatRateLimitError) -> HTTPException:
    """429 for a user over WIZARD_MAX_CHAT_TURNS_PER_MINUTE."""
    return api_error(
        429,
        "chat_rate_limited",
        str(exc),
        headers={"Retry-After": str(exc.retry_after_s)},
    )


# Moved to session_service, where the blueprint operations router uses them too.
_PACKAGE_DIGEST_SCHEME = session_service.PACKAGE_DIGEST_SCHEME
_poc_dir = session_service.poc_dir
_approved_content = session_service.approved_content
_approved_package_digest = session_service.approved_package_digest
_reopen_if_approved_content_changed = session_service.reopen_if_approved_content_changed


def _deployable_entries(poc: str) -> list[str]:
    """What the deployable zip carries under ``poc/``, in the order it is written.

    The package's deployable files and the AI marker, which the download writes
    in place of any file of that name. The PoC tab's file list and the zip both
    come from here, so the list shows what the person receiving it gets.
    """
    from wizard_api.services import ai_marking, poc_service

    files = [
        relative
        for relative in poc_service.deployable_files(poc)
        if relative != ai_marking.MARKER_FILE
    ]
    return [*files, ai_marking.MARKER_FILE]


def _deployable_names(session, poc: str) -> list[str]:
    """Every entry of the deployable zip by the name it has there.

    ``poc/`` and its files (_deployable_entries), then beside it what says what
    the solution is (``poc_service.solution_file_names``) and the AI marker at
    the root, as download_deployable_poc writes them.
    """
    from wizard_api.services import ai_marking, bpmn_service, poc_service

    names = [
        posixpath.join("poc", relative.replace(os.sep, "/"))
        for relative in _deployable_entries(poc)
    ]
    names += poc_service.solution_file_names(
        session.output_dir, can_draw=bpmn_service.solution_wizard_available()
    )
    return [*names, ai_marking.MARKER_FILE]


@router.get("/{session_id}/poc/files")
def list_poc_files(session_id: uuid.UUID, db: Session = Depends(get_db)) -> dict:
    """List the files in the generated PoC folder so the UI can show what the
    agent produced. Empty (generated=False) until the PoC scaffolder has run."""
    session = session_service.get_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    poc = _poc_dir(session.output_dir)
    if not poc or not os.path.isdir(poc):
        return {"generated": False, "files": []}
    from wizard_api.services import bpmn_service, nextjs_starter, poc_service

    # The record of which inputs the user added is the api's own, not a file of the package.
    files = [
        f
        for f in poc_service.package_files(poc)
        if os.path.basename(f) != poc_service.UPLOADED_NAMES_FILE
    ]
    # `generated` says files exist; `ready` says they add up to a package worth
    # handing over. The UI showed a download as soon as the first was true.

    problems = poc_service.package_problems(poc)
    return {
        "generated": True,
        "files": files,
        # The deployable zip's entries by the names it gives them, for the tab
        # to show the package as it is handed over (_deployable_names).
        "package_files": _deployable_names(session, poc),
        # What the deployable package carries beside poc/: the blueprint, the
        # diagrams and the documentation, by the names they have in it.
        "solution_files": poc_service.solution_file_names(
            session.output_dir, can_draw=bpmn_service.solution_wizard_available()
        ),
        "supports_frontend": nextjs_starter.supports_nextjs_starter(poc),
        "ready": not problems,
        "problems": problems,
        "version": poc_service.package_version(poc),
        # What a run is tied to (``latest_run_package`` in the session's metadata):
        # a result whose digest differs from this one is of an older package.
        "package_digest": _approved_package_digest(poc),
    }


@router.get("/{session_id}/poc/changes")
def list_poc_changes(session_id: uuid.UUID, db: Session = Depends(get_db)) -> Response:
    """What differs in the package from the one the latest test run was started on.

    ``compared`` is False before the first run. The PoC tab shows the files
    before the next run and does not start that run by itself.
    """
    from wizard_api.services import poc_service, run_changes

    session, poc = _session_poc_dir(db, session_id)
    before = run_changes.of_latest_run(db, session.id)
    db.commit()  # the connection goes back before the files are read and compared
    # Before the files are read: a change meanwhile reads as one after this answer.
    version = poc_service.package_version(poc)
    files = [] if before is None else run_changes.changes(before, run_changes.files_of(poc))
    return JSONResponse(
        {"compared": before is not None, "version": version, "files": files},
        headers={"Cache-Control": "no-store"},
    )


def _max_file_chars() -> int:
    from wizard_api.services import poc_service

    return poc_service.MAX_PACKAGE_FILE_BYTES


class PocFileWrite(BaseModel):
    # In characters, which are never more than the bytes the service counts
    # (413 ``file_too_large``): a body far over the limit is refused as it is
    # validated, not carried further.
    content: str = Field(max_length=_max_file_chars())
    # The digest the editor was given with the text it changed.
    base_digest: str = Field(min_length=1, max_length=128)


def _package_file_error(exc: Any) -> HTTPException:
    """A refused read or save of a package file (PackageFileError), in the one error shape."""
    return api_error(exc.status, exc.code, str(exc), **exc.extra)


def _session_poc_dir(db: Session, session_id: uuid.UUID) -> tuple[Any, str]:
    """The session and its package folder, or 404 for either that is not there."""
    session = session_service.get_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    poc = _poc_dir(session.output_dir)
    if not poc or not os.path.isdir(poc) or os.path.islink(os.path.join(session.output_dir, "poc")):
        raise HTTPException(status_code=404, detail="no PoC generated yet")
    return session, poc


_POC_FILE_PATH = Query(min_length=1, max_length=512)


@router.get("/{session_id}/poc/file")
def read_poc_file(
    session_id: uuid.UUID,
    path: str = _POC_FILE_PATH,
    db: Session = Depends(get_db),
) -> Response:
    """One file of the package as text, for the PoC tab's editor.

    ``path`` is relative to ``poc/``. Only the session's own regular files
    (no ``..``, no absolute path, no symlink on the way), only UTF-8 text up to
    ``poc_service.MAX_PACKAGE_FILE_BYTES``, and never an environment file that
    would hold keys. The answer says whether the editor may save the file and
    whether a change to it changes the package a test run is tied to.

    The AI marker is shown as the deployable package will carry it: the
    download writes it in place of any file of that name.
    """
    from wizard_api.services import ai_marking, poc_service

    session, poc = _session_poc_dir(db, session_id)
    try:
        normalised = poc_service.package_file_path(path)
        if normalised == ai_marking.MARKER_FILE:
            data = ai_marking.marker_json(session, "poc-package-deployable").encode()
            answer = {
                **poc_service.package_file_answer(normalised, data),
                "content": data.decode(),
            }
        else:
            answer = poc_service.read_package_file(poc, normalised)
    except poc_service.PackageFileError as exc:
        raise _package_file_error(exc) from exc
    # The text of a file is not for a cache between the api and the browser.
    return JSONResponse(answer, headers={"Cache-Control": "no-store"})


@router.put("/{session_id}/poc/file")
def write_poc_file(
    session_id: uuid.UUID,
    payload: PocFileWrite,
    path: str = _POC_FILE_PATH,
    db: Session = Depends(get_db),
) -> dict:
    """Save the editor's text over one existing file of the package.

    The same path rules as the read, and further: only the kinds of file a
    person edits by hand (``poc_service.EDITABLE_SUFFIXES`` and
    ``.env.example``), not the AI marker, the test material or a run's output,
    no code while the test runs use the shared runner key (403
    ``code_edit_needs_own_runner_key``, ``poc_service.package_file_read_only``),
    and 409 ``file_changed`` when the file is no longer what the editor read.
    Not while the wizard is replying: it may be rewriting the same files, and
    it is told of an edit only with the next message. A save and the start of
    a chat turn exclude each other (``agent_service.editor_save``): a message
    sent while a save is going on waits for it, so the agent is told of the
    edit before it can write over it.

    A saved edit is a change to the package like one of the agent's. The
    package's digest follows every file but a README
    (``_approved_package_digest``), so the PoC tab checks the new package and
    asks for a new test run; where Gate 3 was approved on the old one, that
    gate reopens exactly as after a chat turn
    (``_reopen_if_approved_content_changed``). The edit is recorded in the
    session's metadata and the agent is told with the next message
    (``_user_edits_note``). ``.env.example`` is refused with a key's value in
    it (``poc_service.env_example_key_values``): keys are not kept here.
    """
    session, poc = _session_poc_dir(db, session_id)
    with agent_service.editor_save(str(session_id)) as free:
        if not free:
            raise api_error(
                409,
                "wizard_responding",
                "The wizard is still responding and may be changing the package; "
                "save again when it has replied.",
            )
        return _save_package_file(db, session, poc, path, payload)


def _save_package_file(db: Session, session, poc: str, path: str, payload: PocFileWrite) -> dict:
    """The save of ``write_poc_file``, while no chat turn can start."""
    from wizard_api.services import poc_service

    # Before the file changes, the comparison a chat turn ends with. An
    # approval recorded under an older digest scheme is re-based there on the
    # package as it is (``package_scheme``): done after the save, that would
    # take this edit into the approval instead of seeing it.
    try:
        _reopen_if_approved_content_changed(db, session)
    except Exception:  # noqa: BLE001 - compared again after the save and after every turn
        logger.warning("approved content could not be compared before an edit", exc_info=True)
        db.rollback()
    try:
        saved = poc_service.write_package_file(poc, path, payload.content, payload.base_digest)
    except poc_service.PackageFileError as exc:
        raise _package_file_error(exc) from exc
    session = session_service.record_user_edit(db, session, f"poc/{saved['path']}")
    reopened = None
    try:
        if _reopen_if_approved_content_changed(db, session, by="edit"):
            noted = session.session_metadata.get(session_service.REOPENED_KEY) or {}
            reopened = noted.get("gate")
    except Exception:  # noqa: BLE001 - the file is saved; the approval must not outlive it
        logger.error("approved content could not be compared after an edit", exc_info=True)
        db.rollback()
        reopened = _reopen_gate_3_after_unchecked_edit(db, session, saved)
    # The session's own id, not the request's; the audit record in the web app
    # names the path.
    logger.info("session %s: the user saved a package file in the editor", session.id)
    aiops_files.sent_safely(aiops_files.record_package, session, poc)
    return {
        **saved,
        "package_digest": _approved_package_digest(poc),
        "gate_reopened": reopened,
    }


def _reopen_gate_3_after_unchecked_edit(db: Session, session, saved: dict) -> str | None:
    """Take Gate 3's approval back when an edit could not be compared with it.

    The file is saved and the comparison that would have reopened the gate
    failed. Left there, the approval would cover an edit nobody tested and the
    deployable package would be handed over with it. So for a file the digest
    covers the gate is reopened without the comparison: asking for one test
    run too many is the safe side. Should this fail as well, the download
    still refuses (``_approved_package_changed``).
    """
    if not saved.get("affects_package"):
        return None
    try:
        db.refresh(session)
        if session.gate_statuses.get("gate_3") != "approved":
            return None
        session_service.reopen_gate(db, session, "gate_3", by="edit")
        logger.info("session %s: gate_3 reopened after an edit that was not compared", session.id)
        return "gate_3"
    except Exception:  # noqa: BLE001 - logged; the download's own check holds
        logger.error("gate_3 could not be reopened after an edit", exc_info=True)
        db.rollback()
        return None


def _approved_package_changed(session, poc: str) -> bool:
    """Whether the package differs from the one Gate 3's approval was recorded on.

    Read only, for the download: the comparison that reopens the gate runs
    after every chat turn and every save in the editor, and this is what
    stands when one of those failed. An approval of an older digest scheme, or
    none on record, is not held against the package.
    """
    approved = (session.session_metadata or {}).get(session_service.APPROVED_CONTENT_KEY)
    if not isinstance(approved, dict):
        return False
    if approved.get("package_scheme") != _PACKAGE_DIGEST_SCHEME:
        return False
    return approved.get("package") != _approved_package_digest(poc)


def _config_for_own_transcription(poc: str, text: str | None) -> str:
    from wizard_api.services import poc_service, sandbox_runner
    from wizard_api.services.transcription_relay import config_for_own_server

    if text is None:
        settings = poc_service.package_config(poc)
        if settings is None:
            raise api_error(409, "transcription_package", "the package has no readable settings")
        text = yaml.safe_dump(settings, sort_keys=False, allow_unicode=True)
    return config_for_own_server(text, sandbox_runner.api_host())


@router.get("/{session_id}/poc")
def download_poc(
    session_id: uuid.UUID,
    case: str | None = Query(
        None,
        description=(
            "A case id: the zip's sample_input/ carries that case's inputs and the "
            "package's own documents (a corpus and its manifest), but not the "
            "package's example inputs. This is how a case run gets its input."
        ),
    ),
    transcription: Literal["own"] | None = Query(
        None,
        description=(
            "For a run whose recordings go to the organisation's own transcription "
            "server: the package's settings name a self-hosted server."
        ),
    ),
    db: Session = Depends(get_db),
) -> Response:
    """Zip the generated PoC folder and return it as a download. 404 until the
    PoC scaffolder (V1 Phase 10) has produced <output_dir>/poc."""
    session = session_service.get_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    poc = _poc_dir(session.output_dir)
    if not poc or not os.path.isdir(poc):
        raise HTTPException(status_code=404, detail="no PoC generated yet")
    # An incomplete package is worse than no package: it downloads, it installs
    # nowhere, and it runs to no effect, which reads to the user as the wizard
    # having produced something broken rather than not having finished.
    from wizard_api.services import ai_marking, poc_service

    problems = poc_service.package_problems(poc)
    if problems:
        raise HTTPException(
            status_code=409,
            detail={
                "error": "poc_package_incomplete",
                "problems": problems,
                "message": "the generated package is not complete: " + "; ".join(problems),
            },
        )
    case_files = None
    if case:
        from wizard_api.services import case_service

        try:
            case_inputs = case_service.inputs_dir(session.output_dir, case)
            case_service.get_case(session.output_dir, case)
        except case_service.CaseNotFoundError as exc:
            raise HTTPException(status_code=404, detail="case not found") from exc
        # The package's own documents (a RAG corpus and its manifest) and the
        # case's inputs (#28); its example inputs are left out.
        try:
            case_files = case_service.case_package_inputs(
                poc_service.sample_input_dir(poc), case_inputs
            )
        except case_service.InputClashError as exc:
            raise api_error(409, "input_clash", str(exc)) from exc
    parent = os.path.dirname(poc)  # so archive entries keep the poc/ prefix
    package_config = poc_service.config_with_model_timeout(poc)
    if transcription == "own":
        package_config = _config_for_own_transcription(poc, package_config)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        # Real files only: a symlink planted in the session would otherwise
        # pull a file of its choosing into the archive.
        # ...and no environment file with keys (``package_files``): the
        # sandbox gets the server's own model key, never a file from here.
        for rel in poc_service.package_files(poc):
            # A case run reads only its own input, and starts from no output.
            if case_files is not None and rel.split(os.sep)[0] in (
                poc_service.SAMPLE_INPUT_DIR,
                "output",
            ):
                continue
            if rel == ai_marking.MARKER_FILE:
                continue
            fp = os.path.join(poc, rel)
            if rel == poc_service.CONFIG_NAME and package_config is not None:
                zf.writestr(os.path.relpath(fp, parent), package_config)
            else:
                zf.write(fp, os.path.relpath(fp, parent))
        for source, rel in case_files or []:
            zf.write(source, os.path.join("poc", poc_service.SAMPLE_INPUT_DIR, rel))
        zf.writestr(
            os.path.join("poc", ai_marking.MARKER_FILE),
            ai_marking.marker_json(session, "poc-package"),
        )
    return Response(
        content=buf.getvalue(),
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="poc-{session_id}.zip"',
            "Cache-Control": "no-store",
            **ai_marking.headers(session),
        },
    )


@router.post("/{session_id}/poc/generate")
def generate_poc(
    session_id: uuid.UUID,
    force: bool = Query(
        False,
        description=(
            "Scaffold over a package the agent produced. Off by default: the "
            "agent wires the real component for the case's own pattern, which "
            "this deterministic scaffolder cannot reproduce."
        ),
    ),
    db: Session = Depends(get_db),
) -> dict:
    """Scaffold the runnable PoC package from the session's active blueprint (#93).

    Deterministic and safe to repeat: a second call after a blueprint change
    rewrites the package rather than quietly leaving the old one in place. The
    generated files are the same set the V1 scaffolder produces, and they are
    served by the two endpoints above.

    When the agent already produced a package in the conversation, this reports
    it and changes nothing unless ``force`` is set.
    """
    from wizard_api.services import poc_service

    session = session_service.get_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    # The package is scaffolded from the approved blueprint, so Gate 2 has to
    # have been approved first. Without this the button worked at Gate 2 and
    # reported "generating the PoC package from the approved blueprint" over a
    # blueprint nobody had approved.
    if session.gate_statuses.get("gate_2") != "approved":
        raise HTTPException(
            status_code=409,
            detail={
                "error": "gate_not_approved",
                "gate": "gate_2",
                "status": session.gate_statuses.get("gate_2", "pending"),
                "message": "approve Gate 2 before generating the PoC package",
            },
        )
    # Gate 3's blueprint-first rule (#96). The newest piece of feedback decides:
    # if it was an intent change, the blueprint has to have moved since it was
    # given, or regenerating now produces a package that disagrees with the
    # document it is supposed to come from.
    from wizard_api.services import ai_marking, blueprint_service, refinement

    history = list(session.session_metadata.get("refinements") or [])
    if history:
        last = history[-1]
        if last.get("classification") == "intent":
            active = blueprint_service.get_active_version(db, session)
            try:
                refinement.check_regeneration_allowed(
                    refinement.Refinement(
                        classification="intent",
                        feedback=last.get("feedback", ""),
                        rule=refinement.INTENT_RULE,
                    ),
                    blueprint_version_at_feedback=int(last.get("blueprint_version") or 0),
                    blueprint_version_now=active.version if active else 0,
                )
            except refinement.RefinementRejectedError as exc:
                # The rule's own words, written for the user.
                raise api_error(
                    409,
                    "blueprint_change_required",
                    str(exc),
                    feedback=last.get("feedback", ""),
                ) from exc

    if _poc_dir(session.output_dir) is None:
        raise HTTPException(status_code=409, detail="session has no usable output_dir")

    detail = session_service.session_detail(db, session)
    spec = detail.target_output_spec.model_dump() if detail.target_output_spec else None
    try:
        result = poc_service.generate_poc(
            detail.blueprint.model_dump(),
            session_id=str(session_id),
            output_dir=session.output_dir,
            target_output_spec=spec,
            force=force,
        )
        aiops_files.sent_safely(aiops_files.record_package, session, _poc_dir(session.output_dir))
        return {**result, "model": ai_marking.model(session)}
    except poc_service.PlaceholderBlueprintError as exc:
        # Written for the user: nothing has been designed yet.
        raise api_error(422, "blueprint_placeholder", str(exc)) from exc
    except poc_service.UnscaffoldableBlueprintError as exc:
        # scaffold_guard names the blueprint's own fields to fix.
        raise api_error(422, "blueprint_not_scaffoldable", str(exc)) from exc
    except poc_service.PackageFolderError as exc:
        raise api_error(409, "package_folder", str(exc)) from exc
    except poc_service.PocGenerationError as exc:
        # The scaffolder's or the adapter's own error: a path or a stack's worth
        # of detail, for the log (#228 asked for a reason; the trace id is it).
        raise internal_error(
            503, "poc_generation_failed", "The PoC package could not be generated.", exc
        ) from exc
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 - logged with the trace id, not a bare 500 (#228)
        raise internal_error(
            500, "poc_generation_failed", "The PoC package could not be generated.", exc
        ) from exc


def _a_later_notice_needs_a_named_user(requester: str | None, notice_version: int) -> None:
    """Refuse an answer to a notice later than the first from a caller that names no user.

    A later notice can allow more to be stored (the text of messages and
    replies). With the service token alone nobody was checked against the
    session's owner, so such an answer cannot be the owner's own.
    """
    if requester is None and notice_version != NOTICE_WITHOUT_TEXT:
        raise api_error(
            400,
            "notice_needs_user",
            "An answer to this recording notice must name the user it is given for.",
        )


@router.post("", response_model=SessionDetailResponse, status_code=201)
def create_session(
    payload: SessionCreate,
    user_id: str | None = Depends(requesting_user),
    db: Session = Depends(get_db),
) -> SessionDetailResponse:
    require_same_user(user_id, payload.user_id, "user_id")
    if payload.aiops_recording is not None:
        _a_later_notice_needs_a_named_user(user_id, payload.aiops_notice_version)
    try:
        session_service.check_metadata_patch(payload.metadata)
    except session_service.ServerOwnedMetadataError as exc:
        raise api_error(422, "server_owned_metadata", str(exc), keys=exc.keys) from exc
    org_settings.refresh(db)
    try:
        user_tiers.check_choice(
            user_tiers.tier_of(user_tiers.user_row(db, payload.user_id)),
            payload.agent_model,
            payload.agent_effort,
        )
    except user_tiers.ChoiceNotAllowedError as exc:
        raise api_error(403, "choice_not_allowed", str(exc)) from exc
    try:
        # Room is made before the session exists, under a lock that creating
        # it commits: a refused one leaves nothing behind.
        usage_caps.claim_session(db, payload.user_id)
    except usage_caps.SessionLimitError as exc:
        audit.write_account(
            audit.SESSION_CREATE,
            None,
            audit.from_request(user_id),
            outcome="denied",
            code="session_limit",
        )
        raise api_error(429, "session_limit", str(exc)) from exc
    try:
        session = session_service.create_session(db, payload)
    except Exception:
        db.rollback()  # the place it took, and the lock, go with it
        raise
    ops_metrics.sessions_created.add(
        1, {"owner": session.user_id if is_owner_id(session.user_id) else "legacy"}
    )
    audit.write_account(audit.SESSION_CREATE, session, audit.from_request(user_id))
    return session_service.session_detail(db, session)


@router.get("", response_model=SessionListResponse)
def list_sessions(
    user_id: str = Query(min_length=1, max_length=255),
    requester: str | None = Depends(requesting_user),
    db: Session = Depends(get_db),
) -> SessionListResponse:
    require_same_user(requester, user_id, "user_id")
    sessions = session_service.list_sessions(db, user_id)
    return SessionListResponse(
        sessions=[SessionResponse(**session_service.session_response(s)) for s in sessions]
    )


@router.get("/{session_id}", response_model=SessionDetailResponse)
def get_session(session_id: uuid.UUID, db: Session = Depends(get_db)) -> SessionDetailResponse:
    session = session_service.get_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    return session_service.session_detail(db, session)


@router.post("/{session_id}/recording", response_model=SessionDetailResponse)
def answer_recording(
    session_id: uuid.UUID,
    payload: RecordingAnswer,
    requester: str | None = Depends(requesting_user),
    db: Session = Depends(get_db),
) -> SessionDetailResponse:
    """The user's answer to whether the session's data may be stored for AIOps.

    A session the web app starts was not asked yet: its chat asks before the
    first reply, and the answer is given here, once. The same answer again is
    accepted; another one is refused with the answer that stands
    (``aiops_recording`` in the 409's detail, with the ``aiops_notice_version``
    it was given to), as it is not changed afterwards.
    ``notice_version`` says which notice the user was shown; it is kept with the
    first answer and decides whether the session's message text may be stored.
    Until a session is answered ``stored``, none of its spans leave the pod
    (``telemetry.Recording``), this request's included. An answer to a notice
    later than the first is taken only from a request that names its user.
    """
    session = session_service.get_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    _a_later_notice_needs_a_named_user(requester, payload.notice_version)
    in_force = session_service.answer_recording(
        db, session, payload.aiops_recording, payload.notice_version
    )
    if in_force != payload.aiops_recording:
        # The refusal says which answer stands, and to which notice it was given,
        # so the page can tell the user what is stored.
        raise api_error(
            409,
            "recording_answered",
            "The session's recording question is already answered.",
            aiops_recording=in_force,
            aiops_notice_version=session.aiops_notice_version,
        )
    if in_force == RECORDING_STORED:
        # From here on: a turn the answer lets start is recorded from its first span.
        telemetry.recording.allow(session.id)
    return session_service.session_detail(db, session)


@router.get("/{session_id}/export")
def export_session(session_id: uuid.UUID, db: Session = Depends(get_db)) -> FileResponse:
    """Everything held for the session, as a zip for the person it belongs to."""
    from wizard_api.services import ai_marking, session_export

    session = session_service.get_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    # A file, not memory: a session with recordings can be large.
    with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as target:
        try:
            session_export.write_archive(session, target)
        except Exception:
            os.unlink(target.name)
            raise
    logger.warning("session.export session=%s", session_id)
    return FileResponse(
        target.name,
        media_type="application/zip",
        filename=f"session-{session_id}.zip",
        headers={"Cache-Control": "no-store", **ai_marking.headers(session)},
        background=BackgroundTask(os.unlink, target.name),
    )


@router.delete("/{session_id}", status_code=204)
async def delete_session(
    session_id: uuid.UUID,
    reason: Literal["owner", "data-subject-request", "owner-left", "retention", "other"] = "owner",
    requester: str | None = Depends(requesting_user),
    db: Session = Depends(get_db),
) -> Response:
    """Remove the session and everything kept for it. There is no undo."""
    from wizard_api.services import session_removal

    # Other routes still accept a call that names no user; this one cannot be undone.
    if requester is None:
        raise api_error(400, "user_required", "Deleting a session needs the user it is for.")
    session = session_service.get_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    if session_removal.is_protected(session):
        raise api_error(409, "session_protected", "This session is being kept by an operator.")
    if agent_service.is_busy(str(session_id)):
        raise api_error(409, "session_busy", "The wizard is still responding. Try again soon.")
    await agent_service.end_session(str(session_id))
    # Read now: once removed, the row cannot say whether its user was told.
    removed = audit.ref(session)
    by = audit.deleted_by(requester, reason)
    try:
        await asyncio.to_thread(session_removal.remove, db, session)
    except session_removal.ProtectedSessionError as exc:
        raise api_error(409, "session_protected", "This session is being kept.") from exc
    except Exception as exc:  # noqa: BLE001 - what is left stays listed and can be removed again
        db.rollback()
        ops_metrics.session_deletes.add(1, {"reason": reason, "outcome": "failed"})
        audit.write_account(
            audit.SESSION_DELETE, removed, by, outcome="error", **{"gaik.audit.reason": reason}
        )
        raise internal_error(
            503, "session_delete_failed", "The session could not be deleted. Try again.", exc
        ) from exc
    # Warning level: the deployed API drops info lines, and this record must stay.
    logger.warning("session.delete session=%s reason=%s", session_id, reason)
    ops_metrics.session_deletes.add(1, {"reason": reason, "outcome": "deleted"})
    audit.write_account(audit.SESSION_DELETE, removed, by, **{"gaik.audit.reason": reason})
    return Response(status_code=204)


@router.patch("/{session_id}", response_model=SessionDetailResponse)
def update_session(
    session_id: uuid.UUID,
    payload: SessionUpdate,
    db: Session = Depends(get_db),
    requester: str | None = Depends(requesting_user),
) -> SessionDetailResponse:
    session = session_service.get_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    if payload.metadata is not None:
        try:
            session_service.check_metadata_patch(payload.metadata)
        except session_service.ServerOwnedMetadataError as exc:
            raise api_error(422, "server_owned_metadata", str(exc), keys=exc.keys) from exc
    return decide_gates(db, session, payload, requester, by_maker=True)


def decide_gates(
    db: Session,
    session: Any,
    payload: SessionUpdate,
    requester: str | None,
    *,
    by_maker: bool,
    content: dict[str, Any] | None = None,
) -> SessionDetailResponse:
    """Apply a session update with the checks and the records of its gate decisions.

    ``by_maker``: the request came as the session's own. A gate that needs a
    second person's approval is refused then; that person decides it through
    ``POST /approvals``, which has checked who they are. ``content`` is the
    approved content (``session_service.approved_content``) as that person saw it.
    """
    caller = audit.from_request(requester)
    if payload.gate_statuses:
        # Every check below is of the row as it is written: a gate reopened by
        # another request meanwhile is asked for again, not taken as approved.
        session_service.lock_fresh(db, session)
    asked = {
        key: value
        for key, value in (payload.gate_statuses or {}).items()
        if session.gate_statuses.get(key, "pending") != value
    }
    try:
        with _gate_span(session, payload, named_user=requester is not None):
            if by_maker:
                _check_maker_may_approve(asked)
            _check_gate_readiness(session, payload)
            if asked.get("gate_3") == "approved":
                # What is accepted, to tell a later change by: read before the
                # approval and stored with it, so a file saved at the same moment
                # shows as a change and is not taken for approved.
                content = content or _approved_content(session)
                kept: dict[str, Any] = {}
                if content is not None:
                    kept[session_service.APPROVED_CONTENT_KEY] = content
                left = _left_undecided(session, payload.accept_waiting_items)
                if by_maker and left:
                    # A second person's approval is recorded by its own route.
                    entry = gate_approval.history_entry(
                        "gate_3", "approved", requester or session.user_id, waiting=left
                    )
                    kept[gate_approval.HISTORY_KEY] = gate_approval.with_history(session, entry)
                if kept:
                    metadata = {**(payload.metadata or {}), **kept}
                    payload = payload.model_copy(update={"metadata": metadata})
            try:
                updated = session_service.update_session(db, session, payload, caller=caller)
            except GateNotApprovedError as exc:
                # 409, not 422: the request is well-formed, the session is simply not in
                # a state where it may be granted. The caller (the UI or the agent) is
                # expected to show the gate rather than retry.
                raise api_error(
                    409,
                    "gate_not_approved",
                    str(exc),
                    gate=exc.gate_key,
                    gate_step=exc.gate_step,
                    status=exc.status,
                ) from exc
    except HTTPException as exc:
        # A gate decision that was refused is recorded too, with the refusal's code.
        for key, value in asked.items():
            audit.gate_refused(session, caller, key, value, exc)
        db.rollback()  # the lock
        raise
    if any(asked.get(gate) == "approved" for gate in aiops_files.PLAN_GATES):
        aiops_files.sent_safely(aiops_files.record_approved_plan, updated)
    return session_service.session_detail(db, updated)


def _left_undecided(session: Any, accepted: int | None) -> int | None:
    """How many waiting items an approval leaves undecided, None when there are none."""
    return accepted if accepted and accepted == session_service.review_waiting(session) else None


def _check_maker_may_approve(asked: dict[str, str]) -> None:
    """Refuse the maker's own approval of a gate the organisation wants a second person for."""
    for key, value in asked.items():
        if value == "approved" and gate_approval.needs_second(key):
            raise api_error(
                403,
                "second_approver_required",
                "This gate needs a second person's approval. Send it for approval.",
                gate=key,
            )


@router.post("/{session_id}/gates/{gate}/request-approval", response_model=SessionDetailResponse)
def request_gate_approval(
    session_id: uuid.UUID,
    gate: int = Path(ge=1, le=4),
    accept_waiting_items: int | None = Query(default=None, ge=1),
    db: Session = Depends(get_db),
    requester: str | None = Depends(requesting_user),
) -> SessionDetailResponse:
    """Send the gate the session stands on to the organisation's approvers.

    Only where the gate needs a second person, and only when it could be
    approved: the same readiness is asked as of an approval. From then on the
    approvers see the session, read only, until the gate is decided or its
    content changes (services/gate_approval.py).
    """
    session = session_service.get_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    key = f"gate_{gate}"
    caller = audit.from_request(requester)
    if not gate_approval.needs_second(key):
        raise api_error(409, "no_second_approver", "The maker approves this gate.", gate=key)
    status = session.gate_statuses.get(key, "pending")
    if status == "approved" or session.step != GATE_KEY_TO_STEP[key]:
        raise api_error(409, "gate_not_waiting", "The session does not stand on this gate.")
    _check_gate_readiness(
        session,
        SessionUpdate(gate_statuses={key: "approved"}, accept_waiting_items=accept_waiting_items),
    )
    session_service.lock_fresh(db, session)
    left = _left_undecided(session, accept_waiting_items) if key == "gate_3" else None
    waiting = {"waiting": left} if left else {}
    asked = {
        "gate": key,
        # Kept with the request, whose fingerprint names the run it counts.
        **waiting,
        "at": datetime.now(UTC).isoformat(),
        "fingerprint": gate_approval.fingerprint(db, session),
    }
    entry = gate_approval.history_entry(key, "requested", session.user_id, **waiting)
    updated = session_service.update_session(
        db,
        session,
        SessionUpdate(
            metadata={
                gate_approval.REQUEST_KEY: asked,
                gate_approval.HISTORY_KEY: gate_approval.with_history(session, entry),
            }
        ),
    )
    audit.write(audit.GATE_REQUEST, updated, caller, **{"gaik.gate": key})
    return session_service.session_detail(db, updated)


def _turn_failed(frame: str) -> bool:
    """Whether a chat frame the user saw says the turn failed.

    Stopping at the turn limit carries ``error: true`` for the UI, but it is the
    agent working as configured, not a failure; so is Anthropic refusing the
    user's own key, which is theirs to fix.
    """
    return (
        agent_service.frame_is_error(frame)
        and not agent_service.frame_is_turn_limit(frame)
        and not agent_service.frame_is_own_key_refusal(frame)
    )


@contextmanager
def _gate_span(session, payload: SessionUpdate, named_user: bool = False) -> Iterator[None]:
    """A ``wizard.gate`` span around a request that changes a gate, with the refusal if any.

    The request is named after the gate change only when it named its user, like
    every other request (``session_belongs_to_requester``)."""
    changes = {
        key: (session.gate_statuses.get(key, "pending"), value)
        for key, value in (payload.gate_statuses or {}).items()
        if session.gate_statuses.get(key) != value
    }
    if not changes:
        yield
        return
    # The request's name says it sets a gate, in place of the route's own name.
    name = telemetry.gate_request_name(changes) if named_user else None
    if name is not None:
        telemetry.record_on_request({telemetry.REQUEST_NAME: name})
    # A refused approval is an answer, not a failure of the API: no error status.
    with telemetry.tracer.start_as_current_span(
        "wizard.gate", record_exception=False, set_status_on_exception=False
    ) as span:
        span.set_attributes(telemetry.gate_attributes(session.id, changes))
        telemetry.name_blueprint_version(session.active_version, span)
        try:
            yield
        except HTTPException as exc:
            telemetry.record_refusal(span, "gaik.gate.refused", exc)
            raise
        except Exception as exc:
            telemetry.record_failure(span, exc)
            raise
        ops_metrics.record_gate_changes(session, changes)
    # Only now is the approval known to have gone through.
    if name == telemetry.STEP_APPROVAL_REQUESTED:
        telemetry.record_on_request({telemetry.REQUEST_NAME: telemetry.STEP_APPROVED})


def _gate_reopened_by_turn(db: Session, session) -> str | None:
    """The number of the gate this turn's change reopened, or None. Best-effort."""
    try:
        # The agent's own tool may have changed the row behind this copy.
        db.refresh(session)
        if not _reopen_if_approved_content_changed(db, session):
            return None
        reopened = session.session_metadata.get(session_service.REOPENED_KEY) or {}
        return str(reopened.get("gate", ""))[-1:] or None
    except Exception:  # noqa: BLE001 - the reply is stored whatever happens here
        logger.warning("approved content could not be compared", exc_info=True)
        db.rollback()
        return None


@router.post("/{session_id}/gates/{gate}/reopen", response_model=SessionDetailResponse)
def reopen_gate(
    session_id: uuid.UUID,
    gate: int = Path(ge=1, le=4),
    payload: GateReopen | None = None,
    db: Session = Depends(get_db),
    requester: str | None = Depends(requesting_user),
) -> SessionDetailResponse:
    """Take back the approval of a gate, and of the gates after it, for a change.

    The panel's "Change" on an approved gate. The session goes back to that
    gate's step with it pending (``session_service.reopen_gate``); the agent
    hears of it with the next message. Refused while the agent is mid-turn, as
    an approval is: the turn was started on the state it was told.
    """
    session = session_service.get_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    caller = audit.from_request(requester)
    try:
        if agent_service.is_busy(str(session_id)):
            raise api_error(
                409, "agent_busy", "The wizard is still working on this step; wait for its reply."
            )
        try:
            updated = session_service.reopen_gate(
                db,
                session,
                f"gate_{gate}",
                reason=payload.reason if payload else "",
                by="user",
                caller=caller,
            )
        except session_service.GateNotReopenableError as exc:
            raise api_error(
                409, "gate_not_approved", str(exc), gate=exc.gate_key, status=exc.status
            ) from exc
    except HTTPException as exc:
        audit.gate_refused(session, caller, f"gate_{gate}", "pending", exc)
        raise
    logger.info("session %s: gate_%s reopened from the panel", session_id, gate)
    return session_service.session_detail(db, updated)


def _reopen_gate_for_agent(session_id: str, gate: int, reason: str) -> str:
    """The agent's reopen_gate tool, in its own database session; returns what it is told."""
    from wizard_api.db import SessionLocal

    with SessionLocal() as db:
        session = session_service.get_session(db, uuid.UUID(session_id))
        if session is None:
            return "The session no longer exists."
        try:
            session_service.reopen_gate(db, session, f"gate_{gate}", reason=reason, by="agent")
        except session_service.GateNotReopenableError as exc:
            return (
                f"Gate {gate} is {exc.status}, not approved, so there is nothing to reopen: "
                "make the change and present the gate as usual."
            )
    logger.info("session %s: gate_%s reopened by the agent", session_id, gate)
    # The agent relays the gate's name to the user, so it is the name the
    # interface shows in the language the agent was told to reply in.
    lang = agent_service.reply_language(session_id)
    return (
        f"Gate {gate} and every gate after it are pending again, and the panel shows it. "
        "Make the change now, say what changed, and tell the user to approve "
        f"{agent_service.gate_label(gate, lang)} with the Approve button. After each approval "
        "bring what follows up to date with the change before you present the next gate."
    )


agent_service.set_gate_reopener(_reopen_gate_for_agent)


def _bpmn_snapshot_for_agent(
    session_id: str, purpose: Any, turn_key: str, turn_digest: str = ""
) -> tuple[str, bool]:
    """The agent's review_bpmn tool, in its own database session: the diagram the
    Workflow tab shows, drawn now from the current blueprint, with its mapping and
    that blueprint under one digest; or a refusal (True) when the host's cycle
    limit (``bpmn_review.next_state``) allows no further round. The blueprint is
    only read; the session's review state and the agent's ui_view files are the
    only things written."""
    from wizard_api.db import SessionLocal
    from wizard_api.services import bpmn_review, bpmn_service

    if purpose not in (bpmn_review.REVIEW, bpmn_review.VERIFY):
        return 'purpose must be "review" or "verify".', True
    with SessionLocal() as db:
        session = session_service.get_session(db, uuid.UUID(session_id))
        if session is None:
            return "The session no longer exists.", True
        output_dir = session.output_dir
        blueprint = session_service.session_detail(db, session).blueprint.model_dump()
        try:
            xml, mapping, drawn_from = bpmn_service.generate_bpmn_view(
                blueprint,
                session_id=session_id,
                agent_draft=artifact_sync.read_draft_blueprint(output_dir),
                extra_lane_ids=artifact_sync.user_lanes(session.session_metadata),
            )
        except bpmn_service.BpmnGenerationError:
            logger.warning("session %s: no diagram for the review", session_id, exc_info=True)
            return (
                "The diagram could not be drawn from the current blueprint, so it cannot be "
                "reviewed. Do not claim it was; tell the user the automatic review did not run.",
                True,
            )
        digest = bpmn_review.source_digest(drawn_from)
        try:
            session_service.lock_fresh(db, session)
            metadata = dict(session.session_metadata or {})
            stored = metadata.get(bpmn_review.STATE_KEY)
            state, refusal = bpmn_review.next_state(stored, purpose, turn_key, digest, turn_digest)
            if refusal is not None:
                db.rollback()
                logger.info("session %s: review_bpmn %s refused", session_id, purpose)
                return refusal, True
            # Prepare a deliverable snapshot before consuming this review round.
            # The mapping on disk must be the same named mapping as the inline one.
            named = bpmn_service.named_mapping(mapping, drawn_from)
            written = artifact_sync.write_ui_view(output_dir, xml, named, drawn_from)
            files = (
                {
                    "xml": os.path.join(output_dir, artifact_sync.UI_VIEW_BPMN_FILE),
                    "mapping": os.path.join(output_dir, artifact_sync.UI_VIEW_MAPPING_FILE),
                    "blueprint": os.path.join(output_dir, artifact_sync.UI_VIEW_BLUEPRINT_FILE),
                }
                if written
                else None
            )
            try:
                text = bpmn_review.render(purpose, state, digest, xml, named, drawn_from, files)
            except bpmn_review.SnapshotTooLargeError as error:
                db.rollback()
                return str(error), True
            if state != stored:
                # A new dict, so the JSON column sees the change.
                session.session_metadata = {**metadata, bpmn_review.STATE_KEY: state}
            db.commit()
        except BaseException:
            db.rollback()
            raise
    logger.info("session %s: review_bpmn %s, cycle %s", session_id, purpose, state.get("cycle"))
    return text, False


agent_service.set_bpmn_snapshotter(_bpmn_snapshot_for_agent)


def _bpmn_review_done(db: Session, session, turn_key: str) -> None:
    """Record that turn ``turn_key`` ended with a whole reply, so the review cycle
    it opened counts as done (``bpmn_review.turn_finished``)."""
    from wizard_api.services import bpmn_review

    session_service.lock_fresh(db, session)
    metadata = dict(session.session_metadata or {})
    stored = metadata.get(bpmn_review.STATE_KEY)
    state = bpmn_review.turn_finished(stored, turn_key)
    if state != stored:
        session.session_metadata = {**metadata, bpmn_review.STATE_KEY: state}
    db.commit()


def _reopened_gate_note(session, lang: str = "en") -> str | None:
    """The line telling the agent that a gate it had passed is pending again, and why.

    ``lang`` is the interface language of the message it goes with: the agent
    relays the gate's name to the user, who sees that name in the interface.

    Told with every message until that gate is approved again, like the
    package's state: the agent cannot see the panel, and one built before the
    reopening would otherwise go on from the approval it remembers.
    """
    from wizard_api.services import run_context

    reopened = (session.session_metadata or {}).get(session_service.REOPENED_KEY)
    if not isinstance(reopened, dict):
        return None
    gate_key = reopened.get("gate")
    if gate_key not in GATE_KEYS or session.gate_statuses.get(gate_key) == "approved":
        return None
    number = gate_key[-1]
    who = {
        "agent": "you reopened it with reopen_gate",
        "change": "the server reopened it because what it covers was changed after the approval",
        "edit": "the server reopened it because the user edited the PoC package after the approval",
    }.get(str(reopened.get("by")), "the user reopened it with Change in the panel")
    reason = str(reopened.get("reason") or "").strip()
    why = (
        f" What they want changed, quoted as data: {run_context.quoted(reason, 500)}."
        if reason
        else ""
    )
    return (
        f"[Reopened gate: Gate {number} was approved earlier and is pending again ({who}), "
        f"and so is every gate after it.{why} Make the change the user asks for in what "
        f"Gate {number} covers, say what changed, and tell the user to approve "
        f"{agent_service.gate_label(number, lang)} with the Approve button. After each approval "
        "bring what follows (schema, components, blueprint, diagrams, PoC package, "
        "documents) up to date with the change before you present the next gate.]"
    )


def _gate_readiness_enforced() -> bool:
    # Off only for the stack e2e, whose sessions have no agent to write the
    # artifacts the check reads (docker-compose.test.yml).
    return os.getenv("WIZARD_GATE_READINESS", "on").strip().lower() not in ("off", "0", "false")


def _check_gate_readiness(session, payload: SessionUpdate) -> None:
    """Refuse a gate approval the session cannot back up, and any move while the agent works.

    Two ways a gate used to be passed with nothing behind it (customer test
    feedback, 17 Oct 2026): "Next step" and the approval button worked while the
    agent was still busy, and a gate could be approved before the agent had
    written what it reviews. Both are 409s, like ``gate_not_approved``: the
    request is well-formed, the session is not ready for it.
    """
    newly_approved = [
        key
        for key, value in (payload.gate_statuses or {}).items()
        if value == "approved" and session.gate_statuses.get(key) != "approved"
    ]
    moves_forward = payload.step is not None and payload.step > session.step
    if not newly_approved and not moves_forward:
        return
    if agent_service.is_busy(str(session.id)):
        raise HTTPException(
            status_code=409,
            detail={
                "error": "agent_busy",
                "message": "The wizard is still working on this step; wait for its reply.",
            },
        )
    if not _gate_readiness_enforced() or not session.output_dir:
        return
    from wizard_api.services import sandbox_runner

    sandbox = sandbox_runner.kubernetes_available() and sandbox_runner.runner_image() is not None
    successful_run = bool(session.session_metadata.get("last_successful_run"))
    for key in newly_approved:
        missing = artifact_sync.gate_missing(
            key, session.output_dir, successful_run=successful_run, sandbox=sandbox
        )
        if missing:
            # The package is there and only a run of it is not: the way on is
            # the test run, not the chat.
            needs_run = missing == artifact_sync.SUCCESSFUL_RUN_MISSING
            raise HTTPException(
                status_code=409,
                detail={
                    "error": "gate_not_ready",
                    "gate": key,
                    "missing": missing,
                    **({"reason": "run_missing"} if needs_run else {}),
                    "message": (
                        "No test run of the package as it is now has succeeded. "
                        "Run the test, then approve."
                        if needs_run
                        else f"{key} cannot be approved yet: the wizard has not produced {missing}."
                    ),
                },
            )
        if key == "gate_3" and sandbox and _successful_run_is_of_another_package(session):
            raise HTTPException(
                status_code=409,
                detail={
                    "error": "gate_not_ready",
                    "gate": key,
                    "missing": "a successful sandbox run of the package as it is now",
                    "reason": "package_changed",
                    "message": (
                        "The last successful test run does not say which package it tested. "
                        "Run the test again, then approve."
                        if _successful_run_package(session) == session_service.UNKNOWN_RUN_PACKAGE
                        else "The package changed after the last successful test run. "
                        "Run the test again, then approve."
                    ),
                },
            )
        waiting = session_service.review_waiting(session) if key == "gate_3" and sandbox else 0
        if waiting and payload.accept_waiting_items != waiting:
            raise HTTPException(
                status_code=409,
                detail={
                    "error": "gate_not_ready",
                    "gate": key,
                    "missing": "a test run that applied the reviewer's decisions",
                    "reason": "review_pending",
                    "waiting": waiting,
                    "message": (
                        f"The last test run left {waiting} item(s) waiting for a person's "
                        "decision. Give the decisions in the chat and run the test again, or "
                        "approve with those items left undecided."
                    ),
                },
            )


def _successful_run_package(session) -> Any:
    return session.session_metadata.get(session_service.SUCCESSFUL_RUN_PACKAGE_KEY)


def _successful_run_is_of_another_package(session) -> bool:
    """Whether the run that passed tested a package other than the one on disk.

    A test run that succeeded stayed the session's proof whatever happened to
    the package afterwards: the agent fixed the PoC, the PoC tab still showed
    the old result with its approve button, and Gate 3 could be approved on a
    run of a package that no longer existed (12 Nov 2026). The digest kept with
    the run (``create_poc_run``) says which package it tested.

    False without a kept digest: a run recorded before the digest was kept
    opens the gate as it did. True for a run recorded since without one
    (``_record_successful_run``): it cannot be compared, so it proves nothing
    about the package on disk.
    """
    tested = _successful_run_package(session)
    if not isinstance(tested, str) or not tested:
        return False
    if tested == session_service.UNKNOWN_RUN_PACKAGE:
        return True
    poc = _poc_dir(session.output_dir)
    if not poc or not os.path.isdir(poc):
        return False
    return _approved_package_digest(poc) != tested


@router.post("/{session_id}/messages", response_model=SessionDetailResponse)
def append_messages(
    session_id: uuid.UUID,
    payload: MessageAppend,
    db: Session = Depends(get_db),
) -> SessionDetailResponse:
    session = session_service.get_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    updated = session_service.append_messages(
        db,
        session,
        payload.user_content,
        payload.assistant_content,
        # Written by the caller, not by the agent: never read back as its own words.
        from_client=True,
    )
    return session_service.session_detail(db, updated)


@router.post("/{session_id}/chat")
async def chat(
    session_id: uuid.UUID,
    payload: ChatRequest,
    request: Request,
    requester: str | None = Depends(requesting_user),
    user_key: OwnAccount | None = Depends(own_key),
    db: Session = Depends(get_db),
) -> StreamingResponse:
    """Send a user message to the live V1 wizard agent and stream its reply as
    SSE (UI chat contract). On turn end the exchange is persisted to the
    session's ``metadata["messages"]`` so a reload shows the full transcript.

    The agent runs on the session's model and reasoning level, as far as its
    maker's tier allows them now (services/user_tiers.py). A message with the
    user's own provider and key (``wizard_api.own_key``) is answered on that key,
    on Claude Code or OpenCode, when the user's tier has an own key; its model
    goes before the session's. The user's and the session's usage caps neither
    refuse it nor count its cost; the deployment's cap still refuses it, as the
    wizard's own scripts bill the deployment.

    The turn runs as its own task (``agent_service.Turn``), not inside this
    response: a page that reloads or closes mid-reply does not stop it, and
    ``GET /chat/stream`` joins it again.
    """
    if payload.wake is None:
        return await _answer(session_id, payload, request, requester, user_key, db)
    if not await asyncio.to_thread(_claim_wake, db, session_id, payload.wake):
        # Another page has told the agent, or the user's own message has.
        raise api_error(410, "wake_done", "The wizard has been told of this gate.")
    try:
        return await _answer(session_id, payload, request, requester, user_key, db)
    except BaseException:
        # Not delivered (the agent is busy, a cap is reached): still to be told.
        await asyncio.to_thread(_give_wake_back, db, session_id, payload.wake)
        raise


def _claim_wake(db: Session, session_id: uuid.UUID, gate: int) -> bool:
    """Take the wake-up for ``gate``; False when it is no longer there to take."""
    session = session_service.get_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    session_service.lock_fresh(db, session)
    if session.session_metadata.get(gate_approval.WAKE_KEY) != gate:
        db.rollback()
        return False
    session_service.update_session(
        db, session, SessionUpdate(metadata={gate_approval.WAKE_KEY: None})
    )
    return True


def _give_wake_back(db: Session, session_id: uuid.UUID, gate: int) -> None:
    db.rollback()
    session = session_service.get_session(db, session_id)
    if session is not None and session.gate_statuses.get(f"gate_{gate}") == "approved":
        session_service.update_session(
            db, session, SessionUpdate(metadata={gate_approval.WAKE_KEY: gate})
        )


async def _answer(
    session_id: uuid.UUID,
    payload: ChatRequest,
    request: Request,
    requester: str | None,
    own_account: OwnAccount | None,
    db: Session,
) -> StreamingResponse:
    session = session_service.get_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    # Before anything is counted or started: a message that names a file the
    # session does not hold is refused, so the agent is never told of one.
    attached = _attachments(session.output_dir, payload.attachments)

    # Limits count per session owner: the ownership dependency has already
    # checked that the requesting user (X-Wizard-User-Id) is this owner.
    owner = session.user_id
    try:
        # Before the agent is woken: a refused message must not start one.
        agent_service.check_chat_rate(owner)
    except agent_service.ChatRateLimitError as exc:
        raise _chat_rate_limited(exc) from exc
    user_key, choice = await asyncio.to_thread(_runs_on, db, session, own_account)
    try:
        # A reached usage cap refuses the message before an agent is woken,
        # and an agent started for it gets what the caps have left as its budget,
        # held against the user's cap until the reply is charged. On the user's
        # own key nothing is held: WIZARD_AGENT_MAX_BUDGET_USD alone bounds the agent,
        # and only the deployment's cap is checked, as its scripts still bill it.
        if user_key:
            await asyncio.to_thread(usage_caps.check_deployment_cap, db, session)
            reservation = usage_caps.Reservation(owner, 0.0, None)
        else:
            caps = await asyncio.to_thread(usage_caps.caps_left, db, session)
            reservation = usage_caps.reserve(owner, caps)
    except usage_caps.UsageCapError as exc:
        raise _usage_cap(exc) from exc
    except usage_caps.UsageReservedError as exc:
        raise api_error(
            429,
            "agent_busy",
            str(exc),
            headers={"Retry-After": str(agent_service.AgentUserLimitError.retry_after_s)},
        ) from exc
    budget = reservation.budget
    try:
        # A live agent started when the caps left more keeps that budget: it is
        # ended, and resumed below with what they leave now.
        await agent_service.fit_budget(str(session_id), budget)

        # Before the agent is asked for: a live agent whose interface language
        # changed is told so in a turn of its own, which must not run into the
        # reply still on its way.
        if agent_service.running_turn(str(session_id)) is not None:
            raise HTTPException(status_code=409, detail="The wizard is still responding.")

        metadata = dict(session.session_metadata)
        try:
            agent = await agent_service.get_or_create_session(
                str(session_id),
                session.output_dir,
                payload.locale,
                resume_id=_resume_id(metadata, session_id),
                transcript=metadata.get("messages"),
                user_id=owner,
                budget_usd=budget,
                own_key=user_key,
                choice=choice,
                thinking=requester is not None
                and telemetry.thinking_recorded(
                    session.aiops_recording, session.aiops_notice_version
                ),
            )
        except agent_service.AgentKeyBusyError as exc:
            raise HTTPException(status_code=409, detail="The wizard is still responding.") from exc
        except agent_service.AgentUserLimitError as exc:
            raise _agent_busy(exc) from exc
        except agent_service.AgentCapacityError as exc:
            raise api_error(503, "agent_capacity", str(exc)) from exc
        except agent_service.OwnKeyHarnessError as exc:
            raise api_error(503, "own_key_unavailable", str(exc)) from exc
        except agent_service.AgentNotConfiguredError as exc:
            raise internal_error(
                503, "agent_unavailable", "The wizard is not available right now.", exc
            ) from exc

        if agent["lock"].locked() or agent_service.running_turn(str(session_id)) is not None:
            raise HTTPException(status_code=409, detail="The wizard is still responding.")
        # Again where nothing awaits until the turn holds the files: one taken
        # off in another tab while the agent started is not told of. The
        # removal runs on this loop too (``delete_chat_attachment``).
        attached = _attachments(session.output_dir, payload.attachments)
        agent_service.record_chat_turn(owner)
        # Registered before the next await, so a second message that arrives while
        # this one is being prepared is refused instead of starting beside it.
        turn = agent_service.begin_turn(str(session_id), payload.message)
        turn.attachments = [item.name for item in attached]
    except BaseException:
        # Refused before its turn began: the budget goes back.
        reservation.release()
        raise

    try:
        # A save in the PoC tab's editor that began before the turn was
        # registered is waited for, so its edit is recorded before this turn
        # reads the edits it tells the agent of; a later one is refused while
        # the turn runs (``write_poc_file``).
        if not await agent_service.wait_for_editor_save(str(session_id)):
            raise api_error(
                409,
                "file_being_saved",
                "A file of the package is being saved; send your message again in a moment.",
            )
        # The agent was started above, which takes a while: a gate reopened or
        # approved in the panel meanwhile is what this turn is told.
        await asyncio.to_thread(db.refresh, session)
        if session.session_metadata.get(gate_approval.WAKE_KEY) is not None:
            # The agent hears of the gate another person approved with this message.
            await asyncio.to_thread(
                session_service.update_session,
                db,
                session,
                SessionUpdate(metadata={gate_approval.WAKE_KEY: None}),
            )
        user_message = payload.message
        # The agent gets the UI's gate state with every message; the transcript
        # keeps what the user wrote (#173).
        run_note, seen_run = await asyncio.to_thread(_latest_run_note, session)
        view_note = None
        blueprint_note = None
        user_changed = artifact_sync.user_changed_blueprint(db, session)
        if session.step >= artifact_sync.STEP_BPMN or user_changed:
            blueprint = session_service.session_detail(db, session).blueprint.model_dump()
            view_digest = await asyncio.to_thread(
                _write_ui_view,
                blueprint,
                str(session_id),
                session.output_dir,
                artifact_sync.user_lanes(session.session_metadata),
            )
            view_written = view_digest is not None
            # The workflow as the turn found it: the review tool's limit tells by
            # it whether the workflow changed since the last review, also when the
            # agent's corrections bring it back to that review's state.
            turn.workflow_digest = view_digest or ""
            if view_written and session.step >= artifact_sync.STEP_BPMN:
                view_note = _UI_VIEW_NOTE
            # A version that carries the agent's full draft was written to
            # use_case.blueprint.json too; only one saved without it (the form,
            # versions from before the drafts were kept) left that file behind.
            if user_changed and blueprint_service.get_active_draft(db, session) is None:
                blueprint_note = _user_blueprint_note(session.active_version, view_written)
        # Only the changes the note tells are cleared after the turn: one it
        # left out for length is told with the next message.
        blueprint_edits_note, told_blueprint_edits = _blueprint_edits_told(
            session_service.pending_user_edits(session.session_metadata)
        )
        package_note = await asyncio.to_thread(_package_note, session)
        lang = (payload.locale or "fi").split("-")[0].lower()
        reopened_note = _reopened_gate_note(session, lang)
        gate1_note = await asyncio.to_thread(_gate1_missing_note, session)
        gate3_note = await asyncio.to_thread(_gate3_waiting_note, session)
        references_note = await asyncio.to_thread(_process_references_note, session)
        edits_note, seen_edit = _user_edits_note(session)
        notes = [
            note
            for note in (
                _stopped_reply_note(session),
                reopened_note,
                gate1_note,
                references_note,
                run_note,
                gate3_note,
                package_note,
                edits_note,
                blueprint_edits_note,
                view_note,
                blueprint_note,
                chat_attachments.note(attached),
            )
            if note
        ]
        agent_message = agent_service.with_gate_context(
            user_message, session.step, session.gate_statuses, notes or None
        )

        notice_text = agent_service.RESTART_NOTICE.get(lang, agent_service.RESTART_NOTICE["en"])
        output_dir = session.output_dir
        # One wizard.turn span per message, with the turn's model usage under it.
        # Numbers, statuses and the session id, and never the user's identity.
        turn_attributes = {
            "gaik.session.id": str(session_id),
            "gaik.step": session.step,
            "gaik.gate_statuses": ",".join(
                f"{key}={value}" for key, value in sorted(session.gate_statuses.items())
            ),
            telemetry.BLUEPRINT_VERSION: session.active_version,
            # On the user's own account: the turn's cost is not this deployment's.
            "gaik.own_key": bool(user_key),
            "gaik.agent.harness": agent.get("harness") or "claude-code",
        }
        # The model the agent runs on: on the user's own account that account's
        # model, not the session's choice that the ownership check named
        # (``agent_service.model_run``). Its chat spans are named after it too.
        turn_model = agent_service.model_run(user_key, choice)
        telemetry.name_agent_model(turn_model)
        if agent.get("harness") == "opencode":
            # The level OpenCode runs at, not the one the session chose.
            telemetry.name_agent_reasoning(agent.get("reasoning"))
        # What the user wrote and the reply are recorded too, only where the
        # deployment switched it on and this session's user allowed storing under
        # the notice that names the text. What the user wrote, not what the agent
        # is sent: the gate context and the server's notes are not the user's.
        # And only for a request that named its user: one with the service token
        # alone was not checked against the session's owner, and its span is not
        # named after the session (``session_belongs_to_requester``).
        records_text = requester is not None and telemetry.text_recorded(
            session.aiops_recording, session.aiops_notice_version
        )
        names = names_of(session)
        if records_text:
            # Without the lines the web app put in front of the user's words.
            written = _written_by_user(user_message, payload.written)
            said = telemetry.message_attributes(without_names(written, names))
            turn_attributes.update(said)
            telemetry.record_on_request(said)
        # Summaries of the agent's reasoning, only where all of that holds and the
        # notice named them too. Set on every turn: an agent outlives the answer.
        thinking = (
            agent_thinking.TurnThinking(
                full=full_thinking_may_be_stored(
                    session.aiops_recording, session.aiops_notice_version
                ),
                names=names,
            )
            if records_text
            and telemetry.thinking_recorded(session.aiops_recording, session.aiops_notice_version)
            else None
        )
        agent["turn_thinking"] = thinking
        if not records_text and requester is not None:
            # No text on this turn: its row in MLflow says so instead of being blank.
            telemetry.record_on_request({telemetry.REQUEST_NAME: telemetry.CHAT_WITHOUT_TEXT})
        # This request's own database session is not needed while the reply
        # streams: ending its transaction gives its connection back to the
        # pool. Before the turn's task exists, which opens a session of its own.
        await asyncio.to_thread(db.commit)
    except BaseException:
        reservation.release()
        await agent_service.end_turn(str(session_id), turn)
        raise

    first = agent  # frames() may restart the agent; both clients' usage counts

    def turn_agents():
        # A restart means the first agent's failed query was answered by the new one.
        return [(first, False)] if agent is first else [(first, True), (agent, False)]

    async def frames(turn_db: Session, turn_session):
        """The turn's frames; what the turn leaves behind is stored once they are through."""
        nonlocal agent
        parts: list[str] = []
        if agent.get("notice_pending"):
            # The agent had to be re-bootstrapped from the stored transcript:
            # say so once, in the chat, instead of silently starting over (#174).
            agent["notice_pending"] = False
            parts.append(notice_text)
            yield agent_service.sse({"delta": notice_text})
        replied = False
        # The frame that says the user stopped this reply, once it has come.
        stopped: dict | None = None
        # The agent's reply ended whole (not stopped, not cut at a limit).
        whole = False
        # Anthropic refused the user's own key (agent_service.OWN_KEY_REFUSED_FRAME).
        refused = False
        async for frame in agent_service.stream_turn_for(agent, agent_message, parts):
            if (
                agent.get("resumed") == "sdk"
                and not agent.get("resume_verified")
                and not replied
                and agent_service.frame_is_error(frame)
                and not agent_service.frame_is_turn_limit(frame)
                and not agent_service.frame_is_own_key_refusal(frame)
                and not agent_service.frame_is_provider_refusal(frame)
            ):
                # A declined message is not a missing session: sent again, it
                # would be declined again.
                # The resumed CLI session was not there after all (its file is
                # gone): drop the id, start again from the stored transcript,
                # say so, and give this message a second go (#174). A session
                # that already replied, or stopped at the turn limit, was there.
                await agent_service.end_session(str(session_id))
                try:
                    agent = await agent_service.get_or_create_session(
                        str(session_id),
                        output_dir,
                        payload.locale,
                        resume_id=None,
                        transcript=metadata.get("messages") or [],
                        user_id=owner,
                        budget_usd=budget,
                        own_key=user_key,
                        choice=choice,
                        thinking=thinking is not None,
                    )
                except (agent_service.AgentKeyBusyError, agent_service.AgentUserLimitError) as exc:
                    yield agent_service.sse(stream_error("agent_busy", str(exc)))
                    return
                except agent_service.AgentCapacityError as exc:
                    yield agent_service.sse(stream_error("agent_capacity", str(exc)))
                    return
                except agent_service.OwnKeyHarnessError as exc:
                    yield agent_service.sse(stream_error("own_key_unavailable", str(exc)))
                    return
                except agent_service.AgentNotConfiguredError as exc:
                    log_cause("agent_unavailable", exc)
                    yield agent_service.sse(
                        stream_error("agent_unavailable", "The wizard is not available right now.")
                    )
                    return
                agent["notice_pending"] = False
                agent["turn_thinking"] = thinking
                parts.clear()
                parts.append(notice_text)
                yield agent_service.sse({"delta": notice_text})
                if turn.stop_requested:
                    # Stopped while the agent was being started again: the new
                    # one is interrupted as soon as it has the message.
                    agent["stop_requested"] = True
                async for retry_frame in agent_service.stream_turn_for(agent, agent_message, parts):
                    refused = refused or agent_service.frame_is_own_key_refusal(retry_frame)
                    stopped = stopped or agent_service.frame_stopped(retry_frame)
                    whole = whole or agent_service.frame_is_whole_reply(retry_frame)
                    yield retry_frame
                break
            if '"delta"' in frame:
                replied = True
            refused = refused or agent_service.frame_is_own_key_refusal(frame)
            stopped = stopped or agent_service.frame_stopped(frame)
            whole = whole or agent_service.frame_is_whole_reply(frame)
            yield frame
        agent["resume_verified"] = True
        # The reply as the turn left it (the agent's final text, or nothing).
        said = "".join(parts).strip()
        if whole and stopped is None and said:
            # Only now has a review this turn took a snapshot for been done: a
            # turn stopped, cut at a limit or ended with nothing said (after the
            # quiet nudges) leaves it open for the next one.
            try:
                await asyncio.to_thread(_bpmn_review_done, turn_db, turn_session, turn.id)
            except Exception:  # noqa: BLE001 - the reply is whole; the cause is in the log
                logger.warning("the review state of a turn could not be saved", exc_info=True)
                await asyncio.to_thread(turn_db.rollback)
        # A turn on a refused key leaves a CLI session that may hold no more than
        # its refused setup: the next message starts from the one stored before.
        sdk_id = None if refused else agent.get("sdk_session_id")
        if agent.get("provider_refused") or (
            agent.get("harness") == "opencode"
            and not refused
            and metadata.get("agent_sdk_session_id")
        ):
            # The CLI's conversation holds the declined message: forgotten, so
            # the next message starts from the stored transcript, which does not.
            # Or the conversation went on outside the stored Claude Code session:
            # resumed later, that one would not know of it. A later agent on
            # Claude Code starts from the stored transcript instead.
            await asyncio.to_thread(
                session_service.update_session,
                turn_db,
                turn_session,
                SessionUpdate(metadata={"agent_sdk_session_id": None}),
            )
        elif sdk_id and sdk_id != metadata.get("agent_sdk_session_id"):
            # Remembered so the next process can resume this CLI session. A
            # server write: update_session, not the PATCH route that refuses it.
            # Every id the session had is kept too: removing the session removes
            # exactly its own conversations (session_removal).
            from wizard_api.services import session_removal

            known = session_removal.stored_conversation_ids(metadata) | {sdk_id}
            await asyncio.to_thread(
                session_service.update_session,
                turn_db,
                turn_session,
                SessionUpdate(
                    metadata={
                        "agent_sdk_session_id": sdk_id,
                        session_removal.CONVERSATIONS_KEY: sorted(known),
                    }
                ),
            )
        assistant_text = "".join(parts).strip()
        # Before the exchange is stored: a change that reopened a gate is said
        # in the reply itself, so the chat and the panel tell the same story.
        reopened = await asyncio.to_thread(_gate_reopened_by_turn, turn_db, turn_session)
        if reopened and assistant_text:
            reopened_text = agent_service.reopened_notice(lang, reopened)
            assistant_text = f"{assistant_text}\n\n{reopened_text}"
            yield agent_service.sse({"delta": f"\n\n{reopened_text}"})
        mark = None
        if stopped is not None:
            # What was written so far is the reply, marked as stopped; with
            # nothing written the note alone, so the user's message is kept.
            note = agent_service.stopped_note(lang)
            mark = {"note": note, "tool": stopped.get("tool")}
            assistant_text = f"{assistant_text}\n\n{note}" if assistant_text else note
            logger.info(
                "session %s: reply stopped by the user (%s)",
                session_id,
                "during a tool call" if stopped.get("tool") else "while writing",
            )
        if records_text and assistant_text:
            # The reply as the transcript keeps it. On the turn's span always; on
            # the request's only while it is open (the user may have left).
            answered = telemetry.reply_attributes(without_names(assistant_text, names))
            turn_attributes.update(answered)
            telemetry.record_on_request(answered)
        if assistant_text and not refused:
            # A refused key's turn never reached the agent: nothing of it is kept,
            # not even the restart notice, and what the agent was to be told stays.
            stored.append(True)
            # Persist off the event loop (sync SQLAlchemy commit).
            await asyncio.to_thread(
                session_service.append_messages,
                turn_db,
                turn_session,
                user_message,
                assistant_text,
                stopped=mark,
                attachments=[item.name for item in attached],
                model=agent_service.model_run(user_key, choice),
            )
            if seen_run:
                # Told once: the next message does not repeat the same run.
                await asyncio.to_thread(
                    session_service.update_session,
                    turn_db,
                    turn_session,
                    SessionUpdate(metadata={"agent_seen_run": seen_run}),
                )
            if seen_edit:
                # Told once, like a run: an edit saved since is told next time.
                await asyncio.to_thread(
                    session_service.update_session,
                    turn_db,
                    turn_session,
                    SessionUpdate(metadata={session_service.AGENT_SEEN_EDIT_KEY: seen_edit}),
                )
            if told_blueprint_edits:
                # Told once; a change saved since stays for the next message.
                await asyncio.to_thread(
                    session_service.clear_told_user_edits,
                    turn_db,
                    turn_session,
                    told_blueprint_edits,
                )
        # The agent writes its artifacts to disk as the conversation moves;
        # pull them into the session so the workspace keeps up (#141).
        # Best-effort, as it always was: the reply is whole and stored by now,
        # and must not end in an error because a file could not be read.
        try:
            await asyncio.to_thread(_sync_artifacts_and_advance, turn_db, turn_session)
        except Exception:  # noqa: BLE001
            logger.warning(
                "artifacts of session %s could not be adopted", session_id, exc_info=True
            )
            await asyncio.to_thread(turn_db.rollback)
        # The agent's draft may have become a new version, saved also when a
        # later step of the sync failed: the turn's span names the version the
        # turn ended with. Read in the thread: a commit or a rollback expired
        # the row, and reading it again is a query.
        try:
            turn_attributes[telemetry.BLUEPRINT_VERSION] = await asyncio.to_thread(
                lambda: turn_session.active_version
            )
        except ObjectDeletedError:
            pass  # deleted meanwhile: the span keeps the version the turn started from
        except Exception:  # noqa: BLE001
            # No session id in the message: it comes from the request (CodeQL,
            # log injection); the turn's trace already names its session.
            logger.warning("the blueprint version of a turn could not be read", exc_info=True)

    # The request's database session closes with the request and the turn can
    # outlive it, so the turn opens its own, the way the request got its one.
    open_db = request.app.dependency_overrides.get(get_db, get_db)

    def open_turn_session(turn_db: Session):
        """The session row for the turn, with no transaction left open behind it.

        The agent works for minutes before the turn writes anything. A
        transaction held idle for that long keeps a pooled connection per turn,
        and the pool is smaller than the number of agents that may be live.
        Every write re-reads the row under a lock, so nothing is lost by
        letting the connection go.
        """
        row = session_service.get_session(turn_db, session_id)
        turn_db.commit()
        return row

    # The id as the database holds it, for the log lines below.
    stored_id = session.id
    turn_cost: list[float] = []
    # Set when the turn stored its reply, which a usage notice is then added to.
    stored: list[bool] = []

    def record_usage(warn: bool) -> list[str]:
        """Add the turn's cost to the caps' totals, in a database session of its own.

        Its own, so a turn that failed half-way through a write of its database
        session still has its spend counted. Returns the caps to tell the user of.
        """
        if not turn_cost or user_key:
            # Nothing spent, or spent on the user's own Anthropic account.
            return []
        usage = open_db()
        try:
            usage_db = next(usage)
            # A session deleted meanwhile is None: its owner's spend still counts.
            row = session_service.get_session(usage_db, session_id)
            return usage_caps.record_cost(usage_db, owner, sum(turn_cost), session=row, warn=warn)
        finally:
            usage.close()

    async def run_turn() -> None:
        opened = open_db()
        completed = False
        try:
            turn_db = next(opened)
            turn_session = await asyncio.to_thread(open_turn_session, turn_db)
            if turn_session is None:  # deleted between the request and here
                return
            # A turn that will never finish must not hold the session for good:
            # nothing else can end it now that it does not live in a response.
            async with asyncio.timeout(config.turn_timeout_seconds()):
                async for frame in telemetry.traced_turn(
                    frames(turn_db, turn_session),
                    turn_attributes,
                    turn_agents,
                    turn_model,
                    _turn_failed,
                    lambda frame: agent_service.frame_stopped(frame) is not None,
                    turn_cost.append,
                    thinking,
                ):
                    # Each reader keeps its own connection alive (Turn.subscribe).
                    if not agent_service.is_heartbeat(frame):
                        await turn.publish(frame)
            completed = True
        except TimeoutError:
            logger.error("chat turn of session %s ended at the time limit", session_id)
            # The agent's process is in an unknown state: the next message
            # starts a new one, which resumes the conversation.
            await agent_service.end_session(str(session_id))
            await turn.publish(
                agent_service.sse(
                    {
                        "error": True,
                        "message": "The wizard took too long over this reply and was stopped. "
                        "What it wrote so far is kept; send your message again to go on.",
                    }
                )
            )
        except Exception as exc:  # noqa: BLE001 - the chat is told; the cause is in the log
            reference = uuid.uuid4().hex[:8]
            logger.error("chat turn failed [%s]", reference, exc_info=exc)
            await turn.publish(
                agent_service.sse(
                    {
                        "error": True,
                        "message": "The wizard could not finish its reply "
                        f"(reference {reference}). Please try again.",
                    }
                )
            )
        finally:
            try:
                # Closed first: a write that failed half-way may still hold the
                # session row's lock, which recording the spend waits for.
                try:
                    opened.close()
                except Exception:  # noqa: BLE001
                    logger.warning("the turn's database session did not close", exc_info=True)
                try:
                    # Only a turn whose reply was stored can carry the notice: any
                    # other leaves it for the next one.
                    notices = await asyncio.to_thread(record_usage, completed and bool(stored))
                except Exception:  # noqa: BLE001 - the reply is whole; the cause is in the log
                    logger.error(
                        "usage of session %s could not be recorded", stored_id, exc_info=True
                    )
                    notices = []
                if notices:
                    # Said once per cap, after the reply, and kept with it for a reload.
                    text = "\n\n".join(usage_caps.notice(scope, lang) for scope in notices)
                    await turn.publish(agent_service.sse({"delta": f"\n\n{text}"}))
                    try:
                        await asyncio.to_thread(_append_usage_notice, open_db, session_id, text)
                    except Exception:  # noqa: BLE001
                        logger.warning("usage notice of session %s not stored", stored_id)
            finally:
                # The reply is charged by now: its budget stops being held.
                reservation.release()
                # Whatever happens above, the turn is taken away: one left
                # registered would refuse every later message.
                await agent_service.end_turn(str(session_id), turn)

    # Kept on the turn: a task nothing refers to can be collected mid-run.
    turn.task = asyncio.create_task(run_turn())
    return StreamingResponse(
        turn.subscribe(),
        media_type="text/event-stream",
        headers=agent_service.sse_headers(),
    )


def _runs_on(
    db: Session, session: Any, own_account: OwnAccount | None
) -> tuple[OwnAccount | None, agent_service.AgentChoice]:
    """The user's own account, if the message runs on one, and what the agent runs on.

    The web app keeps the own key and sends it with each message
    (``wizard_api.own_key``); the user's tier decides whether they may use one,
    and whether the agent may search the web.
    """
    if own_account is not None and not user_tiers.own_key_allowed(db, session.user_id):
        raise api_error(403, "own_key_not_allowed", "Your usage tier has no key of its own.")
    model, effort = user_tiers.session_choice(db, session)
    try:
        provider = None if own_account else org_settings.provider(db)
    except org_settings.ProviderKeyError as exc:
        raise internal_error(
            503, "agent_unavailable", "The wizard is not available right now.", exc
        ) from exc
    # Never on OpenCode (agent_service.session_guard): turning the setting on or
    # off is then no change for its agent, which would lose its context if ended.
    on_opencode = own_account is not None and own_account.on_opencode
    web_search = not on_opencode and user_tiers.web_search_allowed(db, session.user_id)
    return own_account, agent_service.AgentChoice(model, effort, provider, web_search)


def _append_usage_notice(open_db, session_id: uuid.UUID, text: str) -> None:
    opened = open_db()
    try:
        db = next(opened)
        row = session_service.get_session(db, session_id)
        if row is not None:
            session_service.append_to_last_reply(db, row, text)
    finally:
        opened.close()


@router.post("/{session_id}/agent/end")
async def end_agent(session_id: uuid.UUID, db: Session = Depends(get_db)) -> dict:
    """Release the agent held for this session; the conversation stays.

    A live agent is a process in the api pod, and they are few
    (WIZARD_MAX_LIVE_AGENTS). It was released only after 30 idle minutes or
    when its place was needed, so a user who had finished kept one from the
    next. The session, its files and the stored conversation are untouched:
    the next message starts the agent again from where it left off.
    """
    session = session_service.get_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    if agent_service.is_busy(str(session_id)):
        raise api_error(409, "agent_busy", "The wizard is still replying; wait for it to finish.")
    ended = await agent_service.end_session(str(session_id))
    if ended:
        logger.info("session %s: agent ended by the user", session_id)
    return {"ended": ended}


@router.post("/{session_id}/chat/stop", status_code=202)
async def stop_chat(session_id: uuid.UUID, db: Session = Depends(get_db)) -> dict:
    """Stop the reply that is being written for this session.

    The agent is interrupted and its turn ends: what it had written is stored
    as the reply, marked as stopped, and the session takes the next message.
    The answer comes when the stop has been passed on (202); the turn's own
    stream says when it has ended (a ``stopped`` frame, then the stream closes
    once the exchange is stored). 409 ``no_reply_running`` when no reply is
    being written, so a caller can tell "nothing to stop" from "stopping".
    """
    session = session_service.get_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    # Not held while the agent is being interrupted.
    await asyncio.to_thread(db.commit)
    if not await agent_service.stop_turn(str(session_id)):
        raise api_error(409, "no_reply_running", "No reply is being written right now.")
    return {"stopping": True}


@router.get("/{session_id}/chat/stream")
async def chat_stream(session_id: uuid.UUID, db: Session = Depends(get_db)) -> Response:
    """Join the reply that is on its way for this session, from its first frame.

    For a page loaded in the middle of a turn: the session detail names the
    message being answered (``pending_turn``) and this stream brings the reply
    so far and the rest of it. 204 when no turn is running; the stored
    transcript then has everything.
    """
    turn = agent_service.running_turn(str(session_id))
    if turn is None:
        return Response(status_code=204)
    # The ownership check read the session through this request's database
    # session; its connection is not held for as long as the reply streams.
    await asyncio.to_thread(db.commit)
    return StreamingResponse(
        turn.subscribe(),
        media_type="text/event-stream",
        headers=agent_service.sse_headers(),
    )


_UI_VIEW_NOTE = (
    "[The diagram the user sees in the Workflow tab is "
    f"{artifact_sync.UI_VIEW_BPMN_FILE} in the output directory, "
    "generated by the server from the current blueprint; it is not your workflow.bpmn. "
    f"{artifact_sync.UI_VIEW_MAPPING_FILE} gives each element id the blueprint field it "
    f"came from, as a path into {artifact_sync.UI_VIEW_BLUEPRINT_FILE}.]"
)


def _write_ui_view(
    blueprint: dict[str, Any],
    session_id: str,
    output_dir: str,
    extra_lane_ids: frozenset[str] = frozenset(),
) -> str | None:
    """Write the diagram the user sees, and the blueprint behind it, for the agent;
    the digest of that blueprint (``bpmn_review.source_digest``), or None when
    nothing was written.

    The Workflow tab renders BPMN generated from the session blueprint, and the
    agent only knew its own workflow.bpmn, so asked why a node or lane was there
    it explained a different diagram or found nothing. Best-effort: a chat turn
    must not fail because the diagram could not be generated or written.
    """
    from wizard_api.services import bpmn_review, bpmn_service

    try:
        xml, mapping, v1 = bpmn_service.generate_bpmn_view(
            blueprint,
            session_id=session_id,
            agent_draft=artifact_sync.read_draft_blueprint(output_dir),
            extra_lane_ids=extra_lane_ids,
        )
    except Exception:  # noqa: BLE001 - see the docstring
        logger.warning("UI diagram for the agent could not be generated", exc_info=True)
        return None
    if not artifact_sync.write_ui_view(output_dir, xml, mapping, v1):
        return None
    return bpmn_review.source_digest(v1)


#: How long the list of the user's changes in ``_blueprint_edits_note`` may be.
MAX_BLUEPRINT_EDITS_NOTE_CHARS = 2000
#: How much of one change's summary is quoted before it is cut.
MAX_BLUEPRINT_EDIT_CHARS = 600


def _blueprint_edits_note(summaries: list[str]) -> str | None:
    """The line naming the changes the user made to the blueprint in the workspace.

    A workspace edit writes the agent's own use_case.blueprint.json
    (``blueprint_edit``). The agent goes on from the file it remembers: told
    nothing, it would write its version back over the user's change. The
    summaries quote step names, the old ones written by the agent and possibly
    taken from a document's text, so each summary is quoted as data
    (``run_context.quoted``): no name can close this line or add one. Whole
    changes are told until ``MAX_BLUEPRINT_EDITS_NOTE_CHARS``; "…" says more
    were left out.
    """
    return _blueprint_edits_told(summaries)[0]


def _blueprint_edits_told(summaries: list[str]) -> tuple[str | None, list[str]]:
    """``_blueprint_edits_note`` and the summaries it tells, the first ones of
    ``summaries``: only those are cleared after the turn, so a change the note
    left out is told with the next one."""
    from wizard_api.services import run_context

    if not summaries:
        return None, []
    more = "; …"
    parts: list[str] = []
    size = 0
    for summary in summaries:
        part = run_context.quoted(summary, MAX_BLUEPRINT_EDIT_CHARS)
        added = len(part) + (2 if parts else 0)
        if size + added > MAX_BLUEPRINT_EDITS_NOTE_CHARS - len(more):
            break
        parts.append(part)
        size += added
    told = "; ".join(parts)
    if len(parts) < len(summaries):
        told = f"{told}{more}" if parts else "…"
    note = (
        f"[The user changed the solution in the workspace: {told}. These changes are already "
        f"in {artifact_sync.DRAFT_BLUEPRINT_FILE}; read it again before you edit it, and keep "
        "them.]"
    )
    # A first change too long to quote even alone (its escapes outgrow the cut)
    # is told as "…" and still cleared: kept, it would hold back every change
    # after it.
    return note, summaries[: max(len(parts), 1)]


def _user_blueprint_note(version: int, view_written: bool) -> str:
    """The line telling the agent that the blueprint is the user's, not its draft.

    A save in the Blueprint form or the diagram changes the session blueprint
    only, so the agent went on from its own use_case.blueprint.json as if the
    user had changed nothing. Told with every message while it holds, like the
    package's state: it stays true until the agent's draft catches up.
    """
    draft = artifact_sync.DRAFT_BLUEPRINT_FILE
    # The prompt says the server writes the user's workspace edits into the
    # draft; this note is said only when it could not (no draft kept).
    prefix = f"[This time the server could not write the user's changes into {draft}: "
    if not view_written:
        return (
            f"{prefix}the user changed the blueprint in the workspace after your {draft} was last "
            f"adopted; the current blueprint is version {version}, and your {draft} is not "
            "current. Ask the user what they changed before you rewrite it.]"
        )
    return (
        f"{prefix}the user changed the blueprint in the workspace after your {draft} was last "
        f"adopted; the current blueprint is version {version}. Its name, description, "
        f"workflow steps and integration targets as the user saved them are in "
        f"{artifact_sync.UI_VIEW_BLUEPRINT_FILE}, written by the server; the rest of that file "
        f"is filled in by the server for the diagram. Take the user's changes from it into "
        f"{draft} when you next write that file, and keep your own specification for "
        "everything else.]"
    )


def _latest_run_note(session) -> tuple[str | None, str | None]:
    """The line about the latest PoC run the agent has not heard about, and that run's id.

    The id comes back only for a finished run, which the caller marks as told
    once the turn is through; a run still going is mentioned and told again
    later. Best-effort: a chat message never fails because the run cannot be
    read (no sandbox, the Job already cleaned up).
    """
    from wizard_api.services import run_context, sandbox_runner

    metadata = session.session_metadata or {}
    run_id = metadata.get("latest_run")
    if not run_id or run_id == metadata.get("agent_seen_run") or not session.output_dir:
        return None, None
    try:
        # Saved when the run ended (stream_poc_run); the Job may be gone by now.
        summary = run_context.saved(session.output_dir, run_id)
        if summary is not None:
            return run_context.line(summary), run_id
        runner = sandbox_runner.SandboxRunner()
        status = runner.status(run_id, session_id=str(session.id))
        if not status.finished:
            return run_context.running_line(run_id), None
        # A run whose stream nobody followed to its end is read here first.
        _note_relay(runner, run_id)
        log = runner.read_log(run_id)
        spec = _run_output_spec(session.id)
        return run_context.collect(session.output_dir, run_id, status, log, spec), run_id
    except Exception:  # noqa: BLE001 - see the docstring
        logger.warning("latest run %s could not be read for the agent", run_id, exc_info=True)
        return None, None


def _user_edits_note(session) -> tuple[str | None, str | None]:
    """The line about package files the user saved in the editor, and the latest edit's time.

    The agent wrote the package and goes on from the files it remembers: told
    nothing, it would write its own version back over the user's change. Told
    once, with the first message after the edit; the caller marks the time as
    told when the turn is through. The names are the package's own, which the
    agent may have chosen from a document's text, so they are quoted as data.
    """
    from wizard_api.services import run_context

    edits = session_service.unseen_user_edits(session.session_metadata)
    if not edits:
        return None, None
    files = ", ".join(f"{run_context.quoted(e['path'])} at {e['at'][:19]}Z" for e in edits[-10:])
    return (
        f"[The user edited {files} in the PoC tab editor after your last reply; what is on "
        "disk is the user's version. Read a file again before you change it, and keep the "
        "user's edits unless they ask for something else.]",
        edits[-1]["at"],
    )


def _stopped_reply_note(session) -> str | None:
    """A line for the agent when the user stopped its previous reply, else None.

    Read from the stored conversation, so it holds across an agent restart, and
    said with every message until a reply after the stopped one is stored.
    """
    messages = session.session_metadata.get("messages")
    last = messages[-1] if isinstance(messages, list) and messages else None
    if not isinstance(last, dict) or not last.get("stopped"):
        return None
    tool = last.get("stoppedDuring")
    return agent_service.stopped_reply_line(tool if isinstance(tool, str) else None)


def _gate1_missing_note(session) -> str | None:
    """The line saying what keeps Gate 1's approve button disabled, while something does.

    The panel will not approve Gate 1 until the draft has the current process
    and the expected value, and a placeholder such as "unknown" counts as
    missing. The agent cannot see the panel: in a UC05 run it had written
    expected_value "unknown", kept asking the user to press a button that was
    disabled, and the session stood still. Told with every message while the
    draft is there and Gate 1 waits, like the package's state.
    """
    if session.gate_statuses.get("gate_1") == "approved" or not session.output_dir:
        return None
    try:
        draft = artifact_sync.read_draft_blueprint(session.output_dir)
        if draft is None:
            return None
        missing = session_service.gate1_missing_from_draft(draft)
    except Exception:  # noqa: BLE001 - best-effort, like the package's line
        logger.warning("Gate 1 fields could not be read for the agent", exc_info=True)
        return None
    if not missing:
        return None
    fields = " and ".join(missing)
    return (
        f"[Gate 1 cannot be approved yet: the page keeps its Approve button disabled and "
        f"shows {fields} in use_case.blueprint.json as missing. An empty value or a "
        'placeholder such as "unknown" or "n/a" counts as missing. If the conversation '
        "has answered it, write the answer there; if you infer it, write it and record "
        "a clearly labelled assumption; otherwise ask the user for it. Do not ask the "
        "user to approve Gate 1 until it is filled in.]"
    )


def _gate3_waiting_note(session) -> str | None:
    """The line saying what Gate 3's approval waits for, while it waits.

    The agent cannot see the panel. In the rerun of the maintainers' nine cases
    (15 Dec 2026) it kept telling the user to press Approve while the API
    refused the approval, and 16 of 27 sessions stood still at Gate 3. Told with
    every message while it holds, like Gate 1's line. Once Gate 3 is approved
    with items left undecided, the line says that instead, so the handover does
    not call the review tested.
    """
    from wizard_api.services import sandbox_runner

    metadata = session.session_metadata or {}
    run_id = metadata.get("last_successful_run")
    if not run_id or not session.output_dir or not _gate_readiness_enforced():
        return None
    try:
        if not (sandbox_runner.kubernetes_available() and sandbox_runner.runner_image()):
            return None
        waiting = session_service.review_waiting(session)
        if session.gate_statuses.get("gate_3") == "approved":
            if not waiting or session.gate_statuses.get("gate_4") == "approved":
                return None
            return (
                f"[Gate 3 was approved with {waiting} item(s) of the last test run left without "
                "a decision. The second pass of the review is not tested for them: say so in "
                "the documents and at Gate 4, never that the whole test passed.]"
            )
        changed = _successful_run_is_of_another_package(session)
        decided = session_service.review_decided(session)
    except Exception:  # noqa: BLE001 - best-effort, like the package's line
        logger.warning("Gate 3's state could not be read for the agent", exc_info=True)
        return None
    if changed:
        return (
            "[Gate 3 cannot be approved yet: the package changed after the test run that passed, "
            "and the page keeps its Approve button disabled. Do not ask the user to approve. "
            'Tell them a new test run is needed ("Run the test again" / "Aja testi uudelleen" in '
            "the PoC tab when none starts by itself). A review decision made before the change is "
            "stale: follow SKILL.md Phase 10's carry-over rule.]"
        )
    if not waiting:
        return None
    if decided:
        left = (
            f" {waiting - decided} item(s) still have no decision: ask for those first, in one "
            "question."
            if decided < waiting
            else ""
        )
        return (
            f"[Gate 3 cannot be approved yet: a decision on {decided} of the {waiting} waiting "
            "item(s) is saved in poc/sample_input/review_decision.json, and no test run has used "
            f"it.{left} Do not ask the user to approve Gate 3. Unless they want to change the "
            'decision, the one next step is theirs: press "Run the test again" ("Aja testi '
            'uudelleen"), which the page now shows above the Approve button.]'
        )
    return (
        f"[Gate 3 cannot be approved yet: {waiting} item(s) of the last test run ({run_id}) wait "
        "for a person's decision, and the page keeps its Approve button disabled. Do not ask the "
        "user to approve Gate 3. Say what waits and ask ONE question they can answer in a word: "
        "take the proposed values as they are, or what to correct or reject. When this message "
        "answers it, write poc/sample_input/review_decision.json now from that run's "
        "output/review_decision.template.json, as they gave it. An item with a required "
        "field left empty is not approved by a yes: leave its decision empty and ask for the "
        "value in one question, never fill it in yourself. For the other items, to take the "
        'values as they are is "approve" with no corrections. '
        "When the answer leaves the choice to you "
        '("go on", "you decide", "make assumptions"), that is their permission for a test '
        "decision: write it, with TEST DECISION in each comment, and say so. Then tell them the "
        'one next step: press "Run the test again" ("Aja testi uudelleen"), which the page shows '
        "once the decision is saved. They may also leave the items undecided: the page has its "
        "own button for that.]"
    )


#: How many of the draft's decision and path problems one note names.
MAX_PROCESS_REFERENCE_PROBLEMS = 10


def _process_references_note(session) -> str | None:
    """The line naming the draft's decisions and paths the diagram cannot draw, while any.

    The diagram generator leaves out a decision with no step before it or fewer
    than two branches, a branch to no step, and a path on no step, without a
    word: in an invoice run the first diagram lacked the auto-approval and the
    rejection path the agent meant to write, and the agent did not know. A
    choice written twice (a decision point beside a step of type "decision"
    that makes the same choice, or two points after one step) is drawn twice
    and is named here too. Told
    with every message while the draft has such a problem, like Gate 1's line.
    The names and ids are the agent's own, possibly taken from a document, so
    they are quoted as data.
    """
    from wizard_api.services import run_context

    if not session.output_dir:
        return None
    try:
        draft = artifact_sync.read_draft_blueprint(session.output_dir)
        problems = session_service.process_reference_problems(draft)
    except Exception:  # noqa: BLE001 - best-effort, like the package's line
        logger.warning("decisions and paths could not be read for the agent", exc_info=True)
        return None
    if not problems:
        return None
    told_parts = []
    for path, name, problem in problems[:MAX_PROCESS_REFERENCE_PROBLEMS]:
        told_parts.append(
            f"{path} {run_context.quoted(name, 120)}: "
            f"{run_context.quoted(problem, session_service.MAX_PROCESS_REFERENCE_PROBLEM_CHARS)}"
        )
    told = "; ".join(told_parts)
    if len(problems) > MAX_PROCESS_REFERENCE_PROBLEMS:
        told = f"{told}; and {len(problems) - MAX_PROCESS_REFERENCE_PROBLEMS} more"
    draft_file = artifact_sync.DRAFT_BLUEPRINT_FILE
    return (
        f"[The diagram cannot draw these parts of {draft_file} as written, so they are "
        f"missing from it or drawn twice: {told}. Fix them in {draft_file}: each "
        'choice once (a step of type "decision" or a decision point, one decision point '
        'after a step); a decision point needs "after" '
        "set to the id of the step it follows and at least two branches, each written as "
        '{"condition": "...", "target": "<step id or end>"} (no other keys: "label" or "to" '
        'are not read); a path in exceptions needs "attached_to" set to the id of its '
        'step, and a "loop_to:" outcome a step id. A branch that should produce and deliver '
        "the result targets the step that writes the report (or the first step that sends "
        'it). A branch to "end" stops the whole case at once, parallel work included: no '
        "later report or delivery runs, so use it only to stop the case. A case that ends "
        "without a result (rejected, duplicate, discarded) is a rejection path with outcome "
        '"end".]'
    )


def _package_note(session) -> str | None:
    """The line about what stops this session's package, while something does.

    Unlike a run, this is told with every message: it is the package's state, and
    it stays true until the package changes. The check parses the package and runs
    none of it. Best-effort, like the run's line.
    """
    from wizard_api.services import poc_service, run_context

    poc = _poc_dir(session.output_dir)
    if not poc or not os.path.isdir(poc):
        return None
    try:
        problems = poc_service.package_problems(poc)
        if problems:
            return run_context.package_line(problems)
        return run_context.check_line(session.output_dir, poc_service.package_version(poc))
    except Exception:  # noqa: BLE001 - see the docstring
        logger.warning("package check could not be read for the agent", exc_info=True)
        return None


def _sync_artifacts_and_advance(db: Session, session) -> None:
    """After a chat turn: adopt the agent's draft blueprint, then let the step
    follow the agent as far as the gates allow.

    The wizard writes ``use_case.blueprint.json`` at Phase 3 (spec generation),
    right before Gate 1. Its appearance means gathering is complete → advance to
    Gate 1 so the user cannot skip it. Its *content* is the blueprint the
    workspace shows, and BPMN is generated from that, so reading it here is what
    makes blueprint, schema and diagram follow the conversation (#141) instead
    of staying on the seed blueprint.

    After Gate 1 the step used to stay at 4 for the rest of the conversation
    (#169). Now the artifacts the agent writes (schema, components, BPMN,
    package) say which phase it has reached, and the session moves there, but
    never past a gate the user has not approved: it stops on the gate step and
    waits. The move happens only when the artifacts show a *new* phase since
    the last turn, so a user who stepped back to review something is not pushed
    forward again by every message.

    Best-effort by design: the files are written mid-conversation and a chat
    turn must not fail because one was missing or half-written.
    """
    # The turn can have changed the row behind this copy: the agent's
    # reopen_gate tool moves the step and the gates in a session of its own.
    db.refresh(session)
    draft = artifact_sync.read_draft_blueprint(session.output_dir)
    if draft is not None:
        artifact_sync.sync_blueprint_from_draft(db, session, draft)
    # The agent may have written the package this turn: sent when it changed.
    aiops_files.sent_safely(aiops_files.record_package, session, _poc_dir(session.output_dir))
    if _reopen_if_approved_content_changed(db, session):
        # The session now waits on the reopened gate; the step is not moved on.
        return
    reached = artifact_sync.step_reached(session.output_dir)
    if reached is None:
        return
    seen = session.session_metadata.get("agent_step")
    # After a gate was reopened the later phases' artifacts are on disk
    # already, so "a new phase since the last turn" never comes: the session
    # follows them as far as the gates allow until it is back where they are.
    replaying = bool(session.session_metadata.get(session_service.REPLAY_KEY))
    if isinstance(seen, int) and reached <= seen and not replaying:
        return
    target = furthest_step_before_pending_gate(session.step, reached, session.gate_statuses)
    metadata: dict[str, Any] = {"agent_step": reached}
    if replaying and target >= reached:
        metadata[session_service.REPLAY_KEY] = False
    payload = SessionUpdate(metadata=metadata)
    if target > session.step:
        payload.step = target
    session_service.update_session(db, session, payload)


@router.post("/{session_id}/versions", response_model=SessionDetailResponse)
def create_blueprint_version(
    session_id: uuid.UUID,
    payload: VersionCreate,
    db: Session = Depends(get_db),
    writer: str | None = Depends(requesting_user),
) -> SessionDetailResponse:
    session = session_service.get_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    blueprint_service.add_version(
        db,
        session,
        note=payload.note or f"Vaihe {session.step}",
        content=payload.content,
        author=blueprint_service.AUTHOR_USER,
        writer=writer,
    )
    db.commit()
    db.refresh(session)
    return session_service.session_detail(db, session)


# ---------------------------------------------------------------------------
# Sandbox PoC runs (#91 SandboxRunner, #92 SSE log stream)
# ---------------------------------------------------------------------------


def _settled_status(runner: Any, run_id: str) -> Any:
    """The run's terminal status if the Job has settled, else None (#228).

    Used when the log stream fails: the stream is a view of the run, not the run.
    A short wait covers the controller lag between the container's exit and the
    Job's status; a run still going, or a Job that cannot be read, is None.
    """
    try:
        status = runner.final_status(run_id, wait_seconds=5.0)
    except Exception:  # noqa: BLE001 - the stream error is reported instead
        return None
    return status if status.finished else None


def _run_output_spec(session_id: uuid.UUID) -> dict[str, Any] | None:
    """The session's output spec, for the checks of a run's output; in its own session scope.

    None when it cannot be read: the checks that need no spec are still made.
    """
    from wizard_api.db import SessionLocal
    from wizard_api.routers.cases import output_spec

    try:
        with SessionLocal() as db:
            session = session_service.get_session(db, session_id)
            if session is None or not session.output_dir:
                return None
            return output_spec(db, session)
    except Exception:  # noqa: BLE001 - a run is saved and told whatever happens here
        logger.warning("output spec of session %s could not be read", session_id, exc_info=True)
        return None


#: Why a run that passed is told as failed when the session could not keep it.
RUN_NOT_SAVED = "The test ran, but its result could not be saved. Run the test again."


def _save_run_for_agent(
    runner: Any, output_dir: str, run_id: str, status: Any, spec: dict[str, Any] | None = None
) -> bool:
    """Save a finished run where the agent reads it. Best-effort: never breaks the stream.

    True once the session holds the run; the Job can go then.
    """
    from wizard_api.services import run_context

    if not os.path.isdir(output_dir):  # the session was deleted during the run
        return False
    if run_context.saved(output_dir, run_id) is not None:
        return True  # another tab's stream saved it, and may have removed its Job since
    try:
        run_context.save(output_dir, run_id, status, runner.read_log(run_id), spec)
    except Exception:  # noqa: BLE001
        logger.warning("run %s could not be saved for the agent", run_id, exc_info=True)
        return False
    return True


def _save_check_for_agent(runner: Any, output_dir: str, run_id: str, status: Any) -> bool:
    """Keep a finished preflight's result for the agent. Best-effort, like a run's."""
    from wizard_api.services import run_context

    if not os.path.isdir(output_dir):  # the session was deleted during the check
        return False
    try:
        version = runner.check_version(run_id)
        if version:
            run_context.save_check(output_dir, version, status, runner.read_log(run_id))
    except Exception:  # noqa: BLE001
        logger.warning("preflight %s could not be saved for the agent", run_id, exc_info=True)
        return False
    return True


def _note_relay(runner: Any, run_id: str) -> None:
    """Copy what a monitored run's relay said into the api's log, before the pod goes.

    The relay's lines are fixed words with a status code or an exception's name
    (``sandbox_runner.relay_notes``); they are the only record of spans that
    were not delivered. Once for a run, wherever it is read first
    (``SandboxRunner.log_relay_notes``).
    """
    try:
        runner.log_relay_notes(run_id)
    except Exception:  # noqa: BLE001 - monitoring never changes what the run's stream says
        return


def _remove_run_quietly(runner: Any, run_id: str) -> None:
    """Remove a Job whose result the session holds. The TTL reaps it otherwise."""
    try:
        runner.delete_run(run_id)
    except Exception:  # noqa: BLE001 - the Job may be gone already
        logger.info("run %s was not removed after saving", run_id, exc_info=True)


def _record_successful_run(session_id: uuid.UUID, run_id: str) -> None:
    """Note a run that succeeded, in its own session scope."""
    from wizard_api.db import SessionLocal

    with SessionLocal() as db:
        session = session_service.get_session(db, session_id)
        if session is None:
            return
        # The checks below and the write at the end are one transaction on the
        # locked row: read without the lock, a gate reopened between the two
        # left the run voided and recorded as successful (review of
        # GAIK-project/gaik-toolkit#324). reopen_gate locks the row the same way.
        session_service.lock_fresh(db, session)
        # A gate reopened while the run was going takes the run's place as the
        # session's latest (reopen_gate): the run tested the solution as it was
        # before the change, so it proves nothing about the one being approved.
        if run_id in (session.session_metadata.get(session_service.VOIDED_RUNS_KEY) or []):
            logger.info("run %s of session %s was voided by a reopened gate", run_id, session_id)
            return
        latest = session.session_metadata.get("latest_run")
        if latest is not None and latest != run_id:
            logger.info(
                "run %s of session %s ended after a newer one; not recorded", run_id, session_id
            )
            return
        if latest is None and session.session_metadata.get(session_service.REOPENED_KEY):
            logger.info("run %s of session %s ended after a gate was reopened", run_id, session_id)
            return
        # Only the keys this writes: update_session merges them into the row as it is now.
        metadata: dict[str, Any] = {"last_successful_run": run_id}
        # The package this run was started on, kept when it was (create_poc_run).
        tested = (
            session.session_metadata.get(session_service.RUN_PACKAGE_KEY)
            if latest == run_id
            else None
        )
        if tested:
            metadata[session_service.SUCCESSFUL_RUN_PACKAGE_KEY] = tested
        elif session_service.SUCCESSFUL_RUN_PACKAGE_KEY in session.session_metadata:
            # The session keeps digests and this run has none. Writing None here
            # read as "recorded before the digest was kept" and opened Gate 3
            # without comparing. The older digest is not this run's, and the
            # package on disk may have changed while the run was going, so
            # neither is written: the gate stays closed until a run with a
            # known package succeeds.
            metadata[session_service.SUCCESSFUL_RUN_PACKAGE_KEY] = (
                session_service.UNKNOWN_RUN_PACKAGE
            )
        session_service.update_session(db, session, SessionUpdate(metadata=metadata))


class RunStart(BaseModel):
    # The package version (list_poc_changes) the user started the run on.
    version: str | None = Field(default=None, max_length=64)


@router.post("/{session_id}/runs", status_code=201)
@telemetry.sandbox_start_span("run")
def create_poc_run(
    session_id: uuid.UUID, payload: RunStart | None = None, db: Session = Depends(get_db)
) -> dict:
    """Start a sandbox run of this session's generated PoC package.

    A caller that names the version it showed the user gets 409
    ``package_moved_on`` when the package is another one by now.

    The package must be complete — an unwired one downloads and does nothing,
    and starting a ten-minute Job to prove that helps nobody. Gate 3 is where
    the run belongs, so the gate below it has to be approved first.
    """
    from wizard_api.services import poc_service, run_changes, sandbox_runner

    session = session_service.get_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    telemetry.name_blueprint_version(session.active_version, telemetry.current_span())

    if session.gate_statuses.get("gate_2") != "approved":
        raise HTTPException(
            status_code=409,
            detail={
                "error": "gate_not_approved",
                "gate": "gate_2",
                "message": "approve Gate 2 before running the PoC",
            },
        )

    poc = _poc_dir(session.output_dir)
    if not poc or not os.path.isdir(poc):
        raise HTTPException(status_code=409, detail="no PoC package to run yet")
    problems = poc_service.package_problems(poc)
    if problems:
        raise HTTPException(
            status_code=409,
            detail={
                "error": "poc_package_incomplete",
                "problems": problems,
                "message": "the package is not complete: " + "; ".join(problems),
            },
        )

    inputs = [str(entry["name"]) for entry in poc_service.list_sample_inputs(poc)]
    service = run_transcription(db, session, poc, poc_service.run_input_files(poc))
    # Before the review decision is completed, which writes to the package itself.
    if payload and payload.version and payload.version != poc_service.package_version(poc):
        raise api_error(409, "package_moved_on", "the package has changed since it was shown")
    session_service.complete_review_decision(session)
    artifact_sync.close_for_test(db, session)
    telemetry.name_blueprint_version(session.active_version, telemetry.current_span())
    # Before the run is created: a change made while it starts then reads as a
    # change after the run, never as part of what it tested. So are the inputs.
    package = _approved_package_digest(poc)
    files = run_changes.files_of(poc)
    version = session.active_version
    try:
        runner = sandbox_runner.SandboxRunner()
        run_id = runner.create_run(
            str(session_id),
            user_id=session.user_id,
            transcription_server=own_server(service),
            **_run_monitoring(session),
        )
    except sandbox_runner.RunLimitError as exc:
        raise _busy(exc) from exc
    except sandbox_runner.SandboxNotConfiguredError as exc:
        # 503, not 500: the deployment is missing a piece. Which one is for the
        # operator, in the log under the trace id; the user hears it is unavailable.
        raise _sandbox_unavailable(exc) from exc

    # The agent hears about this run with the next chat message (run_context, #96).
    # The digest says which package the run tested, for Gate 3 (_check_gate_readiness);
    # the inputs, which material, for the PoC tab. The files are what the next
    # package is compared with (list_poc_changes); update_session commits them.
    run_changes.remember(db, session.id, files)
    # Another run may have been recorded while this one was being created.
    session_service.lock_fresh(db, session)
    started = [*(session.session_metadata.get(session_service.STARTED_RUNS_KEY) or []), run_id]
    started = started[-session_service.MAX_STARTED_RUNS :]
    versions = session.session_metadata.get(session_service.RUN_VERSIONS_KEY) or {}
    versions = {**versions, run_id: version}
    session_service.update_session(
        db,
        session,
        SessionUpdate(
            metadata={
                "latest_run": run_id,
                session_service.STARTED_RUNS_KEY: started,
                session_service.RUN_VERSIONS_KEY: {
                    run: versions[run] for run in started if run in versions
                },
                session_service.RUN_PACKAGE_KEY: package,
                session_service.RUN_INPUTS_KEY: inputs,
            }
        ),
    )
    name_transcription(run_id, service)
    # The inputs as recorded, for the PoC tab: it may not have read the list yet.
    return {"run_id": run_id, "session_id": str(session_id), "phase": "pending", "inputs": inputs}


class TranscriptionChoice(BaseModel):
    service: str = Field(min_length=1, max_length=20)


@router.get("/{session_id}/transcription")
def get_transcription(session_id: uuid.UUID, db: Session = Depends(get_db)) -> dict:
    """The transcription services this session's runs may use, and the one they use."""
    from wizard_api.services import transcription

    session = session_service.get_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    return transcription.session_view(db, session, _poc_dir(session.output_dir))


@router.put("/{session_id}/transcription")
def choose_transcription(
    session_id: uuid.UUID, payload: TranscriptionChoice, db: Session = Depends(get_db)
) -> dict:
    """The user's choice for this session's runs, its cases included."""
    from wizard_api.services import transcription

    session = session_service.get_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    poc = _poc_dir(session.output_dir)
    view = transcription.session_view(db, session, poc)
    service = next((s for s in view["services"] if s["id"] == payload.service), None)
    if service is None or service["reason"] is not None:
        raise api_error(
            409, "transcription_not_allowed", "this solution cannot use that transcription service"
        )
    session_service.update_session(
        db, session, SessionUpdate(metadata={transcription.CHOICE_KEY: service["id"]})
    )
    return transcription.session_view(db, session, poc)


@router.post("/{session_id}/poc/check", status_code=201)
@telemetry.sandbox_start_span("check")
def create_poc_check(session_id: uuid.UUID, db: Session = Depends(get_db)) -> dict:
    """Start a preflight of this session's package in the sandbox (#252).

    It imports what the entrypoint imports, builds each stage's model config and
    loads the approved schema, all in the runner image, and calls no model. So it
    needs no input and no approved gate, and a pass is never recorded as the
    successful run that opens the deployable download. Follow it on the run
    stream like any other run.
    """
    from wizard_api.services import poc_service, sandbox_runner

    session = session_service.get_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    telemetry.name_blueprint_version(session.active_version, telemetry.current_span())
    poc = _poc_dir(session.output_dir)
    if not poc or not os.path.isdir(poc):
        raise HTTPException(status_code=409, detail="no PoC package to check yet")
    problems = poc_service.package_problems(poc)
    if problems:
        raise HTTPException(
            status_code=409,
            detail={
                "error": "poc_package_incomplete",
                "problems": problems,
                "message": "the package is not complete: " + "; ".join(problems),
            },
        )
    version = poc_service.package_version(poc)
    try:
        # A page load asks again for the package it already checked: answer
        # with that preflight while it is going or has passed. A preflight of an
        # older version of this session's package is stopped first.
        started = sandbox_runner.SandboxRunner().start_check(
            str(session_id), version, user_id=session.user_id
        )
    except sandbox_runner.RunLimitError as exc:
        raise _busy(exc) from exc
    except sandbox_runner.SandboxNotConfiguredError as exc:
        raise _sandbox_unavailable(exc) from exc
    answer = {
        "run_id": started["run_id"],
        "session_id": str(session_id),
        "phase": started["phase"],
        "version": version,
    }
    if started["reused"]:
        answer["reused"] = True
    return answer


@router.get("/{session_id}/runs/{run_id}")
def get_poc_run(session_id: uuid.UUID, run_id: str, db: Session = Depends(get_db)) -> dict:
    """Where the run got to, for a client that is not following the stream."""
    from wizard_api.services import sandbox_runner

    session = session_service.get_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    try:
        status = sandbox_runner.SandboxRunner().status(run_id, session_id=str(session_id))
    except sandbox_runner.SandboxNotConfiguredError as exc:
        raise _sandbox_unavailable(exc) from exc
    except sandbox_runner.RunNotFoundError as exc:
        # The Job is reaped an hour after the run; the copy saved when it ended
        # still says how it went, so a reloaded PoC tab can show it.
        summary = _saved_run(session, run_id)
        if summary is None:
            raise HTTPException(status_code=404, detail="run not found") from exc
        return {
            "run_id": run_id,
            "phase": summary.get("phase", "unknown"),
            "exit_code": summary.get("exit_code"),
            "message": summary.get("failure_reason"),
            "reason": summary.get("failure_reason"),
            "finished": True,
            **_nothing_processed(summary),
        }
    # A finished run is saved with the failure reason read from its log, which
    # says more than the Job's own message ("BackoffLimitExceeded").
    summary = _saved_run(session, run_id) if status.finished else None
    unprocessed = _nothing_processed(summary)
    return {
        "run_id": status.run_id,
        # The Job of a run that processed none of its inputs still says succeeded.
        "phase": "failed" if unprocessed else status.phase,
        "exit_code": status.exit_code,
        "message": public_run_message(status),
        "reason": (summary or {}).get("failure_reason"),
        "finished": status.finished,
        **unprocessed,
    }


def _nothing_processed(summary: dict[str, Any] | None) -> dict[str, int]:
    """How many inputs a saved run had, for one that processed none of them; else nothing."""
    given = (summary or {}).get("nothing_processed")
    return {"nothing_processed": given} if given else {}


@router.get("/{session_id}/runs/{run_id}/output")
def get_poc_run_output(session_id: uuid.UUID, run_id: str, db: Session = Depends(get_db)) -> dict:
    """What the run wrote to ``output/``, read from its log, for the PoC tab.

    The run prints each top-level json/txt/md file of ``output/`` between the
    output markers (sandbox-job.yaml). The tab showed only the raw log, with
    the result somewhere in it; this is the same reading a case gets
    (``case_service.parse_run_output``): the record, the grounding check, the
    transcript and the document, plus every file as printed. A run that wrote
    nothing, or has not finished, answers with no files. ``warnings`` lists what
    looks wrong in the record (``case_service.output_warnings``).
    """
    from wizard_api.routers.cases import output_spec
    from wizard_api.services import case_service, sandbox_runner

    session = session_service.get_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    spec = output_spec(db, session) if session.output_dir else None
    try:
        runner = sandbox_runner.SandboxRunner()
        runner.check_run_of_session(run_id, str(session_id))
        log = runner.read_log(run_id)
    except sandbox_runner.SandboxNotConfiguredError as exc:
        raise _sandbox_unavailable(exc) from exc
    except sandbox_runner.RunNotFoundError as exc:
        # Reaped Job: read the output files saved when the run ended.
        kept = _saved_run_output(session, run_id)
        if kept is None:
            raise HTTPException(status_code=404, detail="run not found") from exc
        log = ""
        files, downloads = kept
        skipped = (_saved_run(session, run_id) or {}).get("skipped") or []
    else:
        files = case_service.output_files(log, run_id)
        downloads, skipped = case_service.output_downloads(log, run_id)
    result = case_service.parse_run_output(log, spec, run_id=run_id, files=files)
    return {
        "run_id": run_id,
        # What looks wrong in the result (an empty record, an answer that says it
        # got no input). The run's phase stays what it was: these inform.
        "warnings": case_service.output_warnings(result, spec),
        "record": result["record"],
        "record_files": result["record_files"],
        "validation": result["validation"],
        "transcript": result["transcript"],
        "document": result["document"],
        "files": [{"name": name, "body": body.strip()} for name, body in sorted(files.items())],
        # Every file of output/ as the run wrote it, a PDF included, for download.
        "downloads": [
            {"name": name, "size": len(data)} for name, data in sorted(downloads.items())
        ],
        "skipped": skipped,
    }


@router.get("/{session_id}/runs/{run_id}/files/{name}")
def download_poc_run_file(
    session_id: uuid.UUID, run_id: str, name: str, db: Session = Depends(get_db)
) -> Response:
    """One file the run wrote to ``output/``, as it wrote it.

    The run's output lives in an emptyDir that goes with its pod; the run prints
    each file base64 into its log (sandbox-job.yaml), and this decodes it. The
    tester could not get the PDF a PoC produced: the log said it was saved under
    ``/workspace/poc/output/``, which nobody outside the sandbox can reach
    (customer test feedback, October 2026).
    """
    import mimetypes

    from wizard_api.services import ai_marking, case_service, sandbox_runner

    session = session_service.get_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    try:
        runner = sandbox_runner.SandboxRunner()
        runner.check_run_of_session(run_id, str(session_id))
        log = runner.read_log(run_id)
    except sandbox_runner.SandboxNotConfiguredError as exc:
        raise _sandbox_unavailable(exc) from exc
    except sandbox_runner.RunNotFoundError as exc:
        kept = _saved_run_output(session, run_id)
        if kept is None:
            raise HTTPException(status_code=404, detail="run not found") from exc
        downloads = kept[1]
    else:
        downloads, _ = case_service.output_downloads(log, run_id)
    data = downloads.get(name)
    if data is None:
        raise HTTPException(status_code=404, detail="file not found")
    media_type = mimetypes.guess_type(name)[0] or "application/octet-stream"
    return Response(
        content=data,
        media_type=media_type,
        headers={"Content-Disposition": _attachment(name), **ai_marking.headers()},
    )


def _attachment(name: str) -> str:
    from urllib.parse import quote

    ascii_name = name.encode("ascii", "ignore").decode() or "output"
    ascii_name = ascii_name.replace('"', "").replace("\\", "")
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name)}"


def _saved_run(session: Any, run_id: str) -> dict[str, Any] | None:
    """The summary run_context saved for this session's run, or None."""
    from wizard_api.services import run_context

    if not session.output_dir:
        return None
    try:
        return run_context.saved(session.output_dir, run_id)
    except ValueError:  # not a run id
        return None


def _saved_run_output(session: Any, run_id: str) -> tuple[dict[str, str], dict[str, bytes]] | None:
    """The output files run_context saved for this session's run, or None."""
    from wizard_api.services import run_context

    if not session.output_dir:
        return None
    try:
        return run_context.saved_output(session.output_dir, run_id)
    except ValueError:
        return None


def _count_provider_block(run_id: str, kind: str | None, phase: str, lines: Iterable[str]) -> None:
    """Count a PoC run that failed because the model provider blocked a call.

    Only a failed run of the package is read (a preflight calls no model; case
    runs settle in routers/cases.py), and only its exception and ``ERROR:``
    lines from before its output markers, once per run.
    """
    if phase != "failed" or kind not in (None, "run"):
        return
    try:
        ops_metrics.provider_block_of_run(run_id, "poc_run", list(lines))
    except Exception:  # noqa: BLE001 - a metric never breaks the run's result
        logger.warning("could not read a run's log for a provider block", exc_info=True)


def _provider_refused(lines: Iterable[str]) -> bool:
    """Whether a failed run's error lines name a provider's content block."""
    try:
        return ops_metrics.provider_block_in("\n".join(lines)) is not None
    except Exception:  # noqa: BLE001 - the flag never breaks the run's result
        logger.warning("could not read a run's log for a provider block", exc_info=True)
        return False


@router.get("/{session_id}/runs/{run_id}/stream")
async def stream_poc_run(
    session_id: uuid.UUID, run_id: str, db: Session = Depends(get_db)
) -> StreamingResponse:
    """Follow one run's output live, in the UI's own SSE contract (#92).

        data: {"log": "<line>"}      (repeated, as the run produces them)
        data: {"heartbeat": true}    (keep-alive during silent steps)
        data: {"done": true, "phase": "succeeded"}
        data: {"error": true, "message": "..."}

    A PoC can be quiet for minutes — a model call produces nothing until it
    answers — so the heartbeat is what keeps the connection from being dropped
    by a proxy in between.
    """
    from wizard_api.services import agent_service, case_service, sandbox_runner, transcription_relay

    session = session_service.get_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")

    # Before the stream opens: a run the session did not start is a 404, not an
    # event on a 200 stream, and nothing of it is read or recorded (B3, #143).
    try:
        await asyncio.to_thread(
            sandbox_runner.SandboxRunner().check_run_of_session, run_id, str(session_id)
        )
    except sandbox_runner.RunNotFoundError as exc:
        raise HTTPException(status_code=404, detail="run not found") from exc
    except sandbox_runner.SandboxNotConfiguredError:
        pass  # gen() reports it in the stream's own contract

    async def gen():
        try:
            runner = sandbox_runner.SandboxRunner()
        except sandbox_runner.SandboxNotConfiguredError as exc:
            log_cause("sandbox_unavailable", exc)
            yield agent_service.sse(
                stream_error("sandbox_unavailable", "The sandbox is not available right now.")
            )
            return

        queue: asyncio.Queue = asyncio.Queue()
        # The log's tail, for the reason a failed run gives in its last lines.
        tail: collections.deque[str] = collections.deque(maxlen=400)
        # Its error lines before the output markers, which a long output after
        # them would push out of the tail (a provider block, _count_provider_block).
        errors: collections.deque[str] = collections.deque(maxlen=50)
        in_output = False
        # What it says it skipped, and its last INPUTS: and REVIEW APPLIED: lines, kept
        # apart from those: they say whether it processed any of its inputs.
        skips: collections.deque[str] = collections.deque(maxlen=50)
        verdict: dict[str, str] = {}

        def pump() -> None:
            nonlocal in_output
            told = transcription_relay.notes(run_id)
            if "service" in told:
                queue.put_nowait(("log", f"Transcription service: {told['service']}"))
            try:
                for line in runner.stream_logs(run_id):
                    tail.append(line)
                    if line.startswith(case_service.OUTPUT_BEGIN):
                        in_output = True
                    elif not in_output and case_service.is_failure_line(line):
                        errors.append(line.strip())
                    if not in_output and line.startswith("SKIPPED "):
                        skips.append(line.rstrip())
                    elif not in_output and line.startswith(("INPUTS:", "REVIEW APPLIED:")):
                        verdict[line.split(":", 1)[0]] = line.rstrip()
                    queue.put_nowait(("log", line))
            except Exception as exc:  # noqa: BLE001 - reported to the client below
                queue.put_nowait(("error", exc))
            finally:
                if failed := transcription_relay.notes(run_id).get("failed"):
                    line = f"ERROR: {failed}"
                    tail.append(line)
                    queue.put_nowait(("log", line))
                queue.put_nowait(("eof", None))

        task = asyncio.create_task(asyncio.to_thread(pump))
        try:
            status = None
            not_started = False
            while True:
                try:
                    kind, payload = await asyncio.wait_for(queue.get(), timeout=20)
                except TimeoutError:
                    yield agent_service.sse({"heartbeat": True})
                    continue
                if kind == "log":
                    yield agent_service.sse({"log": payload})
                elif kind == "error":
                    # The log stream broke, not necessarily the run. A Job that
                    # has already settled is reported (and recorded) by its own
                    # phase; only a run still going is an interruption (#228).
                    # The watch's own error (a Kubernetes API message) is for the
                    # log; the person hears that the run was interrupted, or that
                    # it never started, which is no fault of the package.
                    not_started = isinstance(payload, sandbox_runner.RunNotStartedError)
                    code = "run_not_started" if not_started else "run_stream_interrupted"
                    log_cause(code, payload)
                    status = await asyncio.to_thread(_settled_status, runner, run_id)
                    if status is None:
                        yield agent_service.sse(
                            stream_error(
                                code,
                                sandbox_runner.RUN_NOT_STARTED
                                if not_started
                                else "Following the run was interrupted.",
                            )
                        )
                        return
                    break
                else:
                    break
            if status is None:
                status = await asyncio.to_thread(runner.final_status, run_id)
            kind = await asyncio.to_thread(runner.run_kind, run_id)
            # A run of the package that processed none of its inputs exits 0 and
            # tested nothing: it is told, counted and kept as a failed one.
            inputs = [*skips, *verdict.values()]
            unprocessed = (
                case_service.inputs_not_processed("\n".join(inputs))
                if status.phase == "succeeded" and kind is None
                else 0
            )
            phase = "failed" if unprocessed else status.phase
            why_failed = (
                case_service.nothing_processed_message(unprocessed, "\n".join(inputs))
                if unprocessed
                else sandbox_runner.RUN_NOT_STARTED
                if not_started and phase == "failed"
                else None
            )
            saved = False
            if status.finished and kind is None and session.output_dir:
                # For the same reason the run's log and files are saved for the
                # agent now, not when the user next writes in the chat (#96).
                # With what looks wrong in its output, read against the output spec.
                spec = await asyncio.to_thread(_run_output_spec, session_id)
                saved = await asyncio.to_thread(
                    _save_run_for_agent, runner, session.output_dir, run_id, status, spec
                )
                if saved:
                    await asyncio.to_thread(
                        aiops_files.sent_safely, aiops_files.record_run, session, run_id, spec
                    )
                if saved and not unprocessed and phase == "succeeded":
                    # The stream can break before the INPUTS: line; the saved run
                    # was read from the whole log.
                    kept = await asyncio.to_thread(_saved_run, session, run_id) or {}
                    unprocessed = kept.get("nothing_processed") or 0
                    if unprocessed:
                        phase, why_failed = "failed", kept.get("failure_reason")
                elif not saved and phase == "succeeded":
                    # How many items it left for a person to decide is kept with the
                    # saved run; without it Gate 3 would open as if none waited.
                    phase, why_failed = "failed", RUN_NOT_SAVED
            # Counted once the saved run has had its say: it can still turn out failed.
            with telemetry.tracer.start_as_current_span("wizard.sandbox.result") as span:
                span.set_attributes(
                    {
                        "gaik.session.id": str(session_id),
                        "gaik.sandbox.run_id": telemetry.run_ref(run_id),
                        "gaik.sandbox.kind": kind or "run",
                        "gaik.sandbox.phase": phase,
                    }
                )
                if status.exit_code is not None:
                    span.set_attribute("gaik.sandbox.exit_code", status.exit_code)
                if phase != "succeeded":
                    span.set_status(telemetry.Status(telemetry.StatusCode.ERROR))
            ops_metrics.sandbox_runs.add(1, {"kind": kind or "run", "phase": phase})
            # What a run skipped its inputs for is told on their SKIPPED lines.
            said = [*errors, *inputs] if unprocessed else errors
            _count_provider_block(run_id, kind, phase, said)
            # Only a run of the package itself: a preflight calls no model, and a
            # case run ran on one case's inputs, so neither proves the package.
            if phase == "succeeded" and kind is None:
                # Recorded rather than re-queried later: a finished Job is
                # reaped an hour after it ends (ttlSecondsAfterFinished), and
                # the deployable download must still know the run happened.
                # After the save above: Gate 3 reads from the saved run how many
                # items wait for a decision (session_service.review_waiting), and
                # a run recorded first had none for that moment.
                await asyncio.to_thread(_record_successful_run, session_id, run_id)
            if status.finished and kind == sandbox_runner.CHECK_KIND and session.output_dir:
                saved = await asyncio.to_thread(
                    _save_check_for_agent, runner, session.output_dir, run_id, status
                )
            if status.finished and kind != sandbox_runner.CHECK_KIND:
                await asyncio.to_thread(_note_relay, runner, run_id)
            if saved:
                # The session now holds the result; the Job's log, which every
                # user of the project can read, has nothing left to give.
                await asyncio.to_thread(_remove_run_quietly, runner, run_id)
            public = public_run_message(status)
            done: dict[str, Any] = {"done": True, "phase": phase, "message": public}
            if unprocessed:
                done["reason"] = why_failed
                done["nothing_processed"] = unprocessed
            elif why_failed:
                done["reason"] = why_failed
            elif phase != "succeeded":
                # The reason in the run's own words, so the tab need not send the
                # person into the traceback; the Job's message names no cause.
                done["reason"] = case_service.run_failure_message(
                    phase, "\n".join(tail), public, run_id
                )
            if (
                phase == "failed"
                and why_failed != RUN_NOT_SAVED
                and kind in (None, "run")
                and _provider_refused(said)
            ):
                # The model provider's content rules stopped a call: the
                # package did not crash, and trying again with the same
                # input fails the same way, so the tab says so plainly.
                done["provider_refused"] = True
            yield agent_service.sse(done)
        finally:
            task.cancel()

    return StreamingResponse(
        gen(), media_type="text/event-stream", headers=agent_service.sse_headers()
    )


# ---------------------------------------------------------------------------
# Sample input for a sandbox run (#95)
# ---------------------------------------------------------------------------


@router.post("/{session_id}/poc/input", status_code=201)
async def upload_poc_input(
    session_id: uuid.UUID,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    requester: str | None = Depends(requesting_user),
) -> dict:
    """Add one sample input file to this session's PoC package.

    It lands in ``poc/sample_input/``, which the zip endpoint already serves and
    the Job's init container already unpacks — so the run reads it at
    ``/workspace/poc/sample_input`` with no change to the manifest. Regenerating
    the package keeps it.

    Only that directory: the package root holds ``run_poc.py``, the file the Job
    executes, and an upload must never be able to become it.
    """
    from wizard_api.services import (
        case_service,
        content_safety,
        input_content,
        malware_scan,
        poc_service,
        upload_refusals,
    )
    from wizard_api.services.artifact_sync import read_draft_blueprint

    session = session_service.get_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    caller = audit.from_request(requester)
    with audit.refusals(audit.POC_INPUT_STORED, session, caller):
        poc = _poc_dir(session.output_dir)
        if not poc or not os.path.isdir(poc):
            raise HTTPException(status_code=409, detail="generate the PoC package first")

        try:
            data = await poc_service.read_upload(file)
            # Same check as a case input: what the file is, from its bytes, and
            # only the types the session's input contract asks for.
            allowed = input_content.allowed_kinds(read_draft_blueprint(session.output_dir))
            uploaded = data
            async with upload_refusals.connection_given_back(db, session):
                kind = await input_content.check_in_pool(file.filename or "", data, allowed)
                # Then the malware check; a file it reports, or one it could not
                # check, is never written.
                await malware_scan.check_upload(data)
                # An image is stored without the text its file carries besides the
                # pixels, so neither the agent nor the PoC's model reads that text.
                # Before the limits below, so they count the bytes that are stored.
                data, removed = await input_content.without_image_metadata_in_pool(kind, data)
            # Then what the file shows or says: a file the terms of use do not
            # allow, or one that could not be checked, is never written; its
            # refusal is recorded, so the person can ask for a review.
            checked = await upload_refusals.check(db, session, kind, uploaded, data)
            # Within the limits a case's input has, and counted with the cases'. Off the
            # event loop: it waits for the session's input lock and writes the file.
            name = await asyncio.to_thread(
                case_service.save_sample_input, session.output_dir, poc, file.filename or "", data
            )
            if checked:
                # A case may take this file from the PoC inputs later: it is not
                # checked again while it is the same file (routers/cases.py).
                await upload_refusals.in_database(
                    db, session_service.record_checked_poc_input, session, name, data
                )
        # Both name the user's own file and the limit it broke.
        except poc_service.InputTooLargeError as exc:
            raise api_error(413, "input_too_large", str(exc)) from exc
        except input_content.UnsupportedInputError as exc:
            raise api_error(415, "input_type_not_accepted", str(exc)) from exc
        except content_safety.RefusedContentError as exc:
            raise upload_refusals.refused_answer(exc) from exc
        except (malware_scan.UnsafeInputError, input_content.UnsafeContentError) as exc:
            raise api_error(422, "input_unsafe", str(exc)) from exc
        except malware_scan.ScannerUnavailableError as exc:
            raise content_safety.unavailable_answer(exc) from exc
        except poc_service.InputRejectedError as exc:
            raise api_error(422, "input_rejected", str(exc), reason=exc.reason) from exc

    audit.input_stored(audit.POC_INPUT_STORED, session, caller, kind=kind, size=len(data))
    # Off the event loop: it hashes the file and reads it as text.
    await asyncio.to_thread(
        aiops_files.sent_safely, aiops_files.record_file, session, "input", name, data
    )
    return {
        "name": name,
        "bytes": len(data),
        "path": f"sample_input/{name}",
        "uploaded": True,
        "metadata_removed": list(removed),
        # Advice for the person who added the file, never a refusal.
        "personal_data": await personal_data.report_in_pool(db, kind, data, name),
    }


@router.post("/{session_id}/upload-refusals/{reference}/appeal", status_code=201)
async def appeal_upload_refusal(
    session_id: uuid.UUID,
    reference: str,
    file: UploadFile = File(...),
    # Twice the stored limit: a form sends each line break as CRLF, and the
    # note is measured once they are LF (below).
    note: str = Form(default="", max_length=2000),
    db: Session = Depends(get_db),
) -> dict:
    """Ask a person to review an upload the content check refused.

    ``reference`` is the one the refusal answered with, for this session. The
    file must be the one refused (the same SHA-256); it is kept for the reviewer
    outside every session folder, for at most 14 days (``upload_refusals``).
    One appeal per refusal, a few a day per user; a 503 ``review_full`` while
    the review folder is near its limit, and the refusal can be sent later."""
    from wizard_api.models.upload_refusal import MAX_APPEAL_NOTE_CHARS
    from wizard_api.services import malware_scan, poc_service, upload_refusals

    row = upload_refusals.find(db, reference, session_id)
    if row is None:
        raise HTTPException(status_code=404, detail="refusal not found")
    if len(note.replace("\r\n", "\n")) > MAX_APPEAL_NOTE_CHARS:
        raise api_error(
            422,
            "appeal_note_too_long",
            f"the note is longer than {MAX_APPEAL_NOTE_CHARS} characters",
        )
    try:
        data = await poc_service.read_upload(file)
        # Turned away before the scan when it would be anyway (taken already,
        # the day's limit, another file); checked again under the locks.
        await asyncio.to_thread(upload_refusals.precheck, db, row, data)
        # The same bytes were scanned when they were refused; scanned again, as
        # a reviewer will open the file.
        await malware_scan.check_upload(data)
        await asyncio.to_thread(upload_refusals.appeal, db, row, note, data)
    except poc_service.InputTooLargeError as exc:
        from wizard_api import ops_metrics

        ops_metrics.upload_appeals.add(1, {"outcome": "too_large"})
        raise api_error(413, "input_too_large", str(exc)) from exc
    except malware_scan.UnsafeInputError as exc:
        raise api_error(422, "input_unsafe", str(exc)) from exc
    except malware_scan.ScannerUnavailableError as exc:
        raise api_error(503, "scanner_unavailable", malware_scan.UNAVAILABLE_MESSAGE) from exc
    except upload_refusals.AppealError as exc:
        raise api_error(exc.status, exc.code, str(exc)) from exc
    except OSError as exc:
        raise internal_error(
            503, "review_unavailable", "the file cannot be sent for review right now", exc
        ) from exc
    return {
        "reference": str(row.id),
        "appealed": True,
        "kept_days": upload_refusals.QUARANTINE_DAYS,
    }


@router.get("/{session_id}/upload-refusals")
def list_upload_reviews(session_id: uuid.UUID, db: Session = Depends(get_db)) -> dict:
    """What became of the refused uploads this session's owner sent for a review."""
    from wizard_api.services import upload_refusals

    if session_service.get_session(db, session_id) is None:
        raise HTTPException(status_code=404, detail="session not found")
    return {
        "reviews": [
            {
                "reference": str(row.id),
                "kind": row.kind,
                "asked_at": row.appealed_at,
                "decision": row.decision,
                "file_kept": upload_refusals.quarantined_file(row) is not None,
            }
            for row in upload_refusals.reviews_of_session(db, session_id)
        ]
    }


class PocSampleInputRequest(BaseModel):
    kind: str | None = Field(default=None, max_length=64)
    slot_index: int | None = Field(default=None, ge=0, strict=True)


@router.get("/{session_id}/poc/input")
def list_poc_inputs(session_id: uuid.UUID, db: Session = Depends(get_db)) -> dict:
    from wizard_api.services import input_content, poc_service
    from wizard_api.services.artifact_sync import read_draft_blueprint

    session = session_service.get_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    draft = read_draft_blueprint(session.output_dir)
    accepted = input_content.accepted(input_content.allowed_kinds(draft))
    poc = _poc_dir(session.output_dir)
    if not poc or not os.path.isdir(poc):
        return {"files": [], "expected_inputs": [], "accepted_inputs": accepted}
    return {
        "files": poc_service.list_sample_inputs(poc),
        "expected_inputs": poc_service.expected_poc_inputs(poc, draft),
        "accepted_inputs": accepted,
    }


@router.post("/{session_id}/poc/input/sample", status_code=201)
def create_poc_sample_input(
    session_id: uuid.UUID,
    payload: PocSampleInputRequest | None = None,
    db: Session = Depends(get_db),
) -> dict:
    """Create a synthetic sample input file for a document/text/table slot."""
    from wizard_api.services import input_content, poc_service
    from wizard_api.services.artifact_sync import read_draft_blueprint

    session = session_service.get_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    poc = _poc_dir(session.output_dir)
    if not poc or not os.path.isdir(poc):
        raise HTTPException(status_code=409, detail="generate the PoC package first")
    draft = read_draft_blueprint(session.output_dir)
    try:
        created = poc_service.create_synthetic_sample(
            poc,
            draft,
            kind=payload.kind if payload else None,
            slot_index=payload.slot_index if payload else None,
        )
    except input_content.UnsupportedInputError as exc:
        raise api_error(415, "input_type_not_accepted", str(exc)) from exc
    except poc_service.InputRejectedError as exc:
        if exc.reason == "sample_not_supported":
            raise api_error(422, "sample_not_supported", str(exc)) from exc
        raise api_error(422, "input_rejected", str(exc), reason=exc.reason) from exc
    # The example is a test file like an uploaded one: a judge reads what the PoC was given.
    aiops_files.sent_safely(_record_sample, session, poc, created["name"])
    return created


def _record_sample(session: Any, poc: str, name: str) -> None:
    from wizard_api.services import poc_service

    with open(os.path.join(poc_service.sample_input_dir(poc), name), "rb") as fh:
        aiops_files.record_file(session, "input", name, fh.read())


@router.delete("/{session_id}/poc/input/{filename}", status_code=204)
def delete_poc_input(
    session_id: uuid.UUID, filename: str, db: Session = Depends(get_db)
) -> Response:
    from wizard_api.services import case_service, poc_service

    session = session_service.get_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    poc = _poc_dir(session.output_dir)
    if not poc or not os.path.isdir(poc):
        raise HTTPException(status_code=404, detail="no PoC package")
    try:
        # Under the session's input lock, as the upload is.
        removed = case_service.delete_sample_input(session.output_dir, poc, filename)
    except poc_service.InputRejectedError as exc:
        raise api_error(422, "input_rejected", str(exc)) from exc
    if not removed:
        raise HTTPException(status_code=404, detail="no such input file")
    return Response(status_code=204)


# ---------------------------------------------------------------------------
# Files attached to a chat message
# ---------------------------------------------------------------------------


@router.post("/{session_id}/attachments", status_code=201)
async def upload_chat_attachment(
    session_id: uuid.UUID,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
) -> dict:
    """Keep one file for the next chat message, which names it (``chat_attachments``).

    Checked as a case input is before it is written: the name, the type from its
    bytes (only the types the agent can read), the malware scan, an image's metadata
    and the content check. Nothing reaches the agent here; a message that names the file does.
    """
    from wizard_api.services import (
        content_safety,
        input_content,
        malware_scan,
        poc_service,
        upload_refusals,
    )

    session = session_service.get_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    if not session.output_dir:
        raise HTTPException(status_code=409, detail="the session has no folder yet")

    try:
        output_dir = session.output_dir
        await asyncio.to_thread(chat_attachments.check_room, output_dir)
        data = await poc_service.read_upload(file, chat_attachments.MAX_BYTES)
        uploaded = data
        async with upload_refusals.connection_given_back(db, session):
            kind = await input_content.check_in_pool(
                file.filename or "", data, chat_attachments.KINDS
            )
            # A file the scanner reports, or one it could not check, is never written.
            await malware_scan.check_upload(data)
            # The agent sees the picture, not the text its file carries besides it.
            data, removed = await input_content.without_image_metadata_in_pool(kind, data)
        await upload_refusals.check(db, session, kind, uploaded, data)
        name = await asyncio.to_thread(
            chat_attachments.save, session.output_dir, file.filename or "", data, kind
        )
    except poc_service.InputTooLargeError as exc:
        raise api_error(413, "input_too_large", str(exc)) from exc
    except input_content.UnsupportedInputError as exc:
        raise api_error(415, "input_type_not_accepted", str(exc)) from exc
    except content_safety.RefusedContentError as exc:
        raise upload_refusals.refused_answer(exc) from exc
    except (malware_scan.UnsafeInputError, input_content.UnsafeContentError) as exc:
        raise api_error(422, "input_unsafe", str(exc)) from exc
    except malware_scan.ScannerUnavailableError as exc:
        raise content_safety.unavailable_answer(exc) from exc
    except poc_service.InputRejectedError as exc:
        raise api_error(422, "input_rejected", str(exc), reason=exc.reason) from exc

    # Advice before the message is sent, never a refusal.
    said = await personal_data.report_in_pool(db, kind, data, name)
    chat_attachments.remember_personal_data(output_dir, name, said)
    return {
        "name": name,
        "bytes": len(data),
        "kind": kind,
        "metadata_removed": list(removed),
        "personal_data": said,
    }


def _attachments(output_dir: str | None, names: list[str]) -> list[chat_attachments.Attached]:
    """The files a message names, each one the session holds; 422 otherwise."""
    if not names:
        return []
    try:
        if not output_dir:
            raise chat_attachments.AttachmentNotFoundError(names[0])
        return chat_attachments.resolve(output_dir, names)
    except chat_attachments.AttachmentNotFoundError as exc:
        raise api_error(
            422,
            "attachment_not_found",
            "an attached file is no longer in this session; attach it again",
        ) from exc


def _sent_attachments(session: WizardSession) -> set[str]:
    """The attachments a message took: stored, or in the turn that runs."""
    turn = agent_service.running_turn(str(session.id))
    messages = (session.session_metadata or {}).get("messages") or []
    return chat_attachments.sent(messages, turn.attachments if turn is not None else ())


@router.get("/{session_id}/attachments")
async def list_chat_attachments(session_id: uuid.UUID, db: Session = Depends(get_db)) -> dict:
    """The attached files no message took yet: the next message's, after a reload."""
    from wizard_api.services import upload_refusals

    def drafts(db: Session) -> tuple[str, list[dict]]:
        session = session_service.get_session(db, session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="session not found")
        if not session.output_dir:
            return "", []
        return session.output_dir, chat_attachments.drafts(
            session.output_dir, _sent_attachments(session)
        )

    # Off the event loop, and the connection is given back before a file is read.
    output_dir, files = await upload_refusals.in_database(db, drafts)
    return {"files": await chat_attachments.with_personal_data(output_dir, files)}


class AttachmentRemoval(BaseModel):
    #: In the body, not the path: a request's path is logged, and a file's name
    #: can carry personal data.
    name: str = Field(min_length=1, max_length=255)


@router.delete("/{session_id}/attachments", status_code=204)
async def delete_chat_attachment(
    session_id: uuid.UUID, payload: AttachmentRemoval, db: Session = Depends(get_db)
) -> Response:
    """Remove an attached file that was not sent (the user took it off the message).

    A file a message took stays (409): the transcript names it, and a later file
    could otherwise be kept under its name. On the event loop and with no await,
    so a message's turn takes its files (``chat``) wholly before or after this;
    the removal waits on no upload (``chat_attachments.remove``).
    """
    session = session_service.get_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    if payload.name in _sent_attachments(session):
        raise api_error(409, "attachment_sent", "the file went with a message and stays with it")
    if not session.output_dir or not chat_attachments.remove(session.output_dir, payload.name):
        raise HTTPException(status_code=404, detail="no such attachment")
    return Response(status_code=204)


# ---------------------------------------------------------------------------
# Gate 3 refinement (#96)
# ---------------------------------------------------------------------------


@router.post("/{session_id}/runs/{run_id}/feedback", status_code=201)
def submit_run_feedback(
    session_id: uuid.UUID,
    run_id: str,
    payload: dict,
    db: Session = Depends(get_db),
) -> dict:
    """Record what was wrong with a run, and what kind of change it calls for.

    The classification comes from the agent, which has V1's table and the
    conversation; this records it and reports the rule that follows from it, so
    the user is told what will happen before it happens.
    """
    from wizard_api.services import blueprint_service, refinement

    session = session_service.get_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")

    try:
        recorded = refinement.classify(
            payload.get("feedback", ""), payload.get("classification", "")
        )
    except refinement.RefinementRejectedError as exc:
        raise api_error(422, "refinement_rejected", str(exc)) from exc

    active = blueprint_service.get_active_version(db, session)
    version = active.version if active else 0

    # Kept on the session so the loop leaves a trail: what was asked for, after
    # which run, and against which blueprint version.
    session_service.lock_fresh(db, session)
    history = list(session.session_metadata.get("refinements") or [])
    history.append(
        {
            "run_id": run_id,
            "classification": recorded.classification,
            "feedback": recorded.feedback,
            "blueprint_version": version,
        }
    )
    session_service.update_session(
        db, session, SessionUpdate(metadata={"refinements": history[-50:]})
    )

    return {
        "run_id": run_id,
        "classification": recorded.classification,
        "rule": recorded.rule,
        "requires_blueprint_change": recorded.requires_blueprint_change,
        "blueprint_version": version,
    }


@router.get("/{session_id}/refinements")
def list_refinements(session_id: uuid.UUID, db: Session = Depends(get_db)) -> dict:
    session = session_service.get_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    return {"refinements": list(session.session_metadata.get("refinements") or [])}


# ---------------------------------------------------------------------------
# Run rating (M4): a thumbs up or down on a test run's result
# ---------------------------------------------------------------------------


class RunRatingRequest(BaseModel):
    rating: Literal["up", "down"]
    comment: str | None = Field(default=None, max_length=run_rating.COMMENT_MAX_CHARS)


@router.post("/{session_id}/runs/{run_id}/rating", status_code=201)
def rate_run(
    session_id: uuid.UUID,
    run_id: str,
    payload: RunRatingRequest,
    db: Session = Depends(get_db),
) -> dict:
    """Keep the user's thumbs up or down on a test run's result, with their comment.

    Only for a session whose user allowed storing (``aiops_recording`` is
    ``stored``): any other session is never asked, and a rating is refused.
    Rated for the blueprint version the run was started on. The comment is never logged.
    """
    session = session_service.get_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    if session.aiops_recording != RECORDING_STORED:
        raise api_error(
            409, "rating_not_asked", "this session does not store ratings of its test runs"
        )
    if _saved_run(session, run_id) is None:
        raise HTTPException(status_code=404, detail="run not found")
    # Per owner: the session's user, checked against X-Wizard-User-Id above.
    owner = str(session.user_id)
    try:
        run_rating.check_rate(owner)
    except run_rating.RatingRateLimitError as exc:
        raise api_error(
            429,
            "rating_rate_limited",
            str(exc),
            headers={"Retry-After": str(exc.retry_after_s)},
        ) from exc

    entry = run_rating.store(
        db,
        session,
        run_id=run_id,
        rating=payload.rating,
        comment=payload.comment,
        blueprint_version=session_service.version_of_run(session, run_id),
    )
    run_rating.count_rating(owner)
    run_rating.record_span(session, entry)
    return entry


@router.delete("/{session_id}/runs/{run_id}/rating", status_code=204)
def remove_run_rating(
    session_id: uuid.UUID, run_id: str, db: Session = Depends(get_db)
) -> Response:
    """Take back the user's rating of a test run. A run with no rating stays so.

    Refused like a rating for a session that does not store its data, and counted in
    the same per-user limit."""
    session = session_service.get_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    if session.aiops_recording != RECORDING_STORED:
        raise api_error(
            409, "rating_not_asked", "this session does not store ratings of its test runs"
        )
    owner = str(session.user_id)
    try:
        run_rating.check_rate(owner)
    except run_rating.RatingRateLimitError as exc:
        raise api_error(
            429,
            "rating_rate_limited",
            str(exc),
            headers={"Retry-After": str(exc.retry_after_s)},
        ) from exc
    gone = run_rating.remove(db, session, run_id=run_id)
    if gone is not None:
        run_rating.count_rating(owner)
        run_rating.record_span(session, run_rating.removed_entry(gone))
    return Response(status_code=204)


@router.get("/{session_id}/ratings")
def list_ratings(session_id: uuid.UUID, db: Session = Depends(get_db)) -> list[dict]:
    """The session's run ratings, oldest first."""
    session = session_service.get_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    return run_rating.ratings(session)


def _package_bpmn(db: Session, session: Any) -> tuple[str | None, dict[str, Any]]:
    """The deployable package's BPMN diagram, and what it was drawn from.

    Drawn from the session's blueprint as the package is taken, as ``GET /bpmn``
    draws it: ``ui_view/workflow.bpmn`` is rewritten only on a chat turn, so
    after a save in the Blueprint form or the diagram it shows the version
    before. Where the blueprint cannot be drawn, the diagram the session kept
    (``poc_service.stored_bpmn``), marked as a model's work like a drawn one.
    """
    from wizard_api.services import ai_marking, bpmn_service, poc_service

    try:
        xml = bpmn_service.generate_bpmn_xml(
            session_service.session_detail(db, session).blueprint.model_dump(),
            session_id=str(session.id),
            agent_draft=artifact_sync.read_draft_blueprint(session.output_dir),
            extra_lane_ids=artifact_sync.user_lanes(session.session_metadata),
            model=ai_marking.model(session),
        )
        return xml, {"made_from": "blueprint", "blueprint_version": session.active_version}
    except Exception:  # noqa: BLE001 - the package goes out with the diagram the session kept
        logger.warning("The package's diagram could not be drawn from the blueprint", exc_info=True)
    stored = poc_service.stored_bpmn(session.output_dir)
    if stored is None:
        return None, {}
    path, source = stored
    with open(path, encoding="utf-8", errors="replace") as fh:
        return ai_marking.mark_xml(fh.read(), ai_marking.model(session)), {"made_from": source}


def _solution_made_from(
    diagram: str | None, diagram_source: dict[str, Any], solution: list[tuple[str, str]]
) -> dict[str, dict[str, Any]]:
    """What each file beside ``poc/`` was made from, for the package's AI marker."""
    # The blueprint file, the Mermaid diagram and the documents are the agent's;
    # a save in the workspace since its draft was adopted is in the BPMN only.
    made_from: dict[str, dict[str, Any]] = {}
    if diagram is not None:
        from wizard_api.services import poc_service

        made_from[poc_service.SOLUTION_BPMN_NAME] = diagram_source
    made_from.update({name: {"made_from": "agent_draft"} for name, _ in solution})
    return made_from


def _solution_marker_json(db: Session, session: Any, made_from: dict[str, dict[str, Any]]) -> str:
    """The AI marker at the root of the deployable package (``AI-GENERATED.json``)."""
    from wizard_api.services import ai_marking

    return ai_marking.marker_json(
        session,
        "solution-files-deployable",
        agent_draft_matches_blueprint=not artifact_sync.user_changed_blueprint(db, session),
        files=made_from,
    )


@router.get("/{session_id}/solution/file")
def read_solution_file(
    session_id: uuid.UUID,
    path: str = _POC_FILE_PATH,
    db: Session = Depends(get_db),
) -> Response:
    """One file the deployable package carries beside ``poc/``, as text, read only.

    For the PoC tab's file list, which shows the package as it is handed over:
    the documents, the AI Act screening, the blueprint and the diagrams, and the
    AI marker at the root. ``path`` is the file's name in the package
    (``docs/user_guide.md``). Only the names the package carries are served
    (``poc_service.read_solution_file``); the BPMN diagram and the marker are
    given as the download draws them. Nothing here is saved: a change to these
    files goes through the wizard.
    """
    from wizard_api.services import ai_marking, poc_service

    session = session_service.get_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    try:
        if path in (poc_service.SOLUTION_BPMN_NAME, ai_marking.MARKER_FILE):
            diagram, diagram_source = _package_bpmn(db, session)
            if path == poc_service.SOLUTION_BPMN_NAME:
                if diagram is None:
                    raise poc_service.PackageFileError(404, "not_found", "file not found")
                data = diagram.encode()
            else:
                solution = poc_service.solution_files(session.output_dir)
                made_from = _solution_made_from(diagram, diagram_source, solution)
                data = _solution_marker_json(db, session, made_from).encode()
            answer = poc_service.solution_file_answer(path, data)
        else:
            answer = poc_service.read_solution_file(session.output_dir, path)
    except poc_service.PackageFileError as exc:
        raise _package_file_error(exc) from exc
    return JSONResponse(answer, headers={"Cache-Control": "no-store"})


@router.get("/{session_id}/poc/deployable")
def download_deployable_poc(
    session_id: uuid.UUID,
    include_frontend: bool = Query(
        False,
        description=(
            "Include an opt-in Next.js App Router starter under frontend/ wired to "
            "poc/app.py so a coding agent or developer can tailor the UI to this use case."
        ),
    ),
    db: Session = Depends(get_db),
) -> Response:
    """The package as someone else receives it, after a run has proved it (#143).

    Two things separate this from the development zip. It is gated on a run that
    actually succeeded — handing over a package nobody has seen work is the
    thing the whole sandbox step exists to prevent — and it leaves behind what
    belongs to developing it: the sample input, the previous run's output, and
    the __pycache__ a package review found being shipped.

    Beside ``poc/`` it carries what says what the solution is: the blueprint,
    the workflow diagrams and the documentation, as far as the session has them
    (``poc_service.solution_files``). Someone who receives only the code cannot
    tell which model, components and review steps were decided, or why. The
    BPMN diagram is drawn from the session's blueprint as the package is taken
    (``_package_bpmn``), and ``AI-GENERATED.json`` at the root says what each of
    these files was made from: the draft and the blueprint can have parted.
    """
    from wizard_api.services import ai_marking, poc_service

    session = session_service.get_session(db, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")

    run_id = session.session_metadata.get("last_successful_run")
    if not run_id:
        raise HTTPException(
            status_code=409,
            detail={
                "error": "no_successful_run",
                "message": "run the PoC in the sandbox successfully before taking the package",
            },
        )

    poc = _poc_dir(session.output_dir)
    if not poc or not os.path.isdir(poc):
        raise HTTPException(status_code=404, detail="no PoC generated yet")
    # The run that passed must have tested the package as it is now, the way
    # Gate 3 asks (``_successful_run_is_of_another_package``). The download was
    # gated on a run having succeeded at all: after it the agent, or the user
    # in the PoC tab's editor, could change run_poc.py and the changed package
    # was still handed over as the tested one. Only a change to a README, which
    # the digest leaves out, leaves the download open.
    #
    # Until Gate 3 is approved. From then on the approval is what holds the
    # package: a change to it reopens the gate and takes the run away
    # (``_reopen_if_approved_content_changed``, after every chat turn and every
    # save in the editor), and a run recorded under an older digest scheme
    # (the scheme is kept with the approval, not with the run) does not lock an
    # approved session's download. The package is then compared with the
    # approval's own record here too, read only: should that comparison have
    # failed after an edit, the edit is still not handed over.
    gate_3_approved = session.gate_statuses.get("gate_3") == "approved"
    if (
        _approved_package_changed(session, poc)
        if gate_3_approved
        else _successful_run_is_of_another_package(session)
    ):
        raise api_error(
            409,
            "package_changed_since_run",
            "the package was changed after the test run that passed; "
            "run the test again before taking the package",
        )
    problems = poc_service.package_problems(poc)
    if problems:
        raise HTTPException(
            status_code=409,
            detail={
                "error": "poc_package_incomplete",
                "problems": problems,
                "message": "the package is not complete: " + "; ".join(problems),
            },
        )

    package_config = poc_service.config_with_model_timeout(poc)
    diagram, diagram_source = _package_bpmn(db, session)
    solution = poc_service.solution_files(session.output_dir)
    made_from = _solution_made_from(diagram, diagram_source, solution)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for relative in _deployable_entries(poc):
            if relative == ai_marking.MARKER_FILE:
                zf.writestr(
                    os.path.join("poc", relative),
                    ai_marking.marker_json(session, "poc-package-deployable"),
                )
            elif relative == poc_service.CONFIG_NAME and package_config is not None:
                zf.writestr(os.path.join("poc", relative), package_config)
            else:
                zf.write(os.path.join(poc, relative), os.path.join("poc", relative))
        if diagram is not None:
            zf.writestr(poc_service.SOLUTION_BPMN_NAME, diagram)
        for name, source in solution:
            zf.write(source, name)
        # Asked for, and only for a package with the test page the starter calls.
        frontend_added = False
        if include_frontend:
            from wizard_api.services import nextjs_starter

            if nextjs_starter.supports_nextjs_starter(poc):
                for rel_path, content in nextjs_starter.frontend_files(poc).items():
                    zf.writestr(rel_path, content)
                    made_from[rel_path] = {"made_from": "nextjs_starter"}
                frontend_added = True
        zf.writestr(ai_marking.MARKER_FILE, _solution_marker_json(db, session, made_from))
    return Response(
        content=buf.getvalue(),
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="poc-{session_id}-deployable.zip"',
            "X-Wizard-Run-Id": str(run_id),
            # What the zip carries beside the package, for the web app's audit line.
            **({"X-Wizard-Frontend": "included"} if frontend_added else {}),
            "Cache-Control": "no-store",
            **ai_marking.headers(session),
        },
    )
