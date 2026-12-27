"""What an admin does in the interface: users and their tiers, the settings, the usage.

Every route is an admin's (``require_admin``). Each change leaves an audit
record of who changed what; a key's value is in no record and no response.
The admin sees what users spend, never what they write; the one exception is a
file, and its note, that its user sent for a review (``/admin/upload-reviews``).
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from wizard_api import audit, config, data_crypto
from wizard_api.db import get_db
from wizard_api.errors import api_error
from wizard_api.models import UploadRefusal, WizardSession, WizardUser
from wizard_api.models.upload_refusal import DECISION_ALLOWED, DECISION_UPHELD
from wizard_api.owner_id import is_address, is_owner_id
from wizard_api.services import (
    org_settings,
    session_service,
    transcription,
    upload_refusals,
    usage_caps,
    user_tiers,
)
from wizard_api.services.user_tiers import require_admin

router = APIRouter(prefix="/admin", tags=["admin"])

Tier = Literal["advanced", "normal", "lite"]
#: How many sessions the usage view reads: their spend is in their encrypted state.
MAX_USAGE_SESSIONS = 200


class Invite(BaseModel):
    #: What the web app makes of the address (lib/owner-id.ts).
    owner_id: str
    email: str = Field(min_length=3, max_length=255)
    tier: Tier

    @field_validator("owner_id")
    @classmethod
    def an_owner_id(cls, value: str) -> str:
        if not is_owner_id(value):
            raise ValueError("owner_id must be an owner id")
        return value

    @field_validator("email")
    @classmethod
    def an_address(cls, value: str) -> str:
        value = value.strip().lower()
        if not is_address(value):
            raise ValueError("email must be an e-mail address")
        return value


class UserChange(BaseModel):
    """Left out: unchanged. ``cap_usd`` null: the tier's cap again."""

    tier: Tier | None = None
    approver: bool | None = None
    cap_usd: float | None = Field(default=None, gt=0, allow_inf_nan=False)


class SettingsChange(BaseModel):
    #: Setting names to values; null puts a setting back to its environment variable.
    values: dict[str, Any] = Field(min_length=1, max_length=40)


class ProviderKey(BaseModel):
    #: The provider the key is for: it is never used with another.
    provider: Literal["anthropic", "foundry"]
    key: str = Field(min_length=1, max_length=400)


