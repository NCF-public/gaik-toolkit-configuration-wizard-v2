"""Uploaded images and documents are checked by a content classifier before they are stored.

``malware_scan`` decides whether a file can harm a machine; this module asks
Azure AI Content Safety whether what the file shows or says is allowed under the
terms of use: hate, sexual content, violence and self-harm, each graded 0, 2, 4
or 6. A file at or above the block level in any category is refused, so it never
reaches the session folder, the agent, the sandbox run or a model.

What is checked:

- an image (PNG, JPEG, GIF, WebP, BMP, TIFF) by the image analysis, every frame
  of an animation or a multi-page TIFF up to ``MAX_FRAMES``; a copy of each
  frame is scaled into the service's limits, a long one in pieces, and the stored
  file is unchanged
- the text of a PDF, DOCX, XLSX, TXT, MD, CSV or JSON file by the text analysis,
  in pieces of at most 10,000 characters: of an office file, every member whose
  content looks like XML, with the attributes that are shown (a sheet's name, a
  picture's alternative text); of a JSON file, every key and string value (a key
  given twice too) with their escapes decoded; of a Markdown file, the text with
  its character references decoded

While the check is required, a file is refused rather than stored unchecked
when its text cannot be read (a damaged document, an office file without
``[Content_Types].xml`` or with a member that looks like XML and does not
parse, no PDF reader), when reading it takes over ``READ_SECONDS`` or too much
memory, when it has more text than
``max_text_chars`` (default 1,000,000 characters, not counting numbers and
punctuation), when an office file's parts decompress to more than 400 MB, or
when it has more frames than ``MAX_FRAMES``, as the malware scanner refuses a
file it cannot check fully. A document that is read and has no text passes.

Audio and video are not checked. Some embedded or scanned content is not
checked; the details are with the maintainers.

Settings:

- ``WIZARD_CONTENT_SAFETY_ENDPOINT``: the Content Safety resource, for example
  ``https://<name>.cognitiveservices.azure.com``; ``WIZARD_CONTENT_SAFETY_KEY``
  its key, from a Secret.
- ``WIZARD_CONTENT_SAFETY``: ``required`` or ``off``. Unset, it is ``required``
  when an endpoint is named and ``off`` otherwise (local development, tests).
  ``required`` fails closed: when the service cannot be reached or gives no
  verdict, the upload is refused with ``ContentCheckUnavailableError`` and
  nothing is stored. An admin can turn a required check off in the settings.
  ``off`` is reported by the ``wizard.config.content_safety`` gauge.
- ``WIZARD_CONTENT_SAFETY_BLOCK_AT``: the lowest severity refused, 2, 4 or 6
  (default 4: medium and high are refused, as the provider's default filter).
  ``WIZARD_CONTENT_SAFETY_BLOCK_AT_HATE``, ``_SEXUAL``, ``_VIOLENCE`` and
  ``_SELFHARM`` set one category's level; unset, it is ``BLOCK_AT``'s. The
  levels in force are reported by the ``wizard.config.content_safety_block_at``
  gauge. ``deploy/openshift/CONTENT-CHECK.md`` says how to choose them.
- ``WIZARD_CONTENT_SAFETY_MAX_REQUESTS_PER_HOUR``: the requests one user's files
  may take in an hour (default 600; 0 is no limit); after it, 429.
- ``WIZARD_CONTENT_SAFETY_MAX_CHARS``: the most text checked in one file
  (default 1,000,000; at least 10,000). Each 10,000 characters is one request.

A file is read by ``content_reader`` in a process of its own, so a slow or large
one cannot hold up the api.

What is logged and counted is the result and the category with its severity,
never the file's name or content.
"""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import http.client
import json
import logging
import math
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from wizard_api import config, content_reader
from wizard_api.services.malware_scan import ScannerUnavailableError

logger = logging.getLogger(__name__)

