"""Content check refusals: their records, a person's appeal and a reviewer's decision.

When the content check (``content_safety``) refuses an upload, a row in
``upload_refusals`` records it without the file: whose and where, the type,
size and SHA-256 of the bytes as uploaded, and the category, severity and level
in force. Its id is the reference the person is shown in the 422 answer.

The person may ask a person to review it, once per refusal and at most
``APPEALS_PER_DAY`` times a day: a short note and the same file again (its
SHA-256 must match the record). That file is kept in the review folder
(``review_root``), outside every session folder, a directory only the api
reads (0700, files 0600); the agent, the sandbox and the other routes never
see it. It is removed when a reviewer decides, or after ``QUARANTINE_DAYS``
days, whichever is first (``purge``: at startup, on every appeal and from the
operator command).

A reviewer decides with ``python -m wizard_api.upload_review``: ``allow``
records that this owner may upload this exact file, and the content check is
then skipped for that owner and SHA-256 only (the malware scan and every other
check still run); ``uphold`` keeps it refused.
"""

from __future__ import annotations

import hashlib
import logging
import os
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from wizard_api import config
from wizard_api.models import UploadAllowance, UploadRefusal
from wizard_api.models.upload_refusal import (
    DECISION_ALLOWED,
    DECISION_UPHELD,
    MAX_APPEAL_NOTE_CHARS,
)
from wizard_api.services import content_safety

logger = logging.getLogger(__name__)

QUARANTINE_DAYS = 14
APPEALS_PER_DAY = 5
REVIEW_ROOT_ENV = "WIZARD_UPLOAD_REVIEW_ROOT"


class AppealError(ValueError):
    """An appeal that is not taken; ``code`` is the answer's stable code."""

    status = 422
    code = "appeal_refused"


class AlreadyAppealedError(AppealError):
    status = 409
    code = "appeal_exists"


class AppealLimitError(AppealError):
    status = 429
    code = "appeal_rate_limited"


class FileDiffersError(AppealError):
    status = 422
    code = "appeal_file_differs"


def review_root() -> Path:
    """The review folder: ``WIZARD_UPLOAD_REVIEW_ROOT``, else ``upload-review``
    beside the sessions root (``/data/upload-review`` in the image)."""
    raw = os.getenv(REVIEW_ROOT_ENV, "").strip()
    if raw:
        return Path(raw)
    return config.get_session_output_root().parent / "upload-review"


def _ensure_root() -> Path:
    root = review_root()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(root, 0o700)
    return root


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def is_allowed(db: Session, owner: str, sha256: str) -> bool:
    found = db.get(UploadAllowance, {"owner_id": owner, "sha256": sha256})
    return found is not None


def record(
    db: Session,
    *,
    owner: str,
    session_id: uuid.UUID,
    case_id: str | None,
    kind: str,
    uploaded: bytes,
    refusal: content_safety.RefusedContentError,
) -> str:
    """Record a refusal; returns its reference."""
    from wizard_api import ops_metrics

    row = UploadRefusal(
        id=uuid.uuid4(),
        owner_id=owner,
        session_id=session_id,
        case_id=case_id,
        kind=kind,
        size=len(uploaded),
        sha256=digest(uploaded),
        category=refusal.category,
        severity=refusal.severity,
        threshold=refusal.threshold,
    )
    db.add(row)
    db.commit()
    ops_metrics.upload_refusals.add(1, {"category": refusal.category})
    return str(row.id)


