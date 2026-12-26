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
  in pieces of at most 10,000 characters: of an office file, every member whose
  content looks like XML; of a JSON file, every key and string value (a key
  given twice too) with their escapes decoded; of a Markdown file, the text with
  its character references decoded

While the check is required, a file is refused rather than stored unchecked
when its text cannot be read (a damaged document, an office file without
``[Content_Types].xml`` or with a member that looks like XML and does not
parse, no PDF reader), when it has more text than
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
- ``WIZARD_CONTENT_SAFETY_MAX_CHARS``: the most text checked in one file
  (default 1,000,000; at least 10,000). Each 10,000 characters is one request.

What is logged and counted is the result and the category with its severity,
never the file's name or content.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import html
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

from wizard_api import config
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
#: The most characters ``whole_text`` gives: a few seconds' reading for its caller.
MAX_WHOLE_CHARS = 5_000_000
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

    def __init__(self, message: str, category: str, severity: int, threshold: int = 0) -> None:
        super().__init__(message)
        self.category = category
        self.severity = severity
        #: The level the category was refused at; 0 for a file not checkable.
        self.threshold = threshold
        #: The refusal's record (``upload_refusals``), once one is made.
        self.reference: str | None = None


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
                # Each frame's own size, before its pixels are decoded (a TIFF's pages differ).
                if frame.width * frame.height > MAX_IMAGE_PIXELS:
                    raise _UnreadableError("too many pixels")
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


#: Office files (ZIP packages) read here: every member whose content looks
#: like XML, whatever its name or declared type, as Word and Excel find their
#: parts through the package's relationships, not by name or by
#: ``[Content_Types].xml``. Relationship parts are read too; they hold no text
#: a person reads, so they add little. Only members that do not look like XML
#: (images, embedded binaries) are left out.
_OFFICE_KINDS = frozenset({"docx", "xlsx"})
_CONTENT_TYPES_PART = "[Content_Types].xml"
#: Elements that end a word: a paragraph, a table cell, a shared string, a row.
_BREAKS = re.compile(r"}(p|tc|si|c|row|br|tab|cr)$")
#: The XML all parts of one file may decompress to while they are read. Parts
#: are read as a stream, so this bounds the time spent, not the memory; a large
#: spreadsheet of numbers stays well inside it.
_MAX_READ_BYTES = 400 * 1024 * 1024
#: How much of a member is looked at to tell whether it is XML.
_SNIFF_BYTES = 4096
#: The most of [Content_Types].xml read to tell that it parses.
_MAX_TYPES_BYTES = 1024 * 1024
_BOMS = (b"\xef\xbb\xbf", b"\xff\xfe", b"\xfe\xff")


_HAS_LETTER = re.compile(r"[^\W\d_]")