API_VERSION = "2024-09-01"
CATEGORIES = ("Hate", "Sexual", "Violence", "SelfHarm")
DEFAULT_BLOCK_AT = 4
#: One text request takes at most this many characters (the service's limit).
TEXT_PIECE_CHARS = 10_000
#: More text than this (``WIZARD_CONTENT_SAFETY_MAX_CHARS``) is not checked piece
#: by piece: the file is refused. Numbers and punctuation are not counted.
MAX_TEXT_CHARS = 1_000_000
#: The most characters ``whole_text`` gives.
MAX_WHOLE_CHARS = 5_000_000
#: The image analysis takes at most 4 MB and 50 to 2,048 pixels a side.
IMAGE_MAX_BYTES = 4 * 1024 * 1024
IMAGE_MIN_SIDE = 50
IMAGE_MAX_SIDE = 2048
#: Frames of an animation or pages of a TIFF checked; more is refused.
MAX_FRAMES = 20
#: Pixels an image (one frame) may have to be checked; more is refused unopened.
MAX_IMAGE_PIXELS = 64_000_000
#: Images sent for one file: its frames, and the pieces of a long picture.
MAX_IMAGES = 60
#: Pages of a PDF; more is refused.
MAX_PDF_PAGES = 2000
#: The XML all parts of an office file may decompress to while they are read as a
#: stream: this bounds the time spent; a large spreadsheet of numbers stays well inside it.
_MAX_READ_BYTES = 400 * 1024 * 1024
#: One part that is markup but not XML, which is read whole.
_MAX_MARKUP_BYTES = 16 * 1024 * 1024
#: How long reading one file may take, and the memory of the process that reads it.
#: Two are read at a time (``input_content``'s threads), beside the api in its container.
READ_SECONDS = 30.0
READER_MEMORY_BYTES = 512 * 1024 * 1024
REQUEST_TIMEOUT_SECONDS = 20.0
#: Requests in flight at a time for the whole api, in a pool of their own.
PARALLEL_REQUESTS = 4
#: Of them, one file's at most, so a long document does not hold up everyone else's.
PARALLEL_REQUESTS_PER_FILE = 2
#: Requests one user's files may take in an hour (``..._MAX_REQUESTS_PER_HOUR``).
MAX_REQUESTS_PER_HOUR = 600
#: A 429 is asked again once, after at most this many seconds.
MAX_RETRY_AFTER_SECONDS = 5.0

IMAGE_KINDS = content_reader.IMAGE_KINDS
TEXT_KINDS = content_reader.TEXT_KINDS

REFUSED_MESSAGE = (
    "the file's content is not accepted under the terms of use, so the upload was not stored"
)
TOO_LARGE_MESSAGE = (
    "the file's text is too large to check fully, so the upload was not stored; "
    "split it into smaller files"
)
UNCHECKABLE_MESSAGE = (
    "the file is damaged or too complex to be checked, so the upload was not stored"
)
UNAVAILABLE_MESSAGE = (
    "files cannot be checked right now, so the upload was not stored; try again in a few minutes"
)

LIMIT_MESSAGE = (
    "you have uploaded as much as can be checked in an hour, so the upload was not stored; "
    "try again later"
)

_requests = ThreadPoolExecutor(max_workers=PARALLEL_REQUESTS, thread_name_prefix="content-check")


class ContentCheckUnavailableError(ScannerUnavailableError):
    """The check is required and the service gave no verdict.

    A ``ScannerUnavailableError``, so a route that answers 503 for the malware
    scanner answers it here too; ``UNAVAILABLE_MESSAGE`` is its own wording."""


class RefusedContentError(ValueError):
    """The file is refused: graded at or above the block level, or not checkable.

    The message is written for the person and names no category."""

    def __init__(self, message: str, category: str, severity: int, threshold: int = 0) -> None:
        super().__init__(message)
        self.category = category
        self.severity = severity
        #: The level the category was refused at; 0 for a file not checkable.
        self.threshold = threshold
        #: The refusal's record (``upload_refusals``), once one is made.
        self.reference: str | None = None


