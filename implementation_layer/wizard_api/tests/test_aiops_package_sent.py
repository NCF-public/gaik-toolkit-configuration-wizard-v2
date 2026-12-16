"""The package goes to AIOps when it is built or changes (services/aiops_files).

A judge reads the package a session's tests ran, so each package file is sent
as a ``wizard.file`` span of kind ``package`` when a chat turn or an edit left
the package different from what was sent last. Never a file that holds keys, the
test data or a run's output.
"""

import os
import uuid

from helpers import requires_postgres
from test_poc_endpoints import _session_output_dir, _write_poc
from wizard_api import telemetry
from wizard_api.services import session_service


def _stored_session(client, db_session, answer: str = "stored"):
    sid = client.post("/sessions", json={"user_id": "pkg", "title": "Package"}).json()["id"]
    client.post(
        f"/sessions/{sid}/recording",
        json={"aiops_recording": answer, "notice_version": 3},
        headers={"X-Wizard-User-Id": "pkg"},
    )
    output_dir = _session_output_dir(db_session, sid)
    _write_poc(output_dir)
    poc = os.path.join(output_dir, "poc")
    for relative, body in (
        (".env", "AZURE_API_KEY=secret\n"),
        ("credentials.json", "{}\n"),
        ("sample_input/order.txt", "order B-5001\n"),
        ("output/result.json", "{}\n"),
    ):
        os.makedirs(os.path.dirname(os.path.join(poc, relative)), exist_ok=True)
        with open(os.path.join(poc, relative), "w", encoding="utf-8") as fh:
            fh.write(body)
    return sid, poc


def _turn_ends(db_session, sid: str) -> None:
    from wizard_api.routers.sessions import _sync_artifacts_and_advance

    _sync_artifacts_and_advance(db_session, session_service.get_session(db_session, uuid.UUID(sid)))


def _package(file_spans) -> dict[str, dict]:
    return {s[telemetry.FILE_NAME]: s for s in file_spans() if s[telemetry.FILE_KIND] == "package"}


@requires_postgres
def test_a_turn_that_wrote_the_package_sends_its_files(client, db_session, file_spans, switches_on):
    sid, _ = _stored_session(client, db_session)
    _turn_ends(db_session, sid)
    sent = _package(file_spans)
    assert set(sent) == {
        "run_poc.py",
        "requirements.txt",
        "README.md",
        os.path.join("schemas", "output_schema.json"),
    }
    assert "Extractor" in sent["run_poc.py"][telemetry.FILE_CONTENT]


@requires_postgres
def test_an_unchanged_package_is_not_sent_again(client, db_session, file_spans, switches_on):
    sid, poc = _stored_session(client, db_session)
    _turn_ends(db_session, sid)
    _turn_ends(db_session, sid)
    assert len(_package(file_spans)) == 4
    assert len([s for s in file_spans() if s[telemetry.FILE_KIND] == "package"]) == 4

    with open(os.path.join(poc, "run_poc.py"), "a", encoding="utf-8") as fh:
        fh.write("print('changed')\n")
    _turn_ends(db_session, sid)
    assert len([s for s in file_spans() if s[telemetry.FILE_KIND] == "package"]) == 8


@requires_postgres
def test_an_edit_in_the_editor_sends_the_package(client, db_session, file_spans, switches_on):
    sid, _ = _stored_session(client, db_session)
    opened = client.get(f"/sessions/{sid}/poc/file", params={"path": "README.md"}).json()
    saved = client.put(
        f"/sessions/{sid}/poc/file",
        params={"path": "README.md"},
        json={"content": "# PoC, edited\n", "base_digest": opened.get("digest")},
    )
    assert saved.status_code == 200, saved.text
    assert _package(file_spans)["README.md"][telemetry.FILE_CONTENT] == "# PoC, edited\n"


@requires_postgres
def test_a_package_of_a_session_that_is_not_stored_is_not_sent(
    client, db_session, file_spans, switches_on
):
    sid, _ = _stored_session(client, db_session, answer="not_stored")
    _turn_ends(db_session, sid)
    assert file_spans() == []
