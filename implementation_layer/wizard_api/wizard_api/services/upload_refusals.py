"""Content check refusals: their records, a person's appeal and a reviewer's decision.

When the content check (``content_safety``) refuses an upload, a row in
``upload_refusals`` records it without the file: whose and where, the type,
size and SHA-256 of the bytes as uploaded, and the category, severity and level
in force. Its id is the reference the person is shown in the 422 answer.

The person may ask a person to review it, once per refusal and at most
``APPEALS_PER_DAY`` times a day: a short note and the same file again (its
SHA-256 must match the record). That file is kept in the review folder
(``review_root``), outside every session folder, a directory only the api
reads (0700, files 0600), on a volume that outlives the pod; the
agent, the sandbox and the other routes never
see it. It is removed when a reviewer decides, or after ``QUARANTINE_DAYS``
days, whichever is first, and encrypted with the database's key
(``WIZARD_DATA_KEYS``) while it is kept. An appeal is turned away (503) while the review
folder is near its size limit (``REVIEW_MAX_BYTES``); the record stays, so it
can be sent again later.

A record goes with its session (``remove_for_session``, from the session's
removal) or after the session retention (``WIZARD_SESSION_RETENTION_DAYS``,
90 days by default), with the allowances made from it. ``purge`` does that and
removes the kept copies that are due and the reviewers' exports older than an
hour: at startup, every ``PURGE_EVERY_SECONDS`` while the api runs, on every
appeal and from the operator command.

An admin decides in the settings (``routers/admin.py``) or an operator with
``python -m wizard_api.upload_review``: ``allow``
records that this owner may upload this exact file, and the content check is
then skipped for that owner and SHA-256 only (the malware scan and every other
check still run); ``uphold`` keeps it refused.
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import logging
import os
import shutil
import unicodedata
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import InvalidRequestError
from sqlalchemy.orm import Session

from wizard_api import config, data_crypto
from wizard_api.errors import api_error
from wizard_api.models import UploadAllowance, UploadRefusal
from wizard_api.models.upload_refusal import (
    DECISION_ALLOWED,
    DECISION_UPHELD,
    MAX_APPEAL_NOTE_CHARS,
)
from wizard_api.services import content_safety, org_settings

logger = logging.getLogger(__name__)

QUARANTINE_DAYS = 14
APPEALS_PER_DAY = 5
REVIEW_ROOT_ENV = "WIZARD_UPLOAD_REVIEW_ROOT"
#: The most the review folder may hold before an appeal is turned away. Kept
#: well under the size of its volume (2Gi in ``deploy/openshift/pvc-upload-review.yaml``).
#: Change the two together.
REVIEW_MAX_BYTES = 1536 * 1024 * 1024
#: The reviewers' copies (``upload_review export``), under the review folder.
EXPORTS_DIR = "exports"
#: An export is removed once it is this old.
EXPORT_KEEP_SECONDS = 3600
#: How often the running api purges (``purge_periodically``).
PURGE_EVERY_SECONDS = 3600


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


class ReviewFullError(AppealError):
    """The review folder is near its limit; the record stays for a later appeal."""

    status = 503
    code = "review_full"


def review_root() -> Path:
    """The review folder: ``files`` under ``WIZARD_UPLOAD_REVIEW_ROOT``, else under
    ``upload-review`` beside the sessions root (``/data/upload-review`` in the image).

    A folder of its own, as the one above it may be a volume's mount point, which
    belongs to root: the api can write there but not change its mode."""
    raw = os.getenv(REVIEW_ROOT_ENV, "").strip()
    above = Path(raw) if raw else config.get_session_output_root().parent / "upload-review"
    return above / "files"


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
    *,
    appealable: bool = True,
) -> bool:
    """``content_safety.check_upload`` of ``data``, for the owner of ``session``.

    The database connection is given back before the check, which can wait long for
    its service, and ``session`` is read again after it: 404 when it was removed
    meanwhile. 429 once the owner's files took the hour's requests.

    ``uploaded`` is the file as the person sent it (before image metadata is
    removed): its SHA-256 is what an appeal and an allowance are matched by.
    Skipped for a file a reviewer allowed this owner. A refusal is recorded and
    its reference set on the error, unless ``appealable`` is false (a file the
    wizard made, which its owner never held). Returns whether the file was
    checked and passed, or allowed by a reviewer; False while the check is off
    or does not take ``kind``."""
    from wizard_api import ops_metrics

    # An admin's switch is in force on every worker within its TTL.
    await in_database(db, org_settings.refresh)
    if not content_safety.enabled() or not content_safety.checks_kind(kind):
        await content_safety.check_upload(kind, data)
        return False
    sha256 = await asyncio.to_thread(digest, uploaded)
    owner, session_id = session.user_id, session.id
    # The connection is given back after it: the check can wait long for its service.
    if await in_database(db, is_allowed, owner, sha256):
        ops_metrics.uploads_content_checked.add(1, {"result": "allowed_by_review"})
        logger.info("upload not content-checked: a reviewer allowed this file for its owner")
        return True
    try:
        await content_safety.check_upload(kind, data, owner)
    except content_safety.ContentCheckLimitError as exc:
        raise api_error(
            429,
            "upload_rate_limited",
            str(exc),
            headers={"Retry-After": str(exc.retry_after_s)},
        ) from exc
    except content_safety.RefusedContentError as exc:
        await in_database(db, _read_again, session)
        if not appealable:
            raise
        try:
            write = functools.partial(
                record,
                owner=owner,
                session_id=session_id,
                case_id=case_id,
                kind=kind,
                uploaded=uploaded,
                refusal=exc,
            )
            exc.reference = await in_database(db, write)
        except Exception:  # noqa: BLE001 - the upload stays refused without a reference
            logger.error("a content check refusal could not be recorded", exc_info=True)
        raise
    await in_database(db, _read_again, session)
    return True


@asynccontextmanager
async def connection_given_back(db: Session, session) -> AsyncIterator[None]:
    """Hold no database connection while a file's own checks wait for a thread
    or the scanner; ``session`` is read again after they pass, 404 when it was removed
    meanwhile. Nothing may be written yet: the commit is only for the connection."""
    _give_back(db)
    yield
    await in_database(db, _read_again, session)


#: Threads for the uploads' own reads and writes. When every connection is taken a read
#: waits for one: on the event loop it would stop the whole api, and in asyncio's
#: threads it would take the place of the work that gives connections back.
_database = ThreadPoolExecutor(max_workers=4, thread_name_prefix="upload-database")


async def in_database(db: Session, work: Callable, *args):
    """``work(db, *args)`` off the event loop, and the connection given back after it."""

    def run():
        try:
            with _still_loaded(db):
                done = work(db, *args)
                db.commit()
        except BaseException:
            db.rollback()
            raise
        return done

    return await asyncio.get_running_loop().run_in_executor(_database, run)


def _give_back(db: Session) -> None:
    with _still_loaded(db):
        db.commit()


@contextmanager
def _still_loaded(db: Session) -> Iterator[None]:
    """What was read stays readable after a commit, instead of the next use of a row
    taking a connection to read it again."""
    before, db.expire_on_commit = db.expire_on_commit, False
    try:
        yield
    finally:
        db.expire_on_commit = before


def _read_again(db: Session, session) -> None:
    try:
        db.refresh(session)
    except InvalidRequestError as exc:
        raise HTTPException(status_code=404, detail="session not found") from exc


def find(db: Session, reference: str, session_id: uuid.UUID | None = None):
    try:
        ref = uuid.UUID(str(reference))
    except ValueError:
        return None
    row = db.get(UploadRefusal, ref)
    if row is None or (session_id is not None and row.session_id != session_id):
        return None
    return row


#: Characters that change how text around them is shown (bidirectional controls).
_BIDI_CONTROLS = frozenset("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


def clean_note(note: str) -> str:
    """The note as stored: line breaks as LF, other control characters
    removed, at most ``MAX_APPEAL_NOTE_CHARS``."""
    text = note.replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ")
    text = "".join(
        c
        for c in text
        if c == "\n" or (unicodedata.category(c) != "Cc" and c not in _BIDI_CONTROLS)
    )
    return text.strip()[:MAX_APPEAL_NOTE_CHARS]


def _appeals_today(db: Session, owner: str, now: datetime) -> int:
    return (
        db.scalar(
            select(func.count())
            .select_from(UploadRefusal)
            .where(
                UploadRefusal.owner_id == owner,
                UploadRefusal.appealed_at > now - timedelta(days=1),
            )
        )
        or 0
    )


def _refuse_unless_taken(db: Session, row: UploadRefusal, data: bytes, now: datetime) -> None:
    """Raise the ``AppealError`` an appeal of ``row`` with ``data`` gets, if any."""
    from wizard_api import ops_metrics

    # Taken once; again only when its kept file was lost before anyone decided
    # (the review folder of a replaced pod starts empty).
    lost = row.quarantine_path is not None and quarantined_file(row) is None
    if row.decision is not None or (row.appealed_at is not None and not lost):
        ops_metrics.upload_appeals.add(1, {"outcome": "already_appealed"})
        raise AlreadyAppealedError("this refusal has already been sent for review")
    if _appeals_today(db, row.owner_id, now) >= APPEALS_PER_DAY:
        ops_metrics.upload_appeals.add(1, {"outcome": "rate_limited"})
        raise AppealLimitError(
            f"at most {APPEALS_PER_DAY} files can be sent for review in a day; try again tomorrow"
        )
    if digest(data) != row.sha256:
        ops_metrics.upload_appeals.add(1, {"outcome": "file_differs"})
        raise FileDiffersError("attach the same file that was refused")


def precheck(db: Session, row: UploadRefusal, data: bytes) -> None:
    """The appeal's own checks before the file is scanned, so a request that
    would be turned away costs no scan. ``appeal`` checks again under its locks."""
    try:
        _refuse_unless_taken(db, row, data, datetime.now(UTC))
    finally:
        db.rollback()


def folder_size(root: Path) -> int:
    """The bytes in the review folder, its exports included."""
    total = 0
    for folder, _dirs, files in os.walk(root):
        for name in files:
            try:
                total += os.lstat(os.path.join(folder, name)).st_size
            except OSError:
                pass
    return total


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
    # One owner's appeals one at a time, so two at once cannot both pass the
    # day's count; held until the commit or rollback below.
    db.execute(select(func.pg_advisory_xact_lock(func.hashtext(row.owner_id))))
    # Locked and read again, so two appeals of one refusal cannot both be taken.
    row = db.execute(
        select(UploadRefusal)
        .where(UploadRefusal.id == row.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one()
    try:
        _refuse_unless_taken(db, row, data, now)
    except AppealError:
        db.rollback()
        raise
    root = _ensure_root()
    name = str(row.id)
    (root / name).unlink(missing_ok=True)
    if folder_size(root) + len(data) > REVIEW_MAX_BYTES:
        db.rollback()
        ops_metrics.upload_appeals.add(1, {"outcome": "review_full"})
        logger.error("the review folder is full: an appeal was turned away")
        raise ReviewFullError(
            "review cannot take files right now; send the file for review again later"
        )
    fd = os.open(root / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data_crypto.seal_file(data, f"upload_review.{name}"))
        row.appeal_note = clean_note(note) or None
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


def read_copy(row: UploadRefusal) -> bytes | None:
    """The kept file as the person sent it, for the reviewer; None once it is gone,
    or encrypted for a key that is no longer listed."""
    path = quarantined_file(row)
    if path is None:
        return None
    try:
        stored = path.read_bytes()
    except FileNotFoundError:
        return None
    try:
        return data_crypto.open_file(stored, f"upload_review.{path.name}")
    except data_crypto.DataKeyError:
        logger.error("a file kept for review does not open with the data keys", exc_info=True)
        return None


def reseal(db: Session) -> int:
    """Write the kept files again that are not on the current data key (or, while
    values are written plain, not plain); returns how many. Before the api serves
    (``data_crypto.start``), so a replaced key is no longer needed for them."""
    written = 0
    for row in db.scalars(select(UploadRefusal).where(UploadRefusal.quarantine_path.is_not(None))):
        path = quarantined_file(row)
        if path is None or data_crypto.file_is_current(path):
            continue
        data = read_copy(row)
        if data is None:
            continue
        fresh = path.with_name(f"{path.name}.new")
        fresh.unlink(missing_ok=True)
        fd = os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as out:
            out.write(data_crypto.seal_file(data, f"upload_review.{path.name}"))
        os.replace(fresh, path)
        written += 1
    return written


def waiting(db: Session) -> list[UploadRefusal]:
    """The refusals a person asked a review of and nobody decided, oldest first."""
    return list(
        db.scalars(
            select(UploadRefusal)
            .where(UploadRefusal.appealed_at.is_not(None), UploadRefusal.decision.is_(None))
            .order_by(UploadRefusal.appealed_at)
        )
    )


def reviews_of_session(db: Session, session_id: uuid.UUID) -> list[UploadRefusal]:
    """A session's refusals its owner asked a review of, newest first."""
    return list(
        db.scalars(
            select(UploadRefusal)
            .where(UploadRefusal.session_id == session_id, UploadRefusal.appealed_at.is_not(None))
            .order_by(UploadRefusal.appealed_at.desc())
        )
    )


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
            .on_conflict_do_update(
                index_elements=[UploadAllowance.owner_id, UploadAllowance.sha256],
                set_={"refusal_id": row.id},
            )
        )
    else:
        # The latest decision on a file holds, also one made on another refusal of it.
        allowance = db.get(UploadAllowance, {"owner_id": row.owner_id, "sha256": row.sha256})
        if allowance is not None:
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


