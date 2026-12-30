"""Send a session's files to the AIOps stack, so a judge can read a session from MLflow.

A judge needs more than the chat: the approved blueprint, the test files, each
test run's log and output files, and the package; and for the PoC's own answers,
each case's input files, what its run answered and what a reviewer decided on it.
This module sends one ``wizard.file`` span per file, through the same collector as
every other span, and one ``wizard.review`` span per review, with its numbers.

What a span carries, by what the deployment and the session's user allow:

- nothing at all, for a session whose user did not allow storing;
- otherwise the file's kind, size and SHA-256 hash, and whether it is text; a run's
  output and a review send the hash only where their text may go;
- its name, except for a test file the user uploaded and a run's output or package
  file, which can be named after one: that name is the user's own words
  (``cv-matti-virtanen.pdf``), so it goes only where its text may;
- its text only where the deployment switched on both chat text
  (``WIZARD_AIOPS_RECORD_TEXT``) and file text (``WIZARD_AIOPS_RECORD_FILE_CONTENT``,
  off by default), and the user allowed storing under a notice that names the files.

A binary file never sends its content. Text has its keys and passwords
(``key_removal``), phone numbers, e-mail addresses and personal identity codes
(``contact_details``) removed and is cut at
``CONTENT_MAX_CHARS``, with ``CUT_MARKER`` at the end and the span's
``gaik.file.content.truncated`` set.

Why span attributes and not MLflow trace artifacts: every span goes through the
collector, which pseudonymises the session id and drops text from every other
way in. An artifact would go to MLflow directly, with MLflow credentials in the
API and none of those rules. The collector takes a request of at most 4 MiB from
the wizard API, and the exporter sends spans in batches, so one file sends at most
``CONTENT_MAX_CHARS`` characters and one ``record_files`` call at most
``CALL_CONTENT_MAX_CHARS``: beyond that a file goes with its size and hash only.
MLflow itself stores a span's attributes as unbounded text and sets no limit of
its own on a request (3.17.2).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from wizard_api import config, telemetry
from wizard_api.services.contact_details import remove_contact_details
from wizard_api.services.key_removal import names_a_credential, remove_keys
from wizard_api.services.session_names import Names, names_of, without_names
from wizard_api.session_state import RECORDING_STORED, files_may_be_stored

logger = logging.getLogger(__name__)

KINDS = ("plan", "input", "run_log", "run_output", "package", "review")
#: Kinds whose file names the user wrote, sent only where the text may be. A run's
#: output file is often named after the test file it was made from, and so can a file
#: of the package be (an expected answer in ``evals/ground_truth``).
_NAMED_BY_USER = frozenset({"input", "run_output", "package"})
#: Kinds whose hash, like their text, goes only where the text may.
_HASH_WITH_TEXT = frozenset({"run_output", "review"})

#: The most text one file sends, in characters (at most 4 bytes each in UTF-8).
CONTENT_MAX_CHARS = 32_000
#: The most text one ``record_files`` call sends, over all its files: well under
#: the collector's 4 MiB a request, with room for the other spans of a batch.
CALL_CONTENT_MAX_CHARS = 256_000
#: Put after text that was cut.
CUT_MARKER = "\n[cut: the rest of this file was not sent]"
#: How far past the cut the text is cleaned first, so a phone number that straddles
#: the cut is still seen whole.
_CLEAN_MARGIN = 256
#: A character written as an escape in JSON or code, also inside a string inside JSON.
_UNICODE_ESCAPE = re.compile(r"(?<!\\)\\+u([0-9a-fA-F]{4})")
#: Only from a run of backslashes' first one: a long run is then read once.
#: An escape that ends a word: a line break, a tab, or a character not written out above.
_BREAK_ESCAPE = re.compile(r"((?<!\\)\\+(?:[abfnrtv]|u[0-9a-fA-F]{4}))")
#: A line of base64 as the sandbox prints a file (76 characters, or one long line).
_BASE64_LINE = re.compile(r"^[A-Za-z0-9+/]{60,}={0,2}$\n?", re.MULTILINE)
_EXTENSION = re.compile(r"\.[A-Za-z0-9]{1,10}$")


@dataclass(frozen=True)
class SentFile:
    """What one file's span said, for a caller's own tests and logs."""

    kind: str
    name: str | None
    size: int
    sha256: str | None
    is_text: bool
    content_chars: int
    truncated: bool


def session_stored(session: Any) -> bool:
    """Whether the session's user allowed storing its data at all."""
    return getattr(session, "aiops_recording", None) == RECORDING_STORED