class ContentCheckLimitError(Exception):
    """The user's files have taken ``max_requests_per_hour``."""

    def __init__(self, retry_after_s: int) -> None:
        super().__init__(LIMIT_MESSAGE)
        self.retry_after_s = retry_after_s


class _UnreadableError(Exception):
    """The file's text or frames could not be read here."""


class _TooMuchTextError(Exception):
    """More text than ``MAX_TEXT_CHARS``."""


def unavailable_answer(exc: ScannerUnavailableError):
    """The 503 of an upload nothing could check: this check's code and wording, or
    the malware scanner's, so that an outage of one is not counted as the other's."""
    from wizard_api.errors import api_error
    from wizard_api.services import malware_scan

    if isinstance(exc, ContentCheckUnavailableError):
        return api_error(503, "content_check_unavailable", UNAVAILABLE_MESSAGE)
    return api_error(503, "scanner_unavailable", malware_scan.UNAVAILABLE_MESSAGE)


# ---------------------------------------------------------------- settings


def checks_kind(kind: str) -> bool:
    """Whether files of ``kind`` are sent to the service (audio is not)."""
    return kind in IMAGE_KINDS or kind in TEXT_KINDS


def endpoint() -> str:
    return os.getenv("WIZARD_CONTENT_SAFETY_ENDPOINT", "").strip().rstrip("/")


def mode() -> str:
    """``required`` or ``off``; anything else set is read as ``required``.

    An admin can turn a required check off (``content_check`` in
    ``org_settings``), never on where the deployment has none."""
    if config.override("content_check") is False:
        return "off"
    raw = os.getenv("WIZARD_CONTENT_SAFETY", "").strip().lower()
    if not raw:
        return "required" if endpoint() else "off"
    return "off" if raw == "off" else "required"


def enabled() -> bool:
    return mode() == "required"


def max_text_chars() -> int:
    raw = os.getenv("WIZARD_CONTENT_SAFETY_MAX_CHARS", "").strip()
    try:
        value = int(raw)
    except ValueError:
        return MAX_TEXT_CHARS
    return value if value >= TEXT_PIECE_CHARS else MAX_TEXT_CHARS


def max_requests_per_hour() -> int:
    """Per user; 0 is no limit."""
    raw = os.getenv("WIZARD_CONTENT_SAFETY_MAX_REQUESTS_PER_HOUR", "").strip()
    return int(raw) if raw.isdecimal() else MAX_REQUESTS_PER_HOUR


#: Each user's requests of the last hour: when, and how many. In the api's memory,
#: as the chat's limit is.
_spent: dict[str, deque[tuple[float, int]]] = {}


def _spend(owner: str | None, requests: int) -> None:
    """Count a file's requests for its owner, or raise ``ContentCheckLimitError``.

    A single file is never over the limit alone: it is refused only after others."""
    limit = max_requests_per_hour()
    if owner is None or limit == 0:
        return
    now = time.monotonic()
    for user in [u for u, spent in _spent.items() if spent[-1][0] <= now - 3600]:
        del _spent[user]
    spent = _spent.setdefault(owner, deque())
    while spent and spent[0][0] <= now - 3600:
        spent.popleft()
    if spent and sum(n for _, n in spent) + requests > limit:
        raise ContentCheckLimitError(max(1, math.ceil(spent[0][0] + 3600 - now)))
    spent.append((now, requests))


def _level(name: str) -> int | None:
    raw = os.getenv(name, "").strip()
    try:
        value = int(raw)
    except ValueError:
        return None
    # 0 would refuse every file; anything else outside the scale is not a level.
    return value if value in (2, 4, 6) else None


def block_at(category: str | None = None) -> int:
    """The lowest severity refused: ``category``'s own level when set, else
    ``WIZARD_CONTENT_SAFETY_BLOCK_AT``, else 4."""
    if category is not None:
        own = _level(f"WIZARD_CONTENT_SAFETY_BLOCK_AT_{category.upper()}")
        if own is not None:
            return own
    found = _level("WIZARD_CONTENT_SAFETY_BLOCK_AT")
    return DEFAULT_BLOCK_AT if found is None else found


