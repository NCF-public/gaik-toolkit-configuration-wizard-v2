"""An upload's personal data is found in the api itself and only told, never refused.

Every number here is made up: the identity code uses an individual number that is not
given to anyone (900-999), the IBAN and the card are published examples."""

import asyncio
import socket
import subprocess
import sys
import threading
import uuid

import pytest
from helpers import requires_postgres
from test_input_content import _case_upload
from wizard_api import config
from wizard_api.ownership import USER_HEADER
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
        "OVT-tunnus 003712345678",
        "Tuote 0012345678, PO-0401234567, #0401234567, tilaus 0301234567",
        "0–100 000 euroa, +1 000 000 €, +46 500 000 kpl, +358 400 000 000 €, 08 500 000 €",
        "08.00 16.00, 08.00-16.00, 06.12.2026, 08 2026",
        "2026-12-26 06:52:04.927217 INFO, 2026-12-26T04:50:12.0451234",
        "Y-tunnus 0201256-6, viite 00 12345 67890, 0,0412345678",
    ],
)
def test_other_numbers_are_not_personal_data(text):
    assert personal_data.find(text) == {}


def test_a_list_of_item_codes_with_leading_zeros_holds_no_phone_number():
    codes = "\n".join(f"{n:010d};item {n};0,{n:04d};{n}.50" for n in range(1000, 1250))
    assert personal_data.report("csv", f"code;name;a;b\n{codes}".encode())["found"] == {}


@pytest.mark.parametrize(
    "number",
    [
        "0401234567",
        "040 123 4567",
        "040-1234567",
        "050 123 45 67",
        "0457 123 4567",
        "09 423 4567",
        "(09) 423 4567",
        "019-423 456",
        "+358401234567",
        "+358 40 123 4567",
        "+358 (0)40 123 4567",
        "(+358) 40 123 4567",
        "00358 40 123 4567",
        "+358 9 423 4567",
        "+46 70 123 45 67",
        "0046 70 123 45 67",
        "+1 555 423 4567",
        "+39 06 4234 5678",
    ],
)
def test_a_phone_number_is_counted_in_the_forms_it_is_written_in(number):
    for text in (number, f"puh. {number}, iltaisin", f"Matti,{number},x", f"{number} 3 kpl"):
        assert personal_data.find(text) == {"phone": 1}, text
    assert personal_data.find(f"{number} / {number}\n{number}") == {"phone": 3}


@pytest.mark.parametrize("quote", ["", '"'])
def test_the_fields_of_a_comma_separated_file_are_read_apart(quote):
    rows = [("id", "name", "phone", "card", "sum")]
    rows += [(1, "Matti", "0401234567", "4111111111111111", 5)]
    rows += [(2, "Maija", "050 123 4567", CARD, 6)]
    text = "\n".join(",".join(f"{quote}{cell}{quote}" for cell in row) for row in rows)
    found = personal_data.report("csv", text.encode())["found"]
    assert found == {"payment_card": 2, "phone": 2}
    assert personal_data.report("csv", b"id,phone\n1,0401234567\n2,050 123 4567")["found"] == {
        "phone": 2
    }
    assert personal_data.report("csv", b"name,card\nMatti,4111111111111111")["found"] == {
        "payment_card": 1
    }
    # In a file with semicolons, and in a quoted field, the comma is a decimal's own.
    for data in (b"a;b\n1,0401234567;2", b'a,b\n"1,0401234567",2'):
        assert personal_data.report("csv", data)["found"] == {}


@pytest.mark.parametrize("sep", [";", ",", " ", "\n"])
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


