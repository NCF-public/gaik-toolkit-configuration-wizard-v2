"""Reads one uploaded file for the upload checks, in a process of its own.

``services/content_safety`` runs this file with the upload on stdin, one process
for each file, and stops it when its time runs out: opening a picture, a PDF or
an office file can take long or a lot of memory, and neither may reach the api.
Only the standard library, Pillow and PyMuPDF are used, and nothing of
``wizard_api``: the process gets no setting and no secret, only ``Limits``.

``python -I content_reader.py '{"kind": "pdf", "limits": {...}}' < file``

The answer on stdout is one line of JSON and then the parts it gives the sizes
of: ``{"status": "ok", "sizes": [...]}`` with the document's text as one part, or
a picture as the PNG and JPEG images to analyse; ``too_much`` for more text than
can be checked; ``unreadable`` with a reason for a file that cannot be read.

With ``"whole": true`` a document's text comes as written, its numbers too, for the
search for personal data (``services/personal_data``); of a longer one only the first
``Limits.text_chars``.
"""

from __future__ import annotations

import codecs
import contextlib
import html
import io
import json
import math
import re
import sys
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from xml.etree import ElementTree

IMAGE_KINDS = frozenset({"png", "jpeg", "gif", "webp", "bmp", "tiff"})
TEXT_KINDS = frozenset({"pdf", "docx", "xlsx", "txt", "md", "csv", "json"})


@dataclass(frozen=True)
class Limits:
    """What the caller allows; the values are set in ``services/content_safety``."""

    text_chars: int
    office_bytes: int
    markup_bytes: int
    pdf_pages: int
    image_bytes: int
    image_min_side: int
    image_max_side: int
    image_pixels: int
    frames: int
    #: Images in all: a long picture is cut into several.
    images: int
    #: The process's own memory, where the system can limit it (Linux).
    memory_bytes: int
    #: Processor time, for a process whose parent is gone.
    cpu_seconds: int


class UnreadableError(Exception):
    """The file's text or frames could not be read here."""


class TooMuchTextError(Exception):
    """More text than ``Limits.text_chars``."""


# ---------------------------------------------------------------- images

#: A picture more than this many times as long as it is wide is cut into pieces
#: along its length, since fitted whole its text would be too small to read.
_LONG = 2
#: The short side of such a picture's pieces, and how much two of them share.
_PIECE_SIDE = 1024
_PIECE_OVERLAP = 256
_ORIENTATION_TAG = 0x0112


def _tiles(view, limits: Limits) -> Iterator:
    """``view`` within the service's side limits: shrunk, or a long one in pieces."""
    width, height = view.size
    long, short = max(view.size), min(view.size)
    side = limits.image_max_side
    if long <= side:
        yield view
        return
    if long <= short * _LONG:
        # Not thumbnail(): it would need a copy of the frame at its full size.
        fit = side / long
        size = (max(1, round(width * fit)), max(1, round(height * fit)))
        yield view.resize(size, reducing_gap=2.0)
        return
    scale = min(1.0, _PIECE_SIDE / short)
    if scale < 1:
        view = view.resize((max(1, round(width * scale)), max(1, round(height * scale))))
        width, height = view.size
        long = max(view.size)
    step = side - _PIECE_OVERLAP
    count = 1 + max(0, math.ceil((long - side) / step))
    if count > limits.images:
        raise UnreadableError("the image is too long")
    for i in range(count):
        start = i * step
        end = min(start + side, long)
        yield view.crop((start, 0, end, height) if width > height else (0, start, width, end))