class TranscriptionServer(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    address: str = Field(min_length=1, max_length=400)
    languages: list[str] = Field(default_factory=list, max_length=40)
    #: Where the audio is processed, as the user is told.
    processed: Literal["own", "external"]
    #: Left out: the key stays as it is.
    key: str | None = Field(default=None, min_length=1, max_length=400, repr=False)


class TranscriptionOptions(BaseModel):
    cloud: bool
    default: str | None = Field(default=None, max_length=20)


def _owner(owner_id: str = Path()) -> str:
    if not is_owner_id(owner_id):
        raise HTTPException(status_code=404, detail="user not found")
    return owner_id


def _user(row: WizardUser, spent: float) -> dict[str, Any]:
    return {
        "owner_id": row.owner_id,
        "email": row.email,
        "tier": user_tiers.tier_of(row),
        "admin": row.seen_as_admin,
        "approver": row.approver,
        "cap_usd": row.cap_usd,
        "cap_in_force_usd": user_tiers.caps_of(row)[0],
        "tier_cap_usd": user_tiers.tier_caps(user_tiers.tier_of(row))[0],
        "used_usd": spent,
        "signed_in": row.first_seen_at is not None,
    }


@router.get("/users")
def list_users(_: str = Depends(require_admin), db: Session = Depends(get_db)) -> dict[str, Any]:
    org_settings.refresh(db)
    spent = usage_caps.users_spent(db)
    rows = sorted(user_tiers.all_rows(db).values(), key=lambda r: (r.email or "~", r.owner_id))
    return {
        "users": [_user(row, spent.get(row.owner_id, 0.0)) for row in rows],
        "approvers": sum(row.approver for row in rows),
        "gate_approval": config.gate_approval(),
        # The most an admin can give one user.
        "highest_cap_usd": config.advanced_user_max_cost_usd(),
        "caps_locked": org_settings.locked(org_settings.USER_CAPS),
    }


@router.post("/users", status_code=201)
def invite_user(
    payload: Invite, admin: str = Depends(require_admin), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """Give a person their tier before they first sign in. The sign-in service lets them in."""
    org_settings.refresh(db)
    # A user who has signed in may be listed under their account's owner id.
    listed = payload.owner_id in (rows := user_tiers.all_rows(db)) or any(
        row.email == payload.email for row in rows.values()
    )
    if listed:
        raise api_error(409, "user_exists", "That user is already in the list.")
    row = user_tiers.ensure_row(db, payload.owner_id)
    row.email = payload.email
    row.tier = payload.tier
    db.commit()
    audit.write_org(
        audit.USER_INVITE,
        admin,
        **{"gaik.target.id": payload.owner_id, "gaik.user.tier": payload.tier},
    )
    return _user(user_tiers.user_row(db, payload.owner_id), 0.0)


@router.patch("/users/{owner_id}")
def change_user(
    payload: UserChange,
    owner_id: str = Depends(_owner),
    admin: str = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    org_settings.refresh(db)
    if user_tiers.user_row(db, owner_id) is None:
        raise HTTPException(status_code=404, detail="user not found")
    row = user_tiers.ensure_row(db, owner_id)
    changes: dict[str, Any] = {}
    # Against what is stored, not the tier in effect: a tier the admin names is kept
    # even when it equals today's default, so a later default does not move the user.
    if payload.tier is not None and payload.tier != row.tier:
        changes["gaik.user.tier"] = row.tier = payload.tier
    if payload.approver is not None and payload.approver != row.approver:
        changes["gaik.user.approver"] = row.approver = payload.approver
    if "cap_usd" in payload.model_fields_set and payload.cap_usd != row.cap_usd:
        if org_settings.locked(org_settings.USER_CAPS):
            db.rollback()
            raise api_error(409, "locked", "The users' caps are locked by the deployment.")
        # The highest cap the deployment has for anyone is what an admin can give.
        most = config.advanced_user_max_cost_usd()
        if payload.cap_usd is not None and most is not None and payload.cap_usd > most:
            db.rollback()
            raise api_error(422, "above_bound", "The cap is above the highest one.", cap_usd=most)
        row.cap_usd = payload.cap_usd
        changes["gaik.user.cap.usd"] = payload.cap_usd if payload.cap_usd is not None else "tier"
    if {"gaik.user.tier", "gaik.user.cap.usd"} & set(changes):
        user_tiers.clear_warning(db, owner_id)
    db.commit()
    if changes:
        audit.write_org(audit.USER_CHANGE, admin, **{"gaik.target.id": owner_id, **changes})
    return _user(user_tiers.user_row(db, owner_id), usage_caps.user_spent(db, owner_id))


@router.delete("/users/{owner_id}", status_code=204)
def remove_user(
    owner_id: str = Depends(_owner),
    admin: str = Depends(require_admin),
    db: Session = Depends(get_db),
) -> None:
    """Take a person off the list: their address, marks, choices and key.

    Their sessions and what they have spent stay. Whether they may sign in is
    the sign-in service's: one who still may comes back on the default tier.
    """
    removed = db.execute(delete(WizardUser).where(WizardUser.owner_id == owner_id)).rowcount
    db.commit()
    if not removed:
        raise HTTPException(status_code=404, detail="user not found")
    audit.write_org(audit.USER_REMOVE, admin, **{"gaik.target.id": owner_id})


def _refused(exc: org_settings.SettingError) -> HTTPException:
    status = 409 if exc.code in ("locked", "no_data_key") else 422
    return api_error(status, exc.code, str(exc), setting=exc.name, bound=exc.bound)


@router.get("/settings")
def get_settings(_: str = Depends(require_admin), db: Session = Depends(get_db)) -> dict[str, Any]:
    return org_settings.view(db)


@router.put("/settings")
def change_settings(
    payload: SettingsChange, admin: str = Depends(require_admin), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """Change settings, all or none of them."""
    try:
        changed = org_settings.change(db, payload.values, admin)
    except org_settings.SettingError as exc:
        db.rollback()
        raise _refused(exc) from exc
    for name in changed:
        value = org_settings.value_of(name)
        audit.write_org(
            audit.SETTINGS_CHANGE,
            admin,
            **{
                "gaik.setting": name,
                "gaik.setting.value": ",".join(value) if isinstance(value, list) else str(value),
            },
        )
    return org_settings.view(db)


@router.put("/settings/provider-key", status_code=204)
def save_provider_key(
    payload: ProviderKey, admin: str = Depends(require_admin), db: Session = Depends(get_db)
) -> None:
    """Store the model provider's key encrypted. It is never given out again."""
    try:
        org_settings.set_provider_key(db, payload.key.strip(), admin, payload.provider)
    except org_settings.SettingError as exc:
        raise _refused(exc) from exc
    fields = {"gaik.setting": org_settings.PROVIDER_KEY, "gaik.change": "saved"}
    audit.write_org(audit.SETTINGS_CHANGE, admin, **fields)


@router.delete("/settings/provider-key", status_code=204)
def remove_provider_key(admin: str = Depends(require_admin), db: Session = Depends(get_db)) -> None:
    try:
        org_settings.set_provider_key(db, None, admin)
    except org_settings.SettingError as exc:
        raise _refused(exc) from exc
    fields = {"gaik.setting": org_settings.PROVIDER_KEY, "gaik.change": "removed"}
    audit.write_org(audit.SETTINGS_CHANGE, admin, **fields)


def _transcription_changed(admin: str, change: str) -> None:
    fields = {"gaik.setting": transcription.OPTIONS, "gaik.change": change}
    audit.write_org(audit.SETTINGS_CHANGE, admin, **fields)


@router.get("/transcription")
def get_transcription(
    _: str = Depends(require_admin), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """The transcription services the organisation allows, without their keys."""
    return transcription.admin_view(db)


@router.put("/transcription")
def change_transcription(
    payload: TranscriptionOptions,
    admin: str = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Whether the deployment's cloud model may be used, and which service is the default."""
    try:
        transcription.save_options(db, admin, cloud=payload.cloud, default=payload.default)
    except org_settings.SettingError as exc:
        raise _refused(exc) from exc
    _transcription_changed(admin, "options")
    return transcription.admin_view(db)


def _save_server(
    db: Session, admin: str, payload: TranscriptionServer, server_id: str | None
) -> dict[str, Any]:
    try:
        saved = transcription.save_server(
            db,
            admin,
            server_id=server_id,
            name=payload.name,
            address=payload.address,
            languages=payload.languages,
            processed=payload.processed,
            key=payload.key.strip() if payload.key else None,
        )
    except org_settings.SettingError as exc:
        db.rollback()
        if exc.code == "not_found":
            raise HTTPException(status_code=404, detail="service not found") from exc
        raise _refused(exc) from exc
    _transcription_changed(admin, "server_saved")
    return {**transcription.admin_view(db), "saved": saved}


@router.post("/transcription/servers", status_code=201)
def add_transcription_server(
    payload: TranscriptionServer,
    admin: str = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return _save_server(db, admin, payload, None)


@router.put("/transcription/servers/{server_id}")
def change_transcription_server(
    server_id: str,
    payload: TranscriptionServer,
    admin: str = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return _save_server(db, admin, payload, server_id)


@router.delete("/transcription/servers/{server_id}", status_code=204)
def remove_transcription_server(
    server_id: str, admin: str = Depends(require_admin), db: Session = Depends(get_db)
) -> None:
    try:
        removed = transcription.remove_server(db, server_id)
    except org_settings.SettingError as exc:
        raise _refused(exc) from exc
    if not removed:
        raise HTTPException(status_code=404, detail="service not found")
    _transcription_changed(admin, "server_removed")


@router.post("/transcription/servers/{server_id}/test")
def test_transcription_server(
    server_id: str, _: str = Depends(require_admin), db: Session = Depends(get_db)
) -> dict[str, str]:
    """Send the server a built-in sample: whether its address and key work."""
    try:
        server = transcription.server_with_key(db, server_id)
    except data_crypto.DataKeyError:
        return {"result": "refused"}
    if server is None:
        raise HTTPException(status_code=404, detail="service not found")
    db.close()  # Not held while the server answers.
    return {"result": transcription.test_connection(server)}


class ReviewDecision(BaseModel):
    decision: Literal["allowed", "upheld"]


def _review(db: Session, reference: uuid.UUID) -> UploadRefusal:
    """A refusal its user asked a review of; any other is a 404: no one asked for it to be seen."""
    row = upload_refusals.find(db, str(reference))
    if row is None or row.appealed_at is None:
        raise HTTPException(status_code=404, detail="review not found")
    return row


@router.get("/upload-reviews")
def list_upload_reviews(
    _: str = Depends(require_admin), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """The refused uploads whose users asked for a review, the longest waiting first."""
    emails = {row.owner_id: row.email for row in db.scalars(select(WizardUser))}
    return {
        "waiting": [
            {
                "reference": str(row.id),
                "email": emails.get(row.owner_id),
                "kind": row.kind,
                "size": row.size,
                "category": row.category,
                "severity": row.severity,
                "note": row.appeal_note,
                "asked_at": row.appealed_at,
                "file_kept": upload_refusals.quarantined_file(row) is not None,
            }
            for row in upload_refusals.waiting(db)
        ],
        "kept_days": upload_refusals.QUARANTINE_DAYS,
    }


@router.get("/upload-reviews/{reference}/file")
def read_upload_review(
    reference: uuid.UUID, admin: str = Depends(require_admin), db: Session = Depends(get_db)
) -> Response:
    """The kept file, to save and open; never shown by the browser itself."""
    row = _review(db, reference)
    if row.decision is not None:
        raise HTTPException(status_code=404, detail="review not found")
    data = upload_refusals.read_copy(row)
    if data is None:
        raise api_error(404, "review_file_gone", "the file is no longer kept")
    audit.write_org(
        audit.UPLOAD_REVIEW, admin, **{"gaik.review.id": str(row.id), "gaik.change": "opened"}
    )
    return Response(
        data,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f'attachment; filename="{row.id}.{row.kind}"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


@router.post("/upload-reviews/{reference}", status_code=204)
async def decide_upload_review(
    reference: uuid.UUID,
    payload: ReviewDecision,
    admin: str = Depends(require_admin),
    db: Session = Depends(get_db),
) -> None:
    """Allow the file for its user, or keep it refused. The kept copy is removed either way."""
    decision = DECISION_ALLOWED if payload.decision == "allowed" else DECISION_UPHELD

    def decide() -> None:
        row = _review(db, reference)
        db.refresh(row, with_for_update=True)
        if row.decision is not None:
            db.rollback()
            raise api_error(409, "review_decided", "this file has already been decided")
        upload_refusals.decide(db, row, decision, admin)

    await asyncio.to_thread(decide)
    audit.write_org(
        audit.UPLOAD_REVIEW, admin, **{"gaik.review.id": str(reference), "gaik.change": decision}
    )


@router.get("/usage")
def usage(_: str = Depends(require_admin), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Amounts only: the deployment's month, every user, and the latest sessions by name."""
    org_settings.refresh(db)
    rows = user_tiers.all_rows(db)
    spent = usage_caps.users_spent(db)

    def share(used: float, cap: float | None) -> float:
        return used / cap if cap else 0.0

    users = [
        {
            "owner_id": owner,
            "email": rows[owner].email if owner in rows else None,
            "tier": user_tiers.tier_of(rows.get(owner)),
            "used_usd": spent.get(owner, 0.0),
            "cap_usd": user_tiers.caps_of(rows.get(owner))[0],
        }
        for owner in {*rows, *spent}
    ]
    users.sort(key=lambda u: -share(u["used_usd"], u["cap_usd"]))
    latest = list(
        db.scalars(
            select(WizardSession)
            .order_by(WizardSession.updated_at.desc())
            .limit(MAX_USAGE_SESSIONS + 1)
        )
    )
    sessions = [
        {
            "id": str(s.id),
            "title": session_service.session_title(s),
            "email": rows[s.user_id].email if s.user_id in rows else None,
            "used_usd": usage_caps.session_spent(s),
            "cap_usd": user_tiers.caps_of(rows.get(s.user_id))[1],
        }
        for s in latest[:MAX_USAGE_SESSIONS]
    ]
    sessions = [s for s in sessions if s["used_usd"] > 0]
    sessions.sort(key=lambda s: -share(s["used_usd"], s["cap_usd"]))
    month = usage_caps.month()
    return {
        "month": month,
        "deployment_used_usd": usage_caps.deployment_spent(db, month),
        "deployment_cap_usd": config.deployment_max_cost_usd(),
        "warn_ratio": config.cost_warn_ratio(),
        "usd_eur_rate": config.usd_eur_rate(),
        "cap_resets_on": usage_caps.next_reset(),
        "users": users,
        "sessions": sessions,
        "more_sessions": len(latest) > MAX_USAGE_SESSIONS,
    }
