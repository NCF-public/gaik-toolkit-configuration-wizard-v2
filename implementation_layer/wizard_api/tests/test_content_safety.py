"""Uploads pass a content classifier before they are stored (content_safety).

The classifier here is a small local HTTP server that answers as Azure AI
Content Safety does; a text that holds the marker word gets the severity the
test asks for, an image gets the severity set for images. No real service and
no real objectionable content is used: the marker is an ordinary word.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from helpers import requires_postgres
from test_input_content import _case_upload, _poc_session, _zip
from wizard_api import ops_metrics
from wizard_api.services import content_safety

MARKER = "zebracrossing"


class FakeService:
    """Answers text:analyze and image:analyze; records what it was sent."""

    def __init__(self) -> None:
        self.text_severity = 0
        self.image_severity = 0
        self.texts: list[str] = []
        self.images: list[bytes] = []
        self.keys: list[str] = []
        #: "ok", "empty" (an answer that grades nothing), "busy_once" (one 429
        #: first) or "status:<code>" (every request answered with that code).
        self.answer = "ok"
        #: The category the severity is given in.
        self.category = "Violence"
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # quiet
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if outer.answer.startswith("status:"):
                    self.send_response(int(outer.answer.split(":", 1)[1]))
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if outer.answer == "busy_once":
                    outer.answer = "ok"
                    self.send_response(429)
                    self.send_header("Retry-After", "0")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                outer.keys.append(self.headers.get("Ocp-Apim-Subscription-Key", ""))
                if "/contentsafety/text:analyze" in self.path:
                    outer.texts.append(body["text"])
                    severity = outer.text_severity if MARKER in body["text"] else 0
                elif "/contentsafety/image:analyze" in self.path:
                    outer.images.append(base64.b64decode(body["image"]["content"]))
                    severity = outer.image_severity
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                answer = {
                    "categoriesAnalysis": [
                        {"category": c, "severity": severity if c == outer.category else 0}
                        for c in content_safety.CATEGORIES
                    ]
                }
                if outer.answer == "empty":
                    answer = {"categoriesAnalysis": []}
                data = json.dumps(answer).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()


@pytest.fixture
def service(monkeypatch):
    fake = FakeService()
    monkeypatch.setenv("WIZARD_CONTENT_SAFETY_ENDPOINT", fake.url)
    monkeypatch.setenv("WIZARD_CONTENT_SAFETY_KEY", "test-key")
    monkeypatch.delenv("WIZARD_CONTENT_SAFETY", raising=False)
    monkeypatch.delenv("WIZARD_CONTENT_SAFETY_BLOCK_AT", raising=False)
    for category in content_safety.CATEGORIES:
        monkeypatch.delenv(f"WIZARD_CONTENT_SAFETY_BLOCK_AT_{category.upper()}", raising=False)
    yield fake
    fake.close()


def _free_url() -> str:
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return f"http://127.0.0.1:{s.getsockname()[1]}"


def _png(width: int, height: int) -> bytes:
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (width, height), (200, 120, 40)).save(out, format="PNG")
    return out.getvalue()


def _check(kind: str, data: bytes) -> None:
    asyncio.run(content_safety.check_upload(kind, data))


#: What Word and Excel write: XML parts by extension, relationships by their own type.
TYPES = (
    b'<?xml version="1.0"?>'
    b'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    b'<Default Extension="rels" '
    b'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    b'<Default Extension="xml" ContentType="application/xml"/>'
    b"%s</Types>"
)


def _types(overrides: bytes = b"") -> bytes:
    return TYPES % overrides


# ---------------------------------------------------------------- settings


def test_the_check_is_required_when_an_endpoint_is_named_and_off_otherwise(monkeypatch):
    monkeypatch.delenv("WIZARD_CONTENT_SAFETY", raising=False)
    monkeypatch.delenv("WIZARD_CONTENT_SAFETY_ENDPOINT", raising=False)
    assert content_safety.mode() == "off"
    monkeypatch.setenv("WIZARD_CONTENT_SAFETY_ENDPOINT", "https://cs.example.org")
    assert content_safety.mode() == "required"
    monkeypatch.setenv("WIZARD_CONTENT_SAFETY", "off")
    assert content_safety.mode() == "off"
    monkeypatch.setenv("WIZARD_CONTENT_SAFETY", "yes please")
    assert content_safety.mode() == "required"


@pytest.mark.parametrize(
    ("raw", "level"), [("", 4), ("2", 2), ("6", 6), ("0", 4), ("five", 4), ("8", 4)]
)
def test_the_block_level_is_one_of_the_scale_and_medium_by_default(monkeypatch, raw, level):
    monkeypatch.setenv("WIZARD_CONTENT_SAFETY_BLOCK_AT", raw)
    assert content_safety.block_at() == level


def test_a_category_level_overrides_the_common_one(monkeypatch):
    monkeypatch.setenv("WIZARD_CONTENT_SAFETY_BLOCK_AT", "2")
    monkeypatch.setenv("WIZARD_CONTENT_SAFETY_BLOCK_AT_VIOLENCE", "6")
    monkeypatch.setenv("WIZARD_CONTENT_SAFETY_BLOCK_AT_HATE", "five")
    assert content_safety.thresholds() == {"Hate": 2, "Sexual": 2, "Violence": 6, "SelfHarm": 2}
    monkeypatch.delenv("WIZARD_CONTENT_SAFETY_BLOCK_AT")
    assert content_safety.block_at("Hate") == 4


def test_each_category_is_refused_at_its_own_level(service, monkeypatch):
    monkeypatch.setenv("WIZARD_CONTENT_SAFETY_BLOCK_AT_VIOLENCE", "6")
    service.text_severity = 4
    _check("txt", f"incident report {MARKER}\n".encode())
    service.category = "Hate"
    with pytest.raises(content_safety.RefusedContentError) as raised:
        _check("txt", f"incident report {MARKER}\n".encode())
    assert (raised.value.category, raised.value.severity, raised.value.threshold) == ("Hate", 4, 4)


def test_the_check_off_contacts_nothing(monkeypatch):
    monkeypatch.setenv("WIZARD_CONTENT_SAFETY", "off")
    monkeypatch.setenv("WIZARD_CONTENT_SAFETY_ENDPOINT", _free_url())
    _check("txt", f"{MARKER}\n".encode())  # would fail if it tried to connect


def test_the_refusal_messages_keep_the_words_the_web_app_reads():
    # lib/case-error.ts words a refusal by these phrases (case-error.test.ts).
    assert "terms of use" in content_safety.REFUSED_MESSAGE
    assert "too large" in content_safety.TOO_LARGE_MESSAGE
    assert "too complex" in content_safety.UNCHECKABLE_MESSAGE
    for message in (
        content_safety.REFUSED_MESSAGE,
        content_safety.TOO_LARGE_MESSAGE,
        content_safety.UNCHECKABLE_MESSAGE,
    ):
        assert not any(c.lower() in message.lower() for c in content_safety.CATEGORIES)


# ---------------------------------------------------------------- text


def test_an_allowed_text_passes_and_the_key_is_sent(service):
    _check("txt", b"Opening hours are nine to five.\n")
    assert service.texts == ["Opening hours are nine to five."]
    assert service.keys == ["test-key"]


def test_a_text_graded_at_the_block_level_is_refused_without_naming_the_category(service):
    service.text_severity = 4
    with pytest.raises(content_safety.RefusedContentError) as raised:
        _check("md", f"# Notes\n{MARKER}\n".encode())
    assert raised.value.category == "Violence" and raised.value.severity == 4
    assert str(raised.value) == content_safety.REFUSED_MESSAGE


def test_a_text_below_the_block_level_passes_and_a_lower_level_refuses_it(service, monkeypatch):
    service.text_severity = 2
    _check("txt", MARKER.encode())
    monkeypatch.setenv("WIZARD_CONTENT_SAFETY_BLOCK_AT", "2")
    with pytest.raises(content_safety.RefusedContentError):
        _check("txt", MARKER.encode())


def test_a_long_text_is_sent_in_pieces_and_a_late_piece_is_found(service):
    service.text_severity = 6
    text = ("word " * 9_000) + MARKER + (" tail" * 100)
    with pytest.raises(content_safety.RefusedContentError):
        _check("txt", text.encode())
    assert len(service.texts) >= 5
    assert all(len(p) <= content_safety.TEXT_PIECE_CHARS for p in service.texts)
    # The pieces go side by side, so they arrive in any order.
    sent = content_safety.pieces(" ".join(text.split()))
    assert sorted(service.texts) == sorted(sent)
    assert "".join(sent).replace(" ", "") == text.replace(" ", "")


def test_more_text_than_can_be_checked_is_refused_before_any_request(service):
    data = ("a" * (content_safety.MAX_TEXT_CHARS + 1)).encode()
    with pytest.raises(content_safety.RefusedContentError) as raised:
        _check("txt", data)
    assert str(raised.value) == content_safety.TOO_LARGE_MESSAGE
    assert service.texts == []


def test_the_text_of_a_docx_and_an_xlsx_is_read_and_checked(service):
    service.text_severity = 4
    word = (
        b'<w:document xmlns:w="w"><w:body><w:p><w:r><w:t>%s</w:t></w:r></w:p></w:body></w:document>'
    )
    docx = _zip({"[Content_Types].xml": _types(), "word/document.xml": word % MARKER.encode()})
    xlsx = _zip(
        {
            "[Content_Types].xml": _types(),
            "xl/sharedStrings.xml": b"<sst><si><t>%s</t></si></sst>" % MARKER.encode(),
        }
    )
    for kind, data in (("docx", docx), ("xlsx", xlsx)):
        with pytest.raises(content_safety.RefusedContentError):
            _check(kind, data)


def test_the_text_of_a_pdf_is_read_and_checked(service):
    pymupdf = pytest.importorskip("pymupdf")
    service.text_severity = 4
    pdf = pymupdf.open()
    pdf.new_page().insert_text((72, 72), f"Report {MARKER}")
    data = pdf.tobytes()
    with pytest.raises(content_safety.RefusedContentError):
        _check("pdf", data)
    assert any(MARKER in t for t in service.texts)


def test_a_document_with_no_readable_text_is_not_sent(service):
    _check("txt", b"   \n")
    _check("docx", _zip({"[Content_Types].xml": _types()}))
    assert service.texts == []


# ---------------------------------------------------------------- images


def test_an_image_is_sent_and_one_graded_high_is_refused(service):
    _check("png", _png(300, 200))
    assert len(service.images) == 1
    service.image_severity = 6
    with pytest.raises(content_safety.RefusedContentError):
        _check("png", _png(300, 200))


@pytest.mark.parametrize("size", [(4000, 3000), (20, 30)])
def test_an_image_is_scaled_into_the_services_limits(service, size):
    from PIL import Image

    _check("png", _png(*size))
    with Image.open(io.BytesIO(service.images[0])) as sent:
        assert max(sent.size) <= content_safety.IMAGE_MAX_SIDE
        assert min(sent.size) >= content_safety.IMAGE_MIN_SIDE
    assert len(service.images[0]) <= content_safety.IMAGE_MAX_BYTES


def test_an_image_that_cannot_be_opened_is_refused_as_not_checkable(service):
    with pytest.raises(content_safety.RefusedContentError) as raised:
        _check("png", b"\x89PNG\r\n\x1a\nnot really")
    assert str(raised.value) == content_safety.UNCHECKABLE_MESSAGE
    assert service.images == []


def _gif(frames: int) -> bytes:
    from PIL import Image

    out = io.BytesIO()
    images = [
        Image.new("RGB", (80, 80), ((i * 37) % 256, (i * 91) % 256, (i * 53) % 256))
        for i in range(frames)
    ]
    images[0].save(out, format="GIF", save_all=True, append_images=images[1:], duration=50)
    return out.getvalue()


def test_every_frame_of_an_animation_is_checked_and_too_many_frames_are_refused(service):
    _check("gif", _gif(3))
    assert len(service.images) == 3
    with pytest.raises(content_safety.RefusedContentError) as raised:
        _check("gif", _gif(content_safety.MAX_FRAMES + 1))
    assert str(raised.value) == content_safety.UNCHECKABLE_MESSAGE
    assert len(service.images) == 3


def test_a_narrow_image_is_padded_into_the_limits_not_stretched(service):
    from PIL import Image

    _check("png", _png(20, 4000))
    with Image.open(io.BytesIO(service.images[0])) as sent:
        assert min(sent.size) >= content_safety.IMAGE_MIN_SIDE
        assert max(sent.size) <= content_safety.IMAGE_MAX_SIDE


def test_a_document_that_cannot_be_read_is_refused_not_passed(service):
    with pytest.raises(content_safety.RefusedContentError) as raised:
        _check("xlsx", b"PK not a zip")
    assert str(raised.value) == content_safety.UNCHECKABLE_MESSAGE
    assert service.texts == []


def test_the_text_of_a_part_that_is_not_well_formed_is_still_checked(service):
    service.text_severity = 4
    broken = _zip(
        {"[Content_Types].xml": _types(), "word/document.xml": f"<w:document>{MARKER}".encode()}
    )
    with pytest.raises(content_safety.RefusedContentError) as raised:
        _check("docx", broken)
    assert str(raised.value) == content_safety.REFUSED_MESSAGE


def test_a_pdf_is_refused_when_no_pdf_reader_is_installed(service, monkeypatch):
    import builtins

    real_import = builtins.__import__

    def no_pymupdf(name, *args, **kwargs):
        if name == "pymupdf":
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_pymupdf)
    with pytest.raises(content_safety.RefusedContentError) as raised:
        _check("pdf", b"%PDF-1.7\n%%EOF\n")
    assert str(raised.value) == content_safety.UNCHECKABLE_MESSAGE


def test_words_split_across_runs_reach_the_service_whole(service):
    word = (
        b'<w:document xmlns:w="w"><w:body><w:p><w:r><w:t>zebra</w:t></w:r>'
        b"<w:r><w:t>crossing</w:t></w:r></w:p><w:p><w:r><w:t>next</w:t></w:r></w:p></w:body></w:document>"
    )
    _check("docx", _zip({"[Content_Types].xml": _types(), "word/document.xml": word}))
    assert service.texts == [f"{MARKER} next"]


def test_an_answer_that_grades_nothing_is_no_verdict(service):
    service.answer = "empty"
    with pytest.raises(content_safety.ContentCheckUnavailableError):
        _check("txt", b"plain notes\n")


def test_a_busy_answer_is_asked_again_once(service):
    service.answer = "busy_once"
    _check("txt", b"plain notes\n")
    assert service.texts == ["plain notes"]


def test_a_utf16_text_file_is_read_as_its_characters(service):
    service.text_severity = 4
    for data in (f"notes {MARKER}".encode("utf-16"), f"notes {MARKER}".encode("utf-16-le")):
        with pytest.raises(content_safety.RefusedContentError):
            _check("csv", data)
    assert all("\x00" not in t for t in service.texts)


def test_numbers_and_punctuation_are_not_sent_or_counted(service, monkeypatch):
    monkeypatch.setenv("WIZARD_CONTENT_SAFETY_MAX_CHARS", "10000")
    rows = "\n".join(f"{i},{i * 3.5:.2f},2026-11-{i % 28 + 1:02d}" for i in range(20_000))
    _check("csv", f"id,price,date\n{rows}\n".encode())
    assert service.texts == ["id,price,date"]


def test_the_text_limit_is_a_setting(service, monkeypatch):
    monkeypatch.setenv("WIZARD_CONTENT_SAFETY_MAX_CHARS", "10000")
    with pytest.raises(content_safety.RefusedContentError) as raised:
        _check("txt", ("word " * 3_000).encode())
    assert str(raised.value) == content_safety.TOO_LARGE_MESSAGE
    monkeypatch.setenv("WIZARD_CONTENT_SAFETY_MAX_CHARS", "5")  # below one piece: the default
    assert content_safety.max_text_chars() == content_safety.MAX_TEXT_CHARS


MIXED_XML = f'<w:document xmlns:w="w"><w:t>alpha<w:x/>{MARKER}</w:t></w:document>'.encode()


def test_an_office_part_is_read_wherever_it_sits_and_mixed_content_too(service):
    service.text_severity = 4
    relocated = _zip(
        {
            "[Content_Types].xml": _types(),
            "word/document.xml": b'<w:document xmlns:w="w"/>',
            "custom/main.xml": MIXED_XML,
            "word/styles.xml": b"<w:styles/>",
        }
    )
    with pytest.raises(content_safety.RefusedContentError):
        _check("docx", relocated)


def test_every_office_member_that_looks_like_xml_is_read_whatever_its_type(service):
    service.text_severity = 4
    body = b"<doc><p>%s</p></doc>" % MARKER.encode()
    sheet = (
        b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        b'<sheetData><row><c t="inlineStr"><is><t>%s</t></is></c></row></sheetData>'
        b"</worksheet>" % MARKER.encode()
    )
    # A worksheet that [Content_Types].xml does not declare at all.
    undeclared = _zip(
        {
            "[Content_Types].xml": b'<Types xmlns="t"/>',
            "xl/workbook.xml": b"<workbook/>",
            "xl/worksheets/sheet1.xml": sheet,
        }
    )
    # One declared with a type that is not XML.
    not_xml_type = _zip(
        {
            "[Content_Types].xml": _types(
                b'<Override PartName="/xl/worksheets/sheet1.xml" ContentType="image/png"/>'
            ),
            "xl/worksheets/sheet1.xml": sheet,
        }
    )
    # A part with its own extension, a byte order mark and leading whitespace.
    other_name = _zip(
        {"[Content_Types].xml": _types(), "word/document.bin": b"\xef\xbb\xbf\n " + body}
    )
    # UTF-16, as a package may store a part.
    utf16 = _zip(
        {
            "[Content_Types].xml": _types(),
            "word/document.xml": f"\ufeff<doc><p>{MARKER}</p></doc>".encode("utf-16-le"),
        }
    )
    styles = _zip({"[Content_Types].xml": _types(), "word/styles.xml": body})
    rels = _zip({"[Content_Types].xml": _types(), "_rels/.rels": body})
    for data, kind in (
        (undeclared, "xlsx"),
        (not_xml_type, "xlsx"),
        (other_name, "docx"),
        (utf16, "docx"),
        (styles, "docx"),
        (rels, "docx"),
    ):
        with pytest.raises(content_safety.RefusedContentError) as raised:
            _check(kind, data)
        assert str(raised.value) == content_safety.REFUSED_MESSAGE


def test_office_members_that_do_not_look_like_xml_are_skipped(service):
    docx = _zip(
        {
            "[Content_Types].xml": _types(),
            "word/document.xml": b'<w:document xmlns:w="w"><w:p>plain words</w:p></w:document>',
            "word/media/image1.png": _png(60, 60),
            "word/embeddings/oleObject1.bin": b"\xd0\xcf\x11\xe0 not text <",
            "word/empty.xml": b"",
        }
    )
    _check("docx", docx)
    assert service.texts == ["plain words"]


def test_an_office_member_of_markup_that_is_not_xml_is_read_without_its_tags(service):
    word = b'<w:document xmlns:w="w"><w:p>plain</w:p></w:document>'
    ordinary = _zip(
        {
            "[Content_Types].xml": _types(),
            "word/document.xml": word,
            "word/afchunk.htm": b"<p>Hi<br>there &amp; welcome</p>",
            "xl/drawings/vmlDrawing1.vml": b"<v:textbox><div>Click<br></div></v:textbox>",
        }
    )
    _check("docx", ordinary)
    assert any("Hi there welcome Click" in t for t in service.texts)
    service.text_severity = 4
    marked = _zip(
        {
            "[Content_Types].xml": _types(),
            "word/document.xml": word,
            "word/afchunk.htm": f"<p>{MARKER}<br></p>".encode(),
        }
    )
    with pytest.raises(content_safety.RefusedContentError) as raised:
        _check("docx", marked)
    assert str(raised.value) == content_safety.REFUSED_MESSAGE


def test_an_office_member_after_long_leading_whitespace_is_read(service):
    service.text_severity = 4
    body = b" " * 20_000 + f"<doc><p>{MARKER}</p></doc>".encode()
    docx = _zip({"[Content_Types].xml": _types(), "word/document.xml": body})
    with pytest.raises(content_safety.RefusedContentError) as raised:
        _check("docx", docx)
    assert str(raised.value) == content_safety.REFUSED_MESSAGE


def test_an_office_file_without_readable_content_types_is_not_checkable(service):
    word = b'<w:document xmlns:w="w"><w:p>plain</w:p></w:document>'
    for types in (None, b"<Types"):
        entries = {"word/document.xml": word}
        if types is not None:
            entries["[Content_Types].xml"] = types
        with pytest.raises(content_safety.RefusedContentError) as raised:
            _check("docx", _zip(entries))
        assert str(raised.value) == content_safety.UNCHECKABLE_MESSAGE


def _numeric_sheet(rows: int) -> bytes:
    head = (
        b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
    )
    body = b"".join(
        b'<row r="%d"><c r="A%d"><v>%d</v></c><c r="B%d"><v>%d.25</v></c>'
        b'<c r="C%d"><v>%d</v></c></row>' % (i, i, i, i, i * 3, i, 20260000 + i)
        for i in range(1, rows + 1)
    )
    return head + body + b"</sheetData></worksheet>"


def test_a_large_spreadsheet_of_numbers_is_read_and_passes(service):
    sheet = _numeric_sheet(120_000)
    assert len(sheet) > 8 * 1024 * 1024
    xlsx = _zip(
        {
            "[Content_Types].xml": _types(),
            "xl/workbook.xml": b"<workbook><sheets><sheet name='Data'/></sheets></workbook>",
            "xl/sharedStrings.xml": b"<sst><si><t>Quantity</t></si></sst>",
            "xl/worksheets/sheet1.xml": sheet,
        }
    )
    _check("xlsx", xlsx)
    # The sheet's name is shown to its reader, so it is read too.
    assert service.texts == ["Data Quantity"]


def test_an_office_file_that_decompresses_past_the_read_limit_is_refused(service, monkeypatch):
    monkeypatch.setattr(content_safety, "_MAX_READ_BYTES", 1024 * 1024)
    xlsx = _zip(
        {"[Content_Types].xml": _types(), "xl/worksheets/sheet1.xml": _numeric_sheet(40_000)}
    )
    with pytest.raises(content_safety.RefusedContentError) as raised:
        _check("xlsx", xlsx)
    assert str(raised.value) == content_safety.TOO_LARGE_MESSAGE
    assert service.texts == []


def test_json_is_checked_as_its_decoded_keys_and_values(service):
    service.text_severity = 4
    escaped = "".join(f"\\u{ord(c):04x}" for c in MARKER)
    data = json.dumps({"note": "x"}).replace('"x"', f'"{escaped}"').encode()
    assert MARKER.encode() not in data
    with pytest.raises(content_safety.RefusedContentError):
        _check("json", data)
    key = ('{"' + escaped + '": 1}').encode()
    with pytest.raises(content_safety.RefusedContentError):
        _check("json", key)
    # Not JSON after all: its strings and what is between them are checked.
    _check("json", b'{"note": "plain words", ')
    assert service.texts[-1] == "note plain words"


def test_json_with_a_key_given_twice_is_checked_for_every_value(service):
    service.text_severity = 4
    data = ('{"note": "' + MARKER + '", "note": "plain"}').encode()
    with pytest.raises(content_safety.RefusedContentError):
        _check("json", data)
    nested = ('[{"a": {"b": "' + MARKER + '", "b": "x"}, "a": 1}]').encode()
    with pytest.raises(content_safety.RefusedContentError):
        _check("json", nested)
    twice = b'{"plain": 1, "plain": 2}'
    _check("json", twice)
    assert service.texts[-1] == "plain plain"


def test_markdown_character_references_are_decoded_before_the_check(service):
    service.text_severity = 4
    referenced = "".join(f"&#{ord(c)};" for c in MARKER)
    with pytest.raises(content_safety.RefusedContentError):
        _check("md", f"# Notes\n\n{referenced}\n".encode())
    assert MARKER in service.texts[-1]


def test_every_frame_is_held_to_the_pixel_limit(service, monkeypatch):
    from PIL import Image

    monkeypatch.setattr(content_safety, "MAX_IMAGE_PIXELS", 100 * 100)
    out = io.BytesIO()
    Image.new("RGB", (60, 60)).save(
        out, format="TIFF", save_all=True, append_images=[Image.new("RGB", (200, 200))]
    )
    with pytest.raises(content_safety.RefusedContentError) as raised:
        _check("tiff", out.getvalue())
    assert str(raised.value) == content_safety.UNCHECKABLE_MESSAGE


def test_a_category_given_twice_counts_at_its_highest():
    answer = {
        "categoriesAnalysis": [{"category": c, "severity": 0} for c in content_safety.CATEGORIES]
    }
    answer["categoriesAnalysis"].insert(0, {"category": "Hate", "severity": 6})
    assert content_safety.verdict(answer) == ("Hate", 6)
    with pytest.raises(ValueError):
        content_safety.verdict({"categoriesAnalysis": [{"category": "Hate", "severity": True}]})


# ---------------------------------------------------------------- what is not checked, outages


def test_audio_is_not_sent(service):
    _check("wav", b"RIFF....WAVEfmt ")
    assert service.texts == [] and service.images == []


def test_a_service_that_does_not_answer_refuses_the_upload_with_its_own_words(monkeypatch):
    monkeypatch.setenv("WIZARD_CONTENT_SAFETY_ENDPOINT", _free_url())
    monkeypatch.delenv("WIZARD_CONTENT_SAFETY", raising=False)
    with pytest.raises(content_safety.ContentCheckUnavailableError) as raised:
        _check("txt", b"plain notes\n")
    answer = content_safety.unavailable_answer(raised.value)
    assert answer.status_code == 503
    assert answer.detail["error"] == "content_check_unavailable"
    assert answer.detail["message"] == content_safety.UNAVAILABLE_MESSAGE


@pytest.mark.parametrize("code", [400, 413, 422])
def test_a_request_the_service_turns_down_makes_the_file_not_checkable(service, code):
    service.answer = f"status:{code}"
    with pytest.raises(content_safety.RefusedContentError) as raised:
        _check("txt", b"plain notes\n")
    assert str(raised.value) == content_safety.UNCHECKABLE_MESSAGE
    assert raised.value.category == "uncheckable"


@pytest.mark.parametrize("code", [401, 403, 404, 405, 408, 415, 429, 500, 503])
def test_a_service_key_quota_or_server_error_is_an_outage(service, code):
    service.answer = f"status:{code}"
    with pytest.raises(content_safety.ContentCheckUnavailableError):
        _check("txt", b"plain notes\n")


def test_a_turned_down_request_is_counted_as_not_checkable(service, monkeypatch):
    counted: list[dict] = []
    monkeypatch.setattr(
        ops_metrics.uploads_content_checked, "add", lambda _n, labels: counted.append(labels)
    )
    service.answer = "status:400"
    with pytest.raises(content_safety.RefusedContentError):
        _check("txt", b"plain notes\n")
    service.answer = "status:503"
    with pytest.raises(content_safety.ContentCheckUnavailableError):
        _check("txt", b"plain notes\n")
    assert counted == [{"result": "uncheckable"}, {"result": "unavailable"}]


def test_required_with_no_endpoint_refuses_the_upload(monkeypatch):
    monkeypatch.setenv("WIZARD_CONTENT_SAFETY", "required")
    monkeypatch.delenv("WIZARD_CONTENT_SAFETY_ENDPOINT", raising=False)
    with pytest.raises(content_safety.ContentCheckUnavailableError):
        _check("txt", b"plain notes\n")


def test_the_results_are_primed_and_the_gauge_shows_whether_uploads_are_checked(monkeypatch):
    assert {"result": "refused"} in ops_metrics._PRIMED["uploads_content_checked"]
    monkeypatch.setenv("WIZARD_CONTENT_SAFETY", "off")
    assert list(ops_metrics._content_safety()) == [(0.0, {})]
    monkeypatch.setenv("WIZARD_CONTENT_SAFETY", "required")
    assert list(ops_metrics._content_safety()) == [(1.0, {})]


# ---------------------------------------------------------------- the upload endpoints


@requires_postgres
def test_a_case_input_the_check_refuses_is_not_stored(client, db_session, service):
    url, folder = _case_upload(client, db_session, ["text"])
    service.text_severity = 6

    res = client.post(
        url, files={"file": ("notes.txt", f"notes {MARKER}\n".encode(), "text/plain")}
    )
    ok = client.post(url, files={"file": ("plain.txt", b"plain notes\n", "text/plain")})

    assert res.status_code == 422, res.text
    assert res.json()["detail"]["error"] == "content_refused"
    assert "Violence" not in res.text
    assert not (folder / "notes.txt").exists()
    assert ok.status_code == 201, ok.text


@requires_postgres
def test_a_case_input_is_not_stored_while_the_check_does_not_answer(
    client, db_session, monkeypatch
):
    url, folder = _case_upload(client, db_session, ["text"])
    monkeypatch.setenv("WIZARD_CONTENT_SAFETY_ENDPOINT", _free_url())
    monkeypatch.delenv("WIZARD_CONTENT_SAFETY", raising=False)

    res = client.post(url, files={"file": ("notes.txt", b"plain notes\n", "text/plain")})

    assert res.status_code == 503, res.text
    assert res.json()["detail"]["error"] == "content_check_unavailable"
    assert res.json()["detail"]["message"] == content_safety.UNAVAILABLE_MESSAGE
    assert not (folder / "notes.txt").exists()


@requires_postgres
def test_a_poc_sample_input_gets_the_same_check(client, db_session, service):
    url, folder = _poc_session(client, db_session, ["text"])
    service.text_severity = 6

    res = client.post(
        url, files={"file": ("notes.txt", f"notes {MARKER}\n".encode(), "text/plain")}
    )

    assert res.status_code == 422 and res.json()["detail"]["error"] == "content_refused"
    assert "notes.txt" not in os.listdir(folder)


def test_the_levels_in_force_are_reported_by_category(monkeypatch):
    monkeypatch.setenv("WIZARD_CONTENT_SAFETY", "required")
    monkeypatch.setenv("WIZARD_CONTENT_SAFETY_BLOCK_AT", "4")
    monkeypatch.setenv("WIZARD_CONTENT_SAFETY_BLOCK_AT_VIOLENCE", "6")
    levels = {labels["category"]: value for value, labels in ops_metrics._content_safety_block_at()}
    assert levels == {"Hate": 4.0, "Sexual": 4.0, "Violence": 6.0, "SelfHarm": 4.0}
    monkeypatch.setenv("WIZARD_CONTENT_SAFETY", "off")
    assert list(ops_metrics._content_safety_block_at()) == []


# ---------------------------------------------------------------- reading in a process of its own


def test_the_reader_gets_none_of_the_apis_settings(service, monkeypatch):
    """Only the path: a reader that a file takes over finds no key and no address."""
    import subprocess

    seen = {}
    real = subprocess.run

    def run(args, **kwargs):
        seen.update(kwargs["env"], args=args)
        return real(args, **kwargs)

    monkeypatch.setenv("WIZARD_SOMETHING_SECRET", "s")
    monkeypatch.setattr(content_safety.subprocess, "run", run)
    _check("txt", b"plain notes\n")
    assert set(seen) == {"PATH", "args"}
    assert "-I" in seen["args"]


def test_a_file_that_takes_too_long_to_read_is_not_checkable(service, monkeypatch):
    monkeypatch.setattr(content_safety, "READ_SECONDS", 0.01)
    with pytest.raises(content_safety.RefusedContentError) as raised:
        _check("txt", b"plain notes\n")
    assert str(raised.value) == content_safety.UNCHECKABLE_MESSAGE
    assert service.texts == []


def test_a_reader_that_stops_midway_makes_the_file_not_checkable(service, monkeypatch, tmp_path):
    reader = tmp_path / "reader.py"
    monkeypatch.setattr(content_safety, "_READER", reader)
    for code in ("raise SystemExit(3)", """print('{"status": "ok", "sizes": [9]}')"""):
        reader.write_text(code)
        with pytest.raises(content_safety.RefusedContentError) as raised:
            _check("txt", b"plain notes\n")
        assert str(raised.value) == content_safety.UNCHECKABLE_MESSAGE
    assert service.texts == []


def test_a_pdf_with_too_many_pages_is_not_checkable(service, monkeypatch):
    pymupdf = pytest.importorskip("pymupdf")
    monkeypatch.setattr(content_safety, "MAX_PDF_PAGES", 2)
    pdf = pymupdf.open()
    for _ in range(3):
        pdf.new_page().insert_text((72, 72), "words")
    with pytest.raises(content_safety.RefusedContentError) as raised:
        _check("pdf", pdf.tobytes())
    assert str(raised.value) == content_safety.UNCHECKABLE_MESSAGE


def test_unclosed_markup_is_read_in_one_pass(service):
    import time

    part = b"<doc>" + b"<" * 4_000_000 + b" plain words"
    docx = _zip({"[Content_Types].xml": _types(), "word/document.xml": part})
    started = time.monotonic()
    _check("docx", docx)
    assert time.monotonic() - started < 10
    assert "plain words" in service.texts[-1]


def test_a_large_part_of_markup_is_not_checkable(service, monkeypatch):
    monkeypatch.setattr(content_safety, "_MAX_MARKUP_BYTES", 100_000)
    part = b"<p>words<br>" * 20_000
    docx = _zip({"[Content_Types].xml": _types(), "word/afchunk.htm": part})
    with pytest.raises(content_safety.RefusedContentError) as raised:
        _check("docx", docx)
    assert str(raised.value) == content_safety.UNCHECKABLE_MESSAGE


def test_text_that_office_shows_from_attributes_is_checked(service):
    service.text_severity = 4
    shown = {
        "a sheet's name": f'<workbook><sheets><sheet name="{MARKER}"/></sheets></workbook>',
        "WordArt": f'<v:shape xmlns:v="v"><v:textpath string="{MARKER}"/></v:shape>',
        "alternative text": f'<w:p xmlns:w="w"><wp descr="{MARKER}"/>text</w:p>',
        "a list's choice": f'<w:p xmlns:w="w"><w:listEntry w:val="{MARKER}"/></w:p>',
        "in broken markup": f'<v:shape><br><v:textpath string="{MARKER}">',
    }
    for what, part in shown.items():
        data = _zip({"[Content_Types].xml": _types(), "word/document.xml": part.encode()})
        with pytest.raises(content_safety.RefusedContentError) as raised:
            _check("docx", data)
        assert str(raised.value) == content_safety.REFUSED_MESSAGE, what


def test_an_attribute_never_splits_a_word_of_the_text(service):
    part = b'<p><r>zebra</r><pic descr="a chart"/><r>crossing</r></p>'
    _check("docx", _zip({"[Content_Types].xml": _types(), "word/document.xml": part}))
    assert service.texts == [f"{MARKER} a chart"]


def test_rows_without_spaces_are_counted_a_field_at_a_time(service, monkeypatch):
    monkeypatch.setenv("WIZARD_CONTENT_SAFETY_MAX_CHARS", "10000")
    rows = "".join(f'2026-01-01T10:00:{i % 60:02d}Z,{i}.5,"{i}";{i}\n' for i in range(20_000))
    _check("csv", f"time,value\n{rows}1,{MARKER},2\n".encode())
    assert service.texts == [f"time,value {MARKER}"]


def test_a_word_is_whole_wherever_the_text_was_cut(monkeypatch):
    from wizard_api import content_reader

    monkeypatch.setattr(content_reader.Text, "TAKE_EVERY", 7)
    text = content_reader.Text(1000)
    for part in ("alpha bet", "a gam", "ma,delta 12", "3 45 ep", "silon"):
        text.add(part)
    assert text.value() == "alpha beta gamma, delta epsilon".replace(", ", ",")


def test_a_long_run_of_one_word_is_read_in_time():
    import time

    from wizard_api import content_reader

    for run in ("1" * 3_000_000, "1," * 1_500_000, "," * 3_000_000, "_-" * 1_500_000):
        text = content_reader.Text(1000)
        started = time.monotonic()
        text.add(run)
        assert text.value() == ""
        assert time.monotonic() - started < 5, run[:4]


@pytest.mark.parametrize("mode", ["I;16", "I", "F"])
def test_a_grey_picture_of_more_than_8_bits_keeps_its_picture(service, mode):
    from PIL import Image

    frame = Image.new("I", (200, 200), 20_000)
    frame.paste(60_000, (50, 50, 150, 150))
    out = io.BytesIO()
    frame.convert(mode).save(out, format="TIFF")
    _check("tiff", out.getvalue())
    pictures = [Image.open(io.BytesIO(sent)).convert("L") for sent in service.images]
    # Fitted to its own range, and cut at 255; they may arrive in either order.
    shades = sorted((p.getpixel((5, 5)), p.getpixel((100, 100))) for p in pictures)
    assert len(shades) == 2
    assert shades[0][0] < 50 and shades[0][1] > 200
    assert shades[1] == (255, 255)


def test_a_picture_with_values_that_are_not_numbers_is_not_checkable(service):
    from PIL import Image

    frame = Image.new("F", (100, 100), 1.0)
    frame.putpixel((3, 3), float("inf"))
    out = io.BytesIO()
    frame.save(out, format="TIFF")
    with pytest.raises(content_safety.RefusedContentError) as raised:
        _check("tiff", out.getvalue())
    assert str(raised.value) == content_safety.UNCHECKABLE_MESSAGE


def test_a_long_picture_is_sent_in_pieces_that_keep_its_size(service):
    from PIL import Image

    picture = Image.new("RGB", (1000, 9000), "white")
    for i in range(9):  # a different grey in each thousand rows
        picture.paste((i * 25,) * 3, (0, i * 1000, 1000, (i + 1) * 1000))
    out = io.BytesIO()
    picture.save(out, format="PNG")
    _check("png", out.getvalue())
    pieces = [Image.open(io.BytesIO(sent)) for sent in service.images]
    assert len(pieces) == 5
    assert all(p.width == 1000 and p.height <= content_safety.IMAGE_MAX_SIDE for p in pieces)
    # They overlap, and the last ends where the picture does.
    assert sum(p.height for p in pieces) == 9000 + 4 * 256
    seen = {round(p.convert("L").getpixel((500, y)) / 25) for p in pieces for y in range(p.height)}
    assert seen == set(range(9))


def test_a_picture_that_would_take_too_many_pieces_is_not_checkable(service, monkeypatch):
    monkeypatch.setattr(content_safety, "MAX_IMAGES", 3)
    with pytest.raises(content_safety.RefusedContentError) as raised:
        _check("png", _png(1000, 9000))
    assert str(raised.value) == content_safety.UNCHECKABLE_MESSAGE
    assert service.images == []


def test_a_photo_is_turned_as_its_orientation_says(service):
    from PIL import Image

    picture = Image.new("RGB", (3000, 2000), "white")
    picture.paste("black", (0, 0, 1500, 2000))  # the left half; turned right, the top
    exif = Image.Exif()
    exif[0x0112] = 6
    out = io.BytesIO()
    picture.save(out, format="JPEG", exif=exif)
    _check("jpeg", out.getvalue())
    [sent] = service.images
    with Image.open(io.BytesIO(sent)) as turned:
        assert turned.height > turned.width
        grey = turned.convert("L")
        assert grey.getpixel((turned.width // 2, 50)) < 50
        assert grey.getpixel((turned.width // 2, turned.height - 50)) > 200


# ---------------------------------------------------------------- one user's share


@pytest.fixture
def spent(monkeypatch):
    monkeypatch.setattr(content_safety, "_spent", {})


def test_one_users_files_have_a_limit_for_the_hour(service, monkeypatch, spent):
    monkeypatch.setenv("WIZARD_CONTENT_SAFETY_MAX_REQUESTS_PER_HOUR", "4")
    clock = [1000.0]
    monkeypatch.setattr(content_safety.time, "monotonic", lambda: clock[0])

    def upload(owner, words):
        asyncio.run(content_safety.check_upload("txt", ("word " * words).encode(), owner))

    # One file is never too much alone; the next one is, until the hour has passed.
    upload("a", 10_000)
    sent = len(service.texts)
    assert sent > 4
    with pytest.raises(content_safety.ContentCheckLimitError) as raised:
        upload("a", 1)
    assert 0 < raised.value.retry_after_s <= 3600
    assert len(service.texts) == sent
    upload("b", 1)
    clock[0] += 3601
    upload("a", 1)
    assert set(content_safety._spent) == {"a"}
    monkeypatch.setenv("WIZARD_CONTENT_SAFETY_MAX_REQUESTS_PER_HOUR", "0")
    upload("a", 10_000)
    upload("a", 1)


def test_one_file_takes_only_part_of_the_requests_at_a_time(service, monkeypatch):
    import threading as t
    import time

    running, most, lock = [0], [0], t.Lock()
    real = content_safety._post

    def post(*args, **kwargs):
        with lock:
            running[0] += 1
            most[0] = max(most[0], running[0])
        time.sleep(0.05)
        try:
            return real(*args, **kwargs)
        finally:
            with lock:
                running[0] -= 1

    monkeypatch.setattr(content_safety, "_post", post)
    _check("txt", ("word " * 15_000).encode())
    assert most[0] == content_safety.PARALLEL_REQUESTS_PER_FILE