def content_allowed(session: Any) -> bool:
    """Whether a file's text may go with it for this session."""
    return config.trace_file_content_enabled() and files_may_be_stored(
        getattr(session, "aiops_recording", None) or "",
        getattr(session, "aiops_notice_version", None) or 0,
    )


def _as_text(data: bytes) -> str | None:
    """``data`` as text, or None when it is not UTF-8 text (a PDF, an image).

    A PDF written without compression can be valid UTF-8 with its words readable in
    it, so a PDF is told by how it starts, as the upload check tells it.
    """
    if data.startswith(b"%PDF-") or b"\x00" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _shown_name(kind: str, name: str, with_content: bool) -> str | None:
    """The name a span may carry: cleaned like text, and for a user's own file only
    with its text; otherwise its extension alone, or none."""
    if kind not in _NAMED_BY_USER or with_content:
        return remove_contact_details(name)
    extension = _EXTENSION.search(name)
    return f"file{extension.group(0).lower()}" if extension else None


def _written_out(escape: re.Match[str]) -> str:
    """The character of a ``\\uXXXX`` escape, or the escape where it must stay one."""
    character = chr(int(escape[1], 16))
    readable = character.isprintable() or character in "\u00a0\u2009\u202f"
    return character if readable and character not in "\"'\\" else escape[0]


def _without_contact_details(text: str) -> str:
    """``text`` as ``remove_contact_details`` leaves it, also where it is JSON or code.

    There a line break is a backslash and an ``n``, and the filter takes the ``n``
    right before a number for a part of a word and keeps the number. So the text
    between two such escapes is cleaned on its own.
    """
    parts = _BREAK_ESCAPE.split(text)
    parts[::2] = [remove_contact_details(part) for part in parts[::2]]
    return "".join(parts)


def cleaned_text(
    text: str, limit: int, marker: str = CUT_MARKER, names: Names = ()
) -> tuple[str, bool]:
    """``text`` cleaned of keys, ``names`` and contact details and cut at ``limit`` characters,
    with ``marker`` after a text that was cut, and whether it was."""
    size = limit + _CLEAN_MARGIN
    # Six characters of an escape become one.
    written = _UNICODE_ESCAPE.sub(_written_out, text[: 6 * size])
    window = written[:size]
    # Keys first: a key can hold a name, and is not known as one without it.
    cleaned = _without_contact_details(without_names(remove_keys(window), names))
    if len(window) == len(written) and len(text) <= 6 * size:
        return (cleaned, False) if len(cleaned) <= limit else (cleaned[:limit] + marker, True)
    # The window's end can hold the first half of a number, which the filter keeps:
    # cleaning made the text shorter, so that end is cut by its own length.
    return cleaned[: max(0, min(limit, len(cleaned) - _CLEAN_MARGIN))] + marker, True


