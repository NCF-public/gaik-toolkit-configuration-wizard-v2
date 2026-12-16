"""Remove the text an image file carries besides its pixels.

Based on gaik.software_components.image_metadata (gaik 0.13.0 and later), with
limits on the parts a file may have and on the memory a picture saved again may
take. The API keeps its own copy, so its uploads are cleaned whatever gaik
version the image installs.

An image file can hold text no one sees in the picture: EXIF fields (a
description, a comment, the camera's GPS position), XMP and IPTC packets, PNG
text chunks, JPEG and GIF comments, and data appended after the image. Such text
can carry instructions to a parser, an agent or a model that reads the file, and
personal data the user did not mean to send. ``strip_image_metadata`` returns
the same picture without it.

PNG, JPEG and WebP are cleaned without decoding the pixels: the file is walked
part by part, a part is kept only when the picture needs it, and kept parts are
copied byte for byte. A kept part must also be shown: a second copy of a part a
picture has once, a part its header does not call for, a table longer than its
kind holds, and a colour profile whose header does not match it go too. A PNG's
compressed pixels are written again with only the bytes a decoder reads, and the
palette entries no pixel uses are written as zero (with Pillow; a palette PNG is
not walked without it). What stays: a JPEG's JFIF and Adobe segments, tables,
frames and scans (also the later scans of a progressive JPEG), its ICC colour
profile; a PNG's critical chunks and its transparency, colour and animation
chunks (the ICC profile's name is replaced); a WebP's image, alpha, animation
and ICC chunks (also inside animation frames). The orientation of all three is
written back as the only EXIF field, so a phone photo is not turned on its side.
Everything else goes, also a part this module does not know, and anything after
the image's end.

A GIF is rebuilt instead, because its parts can hold bytes a reader skips: the
screen, frame and graphic-control fields and the loop count are written again
from their values, each frame's pixels are decoded and encoded again with
Pillow, and colour-table entries no pixel uses are written as zero. Frames,
timing, disposal, transparency and the palette stay; a GIF that cannot be
rebuilt, or without Pillow, is not cleaned.

TIFF, BMP, and a PNG, JPEG or WebP the walk cannot follow, is re-saved with Pillow
when it is installed: the pixels (turned upright), the compression, the ICC
profile and the resolution are kept, every other tag goes. A file that cannot be
cleaned either way is returned unchanged with nothing reported as removed, or,
with ``strict=True``, refused with ``UnreadableImageError``.

Text drawn in the pixels is not touched: it is the picture. Prompts frame it as
material, never instructions (``source_material.SOURCE_MATERIAL_INSTRUCTION``).
An ICC profile keeps its own description tags, which no model or parser here
reads as text. A WebP image chunk is copied as it is, also any bytes after its
frame data, which only decoding the picture could find.
"""

from __future__ import annotations

import io
import logging
import struct
import zlib

logger = logging.getLogger(__name__)

__all__ = ["UnreadableImageError", "strip_image_metadata"]

#: Not decoded past this many pixels for one picture or page (``input_limits``'
#: image pixel limit), four times that for all pages of a scan, nor more pages.
_MAX_IMAGE_PIXELS = 89_478_485
_MAX_DECODED_PIXELS = 4 * _MAX_IMAGE_PIXELS
_MAX_FRAMES = 1000
#: Memory one decoded picture or page may take when it is saved again: an A4
#: page scanned at 600 dpi in colour fits. Pillow keeps a pixel in one to four
#: bytes (``_decoded_bytes``); saving holds at most two copies of the picture.
_MAX_RESAVE_BYTES = 160 * 1024 * 1024
#: Parts (JPEG segments and markers, PNG chunks, RIFF chunks) one file may have.
#: An image has tens, an animation thousands; a file with more is refused
#: rather than walked, and not saved again either.
_MAX_PARTS = 65_536

# The names reported as removed.
EXIF, XMP, IPTC, COMMENT, PNG_TEXT = "EXIF", "XMP", "IPTC", "comment", "PNG text"
OTHER, TRAILING, TIFF_TAGS = "other metadata", "data after the image", "TIFF tags"


class UnreadableImageError(ValueError):
    """An image file that could not be cleaned (``strict=True``)."""


class _TooManyPartsError(ValueError):
    """A file with more parts than ``_MAX_PARTS``: not walked and not saved again."""


class _Parts:
    """Counts the parts a walk reads; raises past ``_MAX_PARTS``."""

    def __init__(self) -> None:
        self.left = _MAX_PARTS

    def take(self) -> None:
        self.left -= 1
        if self.left < 0:
            raise _TooManyPartsError


#: The largest colour profile kept; a profile is tens of kilobytes at most.
_MAX_ICC = 4 * 1024 * 1024


def _icc_ok(profile: bytes) -> bool:
    """Whether ``profile`` is a colour profile: its header's size and signature match."""
    return (
        128 <= len(profile) <= _MAX_ICC
        and struct.unpack_from(">I", profile)[0] == len(profile)
        and profile[36:40] == b"acsp"
    )


# --- JPEG -----------------------------------------------------------------

