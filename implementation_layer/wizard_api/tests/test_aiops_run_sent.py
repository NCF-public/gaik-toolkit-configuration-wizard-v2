"""A finished test run goes to AIOps as the session saved it (services/aiops_files).

A judge reads each run's log and output files, and how many items wait for a
person, so a saved run sends its log (with that count) and each output file.
"""

import base64
import os

import pytest
from helpers import requires_postgres
from test_poc_endpoints import _RunnerThatRemembersRemovals, _session_output_dir
from wizard_api import telemetry
from wizard_api.services import aiops_files

RUN = "run-1"
LOG = "\n".join(
    [
        "Processing invoice B-5001",
        "PENDING REVIEW: 2 items wait for a decision",
        f"=== POC OUTPUT BEGIN === {RUN}",
        f"--- output/approval_report.txt --- {RUN}",
        "Approved: P-302. Questions to 040 123 4567.",
        f"--- output/pending_review.json --- {RUN}",
        '{"items": [{"item": "B-5001"}, {"item": "B-5002"}]}',
        f"=== POC OUTPUT END === {RUN}",
    ]
)


def _run(client, db_session, monkeypatch, answer: str = "stored") -> str:
    from wizard_api.services import sandbox_runner

    sid = client.post("/sessions", json={"user_id": "runner", "title": "Run"}).json()["id"]
    client.post(
        f"/sessions/{sid}/recording",
        json={"aiops_recording": answer, "notice_version": 3},
        headers={"X-Wizard-User-Id": "runner"},
    )
    os.makedirs(_session_output_dir(db_session, sid), exist_ok=True)
    runner = type(
        "R",
        (_RunnerThatRemembersRemovals,),
        {"owner": sid, "removed": [], "read_log": lambda self, run_id: LOG},
    )
    monkeypatch.setattr(sandbox_runner, "SandboxRunner", runner)
    res = client.get(f"/sessions/{sid}/runs/{RUN}/stream")
    assert res.status_code == 200 and '"done": true' in res.text
    return sid


@requires_postgres
def test_a_saved_run_sends_its_log_and_output_files(
    client, db_session, monkeypatch, file_spans, switches_on
):
    _run(client, db_session, monkeypatch)
    spans = file_spans()
    (log,) = [s for s in spans if s[telemetry.FILE_KIND] == "run_log"]
    assert "PENDING REVIEW" in log[telemetry.FILE_CONTENT]
    assert log[aiops_files.RUN_PENDING_ITEMS] == 2
    assert log["gaik.sandbox.run_id"] == telemetry.run_ref(RUN)

    outputs = {s[telemetry.FILE_NAME]: s for s in spans if s[telemetry.FILE_KIND] == "run_output"}
    assert set(outputs) == {"approval_report.txt", "pending_review.json"}
    report = outputs["approval_report.txt"][telemetry.FILE_CONTENT]
    assert "P-302" in report
    assert "123 4567" not in report


@requires_postgres
def test_a_run_of_a_session_that_is_not_stored_sends_nothing(
    client, db_session, monkeypatch, file_spans, switches_on
):
    _run(client, db_session, monkeypatch, answer="not_stored")
    assert file_spans() == []


@requires_postgres
def test_a_run_followed_in_two_tabs_is_sent_once(
    client, db_session, monkeypatch, file_spans, switches_on
):
    sid = _run(client, db_session, monkeypatch)
    once = len(file_spans())
    assert client.get(f"/sessions/{sid}/runs/{RUN}/stream").status_code == 200
    assert len(file_spans()) == once == 3


PDF = b"%PDF-1.7\n\x00\x01 040 123 4567 " + b"x" * 90
PDF_LINES = base64.encodebytes(PDF).decode().strip()
BLOCK = f"=== POC FILES BEGIN === {RUN}\n--- file r.pdf {len(PDF)} --- {RUN}\n{PDF_LINES}\n"


@requires_postgres
def test_the_log_carries_no_output_file(client, db_session, monkeypatch, file_spans, switches_on):
    """The sandbox prints each output file into the log, the second time as base64."""
    monkeypatch.setattr("test_aiops_run_sent.LOG", f"{LOG}\n{BLOCK}=== POC FILES END === {RUN}\n")
    _run(client, db_session, monkeypatch)
    spans = file_spans()
    (log,) = [s for s in spans if s[telemetry.FILE_KIND] == "run_log"]
    assert "PENDING REVIEW" in log[telemetry.FILE_CONTENT]
    assert "P-302" not in log[telemetry.FILE_CONTENT]
    assert PDF_LINES[:40] not in log[telemetry.FILE_CONTENT]
    (pdf,) = [s for s in spans if s.get(telemetry.FILE_NAME) == "r.pdf"]
    assert telemetry.FILE_CONTENT not in pdf


@pytest.mark.parametrize(
    "tail",
    [
        f"{PDF_LINES}\n=== POC FILES END === {RUN}\n",
        f"Approved: 040 123 4567\n=== POC OUTPUT END === {RUN}\n{BLOCK}",
        PDF_LINES,
    ],
)
def test_a_log_cut_inside_its_output_sends_none_of_it(tail):
    """The session keeps the end of a long log, so its first marker can be missing."""
    sent = aiops_files._log_without_output(tail)
    assert "123 4567" not in sent
    assert PDF_LINES[:40] not in sent