async def check(
    db: Session,
    session,
    kind: str,
    uploaded: bytes,
    data: bytes,
    case_id: str | None = None,
) -> None:
    """``content_safety.check_upload`` of ``data``, for the owner of ``session``.

    ``uploaded`` is the file as the person sent it (before image metadata is
    removed): its SHA-256 is what an appeal and an allowance are matched by.
    Skipped for a file a reviewer allowed this owner; a refusal is recorded and
    its reference set on the error."""
    from wizard_api import ops_metrics

    if not content_safety.enabled() or not content_safety.checks_kind(kind):
        await content_safety.check_upload(kind, data)
        return
    sha256 = digest(uploaded)
    if is_allowed(db, session.user_id, sha256):
        ops_metrics.uploads_content_checked.add(1, {"result": "allowed_by_review"})
        logger.info("upload not content-checked: a reviewer allowed this file for its owner")
        return
    try:
        await content_safety.check_upload(kind, data)
    except content_safety.RefusedContentError as exc:
        try:
            exc.reference = record(
                db,
                owner=session.user_id,
                session_id=session.id,
                case_id=case_id,
                kind=kind,
                uploaded=uploaded,
                refusal=exc,
            )
        except Exception:  # noqa: BLE001 - the upload stays refused without a reference
            db.rollback()
            logger.error("a content check refusal could not be recorded", exc_info=True)
        raise


def find(db: Session, reference: str, session_id: uuid.UUID | None = None):
    try:
        ref = uuid.UUID(str(reference))
    except ValueError:
        return None
    row = db.get(UploadRefusal, ref)
    if row is None or (session_id is not None and row.session_id != session_id):
        return None
    return row


