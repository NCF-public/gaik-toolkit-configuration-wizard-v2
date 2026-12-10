"""Usage tiers: what a user may choose and spend, beside the ownership check.

Every user has one tier. **Advanced** chooses any allowed model and, where the
model has one, the reasoning level, and may use an API key of their own;
**Normal** chooses from a shorter list; **Lite** has the default model and no
choices. An admin gives the tier, the approver mark and a cap of the user's own
(``wizard_users``); a user the admin has given nothing has the default tier.

Who is an admin is the sign-in service's to say: the web app names it in
``X-Wizard-User-Admin`` under the service token, as it names the user.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import Depends, Header, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session, defer

from wizard_api import config, data_crypto
from wizard_api.models import UsageTotal, WizardSession, WizardUser
from wizard_api.ownership import USER_HEADER, requesting_user
from wizard_api.services import org_settings

ADMIN_HEADER = "X-Wizard-User-Admin"

#: The session's own choice, made when it starts; written by the server only
#: (session_service.SERVER_OWNED_METADATA_KEYS).
SESSION_MODEL_KEY = "agent_model"
SESSION_EFFORT_KEY = "agent_effort"


def requester_is_admin(
    x_wizard_user_admin: str | None = Header(default=None, alias=ADMIN_HEADER),
    user_id: str | None = Depends(requesting_user),
) -> bool:
    """Whether the signed-in user is an admin. False for a call that names no user."""
    return user_id is not None and (x_wizard_user_admin or "").strip() == "1"


def require_admin(
    admin: bool = Depends(requester_is_admin),
    user_id: str | None = Depends(requesting_user),
) -> str:
    """Route dependency: the admin's owner id, or 403."""
    if not admin or user_id is None:
        raise HTTPException(status_code=403, detail="Only an admin may do this.")
    return user_id


def named_user(user_id: str | None = Depends(requesting_user)) -> str:
    """Route dependency: the user the call acts for; a call without one is a 400."""
    if user_id is None:
        raise HTTPException(status_code=400, detail=f"{USER_HEADER} header required")
    return user_id


def user_row(db: Session, owner_id: str) -> WizardUser | None:
    """The user's row without their key, which only an agent's start opens."""
    return db.execute(
        select(WizardUser)
        .where(WizardUser.owner_id == owner_id)
        .options(defer(WizardUser.own_key, raiseload=True))
    ).scalar_one_or_none()


def tier_of(row: WizardUser | None) -> str:
    """The tier an admin gave, else the default; an admin's own is then Advanced,
    as whoever sets the wizard up has its choices."""
    if row is not None and row.tier:
        return row.tier
    return "advanced" if row is not None and row.seen_as_admin else config.default_tier()


def tier_caps(tier: str) -> tuple[float | None, float | None]:
    """(user cap, session cap) of a tier in USD; None is off."""
    if tier == "advanced":
        return config.advanced_user_max_cost_usd(), config.advanced_session_max_cost_usd()
    return config.user_max_cost_usd(), config.session_max_cost_usd()


def given_cap(row: WizardUser | None) -> float | None:
    """The user cap before the user's own: the admin's for this user, or the tier's."""
    if row is not None and row.cap_usd is not None:
        # Never above the highest one, which may have been lowered since.
        most = config.advanced_user_max_cost_usd()
        return row.cap_usd if most is None else min(row.cap_usd, most)
    return tier_caps(tier_of(row))[0]


def caps_of(row: WizardUser | None) -> tuple[float | None, float | None]:
    """(user cap, session cap) in force for the user, in USD."""
    user_cap = given_cap(row)
    if row is not None and row.own_cap_usd is not None and tier_of(row) != "lite":
        user_cap = row.own_cap_usd if user_cap is None else min(user_cap, row.own_cap_usd)
    return user_cap, tier_caps(tier_of(row))[1]


def caps(db: Session, owner_id: str) -> tuple[float | None, float | None]:
    org_settings.refresh(db)
    return caps_of(user_row(db, owner_id))


def all_rows(db: Session) -> dict[str, WizardUser]:
    rows = db.execute(
        select(WizardUser).options(defer(WizardUser.own_key, raiseload=True))
    ).scalars()
    return {row.owner_id: row for row in rows}


# --- the model and the reasoning level -------------------------------------------


def models_for(tier: str) -> list[str]:
    if tier == "advanced":
        return org_settings.allowed_models()
    if tier == "normal":
        return org_settings.normal_models()
    return [org_settings.default_model()]