def thresholds() -> dict[str, int]:
    """The level in force for each category."""
    return {category: block_at(category) for category in CATEGORIES}


# ---------------------------------------------------------------- reading the file

_READER = Path(content_reader.__file__).resolve()


def _limits() -> content_reader.Limits:
    return content_reader.Limits(
        text_chars=max_text_chars(),
        office_bytes=_MAX_READ_BYTES,
        markup_bytes=_MAX_MARKUP_BYTES,
        pdf_pages=MAX_PDF_PAGES,
        image_bytes=IMAGE_MAX_BYTES,
        image_min_side=IMAGE_MIN_SIDE,
        image_max_side=IMAGE_MAX_SIDE,
        image_pixels=MAX_IMAGE_PIXELS,
        frames=MAX_FRAMES,
        images=MAX_IMAGES,
        memory_bytes=READER_MEMORY_BYTES,
        cpu_seconds=int(READ_SECONDS) + 5,
    )


def read_file(kind: str, data: bytes) -> list[bytes]:
    """What of the file is sent: a document's text, or an image's frames as the
    service takes them, read by ``content_reader`` in a process of its own.

    Raises ``_UnreadableError`` when it cannot be read here, or not within
    ``READ_SECONDS`` and ``READER_MEMORY_BYTES``, and ``_TooMuchTextError`` for
    more text than ``max_text_chars`` or an office file whose parts decompress
    to more than ``_MAX_READ_BYTES``."""
    return _read(kind, data, _limits())


def whole_text(kind: str, data: bytes) -> str:
    """The document's text with its numbers, which ``read_file`` leaves out; of a longer
    one the first ``MAX_WHOLE_CHARS``. Read as ``read_file`` does, with its errors."""
    limits = dataclasses.replace(_limits(), text_chars=MAX_WHOLE_CHARS)
    [text] = _read(kind, data, limits, whole=True)
    return text.decode("utf-8")


def _read(
    kind: str, data: bytes, limits: content_reader.Limits, whole: bool = False
) -> list[bytes]:
    asked = json.dumps({"kind": kind, "limits": dataclasses.asdict(limits), "whole": whole})
    try:
        done = subprocess.run(  # noqa: S603 - our own file; the upload is on stdin only
            # -I: neither the environment nor the working folder adds code to it.
            [sys.executable, "-I", str(_READER), asked],
            input=data,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=READ_SECONDS,
            # None of the api's settings or secrets.
            env={"PATH": os.environ.get("PATH", "")},
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise _UnreadableError("reading the file took too long") from exc
    head, _, rest = done.stdout.partition(b"\n")
    try:
        said = json.loads(head)
    except ValueError as exc:
        raise _UnreadableError(f"the reader stopped ({done.returncode})") from exc
    if said["status"] == "too_much":
        raise _TooMuchTextError
    if said["status"] != "ok":
        raise _UnreadableError(said["reason"])
    if sum(said["sizes"]) != len(rest):
        raise _UnreadableError("the reader's answer was cut short")
    parts, start = [], 0
    for size in said["sizes"]:
        parts.append(rest[start : start + size])
        start += size
    return parts


def pieces(text: str) -> list[str]:
    """The text in pieces of at most ``TEXT_PIECE_CHARS``, cut at whitespace where it can be."""
    out: list[str] = []
    while text:
        if len(text) <= TEXT_PIECE_CHARS:
            out.append(text)
            break
        cut = text.rfind(" ", 0, TEXT_PIECE_CHARS)
        if cut < TEXT_PIECE_CHARS // 2:
            cut = TEXT_PIECE_CHARS
        out.append(text[:cut])
        text = text[cut:].lstrip()
    return out


# ---------------------------------------------------------------- the service


def _post(path: str, body: dict) -> dict:
    request = urllib.request.Request(
        f"{endpoint()}/contentsafety/{path}?api-version={API_VERSION}",
        data=json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "Ocp-Apim-Subscription-Key": config.get_content_safety_key(),
        },
        method="POST",
    )
    for attempt in (1, 2):
        try:
            with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:  # noqa: S310 - endpoint from settings
                return json.loads(response.read())
        except urllib.error.HTTPError as exc:
            if exc.code != 429 or attempt == 2:
                raise
            try:
                wait = float(exc.headers.get("Retry-After", "1"))
            except (TypeError, ValueError):
                wait = 1.0
            time.sleep(min(max(wait, 0.0), MAX_RETRY_AFTER_SECONDS))
    raise RuntimeError("unreachable")