def test_the_place_of_a_picture_or_a_chart_is_no_phone_number():
    from test_chat_attachments import _docx, _sheet, _xlsx

    anchor = (
        '<xdr:wsDr xmlns:xdr="x"><xdr:from><xdr:col>0</xdr:col><xdr:colOff>41910</xdr:colOff>'
        "<xdr:row>0</xdr:row><xdr:rowOff>8123456</xdr:rowOff></xdr:from></xdr:wsDr>"
    )
    chart = (
        '<c:chart xmlns:c="c"><c:pt><c:v>0</c:v></c:pt><c:pt><c:v>401234567</c:v></c:pt></c:chart>'
    )
    sheet = _sheet('<row><c t="inlineStr"><is><t>Matti</t></is></c><c><v>5</v></c></row>')
    book = _xlsx(
        {
            "xl/worksheets/sheet1.xml": sheet,
            "xl/drawings/drawing1.xml": anchor,
            "xl/charts/chart1.xml": chart,
        }
    )
    assert personal_data.report("xlsx", book) == {"checked": True, "found": {}}
    place = "<w:p><w:r><w:posOffset>0</w:posOffset><w:posOffset>401234567</w:posOffset></w:r></w:p>"
    # A number split over two runs of text is still one number.
    split = "<w:p><w:r><w:t>040 123</w:t></w:r><w:r><w:t> 4567</w:t></w:r></w:p>"
    assert personal_data.report("docx", _docx(place))["found"] == {}
    assert personal_data.report("docx", _docx(split))["found"] == {"phone": 1}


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
    """The search runs here, and a document's reader in a process without a connection."""

    def refuse(*_args, **_kwargs):
        raise AssertionError("a connection was opened")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    assert personal_data.report("txt", CODE.encode())["found"] == {"identity_code": 1}
    imported = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, wizard_api.content_reader; "
            "print([m for m in ('socket', 'ssl', 'httpx', 'requests') if m in sys.modules])",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert imported.stdout.strip() == "[]"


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


def _told(folder) -> dict:
    files = chat_attachments.drafts(str(folder), set())
    told = asyncio.run(chat_attachments.with_personal_data(str(folder), files))
    return {f["name"]: f["personal_data"]["found"] for f in told}


def test_the_drafts_say_it_again_after_a_reload(tmp_path, monkeypatch):
    chat_attachments.save(str(tmp_path), "people.csv", f"a;{CODE}".encode(), "csv")
    chat_attachments.save(str(tmp_path), "clean.txt", b"nothing", "txt")
    expected = {"people.csv": {"identity_code": 1}, "clean.txt": {}}
    threads = []
    real = personal_data.report

    def report(*args):
        threads.append(threading.current_thread().name)
        return real(*args)

    monkeypatch.setattr(personal_data, "report", report)
    assert _told(tmp_path) == expected
    # In the threads that limit such reading, and once.
    assert len(threads) == 2 and all(t.startswith("input-check") for t in threads)
    assert _told(tmp_path) == expected and len(threads) == 2
    # Turned off in between: the answer kept from before is not used.
    monkeypatch.setenv("WIZARD_PERSONAL_DATA_CHECK", "0")
    assert _told(tmp_path) == {"people.csv": {}, "clean.txt": {}}


def test_the_answers_kept_are_limited(monkeypatch):
    monkeypatch.setattr(chat_attachments, "_said", type(chat_attachments._said)())
    monkeypatch.setattr(chat_attachments, "_MAX_SAID", 3)
    for n in range(5):
        chat_attachments._keep_said((str(n), 0, 0), {})
    assert [key[0] for key in chat_attachments._said] == ["2", "3", "4"]


@requires_postgres
def test_every_upload_and_the_listing_say_what_was_found(client, db_session, monkeypatch):
    """The routes' own answers; each reads the file with no database connection held."""
    url, _ = _case_upload(client, db_session, ["csv"])
    session = url.rsplit("/cases/", 1)[0]
    in_use = []
    real = personal_data.input_content.in_check_pool

    async def spied(work, *args):
        if work in (personal_data.report, chat_attachments._read_personal_data):
            in_use.append(db_session.in_transaction())
        return await real(work, *args)

    monkeypatch.setattr(personal_data.input_content, "in_check_pool", spied)
    owner = {USER_HEADER: "case-user"}
    said = {"checked": True, "found": {"identity_code": 1, "phone": 1}}
    data = f"name,code,phone\nMatti,{CODE},0401234567\n".encode()
    for path in (f"{session}/poc/input", url, f"{session}/attachments"):
        res = client.post(path, files={"file": ("a.csv", data, "text/csv")}, headers=owner)
        assert res.status_code == 201, res.text
        assert res.json()["personal_data"] == said, path
    assert in_use == [False] * 3
    listing = f"{session}/attachments"
    # The upload's own answer first; after a restart the file is read again.
    for reads in (3, 4):
        [file] = client.get(listing, headers=owner).json()["files"]
        assert file["personal_data"] == said and file["name"] == "a.csv"
        assert in_use == [False] * reads
        chat_attachments._said.clear()
    assert client.get(f"/sessions/{uuid.uuid4()}/attachments", headers=owner).status_code == 404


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
