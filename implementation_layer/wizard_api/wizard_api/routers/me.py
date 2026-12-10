"""The signed-in user's own tier, choices, key and usage.

``POST /me`` is asked with every page: it records that the user is here and
returns what their tier gives them, for the page to offer. The limits
themselves are checked where they apply (the sessions router, ``usage_caps``),
never only on the page.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from wizard_api import audit, config, data_crypto
from wizard_api.db import get_db
from wizard_api.errors import api_error
from wizard_api.models import UsageTotal, WizardUser
from wizard_api.own_key import OWN_KEY_FORMAT
from wizard_api.owner_id import is_owner_id
from wizard_api.services import (
    agent_service,
    gate_approval,
    org_settings,
    session_service,
    usage_caps,
    user_tiers,
)
from wizard_api.services.user_tiers import named_user, requester_is_admin

router = APIRouter(prefix="/me", tags=["me"])


class SignedIn(BaseModel):
    email: str = Field(min_length=3, max_length=255)


class Preferences(BaseModel):
    """What the start view offers first, and the user's own lower cap. Left out: unchanged."""

    model: str | None = Field(default=None, max_length=120)
    effort: str | None = Field(default=None, max_length=16)
    own_cap_usd: float | None = Field(default=None, gt=0, allow_inf_nan=False)


class OwnKey(BaseModel):
    key: str = Field(min_length=1, max_length=400)


def _profile(db: Session, row: WizardUser, admin: bool) -> dict[str, Any]:
    tier = user_tiers.tier_of(row)
    user_cap, session_cap = user_tiers.caps_of(row)
    saved = row.preferences or {}
    model = saved.get("model") if saved.get("model") in user_tiers.models_for(tier) else None
    effort = saved.get("effort") if saved.get("effort") in config.AGENT_EFFORTS else None
    used = db.get(UsageTotal, (usage_caps.USER, row.owner_id))
    return {
        "tier": tier,
        "admin": admin,
        "approver": row.approver,
        "models": [
            {"id": m, "effort": tier == "advanced" and org_settings.takes_effort(m)}
            for m in user_tiers.models_for(tier)
        ],
        "default_model": user_tiers.default_model_for(tier),
        "efforts": list(config.AGENT_EFFORTS),
        "preferences": {"model": model, "effort": effort},
        "own_key": {
            "allowed": tier == "advanced" and config.own_keys_allowed(),
            "can_be_stored": data_crypto.secrets_can_be_stored(),
            "tail": row.own_key_tail,
        },
        "caps": {
            "user_usd": user_cap,
            "session_usd": session_cap,
            "given_usd": user_tiers.given_cap(row),
            "own_usd": row.own_cap_usd if tier != "lite" else None,
        },
        "used_usd": used.cost_usd if used is not None else 0.0,
        "warn_ratio": config.cost_warn_ratio(),
        "usd_eur_rate": config.usd_eur_rate(),
        "gate_approval": config.gate_approval(),
        "awaiting_approval": len(gate_approval.waiting_for(db, row.owner_id, admin)),
    }


@router.post("")
def sign_in(
    payload: SignedIn,
    user_id: str = Depends(named_user),
    admin: bool = Depends(requester_is_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    if not is_owner_id(user_id):
        raise HTTPException(status_code=400, detail="the user must be an owner id")
    org_settings.refresh(db)
    row = user_tiers.signed_in(db, user_id, payload.email.strip().lower(), admin)
    return _profile(db, row, admin)


@router.put("/preferences")
def save_preferences(
    payload: Preferences,
    user_id: str = Depends(named_user),
    admin: bool = Depends(requester_is_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    org_settings.refresh(db)
    row = user_tiers.ensure_row(db, user_id, admin=admin)
    tier = user_tiers.tier_of(row)
    given = payload.model_fields_set
    preferences = dict(row.preferences or {})
    for name in ("model", "effort"):
        if name in given:
            preferences[name] = getattr(payload, name) or None
    try:
        user_tiers.check_choice(tier, preferences.get("model"), preferences.get("effort"))
        if "own_cap_usd" in given and payload.own_cap_usd is not None:
            if tier == "lite":
                raise user_tiers.ChoiceNotAllowedError("Your usage tier has no cap of its own.")
            cap = user_tiers.given_cap(row)
            if cap is not None and payload.own_cap_usd > cap:
                raise api_error(
                    422, "above_cap", "Your own cap can only lower the cap you have.", cap_usd=cap
                )
    except user_tiers.ChoiceNotAllowedError as exc:
        db.rollback()
        raise api_error(403, "choice_not_allowed", str(exc)) from exc
    except HTTPException:
        db.rollback()
        raise
    row.preferences = preferences
    if "own_cap_usd" in given and payload.own_cap_usd != row.own_cap_usd:
        row.own_cap_usd = payload.own_cap_usd
        user_tiers.clear_warning(db, user_id)
    db.commit()
    return _profile(db, user_tiers.user_row(db, user_id), admin)


@router.put("/key", status_code=204)
def save_key(
    payload: OwnKey,
    user_id: str = Depends(named_user),
    admin: bool = Depends(requester_is_admin),
    db: Session = Depends(get_db),
) -> None:
    """Keep the user's own key, encrypted. It is never given out again."""
    org_settings.refresh(db)
    row = user_tiers.ensure_row(db, user_id, admin=admin)
    if user_tiers.tier_of(row) != "advanced" or not config.own_keys_allowed():
        db.rollback()
        raise api_error(403, "own_key_not_allowed", "Your usage tier has no key of its own.")
    key = payload.key.strip()
    if not OWN_KEY_FORMAT.fullmatch(key):
        db.rollback()
        raise api_error(400, "own_key_invalid", "That is not an Anthropic API key.")
    try:
        user_tiers.save_own_key(db, user_id, key)
    except data_crypto.DataKeyError as exc:
        db.rollback()
        raise api_error(409, "no_data_key", "Keys cannot be stored in this deployment.") from exc
    audit.write_org(audit.OWN_KEY_CHANGE, user_id, **{"gaik.change": "saved"})


@router.delete("/key", status_code=204)
def remove_key(user_id: str = Depends(named_user), db: Session = Depends(get_db)) -> None:
    """Forget the key. On any tier: a key left from before can always be removed."""
    if user_tiers.user_row(db, user_id) is None:
        return
    user_tiers.save_own_key(db, user_id, None)
    audit.write_org(audit.OWN_KEY_CHANGE, user_id, **{"gaik.change": "removed"})


@router.get("/usage")
def my_usage(user_id: str = Depends(named_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    """The user's sessions in progress with their spend, and their live agents."""
    _, session_cap = user_tiers.caps(db, user_id)
    sessions = [
        {
            "id": str(s.id),
            "title": session_service.session_title(s),
            "used_usd": usage_caps.session_spent(s),
        }
        for s in session_service.list_sessions(db, user_id)
        if not usage_caps.finished(s)
    ]
    return {
        "session_cap_usd": session_cap,
        "sessions": sessions,
        "max_sessions": config.max_sessions_per_user(),
        "live_agents": agent_service.live_agents_of(user_id),
        "max_live_agents": config.max_live_agents_per_user(),
    }