def _views(frame) -> Iterator:
    """The frame in 8 bits a channel, as a viewer shows it.

    A grey picture of 16 or 32 bits is given twice when its values pass 8 bits:
    fitted to its own darkest and lightest value, and cut at 255, since programs
    show it either way and what one of them shows the other can hide."""
    mode = frame.mode
    if mode in ("I", "F") or mode.startswith("I;16"):
        wide = frame if mode in ("I", "F") else frame.convert("I")
        low, high = wide.getextrema()
        if not (math.isfinite(low) and math.isfinite(high)):
            raise UnreadableError("the image has values that are not numbers")
        if (low, high) != (0, 255):
            scale = 255 / (high - low) if high > low else 0.0
            yield wide.point(lambda v: v * scale - low * scale).convert("L")
        yield wide.convert("L")
    elif mode in ("RGBA", "LA", "PA", "RGBa", "La") or "transparency" in frame.info:
        yield frame if mode == "RGBA" else frame.convert("RGBA")
    else:
        # A palette is resolved before anything is shrunk: its indexes cannot be mixed.
        yield frame if mode in ("RGB", "L") else frame.convert("RGB")


def _padded(tile, limits: Limits):
    from PIL import Image

    width, height = tile.size
    least = limits.image_min_side
    if min(width, height) >= least:
        return tile
    # Padded, not stretched.
    canvas = Image.new(tile.mode, (max(width, least), max(height, least)), "white")
    canvas.paste(tile, (0, 0))
    return canvas


def _encode(tile, limits: Limits) -> bytes:
    if tile.mode == "RGBA":
        out = io.BytesIO()
        tile.save(out, format="PNG")
        if out.tell() <= limits.image_bytes:
            return out.getvalue()
    rgb = tile.convert("RGB")
    for quality in (90, 70, 50):
        out = io.BytesIO()
        rgb.save(out, format="JPEG", quality=quality)
        if out.tell() <= limits.image_bytes:
            return out.getvalue()
    raise UnreadableError("the frame does not fit the service's size limit")


def images(data: bytes, limits: Limits) -> list[bytes]:
    """Every frame of the image as the service takes it (PNG or JPEG)."""
    from PIL import Image, ImageSequence

    turns = {
        2: Image.Transpose.FLIP_LEFT_RIGHT,
        3: Image.Transpose.ROTATE_180,
        4: Image.Transpose.FLIP_TOP_BOTTOM,
        5: Image.Transpose.TRANSPOSE,
        6: Image.Transpose.ROTATE_270,
        7: Image.Transpose.TRANSVERSE,
        8: Image.Transpose.ROTATE_90,
    }
    out: list[bytes] = []
    try:
        with Image.open(io.BytesIO(data)) as opened:
            # Read from the header, before any pixel is decoded.
            if opened.width * opened.height > limits.image_pixels:
                raise UnreadableError("too many pixels")
            if getattr(opened, "n_frames", 1) > limits.frames:
                raise UnreadableError("too many frames")
            for frame in ImageSequence.Iterator(opened):
                # Each frame's own size, before its pixels are decoded (a TIFF's pages differ).
                if frame.width * frame.height > limits.image_pixels:
                    raise UnreadableError("too many pixels")
                turn = turns.get(frame.getexif().get(_ORIENTATION_TAG))
                if opened.format == "JPEG":
                    # Decoded at a fraction of its size, never smaller than it is sent.
                    least = min(frame.size)
                    fit = min(1.0, limits.image_max_side / least)
                    frame.draft(None, (round(frame.width * fit), round(frame.height * fit)))
                for view in _views(frame):
                    for tile in _tiles(view, limits):
                        if len(out) >= limits.images:
                            raise UnreadableError("the image has too many parts")
                        if turn is not None:
                            tile = tile.transpose(turn)
                        out.append(_encode(_padded(tile, limits), limits))
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise UnreadableError(type(exc).__name__) from exc
    return out


# ---------------------------------------------------------------- text

#: A word with a letter in it: what comes before its first letter is taken without
#: going back, so a long run of digits is passed over once.
_WORD = re.compile(r"(?<!\S)(?:[^\w\s]|[\d_])*+[^\W\d_]\S*")
#: The same for a field of a row with no spaces: between commas, semicolons, bars
#: and double quotes.
_FIELD = re.compile(r'(?<![^,;|"])(?:[^\w,;|"]|[\d_])*+[^\W\d_][^,;|"]*')
_ROW = re.compile(r'[,;|"]')
_DIGIT = re.compile(r"\d")
#: 2026-01-01T10:00:00Z: a time, whose letters say nothing.
_TIME = re.compile(
    r"\d{4}-?\d\d-?\d\d[Tt]\d\d(?::?\d\d){0,2}(?:\.\d+)?(?:[Zz]|[+-]\d\d(?::?\d\d)?)?"
)
_CUTS = (" ", "\n", "\t", ",", ";")


