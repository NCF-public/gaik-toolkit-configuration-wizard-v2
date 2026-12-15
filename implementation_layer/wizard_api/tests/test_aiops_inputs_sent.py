"""An uploaded test file goes to AIOps as it is stored (services/aiops_files).

A judge reads the files a session's test runs read, so each upload to the PoC's
test data sends a ``wizard.file`` span of kind ``input``.
"""

from helpers import requires_postgres
from test_poc_endpoints import _session_output_dir, _session_ready_to_generate, _write_poc
from wizard_api import telemetry
from wizard_api.services.contact_details import PHONE_REMOVED

PDF = b"%PDF-1.7\n\x00\x01binary"


def _stored_session(client, db_session, title: str, answer: str = "stored") -> str:
    sid = _session_ready_to_generate(client, title)["id"]
    client.post(
        f"/sessions/{sid}/recording",
        json={"aiops_recording": answer, "notice_version": 3},
        headers={"X-Wizard-User-Id": "poc-user"},
    )
    _write_poc(_session_output_dir(db_session, sid))
    return sid


def _upload(client, sid: str, name: str, data: bytes, media: str) -> None:
    res = client.post(f"/sessions/{sid}/poc/input", files={"file": (name, data, media)})
    assert res.status_code == 201, res.text


@requires_postgres
def test_an_uploaded_pdf_sends_its_size_and_hash(client, db_session, file_spans, switches_on):
    sid = _stored_session(client, db_session, "inputs-pdf")
    _upload(client, sid, "order.pdf", PDF, "application/pdf")
    (sent,) = [s for s in file_spans() if s[telemetry.FILE_KIND] == "input"]
    assert sent[telemetry.FILE_NAME] == "order.pdf"
    assert sent[telemetry.FILE_SIZE] == len(PDF)
    assert sent[telemetry.FILE_IS_TEXT] is False
    assert telemetry.FILE_CONTENT not in sent


@requires_postgres
def test_an_uploaded_text_file_arrives_without_its_phone_number(
    client, db_session, file_spans, switches_on
):
    sid = _stored_session(client, db_session, "inputs-text")
    _upload(client, sid, "note.txt", b"Call me on 040 123 4567 about order B-5001.\n", "text/plain")
    (sent,) = [s for s in file_spans() if s[telemetry.FILE_KIND] == "input"]
    assert PHONE_REMOVED in sent[telemetry.FILE_CONTENT]
    assert "123 4567" not in sent[telemetry.FILE_CONTENT]
    assert "B-5001" in sent[telemetry.FILE_CONTENT]


@requires_postgres
def test_an_upload_to_a_session_that_is_not_stored_sends_nothing(
    client, db_session, file_spans, switches_on
):
    sid = _stored_session(client, db_session, "inputs-no", answer="not_stored")
    _upload(client, sid, "order.pdf", PDF, "application/pdf")
    assert file_spans() == []