def appeal(db: Session, row: UploadRefusal, note: str, data: bytes) -> None:
    """Take a person's request for review: their note and the same file again.

    Raises an ``AppealError`` when it is not taken; nothing is stored then."""
    from wizard_api import ops_metrics

    now = datetime.now(UTC)
    try:
        purge(db, now=now)
    except Exception:  # noqa: BLE001 - a failed clean-up does not stop the appeal
        db.rollback()
        logger.warning("the review folder could not be cleaned before an appeal", exc_info=True)
    # Locked, so two appeals of one refusal cannot both be taken.
    row = db.execute(
        select(UploadRefusal).where(UploadRefusal.id == row.id).with_for_update()
    ).scalar_one()
    # Taken once; again only when its kept file was lost before anyone decided
    # (the review folder of a replaced pod starts empty).
    lost = row.quarantine_path is not None and quarantined_file(row) is None
    if row.decision is not None or (row.appealed_at is not None and not lost):
        db.rollback()
        ops_metrics.upload_appeals.add(1, {"outcome": "already_appealed"})
        raise AlreadyAppealedError("this refusal has already been sent for review")
    recent = db.scalar(
        select(func.count())
        .select_from(UploadRefusal)
        .where(
            UploadRefusal.owner_id == row.owner_id,
            UploadRefusal.appealed_at > now - timedelta(days=1),
        )
    )
    if (recent or 0) >= APPEALS_PER_DAY:
        db.rollback()
        ops_metrics.upload_appeals.add(1, {"outcome": "rate_limited"})
        raise AppealLimitError(
            f"at most {APPEALS_PER_DAY} files can be sent for review in a day; try again tomorrow"
        )
    if digest(data) != row.sha256:
        db.rollback()
        ops_metrics.upload_appeals.add(1, {"outcome": "file_differs"})
        raise FileDiffersError("attach the same file that was refused")
    root = _ensure_root()
    name = str(row.id)
    (root / name).unlink(missing_ok=True)
    fd = os.open(root / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
        row.appeal_note = note.strip()[:MAX_APPEAL_NOTE_CHARS] or None
        row.appealed_at = now
        row.quarantine_path = name
        db.commit()
    except BaseException:
        db.rollback()
        (root / name).unlink(missing_ok=True)
        raise
    ops_metrics.upload_appeals.add(1, {"outcome": "received"})
    logger.info("a refused upload was sent for review: %s", row.id)


def quarantined_file(row: UploadRefusal) -> Path | None:
    """The kept copy of an appealed file, while it is kept."""
    if not row.quarantine_path:
        return None
    path = review_root() / os.path.basename(row.quarantine_path)
    return path if path.is_file() else None


def _remove_copy(row: UploadRefusal) -> None:
    if row.quarantine_path:
        (review_root() / os.path.basename(row.quarantine_path)).unlink(missing_ok=True)
    row.quarantine_path = None


def decide(db: Session, row: UploadRefusal, decision: str, by: str) -> None:
    """A reviewer's decision; the kept copy is removed either way."""
    from wizard_api import ops_metrics

    if decision not in (DECISION_ALLOWED, DECISION_UPHELD):
        raise ValueError(f"decision is {DECISION_ALLOWED} or {DECISION_UPHELD}")
    row.decision = decision
    row.decided_at = datetime.now(UTC)
    row.decided_by = by.strip()[:64]
    if decision == DECISION_ALLOWED:
        db.execute(
            insert(UploadAllowance)
            .values(owner_id=row.owner_id, sha256=row.sha256, refusal_id=row.id)
            .on_conflict_do_nothing()
        )
    else:
        # A decision replaces an earlier one; an upheld file is not allowed.
        allowance = db.get(UploadAllowance, {"owner_id": row.owner_id, "sha256": row.sha256})
        if allowance is not None and allowance.refusal_id == row.id:
            db.delete(allowance)
    _remove_copy(row)
    db.commit()
    ops_metrics.upload_decisions.add(1, {"outcome": decision})


def due_for_purge(db: Session, now: datetime | None = None) -> list[UploadRefusal]:
    """Refusals whose kept copy is to go: decided, or appealed over ``QUARANTINE_DAYS`` ago."""
    cutoff = (now or datetime.now(UTC)) - timedelta(days=QUARANTINE_DAYS)
    stmt = select(UploadRefusal).where(
        UploadRefusal.quarantine_path.is_not(None),
        (UploadRefusal.decision.is_not(None)) | (UploadRefusal.appealed_at < cutoff),
    )
    return list(db.scalars(stmt).all())


#: A file is stray only once it is this old: an appeal writes its file before
#: its record is committed.
STRAY_AFTER_SECONDS = 3600


def stray_files(db: Session, now: datetime | None = None) -> list[Path]:
    """Files in the review folder no record keeps, older than an hour."""
    root = review_root()
    cutoff = (now or datetime.now(UTC)).timestamp() - STRAY_AFTER_SECONDS
    try:
        names = [
            e.name
            for e in os.scandir(root)
            if not e.is_dir(follow_symlinks=False)
            and e.stat(follow_symlinks=False).st_mtime < cutoff
        ]
    except FileNotFoundError:
        return []
    kept = set(
        db.scalars(
            select(UploadRefusal.quarantine_path).where(UploadRefusal.quarantine_path.is_not(None))
        ).all()
    )
    return [root / n for n in names if n not in kept]


def purge(db: Session, *, now: datetime | None = None, apply: bool = True) -> list[str]:
    """Remove the kept copies that are due, and files no record keeps.

    Returns the references (and ``stray`` for files without a record) of what
    was, or without ``apply`` would be, removed."""
    due = due_for_purge(db, now)
    stray = stray_files(db, now)
    if apply:
        for row in due:
            _remove_copy(row)
        db.commit()
        for path in stray:
            path.unlink(missing_ok=True)
    return [str(row.id) for row in due] + ["stray"] * len(stray)


def purge_at_startup() -> None:
    from wizard_api.db import SessionLocal

    try:
        with SessionLocal() as db:
            removed = purge(db)
        if removed:
            logger.info("review folder: %d kept file(s) removed", len(removed))
    except Exception:  # noqa: BLE001 - the next purge tries again
        logger.warning("the review folder could not be cleaned at startup", exc_info=True)


def refused_answer(exc: content_safety.RefusedContentError):
    """The 422 for a refused upload, with the reference to ask for a review by."""
    from wizard_api.errors import api_error

    extra = {"reference": exc.reference} if exc.reference else {}
    return api_error(422, "input_unsafe", str(exc), **extra)
