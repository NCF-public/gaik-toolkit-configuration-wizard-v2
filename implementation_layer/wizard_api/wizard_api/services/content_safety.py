"""Uploaded images and documents are checked by a content classifier before they are stored.

``malware_scan`` decides whether a file can harm a machine; this module asks
Azure AI Content Safety whether what the file shows or says is allowed under the
terms of use: hate, sexual content, violence and self-harm, each graded 0, 2, 4
or 6. A file at or above the block level in any category is refused, so it never
reaches the session folder, the agent, the sandbox run or a model.

What is checked:

- an image (PNG, JPEG, GIF, WebP, BMP, TIFF) by the image analysis, every frame
  of an animation or a multi-page TIFF up to ``MAX_FRAMES``; a copy of each
  frame is scaled into the service's limits, the stored file is unchanged
- the text of a PDF, DOCX, XLSX, TXT, MD, CSV or JSON file by the text analysis,
  in pieces of at most 10,000 characters

While the check is required, a file is refused rather than stored unchecked
when its text cannot be read (a damaged document, a part too large to read, no
PDF reader), when it has more text than ``MAX_TEXT_CHARS`` or more frames than
``MAX_FRAMES``, as the malware scanner refuses a file it cannot check fully. A
document that is read and has no text passes.

Not checked here: audio (the service takes no audio; a recording would have to
be transcribed first) and images inside a PDF or an office file. Those still
reach a model only through the model provider's own content filter.

Settings:

- ``WIZARD_CONTENT_SAFETY_ENDPOINT``: the Content Safety resource, for example
  ``https://<name>.cognitiveservices.azure.com``; ``WIZARD_CONTENT_SAFETY_KEY``
  its key, from a Secret.
- ``WIZARD_CONTENT_SAFETY``: ``required`` or ``off``. Unset, it is ``required``
  when an endpoint is named and ``off`` otherwise (local development, tests).
  ``required`` fails closed: when the service cannot be reached or gives no
  verdict, the upload is refused with ``ContentCheckUnavailableError`` and
  nothing is stored. ``off`` is reported by the ``wizard.config.content_safety``
  gauge.
- ``WIZARD_CONTENT_SAFETY_BLOCK_AT``: the lowest severity refused, 2, 4 or 6
  (default 4: medium and high are refused, as the provider's default filter).

What is logged and counted is the result and the category with its severity,
never the file's name or content.
"""

from __future__ import annotations

import asyncio
import base64
import http.client
import io
import json
import logging
import os
import re
import time
import urllib.error
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from xml.etree import ElementTree

from wizard_api.services.malware_scan import ScannerUnavailableError

logger = logging.getLogger(__name__)

API_VERSION = "2024-09-01"
CATEGORIES = ("Hate", "Sexual", "Violence", "SelfHarm")
DEFAULT_BLOCK_AT = 4
#: One text request takes at most this many characters (the service's limit).
TEXT_PIECE_CHARS = 10_000
#: More text than this is not checked piece by piece: the file is refused.
MAX_TEXT_CHARS = 300_000
#: The image analysis takes at most 4 MB and 50 to 2,048 pixels a side.
IMAGE_MAX_BYTES = 4 * 1024 * 1024
IMAGE_MIN_SIDE = 50
IMAGE_MAX_SIDE = 2048
#: Frames of an animation or pages of a TIFF checked; more is refused.
MAX_FRAMES = 20
#: Pixels an image (one frame) may have to be checked; more is refused unopened.
MAX_IMAGE_PIXELS = 64_000_000
REQUEST_TIMEOUT_SECONDS = 20.0
#: Requests in flight at a time for the whole api, in a pool of their own.
PARALLEL_REQUESTS = 4
#: A 429 is asked again once, after at most this many seconds.
MAX_RETRY_AFTER_SECONDS = 5.0

IMAGE_KINDS = frozenset({"png", "jpeg", "gif", "webp", "bmp", "tiff"})
TEXT_KINDS = frozenset({"pdf", "docx", "xlsx", "txt", "md", "csv", "json"})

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

_requests = ThreadPoolExecutor(max_workers=PARALLEL_REQUESTS, thread_name_prefix="content-check")


class ContentCheckUnavailableError(ScannerUnavailableError):
    """The check is required and the service gave no verdict.

    A ``ScannerUnavailableError``, so a route that answers 503 for the malware
    scanner answers it here too; ``UNAVAILABLE_MESSAGE`` is its own wording."""


class RefusedContentError(ValueError):
    """The file is refused: graded at or above the block level, or not checkable.

    The message is written for the person and names no category."""

    def __init__(self, message: str, category: str, severity: int) -> None:
        super().__init__(message)
        self.category = category
        self.severity = severity


class _UnreadableError(Exception):
    """The file's text or frames could not be read here."""


