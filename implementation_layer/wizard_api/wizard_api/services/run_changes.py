"""What has changed in the PoC package since the latest test run started.

The agent writes the package's code and mends it after a run, and the next run
executes it. The files are kept as a run starts (``models.RunPackage``), and the
PoC tab shows what differs from them before the next one.
"""

from __future__ import annotations

import difflib
import hashlib
import os
import uuid
from typing import Any

from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from wizard_api.models import RunPackage
from wizard_api.services import poc_service

#: Text kept of one package; past it a file is kept as its digest only.
MAX_KEPT_BYTES = 2 * 1024 * 1024
#: Lines of a file, before or after, past which it is not compared line by line.
MAX_COMPARED_LINES = 3000
#: Characters of a diff the answer carries, for one file and for all of them.
MAX_DIFF_CHARS = 40_000
MAX_ANSWER_CHARS = 400_000


def files_of(poc: str) -> dict[str, dict[str, Any]]:
    """Each file a test run is tied to (``poc_service.version_files``): its digest, and its text.

    ``text`` is None for a file that is not text or is too large to keep.
    """
    kept = 0
    found: dict[str, dict[str, Any]] = {}
    for name in poc_service.version_files(poc):
        with open(os.path.join(poc, name), "rb") as fh:
            data = fh.read()
        text = None
        if len(data) <= poc_service.MAX_PACKAGE_FILE_BYTES and kept + len(data) <= MAX_KEPT_BYTES:
            text = _text(data)
        if text is not None:
            kept += len(data)
        found[name.replace(os.sep, "/")] = {
            "sha256": hashlib.sha256(data).hexdigest(),
            "text": text,
        }
    return found


def _text(data: bytes) -> str | None:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return None if "\x00" in text else text


def remember(db: Session, session_id: uuid.UUID, files: dict[str, dict[str, Any]]) -> None:
    """Keep ``files`` as the package of the session's latest run. The caller commits."""
    row = insert(RunPackage).values(session_id=session_id, content={"files": files})
    db.execute(
        row.on_conflict_do_update(
            index_elements=[RunPackage.session_id],
            set_={"content": row.excluded.content, "started_at": func.now()},
        )
    )


def of_latest_run(db: Session, session_id: uuid.UUID) -> dict[str, dict[str, Any]] | None:
    """The files the session's latest run was started on; None when none is kept."""
    row = db.get(RunPackage, session_id, populate_existing=True)
    return None if row is None else row.content["files"]


def changes(
    before: dict[str, dict[str, Any]], now: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    """The files that differ, the code first, each with its lines before and after.

    ``diff`` is None where the lines cannot be shown (not text, or too large),
    and ``cut`` says that it goes on past what is here.
    """
    names = [
        n
        for n in sorted({*before, *now}, key=lambda n: (not poc_service.is_package_code(n), n))
        if before.get(n, {}).get("sha256") != now.get(n, {}).get("sha256")
    ]
    left = MAX_ANSWER_CHARS
    found = []
    for name in names:
        old, new = before.get(name), now.get(name)
        lines = _diff(old["text"] if old else "", new["text"] if new else "")
        entry: dict[str, Any] = {
            "path": name,
            "status": "added" if old is None else "removed" if new is None else "changed",
            "code": poc_service.is_package_code(name),
            "added": None,
            "removed": None,
            "diff": None,
            "cut": False,
        }
        if lines is not None:
            entry["added"] = sum(line.startswith("+") for line in lines)
            entry["removed"] = sum(line.startswith("-") for line in lines)
            text = "\n".join(lines)
            entry["diff"] = text[: min(MAX_DIFF_CHARS, left)]
            entry["cut"] = len(entry["diff"]) < len(text)
            left -= len(entry["diff"])
        found.append(entry)
    return found


def _diff(old: str | None, new: str | None) -> list[str] | None:
    """The unified diff without its file header; None when the texts cannot be compared."""
    if old is None or new is None:
        return None
    # By "\n" alone, so a changed line ending is a changed line. No text is no line.
    before, after = (text.split("\n") if text else [] for text in (old, new))
    if max(len(before), len(after)) > MAX_COMPARED_LINES:
        return None
    return list(difflib.unified_diff(before, after, lineterm=""))[2:]