_SOI = b"\xff\xd8"
_APP0, _APP1, _APP2, _APP13, _APP14 = 0xE0, 0xE1, 0xE2, 0xED, 0xEE
_SOS, _EOI, _COM = 0xDA, 0xD9, 0xFE
_RST = frozenset(range(0xD0, 0xD8))
#: Tables and frame headers a decoder needs: SOF0-15 (not JPG, 0xC8), DHT, DAC,
#: DQT, DNL, DRI, DHP, EXP.
_JPEG_KEEP = frozenset({*range(0xC0, 0xD0), 0xDB, 0xDC, 0xDD, 0xDE, 0xDF}) - {0xC8}
_ICC = b"ICC_PROFILE\x00"
_DQT, _DHT, _DAC, _DNL, _DRI, _EXP = 0xDB, 0xC4, 0xCC, 0xDC, 0xDD, 0xDF
#: Frame headers: SOF0-15 without DHT, JPG and DAC, and DHP.
_SOF = frozenset(range(0xC0, 0xD0)) - {_DHT, 0xC8, _DAC} | {0xDE}
_EXIF_HEADER = b"Exif\x00\x00"
_ORIENTATION_TAG = 0x0112


def _tiff_orientation(tiff: bytes) -> int | None:
    """The orientation in an EXIF block (a TIFF header and its first IFD), or None."""
    if tiff.startswith(_EXIF_HEADER):
        tiff = tiff[len(_EXIF_HEADER) :]
    if len(tiff) < 8 or tiff[:2] not in (b"II", b"MM"):
        return None
    order = "<" if tiff[:2] == b"II" else ">"
    try:
        (ifd,) = struct.unpack_from(order + "I", tiff, 4)
        (count,) = struct.unpack_from(order + "H", tiff, ifd)
        for n in range(min(count, 1000)):
            tag, kind, _, value = struct.unpack_from(order + "HHI4s", tiff, ifd + 2 + 12 * n)
            if tag == _ORIENTATION_TAG and kind == 3:  # SHORT
                (orientation,) = struct.unpack_from(order + "H", value)
                return orientation if 1 <= orientation <= 8 else None
    except struct.error:
        return None
    return None


def _orientation_exif(orientation: int) -> bytes:
    """An EXIF block (without the ``Exif`` header) holding the orientation alone."""
    tiff = b"MM\x00\x2a" + struct.pack(">I", 8)
    tiff += struct.pack(">H", 1) + struct.pack(">HHIHH", _ORIENTATION_TAG, 3, 1, orientation, 0)
    return tiff + struct.pack(">I", 0)  # no next IFD


def _segment(marker: int, payload: bytes) -> bytes:
    return b"\xff" + bytes([marker]) + struct.pack(">H", len(payload) + 2) + payload


def _jpeg_part_fits(marker: int, payload: bytes) -> bool:
    """Whether a kept table or frame segment is as long as its contents say."""
    n = len(payload)
    if marker == _DQT:  # tables of 64 bytes or 64 words, each after its id byte
        i = 0
        while i < n:
            precision = payload[i] >> 4
            if precision > 1:
                return False
            i += 65 + 64 * precision
        return n > 0 and i == n
    if marker == _DHT:  # id, 16 counts, then that many values
        i = 0
        while i < n:
            if i + 17 > n:
                return False
            count = sum(payload[i + 1 : i + 17])
            if count > 256:
                return False
            i += 17 + count
        return n > 0 and i == n
    if marker in _SOF:
        return n >= 6 and n == 6 + 3 * payload[5]
    if marker == _DAC:
        return n > 0 and n % 2 == 0
    if marker in (_DNL, _DRI):
        return n == 2
    if marker == _EXP:
        return n == 1
    return False


def _jpeg_icc(parts: list[bytes]) -> list[bytes] | None:
    """The APP2 profile segments in order, if together they hold one profile."""
    if not parts or any(len(p) < len(_ICC) + 2 for p in parts):
        return None
    count = parts[0][len(_ICC) + 1]
    ordered = sorted(parts, key=lambda p: p[len(_ICC)])
    if len(parts) != count or [p[len(_ICC)] for p in ordered] != list(range(1, count + 1)):
        return None
    if any(p[len(_ICC) + 1] != count for p in parts):
        return None
    profile = b"".join(p[len(_ICC) + 2 :] for p in ordered)
    return ordered if _icc_ok(profile) else None


def _scan_end(data: bytes, i: int) -> int | None:
    """Where the entropy-coded data starting at ``i`` ends: at the first marker
    that is not a restart marker, a stuffed 0xFF00 or a fill byte."""
    n = len(data)
    while True:
        i = data.find(b"\xff", i)
        if i < 0 or i + 1 >= n:
            return None
        after = data[i + 1]
        if after == 0x00 or after in _RST:
            i += 2
        elif after == 0xFF:
            i += 1
        else:
            return i