def decode_text(data: bytes) -> str:
    """A text file's characters: UTF-8 or UTF-16 by BOM, UTF-16 by its zero bytes,
    else UTF-8, else cp1252 (as the parsers read it)."""
    for bom, codec in (
        (b"\xef\xbb\xbf", "utf-8-sig"),
        (b"\xff\xfe", "utf-16"),
        (b"\xfe\xff", "utf-16"),
    ):
        if data.startswith(bom):
            return data.decode(codec, errors="replace")
    head = data[:4096]
    if head and head.count(0) * 4 >= len(head):
        even, odd = head[0::2].count(0), head[1::2].count(0)
        return data.decode("utf-16-be" if even > odd else "utf-16-le", errors="replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def _with_letters(text: str) -> str:
    return " ".join(t for t in text.split() if _HAS_LETTER.search(t))


class _Text:
    """Text gathered for the check.

    Raises ``_TooMuchTextError`` once the letters pass the limit
    (``max_text_chars``), and ``value`` raises it when the text kept for the
    check is longer than the limit. Words with no letter in them are dropped as
    the text grows, so a spreadsheet of numbers is never held in full."""

    #: Parts gathered before the words without letters are dropped.
    COMPACT_EVERY = 10_000

    def __init__(self) -> None:
        self.parts: list[str] = []
        self.size = 0
        self.limit = max_text_chars()

    def add(self, text: str) -> None:
        if not text:
            return
        self.size += sum(1 for c in text if c.isalpha())
        if self.size > self.limit:
            raise _TooMuchTextError
        self.parts.append(text)
        if len(self.parts) >= self.COMPACT_EVERY:
            self._compact()

    def space(self) -> None:
        """A word ends here; nothing is added after whitespace already."""
        if self.parts and not self.parts[-1][-1:].isspace():
            self.parts.append(" ")

    def _compact(self) -> None:
        # The last word may go on in the next part, so it is kept as it is.
        joined = "".join(self.parts)
        done, tail = joined, ""
        if joined and not joined[-1].isspace():
            cut = max(joined.rfind(" "), joined.rfind("\n"), joined.rfind("\t"))
            done, tail = joined[: cut + 1], joined[cut + 1 :]
        kept = _with_letters(done)
        self.parts = [p for p in (kept + " " if kept else "", tail) if p]

    def value(self) -> str:
        # Parts join as written; the readers add a space where a word ends. A
        # token with no letter in it (a number, a date, a price, punctuation)
        # cannot carry what the check looks for, and a spreadsheet is mostly them.
        text = _with_letters("".join(self.parts))
        if len(text) > self.limit:
            raise _TooMuchTextError
        return text


class _WholeText(_Text):
    """The text as written, numbers too, up to ``MAX_WHOLE_CHARS``."""

    def __init__(self) -> None:
        super().__init__()
        self.limit = MAX_WHOLE_CHARS

    def add(self, text: str) -> None:
        room = self.limit - self.size
        self.size += len(text)
        if text and room > 0:
            self.parts.append(text[:room])
        if self.size > self.limit:
            raise _TooMuchTextError

    def space(self) -> None:
        # A bar, so that the numbers of two cells are not read as one.
        if self.parts and self.parts[-1] != " | ":
            self.parts.append(" | ")

    def value(self) -> str:
        return "".join(self.parts).strip(" |")


class _Counted:
    """A part's stream that counts what is read from every part of the file."""

    def __init__(self, stream, budget: list[int]) -> None:
        self.stream = stream
        self.budget = budget

    def read(self, size: int = 64 * 1024) -> bytes:
        chunk = self.stream.read(size if size and size > 0 else 64 * 1024)
        self.budget[0] -= len(chunk)
        if self.budget[0] < 0:
            raise _TooMuchTextError
        return chunk


def _xml_text(source, out: _Text) -> None:
    """The text of one XML part (bytes or a stream), runs within a paragraph joined as written.

    An element's text and tail are read when it closes (text in mixed content
    may come after its children's, which does not matter to a classifier); a
    closed element is then removed from its parent, so the tree never grows."""
    stack: list[ElementTree.Element] = []
    stream = io.BytesIO(source) if isinstance(source, bytes) else source
    try:
        for event, node in ElementTree.iterparse(stream, events=("start", "end")):
            if event == "start":
                stack.append(node)
                continue
            stack.pop()
            # The text is complete once the element has closed; its children were
            # read (and removed) already, so only the element's own text is left.
            if node.text:
                out.add(node.text)
            if _BREAKS.search(node.tag):
                out.space()
            tail = node.tail
            node.clear()
            if stack:
                stack[-1].remove(node)
            if tail:
                out.add(tail)
    except ElementTree.ParseError as exc:
        raise _UnreadableError("a part is not XML") from exc


def looks_like_xml(head: bytes) -> bool:
    """Whether a member's first bytes start, after an optional BOM and
    whitespace, with ``<`` (UTF-8, or UTF-16 with or without a BOM)."""
    for bom in _BOMS:
        if head.startswith(bom):
            head = head[len(bom) :]
            break
    return head.replace(b"\x00", b"").lstrip(b" \t\r\n").startswith(b"<")


def _xml_start(stream) -> bytes | None:
    """A member's first bytes when it starts, after an optional BOM and any
    amount of whitespace, with ``<``; None for one that does not (an image, a
    binary part) or holds only whitespace."""
    head = b""
    while True:
        chunk = stream.read(_SNIFF_BYTES)
        if not chunk:
            return None
        head += chunk
        if head.replace(b"\x00", b"").lstrip(b" \t\r\n").lstrip(b"\xef\xbb\xbf\xff\xfe"):
            return head if looks_like_xml(head) else None


def _read_all(stream) -> bytes:
    chunks = []
    while chunk := stream.read(64 * 1024):
        chunks.append(chunk)
    return b"".join(chunks)


_TAG = re.compile(r"<[^>]*>")


def _markup_text(data: bytes, out: _Text) -> None:
    """The text of markup that is not well-formed XML: tags taken out,
    character references decoded."""
    out.add(html.unescape(_TAG.sub(" ", decode_text(data))))


class _Prefixed:
    """A stream whose first bytes were read already to look at them."""

    def __init__(self, head: bytes, stream) -> None:
        self.head = head
        self.stream = stream

    def read(self, size: int = 64 * 1024) -> bytes:
        if self.head:
            chunk, self.head = self.head, b""
            return chunk
        return self.stream.read(size)


def _office_text(archive: zipfile.ZipFile, out: _Text) -> None:
    """The text of every member that looks like XML, each a word apart.

    A member that looks like XML but does not parse is read as markup, its
    tags taken out. Raises ``_UnreadableError`` when the package has no
    ``[Content_Types].xml``, and ``_TooMuchTextError``
    once the members read decompress past ``_MAX_READ_BYTES``."""
    names = {member.filename for member in archive.infolist()}
    if _CONTENT_TYPES_PART not in names:
        raise _UnreadableError("no content types")
    try:
        ElementTree.fromstring(archive.read(_CONTENT_TYPES_PART)[: _MAX_TYPES_BYTES + 1])
    except ElementTree.ParseError as exc:
        raise _UnreadableError("content types do not parse") from exc
    budget = [_MAX_READ_BYTES]
    for member in archive.infolist():
        if member.is_dir():
            continue
        with archive.open(member) as raw:
            counted = _Counted(raw, budget)
            head = _xml_start(counted)
            if head is None:
                continue
            try:
                _xml_text(_Prefixed(head, counted), out)
            except _UnreadableError:
                parsed = False
            else:
                parsed = True
        if not parsed:
            # Markup that is not well-formed XML (an HTML chunk, a legacy
            # drawing): its text is read with the tags taken out instead.
            with archive.open(member) as raw:
                _markup_text(_read_all(_Counted(raw, budget)), out)
        out.space()


class _Pairs(list):
    """A JSON object as its key and value pairs, every one kept: ``json.loads``
    with a plain ``dict`` keeps only the last value of a key given twice."""


def _json_strings(value: object, out: _Text) -> None:
    """Every key and string value of parsed JSON, in order, each a word apart."""
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            out.add(item)
            out.space()
        elif isinstance(item, _Pairs):
            # Reversed onto the stack, so they are read in the file's order.
            for key, inner in reversed(item):
                stack.append(inner)
                stack.append(key)
        elif isinstance(item, list):
            stack.extend(reversed(item))


def _plain_text(kind: str, data: bytes, out: _Text) -> None:
    text = decode_text(data)
    if kind == "json":
        # The values as the reader of the data sees them: escapes decoded.
        try:
            parsed = json.loads(text, object_pairs_hook=_Pairs)
        except (ValueError, RecursionError):
            parsed = None
        else:
            _json_strings(parsed, out)
            return
    if kind == "md":
        # Character references as a Markdown viewer shows them.
        text = html.unescape(text)
    out.add(text)


def document_text(kind: str, data: bytes) -> str:
    """The file's text for the text analysis, whitespace folded.

    Raises ``_UnreadableError`` when it cannot be read here and ``_TooMuchTextError``
    past ``MAX_TEXT_CHARS``, or when an office file's parts decompress to more
    than ``_MAX_READ_BYTES``."""
    out = _Text()
    _read_text(kind, data, out)
    return out.value()


def whole_text(kind: str, data: bytes) -> str:
    """The file's text with its numbers, which ``document_text`` leaves out; the
    first ``MAX_WHOLE_CHARS`` of a longer one. Raises ``_UnreadableError`` as it does."""
    out = _WholeText()
    with contextlib.suppress(_TooMuchTextError):
        _read_text(kind, data, out)
    return out.value()


def _read_text(kind: str, data: bytes, out: _Text) -> None:
    if kind in ("txt", "md", "csv", "json"):
        _plain_text(kind, data, out)
        return
    if kind in _OFFICE_KINDS:
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                _office_text(archive, out)
        except (zipfile.BadZipFile, OSError, ValueError, KeyError, NotImplementedError) as exc:
            raise _UnreadableError(type(exc).__name__) from exc
        return
    if kind == "pdf":
        try:
            import pymupdf
        except ImportError as exc:
            raise _UnreadableError("no PDF reader") from exc
        try:
            with pymupdf.open(stream=data, filetype="pdf") as pdf:
                for page in pdf:
                    out.add(page.get_text())
                    out.space()
        except _TooMuchTextError:
            raise
        except Exception as exc:  # noqa: BLE001 - any file PyMuPDF cannot read
            raise _UnreadableError(type(exc).__name__) from exc
        return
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
    try:
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(_analyse(path, i, make_body)) for i in items]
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
            graded = await _worst("image:analyze", frames, _image_body)
        else:
            text = await asyncio.to_thread(document_text, kind, data)
            if not text:
                ops_metrics.uploads_content_checked.add(1, {"result": "no_text"})
                return
            graded = await _worst("text:analyze", pieces(text), _text_body)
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