class Text:
    """Text gathered for the check, only the words that have a letter.

    A word with no letter (a number, a date, a price, punctuation) cannot carry
    what the check looks for, and a spreadsheet is mostly them. A row of numbers
    and words with no spaces between its fields is taken a field at a time.
    Raises ``TooMuchTextError`` once what is kept passes the limit; the rest is
    dropped as the text comes, so a file of numbers is never held in full."""

    #: Characters gathered before their words are picked out.
    TAKE_EVERY = 256 * 1024

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.parts: list[str] = []
        self.waiting = 0
        self.kept: list[str] = []
        self.size = 0

    def add(self, text: str) -> None:
        if not text:
            return
        self.parts.append(text)
        self.waiting += len(text)
        if self.waiting >= self.TAKE_EVERY:
            self._take()

    #: Whether every element of an office file but a run of text ends a word.
    apart = False

    def space(self) -> None:
        """A word ends here; nothing is added after whitespace already."""
        if self.parts and not self.parts[-1][-1:].isspace():
            self.parts.append(" ")

    def _keep(self, word: str) -> None:
        self.size += len(word) + 1
        if self.size > self.limit + 1:
            raise TooMuchTextError
        self.kept.append(word)

    def _take(self, last: bool = False) -> None:
        text = "".join(self.parts)
        tail = ""
        if not last:
            # The last word may go on in the next part, so it waits.
            cut = max(text.rfind(c) for c in _CUTS) + 1
            text, tail = text[:cut], text[cut:]
        self.parts = [tail] if tail else []
        self.waiting = 0
        for found in _WORD.finditer(text):
            word = found.group()
            if _ROW.search(word) and _DIGIT.search(word):
                for field in _FIELD.finditer(word):
                    if not _TIME.fullmatch(field.group()):
                        self._keep(field.group())
            elif not _TIME.fullmatch(word):
                self._keep(word)

    def value(self) -> str:
        self._take(last=True)
        return " ".join(self.kept)


class WholeText(Text):
    """The text as written, numbers too; ``TooMuchTextError`` once it is full."""

    # The numbers that place a picture are elements of their own, not one number.
    apart = True

    def add(self, text: str) -> None:
        room = self.limit - self.size
        self.size += len(text)
        if text and room > 0:
            self.parts.append(text[:room])
        if self.size > self.limit:
            raise TooMuchTextError

    def space(self) -> None:
        # A bar, so that the numbers of two cells are not read as one.
        if self.parts and self.parts[-1] != " | ":
            self.parts.append(" | ")

    def value(self) -> str:
        return "".join(self.parts).strip(" |")


_DECODE_BYTES = 1024 * 1024


def _decoded(data: bytes, codec: str, errors: str) -> Iterator[str]:
    decoder = codecs.getincrementaldecoder(codec)(errors)
    for start in range(0, len(data), _DECODE_BYTES):
        yield decoder.decode(data[start : start + _DECODE_BYTES])
    yield decoder.decode(b"", True)


def text_chunks(data: bytes) -> Iterator[str]:
    """A text file's characters, a piece at a time: UTF-8 or UTF-16 by BOM, UTF-16 by
    its zero bytes, else UTF-8, else cp1252 (as the parsers read it)."""
    if data.startswith(b"\xef\xbb\xbf"):
        return _decoded(data, "utf-8-sig", "replace")
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return _decoded(data, "utf-16", "replace")
    head = data[:4096]
    if head and head.count(0) * 4 >= len(head):
        even, odd = head[0::2].count(0), head[1::2].count(0)
        return _decoded(data, "utf-16-be" if even > odd else "utf-16-le", "replace")
    try:
        for _ in _decoded(data, "utf-8", "strict"):
            pass
    except UnicodeDecodeError:
        return _decoded(data, "cp1252", "replace")
    return _decoded(data, "utf-8", "strict")


