"""Uploaded images and documents are checked by a content classifier before they are stored.

``malware_scan`` decides whether a file can harm a machine; this module asks
Azure AI Content Safety whether what the file shows or says is allowed under the
terms of use: hate, sexual content, violence and self-harm, each graded 0, 2, 4
or 6. A file at or above the block level in any category is refused, so it never
reaches the session folder, the agent, the sandbox run or a model.

What is checked:

- an image (PNG, JPEG, GIF, WebP, BMP, TIFF) by the image analysis; a copy is
  scaled into the service's size limits first, the stored file is unchanged
- the text of a PDF, DOCX, XLSX, TXT, MD, CSV or JSON file by the text analysis,
  in pieces of at most 10,000 characters. A file with more text than
  ``MAX_TEXT_CHARS`` is refused as too large to check fully, as the malware
  scanner refuses a file it cannot check fully.

What is not checked here: audio (the service takes no audio, a recording would
have to be transcribed first), images inside a PDF or an office file, and a PDF
whose text cannot be read. Those still reach a model only through the model
provider's own content filter.

Settings:

- ``WIZARD_CONTENT_SAFETY_ENDPOINT``: the Content Safety resource, for example
  ``https://<name>.cognitiveservices.azure.com``; ``WIZARD_CONTENT_SAFETY_KEY``
  its key, from a Secret.
- ``WIZARD_CONTENT_SAFETY``: ``required`` or ``off``. Unset, it is ``required``
  when an endpoint is named and ``off`` otherwise (local development, tests).
  ``required`` fails closed: when the service cannot be reached or does not
  answer, the upload is refused with ``ContentCheckUnavailableError`` and nothing is
  stored. ``off`` is reported by the ``wizard.config.content_safety`` gauge.
- ``WIZARD_CONTENT_SAFETY_BLOCK_AT``: the lowest severity refused, 2, 4 or 6
  (default 4: medium and high are refused, as the provider's default filter).

What is logged and counted is the result and the category with its severity,
never the file's name or content.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import os
import re
import urllib.error
import urllib.request
import zipfile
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
#: The image analysis takes at most 4 MB and 50 to 7,200 pixels a side.
IMAGE_MAX_BYTES = 4 * 1024 * 1024
IMAGE_MIN_SIDE = 50
IMAGE_MAX_SIDE = 2048
REQUEST_TIMEOUT_SECONDS = 20.0
#: Text pieces in flight at a time for one file.
PARALLEL_PIECES = 4

IMAGE_KINDS = frozenset({"png", "jpeg", "gif", "webp", "bmp", "tiff"})
TEXT_KINDS = frozenset({"pdf", "docx", "xlsx", "txt", "md", "csv", "json"})

REFUSED_MESSAGE = (
    "the file's content is not accepted under the terms of use, so the upload was not stored"
)
TOO_LARGE_MESSAGE = (
    "the file's text is too large to check fully, so the upload was not stored; "
    "split it into smaller files"
)
UNAVAILABLE_MESSAGE = (
    "files cannot be checked right now, so the upload was not stored; try again in a few minutes"
)


class ContentCheckUnavailableError(ScannerUnavailableError):
    """The check is required and the service gave no verdict.

    A ``ScannerUnavailableError``, so a route that answers 503 for the malware
    scanner answers it here too; ``UNAVAILABLE_MESSAGE`` is its own wording."""


class RefusedContentError(ValueError):
    """The classifier graded the file at or above the block level.

    The message is written for the person and names no category."""

    def __init__(self, message: str, category: str, severity: int) -> None:
        super().__init__(message)
        self.category = category
        self.severity = severity


def unavailable_message(exc: ScannerUnavailableError) -> str:
    """What a 503 says: this check's wording, or the malware scanner's."""
    from wizard_api.services import malware_scan

    return (
        UNAVAILABLE_MESSAGE
        if isinstance(exc, ContentCheckUnavailableError)
        else malware_scan.UNAVAILABLE_MESSAGE
    )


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


# ---------------------------------------------------------------- what is sent


def image_for_analysis(data: bytes) -> bytes:
    """The image as the service takes it: PNG, within its size limits.

    Raises ``ValueError`` for an image Pillow cannot open (``input_content``
    has already refused such a file; this is a second line)."""
    from PIL import Image, ImageOps

    with Image.open(io.BytesIO(data)) as opened:
        opened.seek(0)  # the first frame of an animation
        image = ImageOps.exif_transpose(
            opened.convert("RGBA" if opened.mode in ("RGBA", "LA", "P") else "RGB")
        )
    width, height = image.size
    if max(width, height) > IMAGE_MAX_SIDE:
        image.thumbnail((IMAGE_MAX_SIDE, IMAGE_MAX_SIDE))
        width, height = image.size
    if min(width, height) < IMAGE_MIN_SIDE:
        scale = IMAGE_MIN_SIDE / max(1, min(width, height))
        image = image.resize(
            (max(IMAGE_MIN_SIDE, round(width * scale)), max(IMAGE_MIN_SIDE, round(height * scale)))
        )
    out = io.BytesIO()
    image.save(out, format="PNG", optimize=True)
    encoded = out.getvalue()
    if len(encoded) > IMAGE_MAX_BYTES:
        out = io.BytesIO()
        image.convert("RGB").save(out, format="JPEG", quality=85)
        encoded = out.getvalue()
    return encoded


_XML_TEXT_PARTS = {
    "docx": re.compile(r"^word/(document|header\d*|footer\d*|footnotes|endnotes|comments)\.xml$"),
    "xlsx": re.compile(r"^xl/(sharedStrings|worksheets/sheet\d+)\.xml$"),
}
#: The XML a part may decompress to before it is read; larger is not read whole.
_MAX_PART_BYTES = 20 * 1024 * 1024


def _xml_text(blob: bytes) -> str:
    try:
        root = ElementTree.fromstring(blob)
    except ElementTree.ParseError:
        return ""
    return " ".join(t for t in (node.text for node in root.iter()) if t and t.strip())


def document_text(kind: str, data: bytes) -> str | None:
    """The file's text for the text analysis; None when it cannot be read here."""
    if kind in ("txt", "md", "csv", "json"):
        return data.decode("utf-8", errors="replace")
    if kind in _XML_TEXT_PARTS:
        pattern = _XML_TEXT_PARTS[kind]
        parts: list[str] = []
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                for info in archive.infolist():
                    if pattern.match(info.filename):
                        if info.file_size > _MAX_PART_BYTES:
                            return None
                        parts.append(_xml_text(archive.read(info)))
        except (zipfile.BadZipFile, OSError, ValueError, KeyError, NotImplementedError):
            return None
        return "\n".join(p for p in parts if p)
    if kind == "pdf":
        try:
            import pymupdf
        except ImportError:
            return None
        try:
            with pymupdf.open(stream=data, filetype="pdf") as pdf:
                return "\n".join(page.get_text() for page in pdf)
        except Exception:  # noqa: BLE001 - any file PyMuPDF cannot read
            return None
    return None


