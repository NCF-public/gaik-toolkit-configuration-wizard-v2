"""Sessions belong to the account a user signs in with, not to their address.

With a sign-in service that names its accounts (Keycloak, Supabase), the web app makes the
owner id of the account's own id (``solution_wizard_v2/lib/owner-id.ts``). An
address that is given to someone else then comes with a new account, which owns
nothing of the earlier one's.

What was saved under the address before that, and what an admin gave an address
before its user signed in, moves to the first account that signs in with it
(``claim``). ``release`` puts an account's data back under its address, for the
next account that signs in with it: a person whose account was made again, or
everyone when the sign-in service changes.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from wizard_api.models import BlueprintVersion, OwnerAccount, WizardUser


def _lock(db: Session, address_owner: str) -> None:
    """One claim or release of an address at a time, until the commit."""
    db.execute(select(func.pg_advisory_xact_lock(func.hashtext(address_owner))))


def _move_user(db: Session, old: str, new: str) -> None:
    """``old``'s row in the user list to ``new``, whose own values stay.

    A page opened a moment earlier can have made either one an empty row, so
    only what a row really holds counts.
    """
    rows = {
        row.owner_id: row
        for row in db.scalars(
            select(WizardUser)
            .where(WizardUser.owner_id.in_([old, new]))
            .order_by(WizardUser.owner_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    }
    source, target = rows.get(old), rows.get(new)
    if source is None:
        return
    if target is None:
        source.owner_id = new
    else:
        for field in ("email", "tier", "cap_usd", "own_cap_usd"):
            if getattr(target, field) is None:
                setattr(target, field, getattr(source, field))
        target.approver = target.approver or source.approver
        target.preferences = {**(source.preferences or {}), **(target.preferences or {})}
        seen = [at for at in (source.first_seen_at, target.first_seen_at) if at is not None]
        target.first_seen_at = min(seen, default=None)
        db.delete(source)
    db.flush()


def _move(db: Session, old: str, new: str) -> int:
    """Everything of ``old`` to ``new``, in the caller's transaction; how many sessions."""
    from wizard_api.services import session_service

    _move_user(db, old, new)
    db.execute(
        update(BlueprintVersion)
        .where(BlueprintVersion.author_id == old)
        .values(author_id=new)
        .execution_options(synchronize_session=False)
    )
    return session_service.move_owner(db, old, new, commit=False)


def claim(db: Session, account: str, address_owner: str) -> int:
    """Move what the address holds to ``account``, which signed in with it."""
    _lock(db, address_owner)
    row = insert(OwnerAccount).values(
        owner_id=account, address_owner_id=address_owner, first_address_owner_id=address_owner
    )
    db.execute(
        row.on_conflict_do_update(
            index_elements=[OwnerAccount.owner_id],
            set_={"address_owner_id": row.excluded.address_owner_id, "released_at": None},
            where=or_(
                OwnerAccount.address_owner_id != row.excluded.address_owner_id,
                OwnerAccount.released_at.is_not(None),
            ),
        )
    )
    moved = _move(db, address_owner, account)
    db.commit()
    db.expire_all()
    return moved


def release(db: Session, account: str) -> int | None:
    """Put the account's data back under its address; None for an account not known."""
    address_owner = db.scalar(
        select(OwnerAccount.address_owner_id).where(
            OwnerAccount.owner_id == account, OwnerAccount.released_at.is_(None)
        )
    )
    if address_owner is None:
        return None
    _lock(db, address_owner)
    moved = _move(db, account, address_owner)
    db.execute(
        update(OwnerAccount).where(OwnerAccount.owner_id == account).values(released_at=func.now())
    )
    db.commit()
    db.expire_all()
    return moved


def accounts_of(db: Session, address_owner: str) -> list[str]:
    """The accounts that last signed in with the address, the earliest first."""
    return list(
        db.scalars(
            select(OwnerAccount.owner_id)
            .where(
                OwnerAccount.address_owner_id == address_owner, OwnerAccount.released_at.is_(None)
            )
            .order_by(OwnerAccount.created_at, OwnerAccount.owner_id)
        )
    )


def known_since(db: Session, account: str) -> datetime | None:
    """When the account first signed in; None for an id that is not a current account's."""
    return db.scalar(
        select(OwnerAccount.created_at).where(
            OwnerAccount.owner_id == account, OwnerAccount.released_at.is_(None)
        )
    )


def all_accounts(db: Session) -> list[tuple[str, str]]:
    """Every account not released, with its address's owner id."""
    rows = db.execute(
        select(OwnerAccount.owner_id, OwnerAccount.address_owner_id)
        .where(OwnerAccount.released_at.is_(None))
        .order_by(OwnerAccount.created_at, OwnerAccount.owner_id)
    )
    return [(row.owner_id, row.address_owner_id) for row in rows]


def current_id(db: Session, owner: str) -> str:
    """Who an owner id written down earlier (an approval's) is now: what an address
    held went to the first account that came with it, and a released account's
    data to the next one."""
    row = db.get(OwnerAccount, owner)
    if row is not None:
        if row.released_at is None:
            return owner
        owner = row.address_owner_id
    found = db.scalar(
        select(OwnerAccount.owner_id)
        .where(OwnerAccount.first_address_owner_id == owner, OwnerAccount.released_at.is_(None))
        .order_by(OwnerAccount.created_at, OwnerAccount.owner_id)
        .limit(1)
    )
    return found or owner