def _whole(data: bytes) -> str:
    return "".join(text_chunks(data))


#: A string of a JSON file, as written with its escapes.
_JSON_STRING = re.compile(r'"(?:[^"\\]++|\\.)*+"', re.DOTALL)
_JSON_WORD = re.compile(r"\b(?:true|false|null)\b")


def _json_text(text: str, out: Text) -> None:
    """Every key and string value with its escapes decoded, in the file's order (a key
    given twice too), each a word apart; of a file that is not JSON, the rest too."""
    end = 0
    for found in _JSON_STRING.finditer(text):
        out.add(_JSON_WORD.sub(" ", text[end : found.start()]))
        out.space()
        end = found.end()
        try:
            value = json.loads(found.group(), strict=False)
        except ValueError:
            value = found.group()
        out.add(value)
        out.space()
    out.add(_JSON_WORD.sub(" ", text[end:]))


# ---------------------------------------------------------------- office files

#: Office files (ZIP packages) read here: every member whose content looks
#: like XML, whatever its name or declared type, as Word and Excel find their
#: parts through the package's relationships, not by name or by
#: ``[Content_Types].xml``. Relationship parts are read too; they hold no text
#: a person reads, so they add little. Only members that do not look like XML
#: (images, embedded binaries) are left out.
OFFICE_KINDS = frozenset({"docx", "xlsx"})
_CONTENT_TYPES_PART = "[Content_Types].xml"
#: Elements that end a word: a paragraph, a table cell, a shared string, a row.
_BREAKS = re.compile(r"}(p|tc|si|c|row|br|tab|cr)$")
#: Attributes that Word and Excel show: a sheet's and a table column's name, the
#: text of WordArt, a picture's alternative text, a hint, the choices of a list.
_SHOWN = frozenset(
    "alt caption descr display displayname displaytext error errortitle name prompt "
    "prompttitle string text title tooltip totalsrowlabel".split()
)
#: Elements whose ``val`` is shown.
_SHOWN_VAL = frozenset("alias default helptext listentry lvltext statustext".split())
#: How much of a member is looked at to tell whether it is XML.
_SNIFF_BYTES = 4096
#: Whitespace a member may start with.
_MAX_LEADING_SPACE = 1024 * 1024
#: The most of [Content_Types].xml read to tell that it parses.
_MAX_TYPES_BYTES = 1024 * 1024
_BOMS = (b"\xef\xbb\xbf", b"\xff\xfe", b"\xfe\xff")


class _Counted:
    """A part's stream that counts what is read from every part of the file."""

    def __init__(self, stream, budget: list[int]) -> None:
        self.stream = stream
        self.budget = budget

    def read(self, size: int = 64 * 1024) -> bytes:
        chunk = self.stream.read(size if size and size > 0 else 64 * 1024)
        self.budget[0] -= len(chunk)
        if self.budget[0] < 0:
            raise TooMuchTextError
        return chunk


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


def _local(name: str) -> str:
    return name.rpartition("}")[2].lower()


class _Attributes:
    """The attributes a reader sees, each different value once."""

    def __init__(self, out: Text) -> None:
        self.out = out
        self.seen: set[str] = set()

    def add(self, value: str) -> None:
        if value and value not in self.seen:
            self.seen.add(value)
            self.out.space()
            self.out.add(value)
            self.out.space()

    def of(self, node: ElementTree.Element) -> None:
        for name, value in node.attrib.items():
            local = _local(name)
            if local in _SHOWN or (local == "val" and _local(node.tag) in _SHOWN_VAL):
                self.add(value)