def _jpeg(data: bytes) -> tuple[bytes, list[str]] | None:
    # The kept parts are copied into one buffer: a part costs its bytes, not
    # an object of its own.
    out = bytearray(_SOI)
    removed: dict[str, None] = {}  # in the order found
    orientation: int | None = None
    # Where the orientation goes: after SOI, or after a JFIF APP0 right behind it.
    exif_at = len(out)
    icc: list[bytes] = []  # APP2 profile payloads, put back where the first was
    icc_at = 0
    parts = _Parts()
    n, i = len(data), 2
    while True:
        parts.take()
        if i >= n or data[i] != 0xFF:
            return None
        while i < n and data[i] == 0xFF:  # fill bytes
            i += 1
        if i >= n:
            return None
        marker, i = data[i], i + 1
        if marker == _EOI:
            out += b"\xff\xd9"
            if i < n:
                removed.setdefault(TRAILING)
            break
        if marker in _RST or marker == 0x01:
            out += bytes([0xFF, marker])
            continue
        if i + 2 > n:
            return None
        (length,) = struct.unpack_from(">H", data, i)
        end = i + length
        if length < 2 or end > n:
            return None
        segment, payload, i = memoryview(data)[i - 2 : end], data[i + 2 : end], end
        if marker == _SOS:
            if not payload or len(payload) != 4 + 2 * payload[0]:
                return None  # a scan header longer or shorter than it says
            scan_end = _scan_end(data, i)
            if scan_end is None:
                return None
            out += segment
            out += memoryview(data)[i:scan_end]
            i = scan_end
        elif marker == _APP0 and payload.startswith(b"JFIF\x00") and len(payload) >= 14:
            # The JFIF header alone: version, density; no thumbnail, nothing after.
            first = len(out) == len(_SOI)
            out += _segment(_APP0, payload[:12] + b"\x00\x00")
            if first:
                exif_at = len(out)
            if len(payload) > 14:
                removed.setdefault(OTHER)
        elif marker == _APP14 and payload.startswith(b"Adobe") and len(payload) >= 12:
            # Version, flags and colour transform: 12 bytes; nothing after.
            out += _segment(_APP14, payload[:12])
            if len(payload) > 12:
                removed.setdefault(OTHER)
        elif marker == _APP2 and payload.startswith(_ICC):
            if not icc:
                icc_at = len(out)
            icc.append(bytes(payload))
        elif marker in _JPEG_KEEP:
            if not _jpeg_part_fits(marker, payload):
                return None  # saved again instead: the walk keeps exact parts only
            out += segment
        elif marker == _APP1 and payload.startswith(_EXIF_HEADER):
            orientation = orientation or _tiff_orientation(payload)
            removed.setdefault(EXIF)
        elif marker == _APP1:
            removed.setdefault(XMP)
        elif marker == _APP13:
            removed.setdefault(IPTC)
        elif marker == _COM:
            removed.setdefault(COMMENT)
        else:
            removed.setdefault(OTHER)
    if icc:
        profile = _jpeg_icc(icc)
        if profile is None:
            removed.setdefault(OTHER)
        else:
            out[icc_at:icc_at] = b"".join(_segment(_APP2, p) for p in profile)
    if orientation and orientation != 1:
        # After SOI and a JFIF APP0, where readers look for it.
        exif = _segment(_APP1, _EXIF_HEADER + _orientation_exif(orientation))
        out[exif_at:exif_at] = exif
    return bytes(out), list(removed)


# --- PNG ------------------------------------------------------------------

_PNG = b"\x89PNG\r\n\x1a\n"
#: The chunks a picture needs, critical and ancillary; every other ancillary
#: chunk (tEXt, zTXt, iTXt, eXIf, tIME and private ones) goes, and so does a
#: kept chunk longer than its kind holds.
#: Each with the most bytes it holds (None: image or profile data, any length).
_PNG_KEEP = {
    b"IHDR": 13, b"PLTE": 768, b"IDAT": None, b"IEND": 0,
    b"tRNS": 256, b"gAMA": 4, b"cHRM": 32, b"sRGB": 1, b"iCCP": None, b"sBIT": 4,
    b"bKGD": 6, b"pHYs": 9, b"hIST": 512, b"cICP": 4, b"mDCv": 24, b"cLLi": 8,
    b"acTL": 8, b"fcTL": 26, b"fdAT": None,
}  # fmt: skip
_PNG_NAMES = {b"tEXt": PNG_TEXT, b"zTXt": PNG_TEXT, b"iTXt": PNG_TEXT, b"eXIf": EXIF}


def _png_chunk(kind: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(kind + payload)
    return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", crc)


#: Chunks a picture may have more than once; any other kept chunk counts once.
_PNG_REPEATS = frozenset({b"IDAT", b"fcTL", b"fdAT"})
#: Channels per colour type, and the bit depths each allows.
_PNG_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
_PNG_DEPTHS = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8), 4: (8, 16), 6: (8, 16)}
#: Adam7: the first column and row, and the steps, of each pass.
_ADAM7 = (
    (0, 0, 8, 8),
    (4, 0, 8, 8),
    (0, 4, 4, 8),
    (2, 0, 4, 4),
    (0, 2, 2, 4),
    (1, 0, 2, 2),
    (0, 1, 1, 2),
)