def grades(result: object) -> dict[str, int]:
    """Each category's severity in one answer.

    Raises ``ValueError`` for an answer that does not grade all four categories:
    such an answer is no verdict, so it never lets a file through."""
    if not isinstance(result, dict) or not isinstance(result.get("categoriesAnalysis"), list):
        raise ValueError("no categoriesAnalysis")
    graded: dict[str, int] = {}
    for item in result["categoriesAnalysis"]:
        if not isinstance(item, dict):
            raise ValueError("a category is not an object")
        severity = item.get("severity")
        if not isinstance(severity, int) or isinstance(severity, bool):
            raise ValueError("a severity is not a number")
        name = str(item.get("category"))
        graded[name] = max(severity, graded.get(name, 0))
    if not set(CATEGORIES) <= set(graded):
        raise ValueError("a category is missing")
    return {category: graded[category] for category in CATEGORIES}


def verdict(result: object) -> tuple[str, int]:
    """The category graded highest in one answer, and its severity (see ``grades``)."""
    graded = grades(result)
    category = max(CATEGORIES, key=lambda c: graded[c])
    return category, graded[category]


def refused_by(graded: dict[str, int]) -> tuple[str, int] | None:
    """The category refused at its own level, graded highest; None when every one passes."""
    over = [c for c in CATEGORIES if graded.get(c, 0) >= block_at(c)]
    if not over:
        return None
    category = max(over, key=lambda c: graded[c])
    return category, graded[category]


_slots: dict[asyncio.AbstractEventLoop, asyncio.Semaphore] = {}


def _slot() -> asyncio.Semaphore:
    """The requests in flight on this event loop, as many as the pool has threads."""
    loop = asyncio.get_running_loop()
    if loop not in _slots:
        _slots[loop] = asyncio.Semaphore(PARALLEL_REQUESTS)
    return _slots[loop]


#: Answers that say the service, its key or its quota is at fault, not the file.
#: Answers about the request body itself: the file is not checkable. Every
#: other error answer (a key, quota, wrong address or version, the server) is
#: an outage, so a misconfigured service is never taken for damaged files.
_FILE_CODES = frozenset({400, 413, 422})


def _is_outage(code: int) -> bool:
    """Whether an HTTP error answer is an outage (503 to the person) rather
    than the service turning down this file (not checkable)."""
    return code not in _FILE_CODES


async def _analyse(path: str, item: object, make_body) -> dict[str, int]:
    loop = asyncio.get_running_loop()
    # The timer starts once a thread is free, so a queue of other uploads'
    # requests does not run it down.
    async with _slot():
        try:
            # The body (an image's base64) is built only now, one at a time per slot.
            body = make_body(item)
            result = await asyncio.wait_for(
                loop.run_in_executor(_requests, _post, path, body), REQUEST_TIMEOUT_SECONDS * 2 + 10
            )
            return grades(result)
        except urllib.error.HTTPError as exc:
            if _is_outage(exc.code):
                raise ContentCheckUnavailableError("the content check gave no verdict") from exc
            # The service turned down this request (too large, not a format it
            # reads): a verdict about the file, not an outage.
            raise _UnreadableError(f"the service did not take the file ({exc.code})") from exc
        except (TimeoutError, OSError, http.client.HTTPException, ValueError) as exc:
            raise ContentCheckUnavailableError("the content check gave no verdict") from exc


def _text_body(piece: str) -> dict:
    return {"text": piece, "categories": list(CATEGORIES), "outputType": "FourSeverityLevels"}


