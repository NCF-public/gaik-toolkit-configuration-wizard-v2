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
        #: "ok", "empty" (an answer that grades nothing) or "busy_once" (one 429 first).
        self.answer = "ok"
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # quiet
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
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
                        {"category": c, "severity": severity if c == "Violence" else 0}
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
    assert "".join(service.texts).replace(" ", "") == " ".join(text.split()).replace(" ", "")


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
    docx = _zip({"[Content_Types].xml": b"<Types/>", "word/document.xml": word % MARKER.encode()})
    xlsx = _zip(
        {
            "[Content_Types].xml": b"<Types/>",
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
    _check("docx", _zip({"[Content_Types].xml": b"<Types/>"}))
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
    broken = _zip({"[Content_Types].xml": b"<Types/>", "word/document.xml": b"<w:document"})
    with pytest.raises(content_safety.RefusedContentError) as raised:
        _check("docx", broken)
    assert str(raised.value) == content_safety.UNCHECKABLE_MESSAGE
    with pytest.raises(content_safety.RefusedContentError):
        _check("xlsx", b"PK not a zip")
    assert service.texts == []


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
    _check("docx", _zip({"[Content_Types].xml": b"<Types/>", "word/document.xml": word}))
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
            "[Content_Types].xml": b"<Types/>",
            "word/document.xml": b'<w:document xmlns:w="w"/>',
            "custom/main.xml": MIXED_XML,
            "word/styles.xml": b"<w:styles/>",
        }
    )
    with pytest.raises(content_safety.RefusedContentError):
        _check("docx", relocated)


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
    assert content_safety.unavailable_message(raised.value) == content_safety.UNAVAILABLE_MESSAGE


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
    assert res.json()["detail"]["error"] == "input_unsafe"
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
    assert res.json()["detail"]["error"] == "scanner_unavailable"
    assert res.json()["detail"]["message"] == content_safety.UNAVAILABLE_MESSAGE
    assert not (folder / "notes.txt").exists()


@requires_postgres
def test_a_poc_sample_input_gets_the_same_check(client, db_session, service):
    url, folder = _poc_session(client, db_session, ["text"])
    service.text_severity = 6

    res = client.post(
        url, files={"file": ("notes.txt", f"notes {MARKER}\n".encode(), "text/plain")}
    )

    assert res.status_code == 422 and res.json()["detail"]["error"] == "input_unsafe"
    assert "notes.txt" not in os.listdir(folder)