def exports_dir() -> Path:
    return review_root() / EXPORTS_DIR


def old_exports(now: datetime | None = None) -> list[Path]:
    """Reviewers' copies older than ``EXPORT_KEEP_SECONDS``."""
    cutoff = (now or datetime.now(UTC)).timestamp() - EXPORT_KEEP_SECONDS
    try:
        entries = list(os.scandir(exports_dir()))
    except FileNotFoundError:
        return []
    return [Path(e.path) for e in entries if e.stat(follow_symlinks=False).st_mtime < cutoff]


def _retention_days() -> int:
    from wizard_api.session_admin import retention_days

    return retention_days()


def expired(db: Session, now: datetime | None = None) -> list[UploadRefusal]:
    """Records older than the session retention."""
    cutoff = (now or datetime.now(UTC)) - timedelta(days=_retention_days())
    return list(db.scalars(select(UploadRefusal).where(UploadRefusal.created_at < cutoff)).all())


def _delete_records(db: Session, rows: list[UploadRefusal]) -> None:
    """Remove ``rows``, the allowances made from them and their kept files; no commit."""
    if not rows:
        return
    ids = [row.id for row in rows]
    for row in rows:
        _remove_copy(row)
    db.execute(delete(UploadAllowance).where(UploadAllowance.refusal_id.in_(ids)))
    db.execute(delete(UploadRefusal).where(UploadRefusal.id.in_(ids)))