def default_model_for(tier: str) -> str:
    """The organisation's default, or the first of the tier's list when it is not on it."""
    default = org_settings.default_model()
    models = models_for(tier)
    return default if default in models else models[0]


class ChoiceNotAllowedError(ValueError):
    """The tier does not allow the chosen model or reasoning level."""


def check_choice(tier: str, model: str | None, effort: str | None) -> None:
    if model and model not in models_for(tier):
        raise ChoiceNotAllowedError("Your usage tier does not include that model.")
    if not effort:
        return
    if tier != "advanced" or effort not in config.AGENT_EFFORTS:
        raise ChoiceNotAllowedError("Your usage tier does not include that reasoning level.")
    if not org_settings.takes_effort(model or default_model_for(tier)):
        raise ChoiceNotAllowedError("That model has no reasoning level.")


def resolve_choice(tier: str, model: Any, effort: Any) -> tuple[str, str | None]:
    """(model, reasoning level) to run on: the choice as far as the tier still allows it.

    A choice the admin has since taken away falls back to the default, so a
    session started on it goes on. The deployment's own reasoning level goes
    with its default model, as before tiers, and with models that take one.
    """
    default = default_model_for(tier)
    chosen = model if isinstance(model, str) and model in models_for(tier) else default
    if tier == "advanced" and effort in config.AGENT_EFFORTS and org_settings.takes_effort(chosen):
        return chosen, effort
    return chosen, config.agent_effort() if org_settings.gets_default_effort(chosen) else None


def session_choice(db: Session, session: WizardSession) -> tuple[str, str | None]:
    org_settings.refresh(db)
    metadata = session.session_metadata or {}
    return resolve_choice(
        tier_of(user_row(db, session.user_id)),
        metadata.get(SESSION_MODEL_KEY),
        metadata.get(SESSION_EFFORT_KEY),
    )


# --- the user's own key ------------------------------------------------------------


def own_key_for(db: Session, owner_id: str) -> str | None:
    """The key the user's messages run on, or None for the organisation's account.

    Only on the Advanced tier and while the admin allows own keys. A stored key
    that can no longer be opened (the data key is gone) is an error for the
    caller to say, not a quiet turn on the organisation's account.
    """
    org_settings.refresh(db)
    if not config.own_keys_allowed() or tier_of(user_row(db, owner_id)) != "advanced":
        return None
    return db.execute(
        select(WizardUser.own_key).where(WizardUser.owner_id == owner_id)
    ).scalar_one_or_none()


def ensure_row(db: Session, owner_id: str, *, admin: bool = False) -> WizardUser:
    """The user's row, locked; made without a tier of its own when there is none."""
    from sqlalchemy.dialects.postgresql import insert

    db.execute(
        insert(WizardUser)
        .values(
            owner_id=owner_id,
            seen_as_admin=admin,
        )
        .on_conflict_do_nothing(index_elements=[WizardUser.owner_id])
    )
    return db.execute(
        select(WizardUser)
        .where(WizardUser.owner_id == owner_id)
        .options(defer(WizardUser.own_key, raiseload=True))
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one()


def signed_in(db: Session, owner_id: str, email: str, admin: bool) -> WizardUser:
    """Record that the user is here: their address, and whether they came as an admin."""
    row = user_row(db, owner_id)
    if (
        row is not None
        and row.email == email
        and row.seen_as_admin == admin
        and row.first_seen_at is not None
    ):
        return row
    row = ensure_row(db, owner_id, admin=admin)
    row.email = email
    row.seen_as_admin = admin
    row.first_seen_at = row.first_seen_at or datetime.now(UTC)
    db.commit()
    return user_row(db, owner_id)  # type: ignore[return-value]


def save_own_key(db: Session, owner_id: str, key: str | None, *, admin: bool = False) -> None:
    """Keep the user's key encrypted, or remove it with None. DataKeyError without a data key."""
    if key is not None and not data_crypto.secrets_can_be_stored():
        raise data_crypto.DataKeyError("no data key is set")
    row = ensure_row(db, owner_id, admin=admin)
    row.own_key = key
    row.own_key_tail = key[-4:] if key else None
    db.commit()


def clear_warning(db: Session, owner_id: str) -> None:
    """The user's cap changed: the chat may warn of the new one. In the caller's transaction."""
    row = db.get(UsageTotal, ("user", owner_id))
    if row is not None:
        row.warned = False