def record_file(
    session: Any,
    kind: str,
    name: str,
    data: bytes,
    *,
    run_id: str | None = None,
    case_id: str | None = None,
    blueprint_version: int | None = None,
    content_budget: int = CONTENT_MAX_CHARS,
    counts: dict[str, int] | None = None,
) -> SentFile | None:
    """Send one of ``session``'s files as a ``wizard.file`` span.

    ``kind`` is one of ``KINDS``; ``run_id`` names the test run a log or output
    file came from; ``case_id`` the case an input, answer or review belongs to;
    ``blueprint_version`` the version a plan or package belongs to.
    ``content_budget`` is the most text this file may still send; ``counts`` are
    numbers to put on the span beside it (``gaik.*`` names). Returns what was
    sent, or None when the session's user did not allow storing.
    """
    if kind not in KINDS:
        raise ValueError(f"unknown file kind: {kind}")
    if not session_stored(session):
        return None
    session_id = str(getattr(session, "id", None) or getattr(session, "session_id", ""))
    text = _as_text(data)
    may_show = content_allowed(session)
    allowed = text is not None and may_show
    with_content = allowed and content_budget > 0
    names = names_of(session)
    shown = _shown_name(kind, name, may_show)
    if shown is not None:
        shown = without_names(shown, names)
    # A file past the call's budget sends no text, and says it was cut.
    content, truncated = ("", allowed and bool(text) and not with_content)
    if with_content:
        content, truncated = cleaned_text(text, min(content_budget, CONTENT_MAX_CHARS), names=names)
    # The session is allowed here as on a request (``name_session``): a run's result
    # is sent from a task outside any request, and the guard drops a span whose
    # session it does not know as stored.
    telemetry.recording.allow(session_id)
    attributes: dict = {
        "gaik.session.id": session_id,
        telemetry.FILE_KIND: kind,
        telemetry.FILE_SIZE: len(data),
        telemetry.FILE_IS_TEXT: text is not None,
    }
    digest = None
    if may_show or kind not in _HASH_WITH_TEXT:
        digest = attributes[telemetry.FILE_SHA256] = hashlib.sha256(data).hexdigest()
    if shown is not None:
        attributes[telemetry.FILE_NAME] = shown
    if with_content:
        attributes[telemetry.FILE_CONTENT] = content
    if truncated:
        attributes[telemetry.FILE_CONTENT_TRUNCATED] = True
    if run_id:
        attributes["gaik.sandbox.run_id"] = telemetry.run_ref(run_id)
    if case_id:
        attributes[telemetry.CASE_ID] = telemetry.case_ref(case_id)
    for key, count in (counts or {}).items():
        if key.startswith("gaik.") and isinstance(count, int):
            attributes[key] = count
    with telemetry.tracer.start_as_current_span(telemetry.FILE_SPAN) as span:
        span.set_attributes(attributes)
        telemetry.name_blueprint_version(blueprint_version, span)
    return SentFile(
        kind=kind,
        name=shown,
        size=len(data),
        sha256=digest,
        is_text=text is not None,
        content_chars=len(content),
        truncated=truncated,
    )


def record_files(
    session: Any,
    kind: str,
    files: Iterable[tuple[str, bytes]],
    *,
    run_id: str | None = None,
    blueprint_version: int | None = None,
) -> list[SentFile]:
    """Send several files of one kind, as ``record_file`` does, with at most
    ``CALL_CONTENT_MAX_CHARS`` of text over all of them. A file past that budget
    goes with its size and hash only, marked as cut when it had text to send."""
    sent: list[SentFile] = []
    budget = CALL_CONTENT_MAX_CHARS
    for name, data in files:
        result = record_file(
            session,
            kind,
            name,
            data,
            run_id=run_id,
            blueprint_version=blueprint_version,
            content_budget=budget,
        )
        if result is None:
            return sent
        sent.append(result)
        budget -= result.content_chars
    return sent


