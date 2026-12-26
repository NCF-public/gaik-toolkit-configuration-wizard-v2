"""An upload's personal data is found in the api itself and only told, never refused.

Every number here is made up: the identity code uses an individual number that is not
given to anyone (900-999), the IBAN and the card are published examples."""

import asyncio
import socket

import pytest
from wizard_api import config
from wizard_api.services import chat_attachments, contact_details, content_safety, personal_data


def _identity_code() -> str:
    nine = "010190" + "900"
    return f"010190-900{contact_details._CHECK_CHARACTERS[int(nine) % 31]}"


CODE = _identity_code()
IBAN = "FI21 1234 5600 0007 85"
CARD = "4111 1111 1111 1111"


@pytest.fixture(autouse=True)
def on(monkeypatch):
    monkeypatch.delenv("WIZARD_PERSONAL_DATA_CHECK", raising=False)


def test_each_kind_is_counted():
    text = (
        f"{CODE}, {IBAN}, {IBAN.replace(' ', '')}, {CARD}, 040 123 4567, a@example.fi b@example.fi"
    )
    assert personal_data.find(text) == {
        "identity_code": 1,
        "bank_account": 2,
        "payment_card": 1,
        "phone": 1,
        "email": 2,
    }


@pytest.mark.parametrize(
    "text",
    [
        "",
        "Order 1234567890123456, business ID 0123456-7, 26.12.2026 08.00-16.00",
        "FI21 1234 5600 0007 86",  # wrong check digits
        "4111 1111 1111 1112",
        "12 0 4567 890 0 12 3456 7 0",  # a table's cells, one after another
        "ERP 2026-04 40 36 4000 80 and 2026-04-01 50 1200",
        "contact_details.PHONE_REMOVED is [phone number removed]",
    ],
)
def test_other_numbers_are_not_personal_data(text):
    assert personal_data.find(text) == {}


@pytest.mark.parametrize("sep", [";", " ", "\n"])
def test_numbers_standing_alone_in_a_file_are_read(sep):
    """The content check leaves out words without letters; here they are what counts."""
    text = sep.join(["Matti", CODE, "040 123 4567", IBAN, CARD, ""])
    assert personal_data.report("csv", text.encode())["found"] == {
        "identity_code": 1,
        "bank_account": 1,
        "payment_card": 1,
        "phone": 1,
    }


def test_the_cells_of_a_sheet_are_read_apart():
    from test_chat_attachments import _sheet, _xlsx

    def sheet(*cells):
        row = "".join(f'<c t="inlineStr"><is><t>{c}</t></is></c>' for c in cells)
        return _xlsx({"xl/worksheets/sheet1.xml": _sheet(f"<row>{row}</row>")})

    assert personal_data.report("xlsx", sheet("040", "123", "4567"))["found"] == {}
    assert personal_data.report("xlsx", sheet("040 123 4567", IBAN))["found"] == {
        "bank_account": 1,
        "phone": 1,
    }


def test_a_word_document_and_a_long_file_are_read():
    from test_chat_attachments import _docx

    body = f"<w:p><w:r><w:t>{CARD}</w:t></w:r></w:p><w:p><w:r><w:t>040 123 4567</w:t></w:r></w:p>"
    assert personal_data.report("docx", _docx(body))["found"] == {"payment_card": 1, "phone": 1}
    long = f"{CODE}\n" + "1 " * content_safety.MAX_WHOLE_CHARS
    assert personal_data.report("txt", long.encode())["found"] == {"identity_code": 1}


def test_the_files_name_counts_even_when_its_content_is_not_read():
    said = personal_data.report("png", b"not read", f"{CODE}.png")
    assert said == {"checked": False, "found": {"identity_code": 1}}


def test_a_file_that_cannot_be_read_is_not_an_error(monkeypatch):
    def broken(*_args):
        raise RuntimeError(CODE)

    monkeypatch.setattr(content_safety, "whole_text", broken)
    assert personal_data.report("txt", b"x") == {"checked": False, "found": {}}


def test_nothing_leaves_the_api(monkeypatch):
    def refuse(*_args, **_kwargs):
        raise AssertionError("a connection was opened")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    assert personal_data.report("txt", CODE.encode())["found"] == {"identity_code": 1}


def test_the_log_does_not_say_what_was_found(caplog):
    caplog.set_level("DEBUG")
    personal_data.report("txt", CODE.encode(), "x.txt")
    personal_data.report("pdf", CODE.encode(), f"{CODE}.pdf")
    assert CODE not in caplog.text


@pytest.mark.parametrize("by", ["deployment", "admin"])
def test_it_can_be_turned_off(monkeypatch, by):
    if by == "deployment":
        monkeypatch.setenv("WIZARD_PERSONAL_DATA_CHECK", "0")
    else:
        monkeypatch.setattr(
            config, "override", lambda n: False if n == "personal_data_check" else None
        )
    assert personal_data.report("txt", CODE.encode()) == {"checked": False, "found": {}}


def test_the_drafts_say_it_again_after_a_reload(tmp_path, monkeypatch):
    chat_attachments._personal_data.cache_clear()
    name = chat_attachments.save(str(tmp_path), "people.csv", f"a;{CODE}".encode(), "csv")
    chat_attachments.save(str(tmp_path), "clean.txt", b"nothing", "txt")
    found = {
        f["name"]: f["personal_data"]["found"]
        for f in chat_attachments.drafts(str(tmp_path), set())
    }
    assert found == {name: {"identity_code": 1}, "clean.txt": {}}
    # Turned off in between: the answer kept from before is not used.
    monkeypatch.setenv("WIZARD_PERSONAL_DATA_CHECK", "0")
    assert all(
        not f["personal_data"]["found"] for f in chat_attachments.drafts(str(tmp_path), set())
    )


def test_the_routes_wait_off_the_event_loop_without_a_database_connection():
    done = []

    class Db:
        def commit(self):
            done.append("given back")

    said = asyncio.run(personal_data.report_in_pool(Db(), "txt", CODE.encode(), "a.txt"))
    assert said == {"checked": True, "found": {"identity_code": 1}}
    assert done == ["given back"]


def test_a_long_text_is_searched_in_pieces_that_split_no_number(monkeypatch):
    monkeypatch.setattr(personal_data, "PIECE_CHARS", 40)
    lines = [f"{CODE};x", "040 123 4567;y", f"{IBAN};z"] * 20
    text = "\n".join(lines)
    assert "".join(personal_data._pieces(text)) == text
    assert personal_data.find(text) == {"identity_code": 20, "bank_account": 20, "phone": 20}
    assert personal_data.find("a" * 500) == {}


def test_a_long_file_gives_its_beginning(monkeypatch):
    monkeypatch.setattr(content_safety, "MAX_WHOLE_CHARS", 30)
    text = f"{CODE} " + "1 " * 100 + CARD
    assert personal_data.report("txt", text.encode()) == {
        "checked": True,
        "found": {"identity_code": 1},
    }