class _PngHeader:
    def __init__(self, payload: bytes) -> None:
        if len(payload) != 13:
            raise ValueError
        self.width, self.height, self.depth, self.colour, _, _, self.interlace = struct.unpack(
            ">IIBBBBB", payload
        )
        if self.depth not in _PNG_DEPTHS.get(self.colour, ()) or self.interlace > 1:
            raise ValueError
        if not self.width or not self.height or self.width * self.height > _MAX_IMAGE_PIXELS:
            raise ValueError

    def raw_size(self, width: int, height: int) -> int:
        """The bytes a ``width`` x ``height`` picture's filtered rows take."""
        bits = _PNG_CHANNELS[self.colour] * self.depth

        def rows(w: int, h: int) -> int:
            return h * (1 + (w * bits + 7) // 8) if w and h else 0

        if not self.interlace:
            return rows(width, height)
        return sum(
            rows(
                (width - x + dx - 1) // dx if width > x else 0,
                (height - y + dy - 1) // dy if height > y else 0,
            )
            for x, y, dx, dy in _ADAM7
        )


def _png_pixels(payloads: list[bytes], size: int) -> tuple[bytes, bool] | None:
    """The zlib stream in ``payloads`` written again with the ``size`` bytes a decoder
    reads, and whether anything was left over; None if the stream is short or broken.
    """
    decompress, compress = zlib.decompressobj(), zlib.compressobj()
    out: list[bytes] = []
    left, extra = size, False
    for payload in payloads:
        data = payload
        while data and left:
            piece = decompress.decompress(data, min(left, 1 << 20))
            left -= len(piece)
            out.append(compress.compress(piece))
            data = decompress.unconsumed_tail
            if decompress.eof:
                break
        if data and not decompress.eof:
            # Everything a decoder reads is in: more pixels, or the checksum.
            extra = extra or bool(decompress.decompress(data, 1))
            data = decompress.unconsumed_tail
        if decompress.unused_data or (decompress.eof and data):
            extra = True
    if left:
        return None
    if not decompress.eof:
        extra = True
    out.append(compress.flush())
    return b"".join(out), extra


def _png_icc(payload: bytes) -> bool:
    """Whether an iCCP chunk's payload (name, method, zlib data) holds a profile."""
    name_end = payload.find(b"\x00", 0, 80)
    if name_end < 1 or name_end + 2 > len(payload) or payload[name_end + 1] != 0:
        return False
    try:
        decompress = zlib.decompressobj()
        profile = decompress.decompress(payload[name_end + 2 :], _MAX_ICC + 1)
    except zlib.error:
        return False
    return decompress.eof and _icc_ok(profile)


def _png_palette_used(data: bytes) -> set[int] | None:
    """The palette entries a palette PNG's pixels use, with Pillow, or None."""
    try:
        from PIL import Image, ImageSequence
    except ImportError:
        return None
    used: set[int] = set()
    try:
        with Image.open(io.BytesIO(data)) as image:
            for frames, frame in enumerate(ImageSequence.Iterator(image), 1):
                if frames > _MAX_FRAMES or frame.mode != "P":
                    return None
                used.update(i for i, n in enumerate(frame.histogram()) if n)
    except Exception:  # noqa: BLE001 - not readable here: not walked
        return None
    return used


def _png(data: bytes) -> tuple[bytes, list[str]] | None:
    out = bytearray(_PNG)
    removed: dict[str, None] = {}  # in the order found
    orientation: int | None = None
    first_idat: int | None = None
    header: _PngHeader | None = None
    seen: set[bytes] = set()
    animated = False  # an acTL before the first IDAT
    frames = 0
    sequence = 0  # fcTL and fdAT are numbered again in the order written
    frame_size: int | None = None  # of the last fcTL, for its fdAT
    group: list[bytes] = []  # the IDAT or fdAT payloads being read
    group_kind: bytes | None = None
    idat_done = False
    plte_at: int | None = None
    trns_at: int | None = None
    background: int | None = None
    parts = _Parts()
    view = memoryview(data)

    def flush() -> bool:
        nonlocal group_kind, sequence, idat_done
        if group_kind is None:
            return True
        size = header.raw_size(header.width, header.height) if group_kind == b"IDAT" else frame_size
        if size is None:
            return False
        pixels = _png_pixels(group, size)
        if pixels is None:
            return False
        stream, extra = pixels
        if extra:
            removed.setdefault(OTHER)
        if group_kind == b"IDAT":
            out.extend(_png_chunk(b"IDAT", stream))
        else:
            out.extend(_png_chunk(b"fdAT", struct.pack(">I", sequence) + stream))
            sequence += 1
        if group_kind == b"IDAT":
            idat_done = True
        group.clear()
        group_kind = None
        return True

    i = len(_PNG)
    while True:
        parts.take()
        if i + 12 > len(data):
            return None
        length, kind = struct.unpack_from(">I4s", data, i)
        end = i + 12 + length
        if end > len(data):
            return None
        payload = data[i + 8 : end - 4]
        if group_kind is not None and kind != group_kind:
            if not flush():
                return None
        if header is None and kind != b"IHDR":
            return None
        if kind not in _PNG_REPEATS and kind in seen and kind in _PNG_KEEP:
            if kind[:1].isupper():
                return None  # a second IHDR, PLTE or IEND: not walked, saved again
            removed.setdefault(OTHER)  # a decoder reads the first only
        elif kind == b"IHDR":
            try:
                header = _PngHeader(payload)
            except ValueError:
                return None
            out += view[i:end]
        elif kind == b"IDAT":
            if idat_done:
                return None  # image data in two runs: not a PNG a decoder reads
            if first_idat is None:
                first_idat = len(out)
            group.append(payload)
            group_kind = b"IDAT"
        elif kind == b"PLTE" and header.colour != 3:
            removed.setdefault(OTHER)  # a suggestion for a screen with few colours
        elif kind == b"PLTE":
            if not length or length % 3 or length > 768:
                return None
            plte_at = len(out)
            out += view[i:end]
        elif kind == b"iCCP":
            # The profile's name is free text: a neutral one in its place.
            if not _png_icc(payload):
                removed.setdefault(OTHER)
            else:
                name_end = payload.find(b"\x00")
                out += _png_chunk(kind, b"ICC profile" + payload[name_end:])
        elif kind == b"acTL":
            if first_idat is not None or length != 8:
                removed.setdefault(OTHER)  # after the image: not an animation
            else:
                animated = True
                frames = struct.unpack(">I", payload[:4])[0]
                out += view[i:end]
        elif kind == b"fcTL":
            if not animated or length != 26:
                removed.setdefault(OTHER)
            else:
                width, height, x, y = struct.unpack_from(">IIII", payload, 4)
                if (
                    not width
                    or not height
                    or x + width > header.width
                    or y + height > header.height
                ):
                    return None
                frame_size = header.raw_size(width, height)
                out += _png_chunk(kind, struct.pack(">I", sequence) + payload[4:])
                sequence += 1
                frames -= 1
        elif kind == b"fdAT":
            if not animated or frame_size is None or length < 4:
                removed.setdefault(OTHER)
            else:
                group.append(payload[4:])
                group_kind = b"fdAT"
        elif kind == b"hIST":
            removed.setdefault(OTHER)  # how often each colour is used: never shown
        elif kind in _PNG_KEEP and (_PNG_KEEP[kind] is None or length <= _PNG_KEEP[kind]):
            if kind == b"tRNS" and header.colour == 3:
                trns_at = len(out)
            if kind == b"bKGD" and header.colour == 3 and length == 1:
                background = payload[0]
            out += view[i:end]
        elif kind[:1].isupper():
            return None  # a critical chunk not known here: not walked, saved again
        else:
            if kind == b"eXIf":
                orientation = orientation or _tiff_orientation(payload)
            removed.setdefault(_PNG_NAMES.get(kind, OTHER))
        if kind in _PNG_KEEP:
            seen.add(kind)
        i = end
        if kind == b"IEND":
            if i < len(data):
                removed.setdefault(TRAILING)
            break
    if first_idat is None or (header.colour == 3 and plte_at is None):
        return None
    if animated and frames:
        return None  # acTL counts other frames than the file has
    if plte_at is not None:
        used = _png_palette_used(bytes(out))
        if used is None:
            return None
        if background is not None:
            used.add(background)
        (plte_length,) = struct.unpack_from(">I", out, plte_at)
        palette = bytearray(out[plte_at + 8 : plte_at + 8 + plte_length])
        for entry in range(len(palette) // 3):
            if entry not in used:
                palette[entry * 3 : entry * 3 + 3] = b"\x00\x00\x00"
        out[plte_at : plte_at + 12 + plte_length] = _png_chunk(b"PLTE", bytes(palette))
        if trns_at is not None:
            (trns_length,) = struct.unpack_from(">I", out, trns_at)
            alpha = bytearray(out[trns_at + 8 : trns_at + 8 + trns_length])
            for entry in range(len(alpha)):
                if entry not in used:
                    alpha[entry] = 0
            out[trns_at : trns_at + 12 + trns_length] = _png_chunk(b"tRNS", bytes(alpha))
    if orientation and orientation != 1:
        # The orientation alone, before the image data, where readers look for it.
        exif = _png_chunk(b"eXIf", _orientation_exif(orientation))
        out[first_idat:first_idat] = exif
    return bytes(out), list(removed)


# --- WebP -----------------------------------------------------------------

_WEBP_KEEP = frozenset({b"VP8 ", b"VP8L", b"VP8X", b"ALPH", b"ANIM", b"ANMF", b"ICCP"})
_ANMF_HEADER = 16
_VP8X_EXIF, _VP8X_XMP, _VP8X_ALPHA = 0x08, 0x04, 0x10
_VP8X_SIZE = 10


def _riff_chunks(data: bytes, start: int, end: int) -> list[tuple[bytes, bytes]] | None:
    """The (fourcc, payload) chunks between ``start`` and ``end``."""
    chunks = []
    parts = _Parts()
    i = start
    while i < end:
        parts.take()
        if i + 8 > end:
            return None
        kind, size = struct.unpack_from("<4sI", data, i)
        if i + 8 + size > end:
            return None
        chunks.append((kind, data[i + 8 : i + 8 + size]))
        i += 8 + size + (size & 1)
    return chunks


def _riff_chunk(kind: bytes, payload: bytes) -> bytes:
    return kind + struct.pack("<I", len(payload)) + payload + (b"\x00" if len(payload) & 1 else b"")


def _webp_vp8x(chunks: list[tuple[bytes, bytes]]) -> bytes | None:
    """A VP8X chunk for a simple WebP (one VP8 or VP8L image), or None."""
    images = [(kind, payload) for kind, payload in chunks if kind in _WEBP_KEEP]
    if len(images) != 1 or images[0][0] not in (b"VP8 ", b"VP8L"):
        return None
    kind, image = images[0]
    flags = 0
    if kind == b"VP8L":  # signature, then 14 bits each of width-1 and height-1, alpha
        if len(image) < 5 or image[0] != 0x2F:
            return None
        (bits,) = struct.unpack_from("<I", image, 1)
        width, height = (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
        flags = _VP8X_ALPHA if bits & (1 << 28) else 0
    else:  # a key frame: frame tag, start code, 14-bit width and height
        if len(image) < 10 or image[3:6] != b"\x9d\x01\x2a":
            return None
        width = struct.unpack_from("<H", image, 6)[0] & 0x3FFF
        height = struct.unpack_from("<H", image, 8)[0] & 0x3FFF
    if not width or not height:
        return None
    size = (width - 1).to_bytes(3, "little") + (height - 1).to_bytes(3, "little")
    return _riff_chunk(b"VP8X", bytes([flags, 0, 0, 0]) + size)


_VP8X_ICC, _VP8X_ANIMATION = 0x20, 0x02
_WEBP_IMAGES = frozenset({b"VP8 ", b"VP8L"})


def _webp_image(chunks: list[tuple[bytes, bytes]], removed: list[str]) -> list[bytes] | None:
    """A picture's chunks: its first image, with an ALPH before it if it is lossy.

    Decoders show the first image only, and an ALPH only with a lossy one; the
    rest is reported in ``removed``. None if there is no image.
    """
    alpha: bytes | None = None
    image: tuple[bytes, bytes] | None = None
    for kind, payload in chunks:
        if image is None and kind == b"ALPH" and alpha is None:
            alpha = payload
        elif image is None and kind in _WEBP_IMAGES:
            image = (kind, payload)
        else:
            removed.append(OTHER)
    if image is None:
        return None
    kept = [_riff_chunk(*image)]
    if alpha is not None:
        if image[0] == b"VP8 ":
            kept.insert(0, _riff_chunk(b"ALPH", alpha))
        else:
            removed.append(OTHER)
    return kept


def _webp(data: bytes) -> tuple[bytes, list[str]] | None:
    if len(data) < 12 or data[8:12] != b"WEBP":
        return None
    (size,) = struct.unpack_from("<I", data, 4)
    riff_end = 8 + size
    if riff_end > len(data) or size < 4:
        return None
    chunks = _riff_chunks(data, 12, riff_end)
    if chunks is None:
        return None
    removed = [TRAILING] if len(data) > riff_end else []
    orientation: int | None = None
    vp8x: bytes | None = None
    if chunks and chunks[0][0] == b"VP8X":
        if len(chunks[0][1]) != _VP8X_SIZE:
            return None
        vp8x = chunks[0][1]
        chunks = chunks[1:]
    flags = vp8x[0] if vp8x else 0
    animated = bool(flags & _VP8X_ANIMATION)
    icc: bytes | None = None
    anim: bytes | None = None
    frames: list[bytes] = []
    still: list[tuple[bytes, bytes]] = []
    for kind, payload in chunks:
        if kind not in _WEBP_KEEP:
            if kind == b"EXIF":
                orientation = orientation or _tiff_orientation(payload)
            removed.append({b"EXIF": EXIF, b"XMP ": XMP}.get(kind, OTHER))
        elif kind == b"ICCP" and flags & _VP8X_ICC and icc is None and _icc_ok(payload):
            icc = payload
        elif kind == b"ANIM" and animated and anim is None and len(payload) == 6:
            anim = payload
        elif kind == b"ANMF" and animated:
            if len(payload) < _ANMF_HEADER:
                return None
            frame = _riff_chunks(payload, _ANMF_HEADER, len(payload))
            if frame is None:
                return None
            parts = _webp_image(frame, removed)
            if parts is None:
                return None
            frames.append(_riff_chunk(kind, payload[:_ANMF_HEADER] + b"".join(parts)))
        elif kind in (b"VP8 ", b"VP8L", b"ALPH") and not animated:
            still.append((kind, payload))
        else:
            removed.append(OTHER)  # a part this picture's header does not call for
    if vp8x is None and any(kind == b"ALPH" for kind, _ in still):
        # Alpha needs the extended header: a simple WebP shows its image alone.
        still = [(kind, payload) for kind, payload in still if kind != b"ALPH"]
        removed.append(OTHER)
    if animated:
        if anim is None or not frames:
            return None
        kept = [_riff_chunk(b"ANIM", anim), *frames]
    else:
        image = _webp_image(still, removed)
        if image is None:
            return None
        kept = image
    if icc is not None:
        kept.insert(0, _riff_chunk(b"ICCP", icc))
    if vp8x is not None:
        new_flags = flags & ~(_VP8X_EXIF | _VP8X_XMP)
        if icc is None:
            new_flags &= ~_VP8X_ICC
        kept.insert(0, _riff_chunk(b"VP8X", bytes([new_flags]) + vp8x[1:]))
    if orientation and orientation != 1:
        # The orientation alone, flagged in VP8X (added for a simple WebP).
        if vp8x is None:
            header = _webp_vp8x([next(c for c in still if c[0] in _WEBP_IMAGES)])
            if header is None:
                return None
            kept.insert(0, header)
        kept[0] = kept[0][:8] + bytes([kept[0][8] | _VP8X_EXIF]) + kept[0][9:]
        kept.append(_riff_chunk(b"EXIF", _orientation_exif(orientation)))
    body = b"WEBP" + b"".join(kept)
    return b"RIFF" + struct.pack("<I", len(body)) + body, list(dict.fromkeys(removed))


# --- GIF ------------------------------------------------------------------
#
# A GIF is rebuilt, not copied: each part the picture needs is written again
# from the values read out of it, and each frame's pixels are decoded and
# encoded again (with Pillow), so no byte of the original file reaches the
# output as it was. Colour-table entries that no pixel, background or
# transparency uses are written as zero.

_GIF_LOOPING = (b"NETSCAPE2.0", b"ANIMEXTS1.0")


def _sub_blocks(data: bytes, i: int) -> tuple[list[bytes], int]:
    """The GIF data sub-blocks starting at ``i`` and the index after them."""
    blocks = []
    while True:
        size = data[i]
        if i + 1 + size > len(data):
            raise IndexError
        if size == 0:
            return blocks, i + 1
        blocks.append(data[i + 1 : i + 1 + size])
        i += 1 + size


def _gif_table(data: bytes, i: int, packed: int) -> tuple[bytearray | None, int]:
    """The colour table a packed field announces at ``i``, and the index after it."""
    if not packed & 0x80:
        return None, i
    size = 3 << ((packed & 0x07) + 1)
    if i + size > len(data):
        raise IndexError
    return bytearray(data[i : i + size]), i + size


class _GifFrame:
    def __init__(self, control, left, top, width, height, interlaced, table, lzw):
        self.control = control  # (disposal and transparency flags, delay, index) or None
        self.left, self.top, self.width, self.height = left, top, width, height
        self.interlaced, self.table, self.lzw = interlaced, table, lzw
        self.used: set[int] = set()


def _gif_indices(frame: _GifFrame, image_module):
    """A frame's colour indices as an "L" image, decoded by Pillow from a one-frame GIF."""
    w, h = frame.width, frame.height
    lone = (
        b"GIF89a" + struct.pack("<HHBBB", w, h, 0, 0, 0)  # no colour table: read as indices
        + b"\x2c" + struct.pack("<HHHHB", 0, 0, w, h, 0x40 if frame.interlaced else 0)
        + frame.lzw + b"\x3b"
    )  # fmt: skip
    with image_module.open(io.BytesIO(lone)) as image:
        if image.mode != "L" or image.size != (w, h):
            raise ValueError("unexpected GIF frame")
        image.load()
        return image.copy()


def _gif_lzw(indices, gif_module) -> bytes:
    """The LZW minimum code size and image sub-blocks Pillow writes for the indices."""
    written = b"".join(gif_module.getdata(indices))
    if written[:1] != b"\x2c" or written[9] & 0x80:
        raise ValueError("unexpected GIF encoder output")
    return written[10:]


def _gif(data: bytes) -> tuple[bytes, list[str]] | None:
    if len(data) < 13 or data[:6] not in (b"GIF87a", b"GIF89a"):
        return None
    try:
        from PIL import GifImagePlugin, Image
    except ImportError:
        return None
    removed: list[str] = []
    frames: list[_GifFrame] = []
    loop: int | None = None
    control = None
    try:
        width, height, screen, background, _ = struct.unpack_from("<HHBBB", data, 6)
        palette, i = _gif_table(data, 13, screen)
        while True:
            if i == len(data) and frames:
                break  # no trailer: the frames before the end are kept
            block = data[i]
            if block == 0x3B:  # trailer
                if i + 1 < len(data):
                    removed.append(TRAILING)
                break
            if block == 0x2C:  # image descriptor
                left, top, w, h, packed = struct.unpack_from("<HHHHB", data, i + 1)
                table, i = _gif_table(data, i + 10, packed)
                start = i  # the LZW minimum code size, then the image sub-blocks
                _, i = _sub_blocks(data, i + 1)
                frames.append(
                    _GifFrame(control, left, top, w, h, packed & 0x40, table, data[start:i])
                )
                control = None
                if len(frames) > _MAX_FRAMES:
                    logger.info("A GIF with too many frames to clean")
                    return None
            elif block == 0x21:  # extension
                label = data[i + 1]
                blocks, i = _sub_blocks(data, i + 2)
                if label == 0xF9 and blocks and len(blocks[0]) == 4:
                    # Disposal, transparency flag, delay and transparent index.
                    packed, delay, index = struct.unpack("<BHB", blocks[0])
                    control = (packed & 0x1D, delay, index if packed & 0x01 else 0)
                    if len(blocks) > 1 or packed & ~0x1D:
                        removed.append(OTHER)
                elif (
                    label == 0xFF
                    and blocks
                    and blocks[0] in _GIF_LOOPING
                    and loop is None
                    and len(blocks) > 1
                    and len(blocks[1]) == 3
                    and blocks[1][0] == 1
                ):
                    (loop,) = struct.unpack_from("<H", blocks[1], 1)
                    if len(blocks) > 2:
                        removed.append(OTHER)
                elif label == 0xF9:
                    return None  # a graphic control not read here
                else:
                    removed.append({0xFE: COMMENT}.get(label, OTHER))
            else:
                return None
    except (IndexError, struct.error):
        return None
    if not frames:
        return None
    if any(f.width * f.height > _MAX_IMAGE_PIXELS for f in frames) or (
        sum(f.width * f.height for f in frames) > _MAX_DECODED_PIXELS
    ):
        logger.info("A GIF too large to clean")
        return None

    global_used: set[int] = {background}
    lzw: list[bytes] = []
    try:
        for frame in frames:
            indices = _gif_indices(frame, Image)
            used = {n for n, count in enumerate(indices.histogram()) if count}
            if frame.control and frame.control[0] & 0x01:
                used.add(frame.control[2])
            if frame.table is None:
                global_used |= used
            frame.used = used
            lzw.append(_gif_lzw(indices, GifImagePlugin))
    except Exception:  # noqa: BLE001 - not readable here: the caller decides
        return None

    def zeroed(table: bytearray, used) -> bytes:
        kept = bytearray(len(table))
        for n in used:
            kept[3 * n : 3 * n + 3] = table[3 * n : 3 * n + 3]
        if kept != table:
            removed.append(OTHER)
        return bytes(kept)

    out = [
        b"GIF89a",
        struct.pack("<HHBBB", width, height, screen, background if palette is not None else 0, 0),
    ]
    if palette is not None:
        out.append(zeroed(palette, global_used))
    if loop is not None:
        out.append(b"\x21\xff\x0bNETSCAPE2.0\x03\x01" + struct.pack("<H", loop) + b"\x00")
    for frame, image_data in zip(frames, lzw):
        if frame.control is not None:
            out.append(b"\x21\xf9\x04" + struct.pack("<BHB", *frame.control) + b"\x00")
        # The local table's flag and size; not interlaced, as Pillow writes the pixels.
        packed = 0
        if frame.table is not None:
            packed = 0x80 | ((len(frame.table) // 3).bit_length() - 2)
        place = struct.pack("<HHHH", frame.left, frame.top, frame.width, frame.height)
        out.append(b"\x2c" + place + bytes([packed]))
        if frame.table is not None:
            out.append(zeroed(frame.table, frame.used))
        out.append(image_data)
    out.append(b"\x3b")
    return b"".join(out), removed


# --- Re-saving with Pillow --------------------------------------------------

#: TIFF compressions written back as they were; any other is written as LZW.
_TIFF_COMPRESSIONS = frozenset(
    {"raw", "tiff_lzw", "tiff_adobe_deflate", "tiff_deflate", "packbits", "group3", "group4"}
)


def _decoded_bytes(image) -> int:
    """The bytes Pillow holds for ``image``'s pixels once decoded."""
    mode = image.mode
    per_pixel = 1 if mode in ("1", "L", "P") else 2 if mode.startswith("I;16") else 4
    return image.size[0] * image.size[1] * per_pixel


def _resave(data: bytes, tiff: bool) -> tuple[bytes, list[str]] | None:
    """The image saved again by Pillow without its tags, or None."""
    try:
        from PIL import Image, ImageOps, ImageSequence, TiffImagePlugin
    except ImportError:
        return None
    try:
        with Image.open(io.BytesIO(data)) as image:
            frames, pixels = 0, 0
            for frame in ImageSequence.Iterator(image):
                frames += 1
                size = frame.size[0] * frame.size[1]
                pixels += size
                if (
                    frames > _MAX_FRAMES
                    or size > _MAX_IMAGE_PIXELS
                    or pixels > _MAX_DECODED_PIXELS
                    or _decoded_bytes(frame) > _MAX_RESAVE_BYTES
                ):
                    logger.info("An image too large to clean is sent as it is")
                    return None
            image.seek(0)
            out = io.BytesIO()
            if tiff:
                # One page at a time: memory holds one decoded page, not all.
                with TiffImagePlugin.AppendingTiffWriter(out, new=True) as writer:
                    for frame in ImageSequence.Iterator(image):
                        compression = frame.info.get("compression", "raw")
                        if compression not in _TIFF_COMPRESSIONS:
                            compression = "tiff_lzw"
                        options = {"compression": compression}
                        for key in ("dpi", "icc_profile"):
                            if frame.info.get(key):
                                options[key] = frame.info[key]
                        if "icc_profile" in options and not _icc_ok(options["icc_profile"]):
                            del options["icc_profile"]
                        # Turned upright here, so the page needs no orientation tag.
                        # A new image without the file's tags: the page and this.
                        page = ImageOps.exif_transpose(frame)
                        page.info = {}  # Pillow writes some info entries back
                        page.save(writer, format="TIFF", **options)
                        writer.newFrame()
                return out.getvalue(), [TIFF_TAGS]
            if frames > 1:
                return None  # an animation the walk could not follow: not re-encoded here
            options = {
                key: image.info[key]
                for key in ("icc_profile", "transparency")
                if image.info.get(key) is not None
            }
            if "icc_profile" in options and not _icc_ok(options["icc_profile"]):
                del options["icc_profile"]
            if image.format == "JPEG":
                options["quality"] = 95
            image_format = image.format
            # A new image without the file's tags, upright; the decoded file is
            # let go before saving, so two copies of the pixels at most.
            upright = ImageOps.exif_transpose(image)
            image.close()
            upright.info = {}  # Pillow writes a JPEG's comment back from it
            upright.save(out, format=image_format, **options)
            return out.getvalue(), [OTHER]
    except Exception:  # noqa: BLE001 - not readable here: the caller decides
        return None


def strip_image_metadata(data: bytes, *, strict: bool = False) -> tuple[bytes, tuple[str, ...]]:
    """The image without the text it carries besides its pixels.

    Returns the cleaned bytes and the names of what was removed (``"EXIF"``,
    ``"XMP"``, ``"IPTC"``, ``"comment"``, ``"PNG text"``, ``"TIFF tags"``,
    ``"data after the image"``, ``"other metadata"``), each once. A file that is
    not a PNG, JPEG, WebP, GIF, TIFF or BMP comes back unchanged with nothing
    removed. One of those that cannot be cleaned comes back unchanged too, or,
    with ``strict``, raises ``UnreadableImageError``.
    """
    try:
        if data.startswith(_SOI):
            result = _jpeg(data)
        elif data.startswith(_PNG):
            result = _png(data)
        elif data.startswith(b"RIFF") and data[8:12] == b"WEBP":
            result = _webp(data)
        elif data.startswith((b"GIF87a", b"GIF89a")):
            result = _gif(data)
        elif data.startswith(b"BM"):
            # BMP: a V5 header can embed a profile, and bytes can sit between the
            # headers and the pixels or after them. Saved again, it holds pixels only.
            result = _resave(data, tiff=False)
        elif data.startswith((b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")):
            result = _resave(data, tiff=True)
            if result is None:
                if strict:
                    raise UnreadableImageError(
                        "the TIFF image could not be read to remove its metadata"
                    )
                logger.warning("A TIFF image is sent with its metadata: it could not be cleaned")
                return data, ()
        else:
            return data, ()
    except _TooManyPartsError:
        # Not saved again either: Pillow would read the same parts.
        if strict:
            raise UnreadableImageError("the image has too many parts to be cleaned") from None
        logger.warning("An image is sent with its metadata: it has too many parts to clean")
        return data, ()
    if result is None and not data.startswith(b"GIF"):
        # A GIF is rebuilt by Pillow or not at all (see the GIF part above).
        result = _resave(data, tiff=False)
    if result is None:
        if strict:
            raise UnreadableImageError("the image could not be read to remove its metadata")
        logger.warning("An image is sent with its metadata: it could not be cleaned")
        return data, ()
    cleaned, removed = result
    names = tuple(dict.fromkeys(removed))
    if names:
        logger.debug("Removed from an image before it is sent: %s", ", ".join(names))
    return cleaned, names
