"""The API writes an audit line when a gate is approved or reopened and when an input is added.

Each line names who (the session's owner id, never an e-mail address), when,
the session and the gate or the step, and never a file name or anything read
from a file. The first tests run the services on a stand-in database; the ones
marked ``requires_postgres`` go through the routes.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime
from types import SimpleNamespace

import pytest
from helpers import requires_postgres, write_gate_artifacts
from wizard_api import audit
from wizard_api.schemas.session import SessionUpdate
from wizard_api.services import session_service

OWNER = "o_" + "5e" * 16
FILE_NAME = "toimittajan_lasku_2026.pdf"
FILE_BYTES = b"%PDF-1.7 secret invoice line"


class _Db:
    """Enough of a database session for the gate writes: nothing is stored."""

    def refresh(self, obj, with_for_update: bool = False) -> None:
        pass

    def commit(self) -> None:
        pass


def _session(gates: dict[str, str] | None = None, step: int = 4, user_id: str = OWNER):
    return SimpleNamespace(
        id=uuid.uuid4(),
        user_id=user_id,
        step=step,
        gate_statuses={
            "gate_1": "pending",
            "gate_2": "pending",
            "gate_3": "pending",
            "gate_4": "pending",
        }
        | (gates or {}),
        session_metadata={"status": "active"},
        updated_at=None,
        active_version=None,
    )


def _lines(caplog) -> list[dict]:
    lines = []
    for record in caplog.records:
        if record.name != "wizard_api.audit":
            continue
        head, _, body = record.getMessage().partition(" ")
        line = json.loads(body)
        assert head == f"audit.{line['event']}"
        lines.append(line)
    return lines


@pytest.fixture
def lines(caplog):
    caplog.set_level(logging.INFO, logger="wizard_api.audit")
    return lambda: _lines(caplog)


def _assert_who_when_where(line: dict, session_id) -> None:
    assert line["type"] == "audit"
    assert line["actor"] == OWNER
    assert line["resource"] == {"type": "session", "id": str(session_id)}
    assert line["outcome"] == "success"
    assert datetime.fromisoformat(line["at"]).tzinfo is not None
    assert line["traceId"]


def test_approving_a_gate_writes_who_when_the_session_and_the_gate(lines) -> None:
    session = _session()

    session_service.update_session(
        _Db(), session, SessionUpdate(gate_statuses={"gate_1": "approved"})
    )

    [line] = lines()
    assert line["event"] == "gate.approve"
    assert line["gate"] == "gate_1"
    _assert_who_when_where(line, session.id)


def test_each_gate_a_request_approves_gets_its_line_and_an_approved_one_none(lines) -> None:
    session = _session({"gate_1": "approved"}, step=9)

    session_service.update_session(
        _Db(),
        session,
        SessionUpdate(gate_statuses={"gate_1": "approved", "gate_2": "approved"}),
    )

    assert [(line["event"], line["gate"]) for line in lines()] == [("gate.approve", "gate_2")]


def test_a_change_that_approves_nothing_writes_no_line(lines) -> None:
    session = _session()

    session_service.update_session(_Db(), session, SessionUpdate(metadata={"title": "x"}))
    session_service.update_session(
        _Db(), session, SessionUpdate(gate_statuses={"gate_1": "pending"})
    )

    assert lines() == []


def test_reopening_a_gate_writes_who_started_it_and_the_gates_taken_back(lines) -> None:
    session = _session({"gate_1": "approved", "gate_2": "approved"}, step=10)

    session_service.reopen_gate(
        _Db(), session, "gate_1", reason="Lisää kenttä: toimittaja", by="agent"
    )

    [line] = lines()
    assert line["event"] == "gate.reopen"
    assert line["gate"] == "gate_1"
    assert line["by"] == "agent"
    assert line["gates"] == ["gate_1", "gate_2"]
    _assert_who_when_where(line, session.id)
    # The reason is the user's own text: the session keeps it, the line does not.
    assert "toimittaja" not in json.dumps(line)


def test_a_session_owned_by_an_address_is_named_by_no_one(lines) -> None:
    session = _session(user_id="person@example.org")

    session_service.update_session(
        _Db(), session, SessionUpdate(gate_statuses={"gate_1": "approved"})
    )

    [line] = lines()
    assert line["actor"] is None
    assert "example.org" not in json.dumps(line)


def test_an_input_line_carries_the_kind_and_size_but_not_the_name_or_content(lines) -> None:
    session = _session(step=10)

    audit.input_uploaded(
        session, audit.CASE_INPUT_UPLOAD, kind="pdf", size=len(FILE_BYTES), case_id="c-1"
    )

    [line] = lines()
    assert line["event"] == "case.input.upload"
    assert line["case"] == "c-1"
    assert line["step"] == 10
    assert line["kind"] == "pdf"
    assert line["bytes"] == len(FILE_BYTES)
    assert line["source"] == "upload"
    _assert_who_when_where(line, session.id)


# ---------------------------------------------------------------------------
# Through the routes
# ---------------------------------------------------------------------------


def _no_file_in(line: dict) -> None:
    text = json.dumps(line)
    assert FILE_NAME not in text
    assert "toimittajan" not in text
    assert "secret invoice" not in text


def _created(client) -> dict:
    return client.post("/sessions", json={"user_id": OWNER, "title": "Audit"}).json()


@requires_postgres
def test_the_gate_route_writes_the_approval(client, lines) -> None:
    created = _created(client)
    write_gate_artifacts(created["output_dir"], "gate_1")
    client.patch(f"/sessions/{created['id']}", json={"step": 4})

    res = client.patch(f"/sessions/{created['id']}", json={"gate_statuses": {"gate_1": "approved"}})

    assert res.status_code == 200
    approvals = [line for line in lines() if line["event"] == "gate.approve"]
    assert [line["gate"] for line in approvals] == ["gate_1"]
    _assert_who_when_where(approvals[0], created["id"])


@requires_postgres
def test_a_refused_approval_writes_no_line(client, lines) -> None:
    created = _created(client)

    res = client.patch(f"/sessions/{created['id']}", json={"gate_statuses": {"gate_1": "approved"}})

    assert res.status_code >= 400
    assert [line for line in lines() if line["event"] == "gate.approve"] == []


@requires_postgres
def test_the_reopen_route_writes_the_reopening(client, lines) -> None:
    created = _created(client)
    sid = created["id"]
    write_gate_artifacts(created["output_dir"], "gate_1")
    client.patch(f"/sessions/{sid}", json={"step": 4})
    client.patch(f"/sessions/{sid}", json={"gate_statuses": {"gate_1": "approved"}})

    res = client.post(f"/sessions/{sid}/gates/1/reopen", json={"reason": "Lisää kenttä"})

    assert res.status_code == 200
    [line] = [line for line in lines() if line["event"] == "gate.reopen"]
    assert (line["gate"], line["by"]) == ("gate_1", "user")
    _assert_who_when_where(line, sid)
    assert "Lisää" not in json.dumps(line)


@requires_postgres
def test_a_poc_test_file_upload_writes_a_line_without_its_name(client, db_session, lines) -> None:
    from test_poc_endpoints import _write_poc

    created = _created(client)
    sid = created["id"]
    write_gate_artifacts(created["output_dir"], "gate_2")
    client.patch(f"/sessions/{sid}", json={"gate_statuses": {"gate_2": "approved"}})
    out = session_service.get_session(db_session, uuid.UUID(sid)).output_dir
    _write_poc(out)

    res = client.post(
        f"/sessions/{sid}/poc/input", files={"file": (FILE_NAME, FILE_BYTES, "application/pdf")}
    )

    assert res.status_code == 201
    [line] = [line for line in lines() if line["event"] == "poc.input.upload"]
    assert line["kind"] == "pdf"
    assert line["bytes"] == res.json()["bytes"]
    _assert_who_when_where(line, sid)
    _no_file_in(line)


@requires_postgres
def test_a_case_input_upload_writes_a_line_without_its_name(client, db_session, lines) -> None:
    from test_cases import _session_with_package

    sid = _session_with_package(client, db_session)
    # That helper's owner is a plain test id; this test's lines name OWNER.
    session = session_service.get_session(db_session, uuid.UUID(sid))
    session.user_id = OWNER
    db_session.commit()
    case = client.post(f"/sessions/{sid}/cases").json()
    wav = b"RIFF....WAVE secret invoice line"

    res = client.post(
        f"/sessions/{sid}/cases/{case['id']}/inputs",
        files={"file": ("toimittajan_puhelu.wav", wav, "audio/wav")},
    )

    assert res.status_code == 201
    [line] = [line for line in lines() if line["event"] == "case.input.upload"]
    assert line["case"] == case["id"]
    assert line["source"] == "upload"
    _assert_who_when_where(line, sid)
    _no_file_in(line)