def _xml_text(source, out: Text, attributes: _Attributes) -> None:
    """The text of one XML part, runs within a paragraph joined as written.

    An element's text and tail are read when it closes (text in mixed content
    may come after its children's, which does not matter to a classifier); a
    closed element is then removed from its parent, so the tree never grows.
    Attributes are added after the part's text, so they never split a word."""
    stack: list[ElementTree.Element] = []
    shown: list[ElementTree.Element] = []
    try:
        for event, node in ElementTree.iterparse(source, events=("start", "end")):
            if event == "start":
                stack.append(node)
                continue
            stack.pop()
            # The text is complete once the element has closed; its children were
            # read (and removed) already, so only the element's own text is left.
            alone = out.apart and bool(node.text) and _local(node.tag) != "t"
            if alone:
                out.space()
            if node.text:
                out.add(node.text)
            if alone or _BREAKS.search(node.tag):
                out.space()
            if any(_local(name) in _SHOWN or _local(name) == "val" for name in node.attrib):
                shown.append(ElementTree.Element(node.tag, dict(node.attrib)))
                if len(shown) >= 1000 and _BREAKS.search(node.tag):
                    _add_all(shown, attributes)
            tail = node.tail
            node.clear()
            if stack:
                stack[-1].remove(node)
            if tail:
                out.add(tail)
    except ElementTree.ParseError as exc:
        raise UnreadableError("a part is not XML") from exc
    finally:
        _add_all(shown, attributes)


def _add_all(shown: list[ElementTree.Element], attributes: _Attributes) -> None:
    for node in shown:
        attributes.of(node)
    shown.clear()


def _xml_start(stream) -> bytes | None:
    """A member's first bytes when it starts, after an optional BOM and
    whitespace, with ``<`` (UTF-8, or UTF-16 with or without a BOM); None for one
    that does not (an image, a binary part) or holds only whitespace."""
    head = stream.read(_SNIFF_BYTES)
    bom = next((b for b in _BOMS if head.startswith(b)), b"")
    first, skipped = head[len(bom) :], 0
    while True:
        text = first.replace(b"\x00", b"").lstrip(b" \t\r\n")
        if text:
            # The whitespace is left out; a UTF-16 part's halves stay in step.
            return (head if not skipped else bom + first) if text.startswith(b"<") else None
        skipped += len(first)
        if skipped > _MAX_LEADING_SPACE:
            raise UnreadableError("a part starts with too much whitespace")
        first = stream.read(_SNIFF_BYTES)
        if not first:
            return None


# Neither takes in another "<", so markup full of them is read in one pass.
_TAG = re.compile(r"<[^<>]*>")
_MARKUP_ATTRIBUTE = re.compile(
    rf"\b(?:{'|'.join(sorted(_SHOWN))})\s*=\s*(?:\"([^\"<>]*)\"|'([^'<>]*)')", re.IGNORECASE
)


def _markup_text(data: bytes, out: Text, attributes: _Attributes) -> None:
    """The text of markup that is not well-formed XML: tags taken out,
    character references decoded."""
    text = _whole(data)
    out.add(html.unescape(_TAG.sub(" ", text)))
    for found in _MARKUP_ATTRIBUTE.finditer(text):
        attributes.add(html.unescape(found.group(1) or found.group(2) or ""))


def _read_at_most(stream, limit: int) -> bytes:
    chunks, size = [], 0
    while chunk := stream.read(64 * 1024):
        size += len(chunk)
        if size > limit:
            raise UnreadableError("a part of markup is too large")
        chunks.append(chunk)
    return b"".join(chunks)


def _office_text(archive: zipfile.ZipFile, out: Text, limits: Limits) -> None:
    """The text of every member that looks like XML, each a word apart.

    A member that looks like XML but does not parse is read as markup, its
    tags taken out."""
    names = {member.filename for member in archive.infolist()}
    if _CONTENT_TYPES_PART not in names:
        raise UnreadableError("no content types")
    try:
        with archive.open(_CONTENT_TYPES_PART) as types:
            ElementTree.fromstring(types.read(_MAX_TYPES_BYTES + 1))
    except ElementTree.ParseError as exc:
        raise UnreadableError("content types do not parse") from exc
    budget = [limits.office_bytes]
    attributes = _Attributes(out)
    for member in archive.infolist():
        if member.is_dir():
            continue
        with archive.open(member) as raw:
            counted = _Counted(raw, budget)
            head = _xml_start(counted)
            if head is None:
                continue
            try:
                _xml_text(_Prefixed(head, counted), out, attributes)
            except UnreadableError:
                parsed = False
            else:
                parsed = True
        if not parsed:
            # Markup that is not well-formed XML (an HTML chunk, a legacy
            # drawing): its text is read with the tags taken out instead.
            with archive.open(member) as raw:
                part = _read_at_most(_Counted(raw, budget), limits.markup_bytes)
            _markup_text(part, out, attributes)
        out.space()