def _image_body(image: bytes) -> dict:
    return {
        "image": {"content": base64.b64encode(image).decode()},
        "categories": list(CATEGORIES),
        "outputType": "FourSeverityLevels",
    }


async def _worst(path: str, items: list, make_body) -> dict[str, int]:
    """Each category's highest grade over all requests; the first failure cancels the rest."""
    turn = asyncio.Semaphore(PARALLEL_REQUESTS_PER_FILE)

    async def analyse(item: object) -> dict[str, int]:
        async with turn:
            return await _analyse(path, item, make_body)

    try:
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(analyse(i)) for i in items]
    except BaseExceptionGroup as failed:
        # A piece the service turned down decides the file; an outage only
        # when nothing was turned down.
        for kind in (_UnreadableError, ContentCheckUnavailableError):
            found = failed.subgroup(kind)
            if found is not None:
                raise found.exceptions[0] from None
        raise
    found = dict.fromkeys(CATEGORIES, 0)
    for graded in (t.result() for t in tasks):
        for category in CATEGORIES:
            found[category] = max(found[category], graded[category])
    return found


async def check_upload(kind: str, data: bytes, owner: str | None = None) -> None:
    """Check ``data`` of ``kind`` (an ``input_content`` kind); return when allowed or off.

    Raises ``RefusedContentError`` for a file at or above the block level or one
    that cannot be checked fully, and ``ContentCheckUnavailableError`` when the
    check is required and gave no verdict. With ``owner``, the user whose file it
    is, ``ContentCheckLimitError`` once their files took the hour's requests."""
    from wizard_api import ops_metrics
    from wizard_api.services import input_content

    if not enabled():
        return
    if kind not in IMAGE_KINDS and kind not in TEXT_KINDS:
        ops_metrics.uploads_content_checked.add(1, {"result": "not_checked"})
        return
    if not endpoint():
        ops_metrics.uploads_content_checked.add(1, {"result": "unavailable"})
        logger.error("the content check is required but WIZARD_CONTENT_SAFETY_ENDPOINT is not set")
        raise ContentCheckUnavailableError("the content check is not configured")
    try:
        if kind in IMAGE_KINDS:
            frames = await input_content.in_check_pool(read_file, kind, data)
            _spend(owner, len(frames))
            graded = await _worst("image:analyze", frames, _image_body)
        else:
            [read] = await input_content.in_check_pool(read_file, kind, data)
            text = read.decode()
            if not text:
                ops_metrics.uploads_content_checked.add(1, {"result": "no_text"})
                return
            parts = pieces(text)
            _spend(owner, len(parts))
            graded = await _worst("text:analyze", parts, _text_body)
    except ContentCheckLimitError:
        ops_metrics.uploads_content_checked.add(1, {"result": "limited"})
        logger.warning("upload not content-checked, refused: the user's limit for the hour")
        raise
    except _TooMuchTextError as exc:
        ops_metrics.uploads_content_checked.add(1, {"result": "too_large"})
        raise RefusedContentError(TOO_LARGE_MESSAGE, "too_large", 0) from exc
    except _UnreadableError as exc:
        ops_metrics.uploads_content_checked.add(1, {"result": "uncheckable"})
        logger.warning("upload refused, content not checkable: %s", exc)
        raise RefusedContentError(UNCHECKABLE_MESSAGE, "uncheckable", 0) from exc
    except ContentCheckUnavailableError:
        ops_metrics.uploads_content_checked.add(1, {"result": "unavailable"})
        logger.warning("upload not content-checked, refused: the service gave no verdict")
        raise
    refused = refused_by(graded)
    if refused is not None:
        category, severity = refused
        ops_metrics.uploads_content_checked.add(1, {"result": "refused"})
        logger.warning("upload refused by the content check: %s severity %d", category, severity)
        raise RefusedContentError(REFUSED_MESSAGE, category, severity, block_at(category))
    ops_metrics.uploads_content_checked.add(1, {"result": "allowed"})