class _TooMuchTextError(Exception):
    """More text than ``MAX_TEXT_CHARS``."""


def unavailable_message(exc: ScannerUnavailableError) -> str:
    """What a 503 says: this check's wording, or the malware scanner's."""
    from wizard_api.services import malware_scan

    if isinstance(exc, ContentCheckUnavailableError):
        return UNAVAILABLE_MESSAGE
    return malware_scan.UNAVAILABLE_MESSAGE


# ---------------------------------------------------------------- settings


def endpoint() -> str:
    return os.getenv("WIZARD_CONTENT_SAFETY_ENDPOINT", "").strip().rstrip("/")


def mode() -> str:
    """``required`` or ``off``; anything else set is read as ``required``."""
    raw = os.getenv("WIZARD_CONTENT_SAFETY", "").strip().lower()
    if not raw:
        return "required" if endpoint() else "off"
    return "off" if raw == "off" else "required"


def enabled() -> bool:
    return mode() == "required"


def block_at() -> int:
    raw = os.getenv("WIZARD_CONTENT_SAFETY_BLOCK_AT", "").strip()
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_BLOCK_AT
    # 0 would refuse every file; anything else outside the scale is the default.
    return value if value in (2, 4, 6) else DEFAULT_BLOCK_AT


# ---------------------------------------------------------------- images


def _fit(frame):
    """One frame as the service takes it: within 50 to 2,048 pixels a side, unstretched."""
    from PIL import Image

    frame = (
        frame.convert("RGBA") if frame.mode in ("RGBA", "LA", "P", "PA") else frame.convert("RGB")
    )
    if max(frame.size) > IMAGE_MAX_SIDE:
        frame.thumbnail((IMAGE_MAX_SIDE, IMAGE_MAX_SIDE))
    width, height = frame.size
    if min(width, height) < IMAGE_MIN_SIDE:
        # Padded, not stretched: a 20 x 4000 strip stays inside the maximum.
        canvas = Image.new(
            frame.mode, (max(width, IMAGE_MIN_SIDE), max(height, IMAGE_MIN_SIDE)), "white"
        )
        canvas.paste(frame, (0, 0))
        frame = canvas
    return frame


def _encode(frame) -> bytes:
    out = io.BytesIO()
    frame.save(out, format="PNG", optimize=True)
    if out.tell() <= IMAGE_MAX_BYTES:
        return out.getvalue()
    rgb = frame.convert("RGB")
    for quality in (85, 70, 50):
        out = io.BytesIO()
        rgb.save(out, format="JPEG", quality=quality)
        if out.tell() <= IMAGE_MAX_BYTES:
            return out.getvalue()
    raise _UnreadableError("the frame does not fit the service's size limit")


def images_for_analysis(data: bytes) -> list[bytes]:
    """Every frame of the image as the service takes it (PNG or JPEG).

    Raises ``_UnreadableError`` for an image that cannot be opened here or has more
    than ``MAX_FRAMES`` frames."""
    from PIL import Image, ImageOps, ImageSequence

    try:
        with Image.open(io.BytesIO(data)) as opened:
            # Read from the header, before any pixel is decoded.
            if opened.width * opened.height > MAX_IMAGE_PIXELS:
                raise _UnreadableError("too many pixels")
            if getattr(opened, "n_frames", 1) > MAX_FRAMES:
                raise _UnreadableError("too many frames")
            out = []
            for frame in ImageSequence.Iterator(opened):
                # Shrunk before it is converted, so a large image is never held at full size twice.
                copy = frame.copy()
                if max(copy.size) > IMAGE_MAX_SIDE:
                    copy.thumbnail((IMAGE_MAX_SIDE, IMAGE_MAX_SIDE))
                out.append(_encode(_fit(ImageOps.exif_transpose(copy))))
            return out
    except _UnreadableError:
        raise
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise _UnreadableError(type(exc).__name__) from exc


# ---------------------------------------------------------------- documents


#: The parts of an office file whose text a person or a model reads.
_TEXT_PARTS = {
    "docx": re.compile(
        r"^word/(?!(styles|settings|fontTable|webSettings|numbering|theme/|_rels/|glossary/))[^/]+(/[^/]+)*\.xml$"
    ),
    "xlsx": re.compile(
        r"^xl/(sharedStrings|worksheets/[^/]+|comments[^/]*|charts/[^/]+|drawings/[^/]+)\.xml$"
    ),
}
#: Elements that end a word: a paragraph, a table cell, a shared string, a row.
_BREAKS = re.compile(r"}(p|tc|si|c|row|br|tab|cr)$")
#: The XML one part may decompress to; a larger part cannot be read here.
_MAX_PART_BYTES = 20 * 1024 * 1024