def _pdf_text(data: bytes, out: Text, limits: Limits) -> None:
    try:
        import pymupdf
    except ImportError as exc:
        raise UnreadableError("no PDF reader") from exc
    try:
        with pymupdf.open(stream=data, filetype="pdf") as pdf:
            if len(pdf) > limits.pdf_pages:
                raise UnreadableError("too many pages")
            for page in pdf:
                out.add(page.get_text())
                out.space()
    except (TooMuchTextError, UnreadableError, MemoryError):
        raise
    except Exception as exc:  # noqa: BLE001 - any file PyMuPDF cannot read
        raise UnreadableError(type(exc).__name__) from exc


def document_text(kind: str, data: bytes, limits: Limits, out: Text | None = None) -> str:
    """The file's text for the text analysis, whitespace folded."""
    out = Text(limits.text_chars) if out is None else out
    if kind in ("txt", "csv"):
        for chunk in text_chunks(data):
            out.add(chunk)
    elif kind == "json":
        _json_text(_whole(data), out)
    elif kind == "md":
        # Character references as a Markdown viewer shows them.
        out.add(html.unescape(_whole(data)))
    elif kind in OFFICE_KINDS:
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                _office_text(archive, out, limits)
        except (zipfile.BadZipFile, OSError, ValueError, KeyError, NotImplementedError) as exc:
            raise UnreadableError(type(exc).__name__) from exc
    elif kind == "pdf":
        _pdf_text(data, out, limits)
    else:
        raise UnreadableError(f"no text reader for {kind}")
    return out.value()


# ---------------------------------------------------------------- the process


def _limit_process(limits: Limits) -> None:
    import resource

    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CPU, (limits.cpu_seconds, limits.cpu_seconds))
    if sys.platform == "linux":
        # What the process allocates; the libraries it maps are not counted.
        resource.setrlimit(resource.RLIMIT_DATA, (limits.memory_bytes, limits.memory_bytes))


def read(kind: str, data: bytes, limits: Limits) -> list[bytes]:
    if kind in IMAGE_KINDS:
        return images(data, limits)
    return [document_text(kind, data, limits).encode("utf-8", "replace")]


def read_whole(kind: str, data: bytes, limits: Limits) -> list[bytes]:
    """The document's text as written; of a longer one the first ``Limits.text_chars``."""
    out = WholeText(limits.text_chars)
    with contextlib.suppress(TooMuchTextError):
        document_text(kind, data, limits, out)
    return [out.value().encode("utf-8", "replace")]


def main(argument: str) -> None:
    asked = json.loads(argument)
    limits = Limits(**asked["limits"])
    _limit_process(limits)
    # PyMuPDF may print to stdout, which is the answer's: it gets stderr's place.
    import os

    answer = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    parts: list[bytes] = []
    try:
        reader = read_whole if asked.get("whole") else read
        parts = reader(asked["kind"], sys.stdin.buffer.read(), limits)
        said = {"status": "ok", "sizes": [len(p) for p in parts]}
    except TooMuchTextError:
        said = {"status": "too_much"}
    except UnreadableError as exc:
        said = {"status": "unreadable", "reason": str(exc)}
    except (MemoryError, RecursionError) as exc:
        said = {"status": "unreadable", "reason": type(exc).__name__}
    with answer:
        answer.write(json.dumps(said).encode() + b"\n")
        for part in parts:
            answer.write(part)


if __name__ == "__main__":
    main(sys.argv[1])