def remove_for_session(db: Session, session_id: uuid.UUID) -> None:
    """Remove a session's records, their allowances and kept files; the caller commits."""
    rows = list(db.scalars(select(UploadRefusal).where(UploadRefusal.session_id == session_id)))
    _delete_records(db, rows)


def move_owner(db: Session, legacy: str, owner: str) -> None:
    """Move records and allowances from ``legacy`` to ``owner``; the caller commits.

    An allowance ``owner`` holds already for the same file stays, the legacy one goes."""
    db.execute(
        update(UploadRefusal)
        .where(UploadRefusal.owner_id == legacy)
        .values(owner_id=owner)
        .execution_options(synchronize_session=False)
    )
    held = select(UploadAllowance.sha256).where(UploadAllowance.owner_id == owner)
    db.execute(
        delete(UploadAllowance)
        .where(UploadAllowance.owner_id == legacy, UploadAllowance.sha256.in_(held))
        .execution_options(synchronize_session=False)
    )
    db.execute(
        update(UploadAllowance)
        .where(UploadAllowance.owner_id == legacy)
        .values(owner_id=owner)
        .execution_options(synchronize_session=False)
    )


def purge(db: Session, *, now: datetime | None = None, apply: bool = True) -> list[str]:
    """Remove the kept copies that are due, files no record keeps, old
    exports, and records (with their allowances) past the session retention.

    Returns the references of what was, or without ``apply`` would be, removed:
    a kept copy by its reference, a record by ``record <reference>``, and
    ``stray`` and ``export`` for files without a record."""
    now = now or datetime.now(UTC)
    due = due_for_purge(db, now)
    old = expired(db, now)
    stray = stray_files(db, now)
    exports = old_exports(now)
    cutoff = now - timedelta(days=_retention_days())
    if apply:
        for row in due:
            _remove_copy(row)
        _delete_records(db, old)
        # Also an allowance whose record went before records were removed with it.
        db.execute(delete(UploadAllowance).where(UploadAllowance.created_at < cutoff))
        db.commit()
        for path in stray:
            path.unlink(missing_ok=True)
        for path in exports:
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)
    return (
        [str(row.id) for row in due]
        + [f"record {row.id}" for row in old]
        + ["stray"] * len(stray)
        + ["export"] * len(exports)
    )


def run_purge() -> None:
    """One ``purge`` in a database session of its own; a failure is logged."""
    from wizard_api.db import SessionLocal

    try:
        with SessionLocal() as db:
            removed = purge(db)
        if removed:
            logger.info("review folder: %d item(s) removed", len(removed))
    except Exception:  # noqa: BLE001 - the next purge tries again
        logger.warning("the review folder could not be cleaned", exc_info=True)


async def purge_periodically(every: float = PURGE_EVERY_SECONDS) -> None:
    """``run_purge`` every ``every`` seconds until cancelled (the api's lifespan)."""
    while True:
        await asyncio.sleep(every)
        await asyncio.to_thread(run_purge)


def refused_answer(exc: content_safety.RefusedContentError):
    """The 422 for a refused upload, with the reference to ask for a review by."""
    extra = {"reference": exc.reference} if exc.reference else {}
    return api_error(422, "content_refused", str(exc), **extra)