class _Text:
    """Text gathered up to ``MAX_TEXT_CHARS``; one more character raises ``_TooMuchTextError``."""

    def __init__(self) -> None:
        self.parts: list[str] = []
        self.size = 0

    def add(self, text: str) -> None:
        if not text:
            return
        self.size += len(text)
        if (
            self.size > MAX_TEXT_CHARS * 2
        ):  # whitespace is folded later; well past the limit already
            raise _TooMuchTextError
        self.parts.append(text)

    def value(self) -> str:
        # Parts join as written; the readers add a space where a word ends.
        text = " ".join("".join(self.parts).split())
        if len(text) > MAX_TEXT_CHARS:
            raise _TooMuchTextError
        return text


def _xml_text(blob: bytes, out: _Text) -> None:
    """The text of one XML part, runs within a paragraph joined as written."""
    try:
        for event, node in ElementTree.iterparse(io.BytesIO(blob), events=("start", "end")):
            if event == "start":
                continue
            if node.text and len(node) == 0:
                out.add(node.text)
            if _BREAKS.search(node.tag):
                out.add(" ")
            node.clear()
    except ElementTree.ParseError as exc:
        raise _UnreadableError("a part is not XML") from exc


def document_text(kind: str, data: bytes) -> str:
    """The file's text for the text analysis, whitespace folded.

    Raises ``_UnreadableError`` when it cannot be read here and ``_TooMuchTextError``
    past ``MAX_TEXT_CHARS``."""
    out = _Text()
    if kind in ("txt", "md", "csv", "json"):
        out.add(data.decode("utf-8", errors="replace"))
        return out.value()
    if kind in _TEXT_PARTS:
        pattern = _TEXT_PARTS[kind]
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                for info in archive.infolist():
                    if not pattern.match(info.filename):
                        continue
                    if info.file_size > _MAX_PART_BYTES:
                        raise _UnreadableError("a part is too large to read")
                    _xml_text(archive.read(info), out)
                    out.add(" ")
        except (zipfile.BadZipFile, OSError, ValueError, KeyError, NotImplementedError) as exc:
            raise _UnreadableError(type(exc).__name__) from exc
        return out.value()
    if kind == "pdf":
        try:
            import pymupdf
        except ImportError as exc:
            raise _UnreadableError("no PDF reader") from exc
        try:
            with pymupdf.open(stream=data, filetype="pdf") as pdf:
                for page in pdf:
                    out.add(page.get_text())
                    out.add(" ")
        except _TooMuchTextError:
            raise
        except Exception as exc:  # noqa: BLE001 - any file PyMuPDF cannot read
            raise _UnreadableError(type(exc).__name__) from exc
        return out.value()
    raise _UnreadableError(f"no text reader for {kind}")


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
            "Ocp-Apim-Subscription-Key": os.getenv("WIZARD_CONTENT_SAFETY_KEY", ""),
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


def verdict(result: object) -> tuple[str, int]:
    """The category graded highest in one answer, and its severity.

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
        graded[str(item.get("category"))] = severity
    if not set(CATEGORIES) <= set(graded):
        raise ValueError("a category is missing")
    category = max(CATEGORIES, key=lambda c: graded[c])
    return category, graded[category]


async def _analyse(path: str, body: dict) -> tuple[str, int]:
    loop = asyncio.get_running_loop()
    try:
        result = await asyncio.wait_for(
            loop.run_in_executor(_requests, _post, path, body), REQUEST_TIMEOUT_SECONDS * 2 + 10
        )
        return verdict(result)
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


async def _worst(path: str, bodies: list[dict]) -> tuple[str, int]:
    found = ("", 0)
    for category, severity in await asyncio.gather(*(_analyse(path, b) for b in bodies)):
        if severity > found[1]:
            found = (category, severity)
    return found


async def check_upload(kind: str, data: bytes) -> None:
    """Check ``data`` of ``kind`` (an ``input_content`` kind); return when allowed or off.

    Raises ``RefusedContentError`` for a file at or above the block level or one
    that cannot be checked fully, and ``ContentCheckUnavailableError`` when the
    check is required and gave no verdict."""
    from wizard_api import ops_metrics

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
            frames = await asyncio.to_thread(images_for_analysis, data)
            category, severity = await _worst("image:analyze", [_image_body(f) for f in frames])
        else:
            text = await asyncio.to_thread(document_text, kind, data)
            if not text:
                ops_metrics.uploads_content_checked.add(1, {"result": "no_text"})
                return
            category, severity = await _worst("text:analyze", [_text_body(p) for p in pieces(text)])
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
    if severity >= block_at():
        ops_metrics.uploads_content_checked.add(1, {"result": "refused"})
        logger.warning("upload refused by the content check: %s severity %d", category, severity)
        raise RefusedContentError(REFUSED_MESSAGE, category, severity)
    ops_metrics.uploads_content_checked.add(1, {"result": "allowed"})