def sent_safely(send: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
    """Call ``send``; a failure is logged and never fails the request that sent it."""
    try:
        send(*args, **kwargs)
    except Exception:
        logger.warning("A file for AIOps was not sent", exc_info=True)


#: The gates whose approval fixes the plan: the blueprint as the user approved it.
PLAN_GATES = frozenset({"gate_1", "gate_2"})


def record_approved_plan(session: Any) -> SentFile | None:
    """Send the content of the session's active blueprint version, as approved."""
    version = session.active_version
    found = next((v for v in session.blueprint_versions if v.version == version), None)
    if found is None:
        return None
    data = json.dumps(found.content, indent=2, ensure_ascii=False).encode()
    return record_file(
        session, "plan", f"blueprint-v{version}.json", data, blueprint_version=version
    )


#: The runs this process sent, oldest first: a run followed in two tabs is sent once.
_sent_runs: dict[str, None] = {}
_SENT_RUNS_MAX = 10_000

#: On a run's log span: how many items of the run wait for a person's decision.
RUN_PENDING_ITEMS = "gaik.run.pending_items"


def _log_without_output(log: str) -> str:
    """A run's log without the output files the sandbox prints after it.

    They are printed as text and once more as base64, where ``remove_contact_details``
    sees nothing and a PDF counts as text. Each output file has a span of its own.
    A saved log is the end of a longer one: where its first marker is not the one that
    opens the output, all before that marker is output too, and none of it is sent.
    Where the cut left no marker, lines that can only be base64 are left out.
    """
    from wizard_api.services import case_service

    markers = (
        case_service.OUTPUT_BEGIN,
        case_service.OUTPUT_END,
        case_service.FILES_BEGIN,
        case_service.FILES_END,
    )
    found = [(at, marker) for marker in markers if (at := log.find(marker)) >= 0]
    if found:
        at, marker = min(found)
        return log[:at] if marker == case_service.OUTPUT_BEGIN else ""
    return _BASE64_LINE.sub("", log)


def record_run(session: Any, run_id: str, spec: dict[str, Any] | None = None) -> list[SentFile]:
    """Send a finished test run as the session saved it (``run_context.save``): its
    log up to its output, with how many items wait for a reviewer, and each of its
    output files."""
    from wizard_api.services import case_service, run_context

    if not session_stored(session) or run_context.saved(session.output_dir, run_id) is None:
        return []
    if not _first_send(session, run_id):
        return []
    with open(os.path.join(run_context.run_dir(session.output_dir, run_id), "log.txt"), "rb") as fh:
        log = fh.read()
    texts, downloads = run_context.saved_output(session.output_dir, run_id) or ({}, {})
    parsed = case_service.parse_run_output(
        log.decode("utf-8", "replace"), spec, run_id=run_id, files=texts
    )
    version = getattr(session, "active_version", None)
    sent = [
        record_file(
            session,
            "run_log",
            "log.txt",
            _log_without_output(log.decode("utf-8", "replace")).encode(),
            run_id=run_id,
            blueprint_version=version,
            counts={RUN_PENDING_ITEMS: int(parsed.get("pending_items") or 0)},
        )
    ]
    sent += record_files(
        session, "run_output", sorted(downloads.items()), run_id=run_id, blueprint_version=version
    )
    return [item for item in sent if item is not None]


def _first_send(session: Any, run_id: str) -> bool:
    """Whether this process has not sent ``run_id`` of ``session`` yet; marks it sent."""
    key = f"{getattr(session, 'id', '')}/{run_id}"
    if key in _sent_runs:
        return False
    _sent_runs[key] = None
    while len(_sent_runs) > _SENT_RUNS_MAX:
        _sent_runs.pop(next(iter(_sent_runs)))
    return True


def _as_json(value: Any) -> bytes:
    return json.dumps(value, indent=2, ensure_ascii=False, sort_keys=True).encode()


def _case_version(session: Any, case: dict[str, Any]) -> int | None:
    """The blueprint version the case's run was made from, which its answer and its
    review belong to; the session's active one for a case submitted before the case
    kept it."""
    version = case.get("blueprint_version")
    return version if isinstance(version, int) else getattr(session, "active_version", None)


def record_case_run(session: Any, case: dict[str, Any]) -> list[SentFile]:
    """Send what a case's run answered: its record, as the reviewer is shown it, with
    how many items wait for a person. Sent once, when the run has settled the case
    with a result; a failed run has its ``wizard.sandbox.result`` span already."""
    result = case.get("result") or {}
    run_id = case.get("run_id")
    # Only these two statuses come with this run's result: a failed run leaves the
    # result of an earlier round on the case, which this run did not answer.
    settled_with_result = case.get("status") in ("review", "completed")
    if not session_stored(session) or not run_id or not settled_with_result:
        return []
    if result.get("record") is None:
        return []
    if not _first_send(session, f"case:{run_id}"):
        return []
    sent = record_file(
        session,
        "run_output",
        "record.json",
        _as_json(result["record"]),
        run_id=run_id,
        case_id=case.get("id"),
        blueprint_version=_case_version(session, case),
        counts={RUN_PENDING_ITEMS: int(result.get("pending_items") or 0)},
    )
    return [sent] if sent is not None else []


def review_attributes(session: Any, case: dict[str, Any], action: str) -> dict[str, Any] | None:
    """What a ``wizard.review`` span says of a reviewer's decision on ``case``, as the
    review left it; None for a session whose user did not allow storing. Numbers only:
    on an approval, how many fields the AI's record and the approved one have between
    them and how many of them the reviewer changed."""
    from wizard_api.services import case_service

    if not session_stored(session):
        return None
    attributes: dict[str, Any] = {
        "gaik.session.id": str(getattr(session, "id", "")),
        telemetry.REVIEW_ACTION: action,
    }
    if case.get("id"):
        attributes[telemetry.CASE_ID] = telemetry.case_ref(case["id"])
    if case.get("run_id"):
        attributes["gaik.sandbox.run_id"] = telemetry.run_ref(case["run_id"])
    if action == "approve":
        total, changed = case_service.approval_changes(
            (case.get("result") or {}).get("record"), case.get("record")
        )
        attributes[telemetry.REVIEW_FIELDS_TOTAL] = total
        attributes[telemetry.REVIEW_FIELDS_CHANGED] = len(changed)
    return attributes


def record_review(session: Any, case: dict[str, Any], action: str) -> SentFile | None:
    """Send a reviewer's decision: a ``wizard.review`` span with its numbers, and the
    decision itself as a ``review`` file (the fields changed, the approved record and
    the reviewer's role and comment), whose text goes only where a file's may."""
    from wizard_api.services import case_service

    attributes = review_attributes(session, case, action)
    if attributes is None:
        return None
    version = _case_version(session, case)
    telemetry.recording.allow(attributes["gaik.session.id"])
    with telemetry.tracer.start_as_current_span(telemetry.REVIEW_SPAN) as span:
        span.set_attributes(attributes)
        telemetry.name_blueprint_version(version, span)
    events = [e for e in case.get("events") or [] if e.get("action") == action]
    decision: dict[str, Any] = {
        "action": action,
        "role": (events[-1].get("role") if events else "") or "",
        # An approval leaves the comment of an earlier return on the case.
        "comment": "" if action == "approve" else case.get("comment") or "",
    }
    if action == "approve":
        decision["changed"] = case_service.approval_changes(
            (case.get("result") or {}).get("record"), case.get("record")
        )[1]
        decision["record"] = case.get("record")
    return record_file(
        session,
        "review",
        "review.json",
        _as_json(decision),
        run_id=case.get("run_id"),
        case_id=case.get("id"),
        blueprint_version=version,
    )


#: Folders of the package that are not the package: test data (sent as ``input``),
#: a run's output (sent as ``run_output``) and caches.
_NOT_PACKAGE = frozenset({"sample_input", "output", "__pycache__", ".venv", "venv"})
#: The package each session sent last, by its digest, so an unchanged package is
#: not sent again after every chat turn. Per process: after a restart it goes once more.
_last_package: dict[str, str] = {}
_LAST_PACKAGE_MAX = 10_000


def record_package(session: Any, poc_dir: str) -> list[SentFile]:
    """Send the package's files, each with its name, size and hash and its text where
    allowed, when they changed since this process last sent them. Never a file that
    would hold keys (``poc_service.package_files``, ``names_a_credential``)."""
    from wizard_api.services import poc_service

    if not session_stored(session) or not poc_dir or not os.path.isdir(poc_dir):
        return []
    files: list[tuple[str, bytes]] = []
    for relative in poc_service.package_files(poc_dir):
        if _NOT_PACKAGE.intersection(relative.split(os.sep)) or names_a_credential(relative):
            continue
        with open(os.path.join(poc_dir, relative), "rb") as fh:
            files.append((relative, fh.read()))
    digest = hashlib.sha256()
    for name, data in files:
        digest.update(f"{name}\0{hashlib.sha256(data).hexdigest()}\0".encode())
    key = str(getattr(session, "id", ""))
    if _last_package.get(key) == digest.hexdigest():
        return []
    sent = record_files(
        session, "package", files, blueprint_version=getattr(session, "active_version", None)
    )
    _last_package.pop(key, None)
    _last_package[key] = digest.hexdigest()
    while len(_last_package) > _LAST_PACKAGE_MAX:
        _last_package.pop(next(iter(_last_package)))
    return sent