def pieces(text: str) -> list[str]:
    """The text in pieces of at most ``TEXT_PIECE_CHARS``, cut at whitespace where it can be."""
    text = " ".join(text.split())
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
    with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:  # noqa: S310 - https endpoint from settings
        return json.loads(response.read())


def worst(result: dict) -> tuple[str, int]:
    """The category graded highest in one answer, and its severity."""
    best = ("", 0)
    for item in result.get("categoriesAnalysis") or []:
        try:
            severity = int(item.get("severity") or 0)
        except (TypeError, ValueError):
            continue
        if severity > best[1]:
            best = (str(item.get("category") or ""), severity)
    return best


async def _analyse(path: str, body: dict) -> tuple[str, int]:
    try:
        result = await asyncio.wait_for(
            asyncio.to_thread(_post, path, body), REQUEST_TIMEOUT_SECONDS + 5
        )
    except (TimeoutError, OSError, urllib.error.URLError, ValueError) as exc:
        raise ContentCheckUnavailableError("the content check did not answer") from exc
    return worst(result)


async def _analyse_text(text: str) -> tuple[str, int]:
    found = ("", 0)
    gate = asyncio.Semaphore(PARALLEL_PIECES)

    async def one(piece: str) -> tuple[str, int]:
        async with gate:
            return await _analyse(
                "text:analyze",
                {"text": piece, "categories": list(CATEGORIES), "outputType": "FourSeverityLevels"},
            )

    for category, severity in await asyncio.gather(*(one(p) for p in pieces(text))):
        if severity > found[1]:
            found = (category, severity)
    return found


async def check_upload(kind: str, data: bytes) -> None:
    """Check ``data`` of ``kind`` (an ``input_content`` kind); return when allowed or off.

    Raises ``RefusedContentError`` for a file at or above the block level, or
    with more text than can be checked, and ``ContentCheckUnavailableError`` when
    the check is required and gave no verdict."""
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
            try:
                image = await asyncio.to_thread(image_for_analysis, data)
            except (ValueError, OSError) as exc:
                raise RefusedContentError(REFUSED_MESSAGE, "unreadable", 0) from exc
            category, severity = await _analyse(
                "image:analyze",
                {
                    "image": {"content": base64.b64encode(image).decode()},
                    "categories": list(CATEGORIES),
                    "outputType": "FourSeverityLevels",
                },
            )
        else:
            text = await asyncio.to_thread(document_text, kind, data)
            if text is None or not text.strip():
                ops_metrics.uploads_content_checked.add(1, {"result": "not_checked"})
                return
            if len(text) > MAX_TEXT_CHARS:
                ops_metrics.uploads_content_checked.add(1, {"result": "too_large"})
                raise RefusedContentError(TOO_LARGE_MESSAGE, "too_large", 0)
            category, severity = await _analyse_text(text)
    except ContentCheckUnavailableError:
        ops_metrics.uploads_content_checked.add(1, {"result": "unavailable"})
        logger.warning("upload not content-checked, refused: the service did not answer")
        raise
    except RefusedContentError as exc:
        if exc.category == "unreadable":
            ops_metrics.uploads_content_checked.add(1, {"result": "refused"})
        raise
    if severity >= block_at():
        ops_metrics.uploads_content_checked.add(1, {"result": "refused"})
        logger.warning("upload refused by the content check: %s severity %d", category, severity)
        raise RefusedContentError(REFUSED_MESSAGE, category, severity)
    ops_metrics.uploads_content_checked.add(1, {"result": "allowed"})
