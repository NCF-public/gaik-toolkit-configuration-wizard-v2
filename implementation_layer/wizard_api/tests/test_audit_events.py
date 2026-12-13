"""The API writes an audit record for each gate decision, each stored input file and an import.

A record names who acted (the requesting user's owner id, never an e-mail
address or another value; no one for a call with the service token alone, or
for the agent and the API acting for the session's owner), the session, the
gate or the step, and the outcome with a refusal's code; never a file name,
the user's own text or anything read from a file. Records are written at INFO
and reach the collector whatever the API's log levels are, with their fields
as attributes that survive the export's text scrubbing.

The first tests run the services on a stand-in database; the ones marked
``requires_postgres`` go through the routes.
"""

from __future__ import annotations

import contextlib
import logging
import sys
import uuid
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from helpers import requires_postgres, write_gate_artifacts
from wizard_api import audit, telemetry
from wizard_api.ownership import USER_HEADER
from wizard_api.schemas.session import SessionUpdate
from wizard_api.services import session_service

OWNER = "o_" + "5e" * 16
AS_OWNER = {USER_HEADER: OWNER}
FILE_NAME = "toimittajan_lasku_2026.pdf"
FILE_BYTES = b"%PDF-1.7 secret invoice line"
ALL_PENDING = {key: "pending" for key in ("gate_1", "gate_2", "gate_3", "gate_4")}


class _Db:
    """Enough of a database session for the gate writes: nothing is stored."""

    def refresh(self, obj, with_for_update: bool = False) -> None:
        pass

    def commit(self) -> None:
        pass


def _session(
    gates: dict[str, str] | None = None,
    step: int = 4,
    user_id: str = OWNER,
    answer: str = "not_stored",
    notice: int = 3,
):
    """A session whose user answered the notice that names the audit records."""
    return SimpleNamespace(
        id=uuid.uuid4(),
        aiops_recording=answer,
        aiops_notice_version=notice,
        user_id=user_id,
        step=step,
        gate_statuses=ALL_PENDING | (gates or {}),
        session_metadata={"status": "active"},
        updated_at=None,
        active_version=None,
    )


def _fields(record: logging.LogRecord) -> dict:
    return {
        key: value
        for key, value in vars(record).items()
        if key.startswith("gaik.") or key.startswith("enduser.")
    }


@pytest.fixture
def records(caplog):
    caplog.set_level(logging.INFO, logger=audit.logger.name)

    def read(event: str | None = None) -> list[dict]:
        out = []
        for record in caplog.records:
            if record.name != audit.logger.name or record.levelno != logging.INFO:
                continue
            fields = _fields(record)
            assert record.getMessage() == f"audit.{fields['gaik.audit.event']}"
            fields["created"] = record.created
            if event is None or fields["gaik.audit.event"] == event:
                out.append(fields)
        return out

    return read


def _no_file_in(record: dict) -> None:
    text = repr(record)
    assert FILE_NAME not in text
    assert "toimittajan" not in text
    assert "secret invoice" not in text


def _as_user(record: dict, session_id) -> None:
    assert record["enduser.id"] == OWNER
    assert record["gaik.audit.caller"] == "user"
    assert record["gaik.session.id"] == str(session_id)
    assert record["gaik.trace_id"]
    assert record["created"] > 0


# ---------------------------------------------------------------------------
# Services, on a stand-in database
# ---------------------------------------------------------------------------


def test_approving_a_gate_names_the_caller_the_session_and_the_gate(records) -> None:
    session = _session()

    session_service.update_session(
        _Db(),
        session,
        SessionUpdate(gate_statuses={"gate_1": "approved"}),
        caller=audit.from_request(OWNER),
    )

    [record] = records()
    assert record["gaik.audit.event"] == "gate.approve"
    assert record["gaik.audit.outcome"] == "success"
    assert (record["gaik.gate"], record["gaik.gate.from"], record["gaik.gate.to"]) == (
        "gate_1",
        "pending",
        "approved",
    )
    _as_user(record, session.id)


def test_every_gate_status_a_request_changes_is_recorded(records) -> None:
    session = _session({"gate_1": "approved", "gate_2": "approved"}, step=9)

    session_service.update_session(
        _Db(),
        session,
        SessionUpdate(
            gate_statuses={"gate_1": "approved", "gate_2": "rejected", "gate_3": "approved"}
        ),
        caller=audit.from_request(OWNER),
    )
    session_service.update_session(
        _Db(),
        session,
        SessionUpdate(gate_statuses={"gate_3": "pending"}),
        caller=audit.from_request(OWNER),
    )

    seen = [
        (r["gaik.audit.event"], r["gaik.gate"], r["gaik.gate.from"], r["gaik.gate.to"])
        for r in records()
    ]
    # gate_1 stayed approved: nothing about it.
    assert seen == [
        ("gate.reject", "gate_2", "approved", "rejected"),
        ("gate.approve", "gate_3", "pending", "approved"),
        ("gate.reopen", "gate_3", "approved", "pending"),
    ]
    assert records("gate.reopen")[0]["gaik.gate.by"] == "patch"


def test_a_change_that_touches_no_gate_writes_nothing(records) -> None:
    session = _session()

    session_service.update_session(_Db(), session, SessionUpdate(metadata={"title": "x"}))
    session_service.update_session(
        _Db(), session, SessionUpdate(gate_statuses={"gate_1": "pending"})
    )

    assert records() == []


def test_a_reopening_by_the_user_names_them_and_the_gates_taken_back(records) -> None:
    session = _session({"gate_1": "approved", "gate_2": "approved"}, step=10)

    session_service.reopen_gate(
        _Db(),
        session,
        "gate_1",
        reason="Lisää kenttä: toimittaja",
        by="user",
        caller=audit.from_request(OWNER),
    )

    [record] = records()
    assert record["gaik.audit.event"] == "gate.reopen"
    assert (record["gaik.gate"], record["gaik.gate.by"]) == ("gate_1", "user")
    assert record["gaik.gate.taken_back"] == ["gate_1", "gate_2"]
    _as_user(record, session.id)
    # The reason is the user's own text: the session keeps it, the record does not.
    assert "toimittaja" not in repr(record)


@pytest.mark.parametrize(("by", "kind"), [("agent", "agent"), ("change", "system")])
def test_a_reopening_by_the_agent_or_a_change_is_not_put_on_the_user(records, by, kind) -> None:
    session = _session({"gate_1": "approved"}, step=9)

    session_service.reopen_gate(_Db(), session, "gate_1", by=by)

    [record] = records()
    assert "enduser.id" not in record
    assert record["gaik.audit.caller"] == kind
    # The pseudonymised session id ties it to its owner; the owner id is not repeated.
    assert OWNER not in repr(record)


@pytest.mark.parametrize("user_id", ["person@example.org", "case-user", "u_0123456789abcdef"])
def test_only_an_owner_id_is_named(records, user_id) -> None:
    session = _session(user_id=user_id)

    session_service.update_session(
        _Db(),
        session,
        SessionUpdate(gate_statuses={"gate_1": "approved"}),
        caller=audit.from_request(user_id),
    )

    [record] = records()
    assert "enduser.id" not in record
    assert record["gaik.audit.caller"] == "user"
    assert user_id not in repr(record)


def test_a_stored_input_record_has_its_kind_and_size_and_not_its_name(records) -> None:
    session = _session(step=10)

    # The name and the content are what a careless caller would add; the
    # record's fields are fixed, so neither can reach it.
    audit.input_stored(
        audit.CASE_INPUT_STORED,
        session,
        audit.from_request(OWNER),
        kind="pdf",
        size=len(FILE_BYTES),
        case_id="c-1",
    )

    [record] = records()
    assert record["gaik.audit.event"] == "case.input.stored"
    assert record["gaik.case.id"] == "c-1"
    assert record["gaik.step"] == 10
    assert record["gaik.input.kind"] == "pdf"
    assert record["gaik.input.bytes"] == len(FILE_BYTES)
    assert record["gaik.input.source"] == "upload"
    _as_user(record, session.id)
    _no_file_in(record)
    with pytest.raises(TypeError):
        audit.input_stored(  # type: ignore[call-arg]
            audit.CASE_INPUT_STORED,
            session,
            audit.from_request(OWNER),
            kind="pdf",
            size=1,
            name=FILE_NAME,
        )


def test_a_record_that_cannot_be_written_does_not_fail_the_action(
    records, caplog, monkeypatch
) -> None:
    def broken() -> str:
        raise RuntimeError("no trace id")

    monkeypatch.setattr(audit, "current_trace_id", broken)
    session = _session()

    session_service.update_session(
        _Db(), session, SessionUpdate(gate_statuses={"gate_1": "approved"})
    )

    assert session.gate_statuses["gate_1"] == "approved"
    assert records() == []
    [warning] = [r for r in caplog.records if r.name == audit.logger.name]
    assert warning.levelno == logging.WARNING
    assert warning.getMessage() == "an audit record for gate.approve could not be written"


def test_the_fields_survive_the_exports_text_scrubbing(records, caplog) -> None:
    session = _session()
    audit.write(audit.GATE_APPROVE, session, audit.from_request(OWNER), **{"gaik.gate": "x"})
    [record] = [r for r in caplog.records if r.name == audit.logger.name]

    out = telemetry.exportable_record(record)

    # Ids in a message are replaced by <id>; the record's are attributes, which
    # the collector pseudonymises, so they stay.
    assert out.getMessage() == "audit.gate.approve"
    assert getattr(out, "gaik.session.id") == str(session.id)
    assert getattr(out, "enduser.id") == OWNER
    assert getattr(out, "gaik.trace_id") == getattr(record, "gaik.trace_id")


@contextlib.contextmanager
def _a_process_of_its_own(monkeypatch):
    """Logging as a new process has it, with a collector that keeps what it is sent.

    Nothing is on the root, the API's loggers or the audit logger, so a record
    is printed or sent only by what the code under test installs: pytest's own
    capturing handlers are away for the block. Yields the collector's exporter.
    """
    from opentelemetry.exporter.otlp.proto.http import _log_exporter
    from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter

    memory = InMemoryLogRecordExporter()
    monkeypatch.setattr(_log_exporter, "OTLPLogExporter", lambda **kwargs: memory)
    monkeypatch.delenv("WIZARD_OTEL_LOG_LEVEL", raising=False)
    monkeypatch.delenv("WIZARD_LOG_LEVEL", raising=False)
    monkeypatch.setattr(telemetry, "_log_provider", None)
    loggers = [
        logging.getLogger(),
        logging.getLogger(telemetry.API_LOGGER),
        logging.getLogger(telemetry.AUDIT_LOGGER),
    ]
    kept = [(logger, logger.level, logger.handlers[:]) for logger in loggers]
    for logger in loggers:
        logger.handlers = []
    try:
        yield memory
    finally:
        provider = telemetry._log_provider
        for logger, level, handlers in kept:
            logger.handlers = handlers
            logger.setLevel(level)
        if provider is not None:
            provider.shutdown()


def test_audit_records_reach_the_collector_at_the_default_level(monkeypatch) -> None:
    """WIZARD_OTEL_LOG_LEVEL unset sends WARNING and above; audit records go too, once."""
    from opentelemetry.sdk.resources import Resource

    with _a_process_of_its_own(monkeypatch) as memory:
        telemetry._setup_logs(Resource.create({}))
        session_id = (session := _session()).id
        audit.write(audit.GATE_APPROVE, session, audit.from_request(OWNER))
        logging.getLogger("wizard_api.other").info("an ordinary INFO line")
        telemetry._log_provider.force_flush()

        exported = memory.get_finished_logs()
        bodies = [log.log_record.body for log in exported]
        assert bodies == ["audit.gate.approve"]
        attributes = dict(exported[0].log_record.attributes)
        assert attributes["gaik.session.id"] == str(session_id)
        assert attributes["enduser.id"] == OWNER


def _sink():
    """The collection sink's own parser, from this repository."""
    import importlib.util
    from pathlib import Path

    root = Path(__file__).resolve().parents[3]
    path = root / "gaik-aiops/shared/collection/sink/collection_sink/otlp.py"
    spec = importlib.util.spec_from_file_location("collection_sink_otlp", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_the_collection_sink_files_the_record_as_audit(monkeypatch) -> None:
    """What the API exports is what the sink reads as an audit event, not as a plain log line."""
    from opentelemetry.sdk.resources import Resource

    with _a_process_of_its_own(monkeypatch) as memory:
        telemetry._setup_logs(Resource.create({}))
        caller = audit.from_request(OWNER)
        audit.write(audit.GATE_APPROVE, _session(), caller, **{"gaik.gate": "gate_2"})
        telemetry._log_provider.force_flush()
        [exported] = memory.get_finished_logs()
        attributes = dict(exported.log_record.attributes)

    sink = _sink()
    payload = {
        "resourceLogs": [
            {
                "resource": {
                    "attributes": [{"key": "service.name", "value": {"stringValue": "wizard-api"}}]
                },
                "scopeLogs": [
                    {
                        "logRecords": [
                            {
                                "attributes": [
                                    {"key": key, "value": {"stringValue": str(value)}}
                                    for key, value in attributes.items()
                                ]
                            }
                        ]
                    }
                ],
            }
        ]
    }
    batch = sink.parse_logs(payload, sink.Retention(audit_days=365, log_days=30))

    assert batch.logs == [] and batch.rejected == 0
    [row] = batch.audit
    assert row.event_name == "gate.approve" and row.outcome == "success"
    assert row.attributes["gaik.gate"] == "gate_2"
    assert (row.retention_until - row.event_time).days == 365


@pytest.mark.parametrize(
    ("answer", "notice"),
    [("not_stored", 2), ("stored", 2), ("not_stored", 1), ("not_asked", 1), ("not_asked", 3)],
)
def test_a_session_not_told_of_audit_records_is_named_in_none(records, answer, notice) -> None:
    """Notices 1 and 2 said nothing with the session's id is kept unless allowed.

    Decided: only a session whose user answered the notice that names the audit
    records (version 3 on) gets them; an older session and one nobody has asked
    leave no record of a gate decision, a refusal or a stored input."""
    session = _session(answer=answer, notice=notice)
    caller = audit.from_request(OWNER)

    session_service.update_session(
        _Db(), session, SessionUpdate(gate_statuses={"gate_1": "approved"}), caller=caller
    )
    audit.input_stored(audit.POC_INPUT_STORED, session, caller, kind="pdf", size=3)
    audit.gate_refused(session, caller, "gate_2", "approved", HTTPException(409, "no"))

    assert records() == []


def test_the_operators_import_is_recorded_whatever_the_session_answered(records) -> None:
    """An imported copy has not been asked yet; the record is of the operator's act."""
    session = _session(answer="not_asked", notice=1)

    audit.write(audit.SESSION_IMPORT, session, audit.Caller("operator"), whatever_was_answered=True)

    [record] = records("session.import")
    assert record["gaik.session.id"] == str(session.id) and "enduser.id" not in record


def test_a_session_that_is_not_stored_still_gets_its_audit_record(monkeypatch) -> None:
    """The storage answer decides the session's spans, not its audit records.

    The notice the user answered (version 3) says audit records are kept with
    either answer (``recordingChoice`` in ``solution_wizard_v2/lib/i18n.ts``)."""
    from opentelemetry.sdk.resources import Resource

    session = _session(answer="not_stored", notice=3)
    with _a_process_of_its_own(monkeypatch) as memory:
        telemetry._setup_logs(Resource.create({}))
        # What a request of this session does: its spans stay in the pod.
        assert telemetry.name_session(session.id, stored=False) is False
        assert not telemetry.recording.allowed(session.id)

        session_service.update_session(
            _Db(),
            session,
            SessionUpdate(gate_statuses={"gate_1": "approved"}),
            caller=audit.from_request(OWNER),
        )
        telemetry._log_provider.force_flush()

        [exported] = memory.get_finished_logs()
    assert exported.log_record.body == "audit.gate.approve"
    attributes = dict(exported.log_record.attributes)
    assert attributes["gaik.session.id"] == str(session.id)
    assert attributes["enduser.id"] == OWNER
    assert (attributes["gaik.gate"], attributes["gaik.gate.to"]) == ("gate_1", "approved")


# ---------------------------------------------------------------------------
# Records of the account's use
# ---------------------------------------------------------------------------


def test_an_account_record_names_the_session_only_where_its_user_was_told(records) -> None:
    told = _session(answer="stored", notice=3)
    earlier = _session(answer="not_stored", notice=2)
    caller = audit.from_request(OWNER)

    for session in (told, earlier, None):
        audit.write_account(audit.USAGE_COST, session, caller, **{"gaik.cost.usd": 0.25})

    first, second, third = records("usage.cost")
    assert first["gaik.session.id"] == str(told.id)
    for record in (second, third):
        # Who and what, but not in which session.
        assert "gaik.session.id" not in record
        assert record["enduser.id"] == OWNER and record["gaik.cost.usd"] == 0.25


def test_a_removed_session_is_recorded_from_what_was_read_before(records) -> None:
    """Once removed, the row cannot say whether its user was told; ``ref`` is read first."""
    session = _session(answer="not_stored", notice=3)
    removed = audit.ref(session)
    del session.aiops_recording, session.aiops_notice_version

    audit.write_account(
        audit.SESSION_DELETE,
        removed,
        audit.from_request(OWNER),
        **{"gaik.audit.reason": "owner"},
    )

    [record] = records("session.delete")
    assert record["gaik.session.id"] == str(removed.id)
    assert record["gaik.audit.reason"] == "owner"
    assert audit.ref(None) is None


def test_a_record_without_a_user_or_a_session_names_neither(records) -> None:
    audit.write_account(
        audit.TOKEN_REJECTED,
        None,
        audit.Caller("unknown"),
        outcome="denied",
        code="bad_token",
        **{"gaik.http.method": "GET"},
    )

    [record] = records("auth.token_rejected")
    assert record["gaik.audit.caller"] == "unknown" and record["gaik.audit.code"] == "bad_token"
    assert "gaik.session.id" not in record and "enduser.id" not in record


def test_the_agents_budget_stop_is_recorded_without_its_session(records) -> None:
    from wizard_api.services import agent_service

    list(agent_service._budget_stop({"budget_from_caps": True}, "", []))

    [record] = records("usage.budget_stop")
    assert record["gaik.usage.limit"] == "usage_cap" and record["gaik.audit.outcome"] == "denied"
    assert record["gaik.audit.caller"] == "agent" and "gaik.session.id" not in record


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["purge", "--apply"], {"gaik.operator.command": "purge", "gaik.operator.apply": True}),
        (["prune-runs"], {"gaik.operator.command": "prune-runs", "gaik.operator.apply": False}),
        (
            ["delete", "0b0b0b0b-0000-4000-8000-000000000000", "--reason", "owner-left"],
            {"gaik.operator.command": "delete", "gaik.audit.reason": "owner-left"},
        ),
    ],
)
def test_an_operators_command_is_recorded_without_what_it_was_given(
    monkeypatch, records, argv, expected
) -> None:
    """Which command, whether it changed anything and a delete's reason; never a session."""
    from wizard_api import session_admin

    monkeypatch.setattr(session_admin, "_run", lambda parser, args: None)
    monkeypatch.setattr(telemetry, "setup_for_command", lambda: None)
    monkeypatch.setattr(session_admin, "_flush_records", lambda: None)

    session_admin.main(argv)

    [record] = records("operator.session_admin")
    assert expected.items() <= record.items()
    assert record["gaik.audit.outcome"] == "success" and record["gaik.audit.caller"] == "operator"
    assert "gaik.session.id" not in record and "enduser.id" not in record


def test_an_operators_command_that_fails_is_recorded_as_an_error(monkeypatch, records) -> None:
    from wizard_api import session_admin

    def refused(parser, args) -> None:
        raise SystemExit("not deleted: session_busy")

    monkeypatch.setattr(session_admin, "_run", refused)
    monkeypatch.setattr(telemetry, "setup_for_command", lambda: None)
    monkeypatch.setattr(session_admin, "_flush_records", lambda: None)

    with pytest.raises(SystemExit):
        session_admin.main(["protect", "0b0b0b0b-0000-4000-8000-000000000000", "--off"])

    [record] = records("operator.session_admin")
    assert record["gaik.audit.outcome"] == "error" and record["gaik.audit.reason"] == "off"


# ---------------------------------------------------------------------------
# The operator command, a process of its own
# ---------------------------------------------------------------------------


def _an_import_that_only_writes_its_record(monkeypatch) -> uuid.UUID:
    """Stand in for the import itself, which needs the database; the record is real."""
    from wizard_api import session_admin

    session_id = uuid.uuid4()

    def imported(path: str, user: str, title: str | None) -> None:
        audit.write(
            audit.SESSION_IMPORT,
            SimpleNamespace(id=session_id),
            audit.Caller("operator"),
            whatever_was_answered=True,
        )

    monkeypatch.setattr(session_admin, "import_session", imported)
    return session_id


def _without_a_collector(monkeypatch) -> None:
    for name in ("OTEL_EXPORTER_OTLP_ENDPOINT", "OTEL_EXPORTER_OTLP_LOGS_ENDPOINT"):
        monkeypatch.delenv(name, raising=False)


@pytest.mark.parametrize("level", [None, "WARNING"])
def test_the_import_command_prints_its_audit_record_once(monkeypatch, capsys, level) -> None:
    """Whatever WIZARD_LOG_LEVEL is, and with no collector to send it to."""
    from wizard_api import session_admin

    _an_import_that_only_writes_its_record(monkeypatch)
    _without_a_collector(monkeypatch)
    with _a_process_of_its_own(monkeypatch) as memory:
        if level:
            monkeypatch.setenv("WIZARD_LOG_LEVEL", level)

        session_admin.main(["import", "copy.zip", "--user", OWNER])

        assert telemetry._log_provider is None
        assert memory.get_finished_logs() == ()
    lines = [line for line in capsys.readouterr().err.splitlines() if "audit." in line]
    # The import's own record, then the record of the operator's command.
    assert [line.rsplit(" ", 1)[-1] for line in lines] == [
        "audit.session.import",
        "audit.operator.session_admin",
    ]
    assert all(" INFO wizard_api.audit: " in line for line in lines)


def test_the_import_command_sends_its_audit_record_before_it_exits(monkeypatch, capsys) -> None:
    from wizard_api import session_admin

    session_id = _an_import_that_only_writes_its_record(monkeypatch)
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_LOGS_ENDPOINT", "http://127.0.0.1:9/v1/logs")
    with _a_process_of_its_own(monkeypatch) as memory:
        session_admin.main(["import", "copy.zip", "--user", OWNER])

        # Nothing here flushes: what the command left queued would be lost with it.
        exported, command = memory.get_finished_logs()
    assert exported.log_record.body == "audit.session.import"
    attributes = dict(exported.log_record.attributes)
    assert attributes["gaik.session.id"] == str(session_id)
    assert attributes["gaik.audit.caller"] == "operator"
    assert "audit.session.import" in capsys.readouterr().err
    # The command's own record names the command and no session.
    assert command.log_record.body == "audit.operator.session_admin"
    of_command = dict(command.log_record.attributes)
    assert of_command["gaik.operator.command"] == "import"
    assert of_command["gaik.audit.outcome"] == "success"
    assert of_command["gaik.audit.caller"] == "operator"
    assert "gaik.session.id" not in of_command and "enduser.id" not in of_command


def test_an_import_that_fails_still_sends_what_was_recorded(monkeypatch) -> None:
    from wizard_api import session_admin

    def refused(path: str, user: str, title: str | None) -> None:
        audit.write(
            audit.SESSION_IMPORT,
            SimpleNamespace(id=uuid.uuid4()),
            audit.Caller("operator"),
            outcome="error",
            whatever_was_answered=True,
        )
        raise SystemExit("not imported: the archive is not an export")

    monkeypatch.setattr(session_admin, "import_session", refused)
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_LOGS_ENDPOINT", "http://127.0.0.1:9/v1/logs")
    with _a_process_of_its_own(monkeypatch) as memory:
        with pytest.raises(SystemExit):
            session_admin.main(["import", "copy.zip", "--user", OWNER])

        _, command = memory.get_finished_logs()
    assert dict(command.log_record.attributes)["gaik.audit.outcome"] == "error"


def test_an_export_that_cannot_be_set_up_does_not_fail_the_import(monkeypatch, capsys) -> None:
    from wizard_api import session_admin

    def broken(resource) -> None:
        raise RuntimeError("no exporter")

    _an_import_that_only_writes_its_record(monkeypatch)
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_LOGS_ENDPOINT", "http://127.0.0.1:9/v1/logs")
    with _a_process_of_its_own(monkeypatch):
        monkeypatch.setattr(telemetry, "_setup_logs", broken)

        session_admin.main(["import", "copy.zip", "--user", OWNER])

    printed = capsys.readouterr().err
    assert "the log export could not be set up" in printed
    assert "audit.session.import" in printed


_COMMAND_WITH_A_STAND_IN_IMPORT = """
from wizard_api import audit, session_admin

def imported(path, user, title):
    copy = type("Copy", (), {"id": "s-1"})()
    audit.write(audit.SESSION_IMPORT, copy, audit.Caller("operator"), whatever_was_answered=True)

session_admin.import_session = imported
session_admin.main(["import", "copy.zip", "--user", "someone"])
"""


def test_the_import_command_run_as_a_process_prints_its_audit_record() -> None:
    """As an operator starts it: a new interpreter, no handler but the ones it installs."""
    import os
    import subprocess
    import sys

    env = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith("OTEL_") and name != "WIZARD_LOG_LEVEL"
    }
    ran = subprocess.run(  # noqa: S603 - this interpreter, a fixed script
        [sys.executable, "-c", _COMMAND_WITH_A_STAND_IN_IMPORT],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert ran.returncode == 0, ran.stderr
    lines = [line for line in ran.stderr.splitlines() if "audit." in line]
    assert [line.rsplit(" ", 1)[-1] for line in lines] == [
        "audit.session.import",
        "audit.operator.session_admin",
    ]


# ---------------------------------------------------------------------------
# Through the routes
# ---------------------------------------------------------------------------


#: The answer to the notice that names the audit records; a session without it gets none.
ANSWERED = {"aiops_recording": "not_stored", "notice_version": 3}


def _created(client) -> dict:
    res = client.post("/sessions", json={"user_id": OWNER, "title": "Audit"}, headers=AS_OWNER)
    assert res.status_code == 201, res.text
    created = res.json()
    answer = client.post(f"/sessions/{created['id']}/recording", json=ANSWERED, headers=AS_OWNER)
    assert answer.status_code == 200, answer.text
    return created


def _at_gate_1(client) -> dict:
    created = _created(client)
    write_gate_artifacts(created["output_dir"], "gate_1")
    client.patch(f"/sessions/{created['id']}", json={"step": 4}, headers=AS_OWNER)
    return created


@requires_postgres
def test_the_gate_route_records_the_approval_with_the_callers_trace_id(client, records) -> None:
    sid = _at_gate_1(client)["id"]

    res = client.patch(
        f"/sessions/{sid}",
        json={"gate_statuses": {"gate_1": "approved"}},
        headers={**AS_OWNER, "x-trace-id": "trace-audit-0001"},
    )

    assert res.status_code == 200
    [record] = records("gate.approve")
    _as_user(record, sid)
    assert record["gaik.trace_id"] == "trace-audit-0001"


@requires_postgres
def test_an_approval_with_the_service_token_alone_names_no_one(client, records) -> None:
    sid = _at_gate_1(client)["id"]

    res = client.patch(f"/sessions/{sid}", json={"gate_statuses": {"gate_1": "approved"}})

    assert res.status_code == 200
    [record] = records("gate.approve")
    assert "enduser.id" not in record
    assert record["gaik.audit.caller"] == "service"


@requires_postgres
def test_a_refused_approval_is_recorded_with_its_code(client, records) -> None:
    sid = _created(client)["id"]

    res = client.patch(
        f"/sessions/{sid}", json={"gate_statuses": {"gate_1": "approved"}}, headers=AS_OWNER
    )

    assert res.status_code == 409
    [record] = records("gate.approve")
    assert record["gaik.audit.outcome"] == "denied"
    assert record["gaik.audit.code"] == res.json()["detail"]["error"]
    _as_user(record, sid)


@requires_postgres
def test_the_reopen_route_records_the_reopening_and_a_refusal(client, records) -> None:
    sid = _at_gate_1(client)["id"]
    client.patch(
        f"/sessions/{sid}", json={"gate_statuses": {"gate_1": "approved"}}, headers=AS_OWNER
    )

    res = client.post(
        f"/sessions/{sid}/gates/1/reopen", json={"reason": "Lisää kenttä"}, headers=AS_OWNER
    )
    refused = client.post(f"/sessions/{sid}/gates/3/reopen", headers=AS_OWNER)

    assert res.status_code == 200 and refused.status_code == 409
    done, denied = records("gate.reopen")
    assert (done["gaik.gate"], done["gaik.gate.by"], done["gaik.audit.outcome"]) == (
        "gate_1",
        "user",
        "success",
    )
    _as_user(done, sid)
    assert "Lisää" not in repr(done)
    assert (denied["gaik.gate"], denied["gaik.audit.outcome"], denied["gaik.audit.code"]) == (
        "gate_3",
        "denied",
        "gate_not_approved",
    )


def _with_package(client, db_session) -> str:
    from test_poc_endpoints import _write_poc

    created = _created(client)
    sid = created["id"]
    write_gate_artifacts(created["output_dir"], "gate_2")
    client.patch(f"/sessions/{sid}", json={"gate_statuses": {"gate_2": "approved"}})
    _write_poc(session_service.get_session(db_session, uuid.UUID(sid)).output_dir)
    return sid


@requires_postgres
def test_a_stored_poc_test_file_is_recorded_without_its_name(client, db_session, records) -> None:
    sid = _with_package(client, db_session)

    res = client.post(
        f"/sessions/{sid}/poc/input",
        files={"file": (FILE_NAME, FILE_BYTES, "application/pdf")},
        headers=AS_OWNER,
    )

    assert res.status_code == 201
    [record] = records("poc.input.stored")
    assert record["gaik.input.kind"] == "pdf"
    assert record["gaik.input.bytes"] == res.json()["bytes"]
    _as_user(record, sid)
    _no_file_in(record)


@requires_postgres
def test_a_refused_poc_test_file_is_recorded_as_refused(client, db_session, records) -> None:
    sid = _with_package(client, db_session)

    res = client.post(
        f"/sessions/{sid}/poc/input",
        files={"file": ("toimittajan_lasku.exe", FILE_BYTES, "application/octet-stream")},
        headers=AS_OWNER,
    )

    assert res.status_code == 415
    [record] = records("poc.input.stored")
    assert record["gaik.audit.outcome"] == "denied"
    assert record["gaik.audit.code"] == "input_type_not_accepted"
    assert "gaik.input.bytes" not in record
    _as_user(record, sid)
    _no_file_in(record)


def _case_session(client, db_session) -> str:
    from test_cases import _session_with_package

    sid = _session_with_package(client, db_session)
    # That helper's owner is a plain test id; these records name OWNER.
    session = session_service.get_session(db_session, uuid.UUID(sid))
    session.user_id = OWNER
    session.aiops_recording, session.aiops_notice_version = "not_stored", 3
    db_session.commit()
    return sid


@requires_postgres
def test_a_stored_case_input_is_recorded_without_its_name(client, db_session, records) -> None:
    sid = _case_session(client, db_session)
    case = client.post(f"/sessions/{sid}/cases", headers=AS_OWNER).json()

    res = client.post(
        f"/sessions/{sid}/cases/{case['id']}/inputs",
        files={
            "file": ("toimittajan_puhelu.wav", b"RIFF....WAVE secret invoice line", "audio/wav")
        },
        headers=AS_OWNER,
    )

    assert res.status_code == 201
    [record] = records("case.input.stored")
    assert (record["gaik.case.id"], record["gaik.input.source"]) == (case["id"], "upload")
    _as_user(record, sid)
    _no_file_in(record)


@requires_postgres
def test_a_poc_test_file_chosen_for_a_case_is_recorded(client, db_session, records) -> None:
    sid = _case_session(client, db_session)
    out = session_service.get_session(db_session, uuid.UUID(sid)).output_dir
    with open(f"{out}/poc/sample_input/developer.wav", "wb") as fh:
        fh.write(b"RIFF....WAVE")
    case = client.post(f"/sessions/{sid}/cases", headers=AS_OWNER).json()

    res = client.post(
        f"/sessions/{sid}/cases/{case['id']}/inputs/from-poc",
        json={"filename": "developer.wav"},
        headers=AS_OWNER,
    )

    assert res.status_code == 201, res.text
    [record] = records("case.input.stored")
    assert (record["gaik.case.id"], record["gaik.input.source"]) == (case["id"], "poc")
    _as_user(record, sid)
    assert "developer" not in repr(record)


@requires_postgres
def test_an_import_records_the_gates_it_copied(client, db_session, records, tmp_path) -> None:
    from wizard_api.models import WizardSession
    from wizard_api.services import session_export, session_import

    sid = _at_gate_1(client)["id"]
    client.patch(
        f"/sessions/{sid}", json={"gate_statuses": {"gate_1": "approved"}}, headers=AS_OWNER
    )
    row = db_session.get(WizardSession, uuid.UUID(sid))
    target = tmp_path / "copy.zip"
    with open(target, "wb") as out:
        session_export.write_archive(row, out)

    copy = session_import.import_archive(db_session, target, OWNER)

    [record] = records("session.import")
    assert record["gaik.session.id"] == str(copy.id)
    assert "enduser.id" not in record
    assert record["gaik.audit.caller"] == "operator"
    assert OWNER not in repr(record)
    assert record["gaik.gate.statuses"] == [
        "gate_1=approved",
        "gate_2=pending",
        "gate_3=pending",
        "gate_4=pending",
    ]


# ---------------------------------------------------------------------------
# The account's use, through the routes
# ---------------------------------------------------------------------------

OTHER = "o_" + "6f" * 16


@requires_postgres
def test_starting_a_session_is_recorded_without_the_session_until_its_user_is_told(
    client, records
) -> None:
    res = client.post("/sessions", json={"user_id": OWNER, "title": "Audit"}, headers=AS_OWNER)
    assert res.status_code == 201, res.text

    [record] = records("session.create")
    assert record["enduser.id"] == OWNER and record["gaik.audit.outcome"] == "success"
    # Nobody has answered the storing question of a session this new.
    assert "gaik.session.id" not in record


@requires_postgres
def test_a_request_for_someone_elses_session_is_recorded_on_the_requester(client, records) -> None:
    sid = _created(client)["id"]

    res = client.get(f"/sessions/{sid}", headers={USER_HEADER: OTHER})

    assert res.status_code == 404
    [record] = records("authz.denied")
    assert record["enduser.id"] == OTHER and record["gaik.audit.code"] == "not_owner"
    assert record["gaik.audit.outcome"] == "denied" and record["gaik.http.method"] == "GET"
    assert record["gaik.session.id"] == sid


@requires_postgres
def test_removing_a_session_is_recorded_with_its_reason(client, records) -> None:
    sid = _created(client)["id"]

    res = client.delete(f"/sessions/{sid}", headers=AS_OWNER)

    assert res.status_code == 204, res.text
    [record] = records("session.delete")
    assert record["gaik.session.id"] == sid and record["enduser.id"] == OWNER
    assert record["gaik.audit.reason"] == "owner" and record["gaik.audit.outcome"] == "success"
    assert record["gaik.audit.caller"] == "user"


@requires_postgres
@pytest.mark.parametrize(
    ("reason", "caller"),
    [
        ("data-subject-request", "operator"),
        ("owner-left", "operator"),
        ("other", "operator"),
        ("retention", "system"),
    ],
)
def test_a_removal_by_session_admin_is_not_recorded_as_the_owners(
    client, records, reason, caller
) -> None:
    """session_admin deletes with the owner's id so the owner check passes; the
    record must still say the operator or the retention schedule acted."""
    sid = _created(client)["id"]

    res = client.delete(f"/sessions/{sid}?reason={reason}", headers=AS_OWNER)

    assert res.status_code == 204, res.text
    [record] = records("session.delete")
    assert record["gaik.audit.caller"] == caller
    assert "enduser.id" not in record
    assert record["gaik.audit.reason"] == reason and record["gaik.session.id"] == sid


@requires_postgres
def test_a_turns_cost_is_recorded_with_the_totals_it_brought(client, db_session, records) -> None:
    from wizard_api.services import usage_caps

    sid = _created(client)["id"]
    session = session_service.get_session(db_session, uuid.UUID(sid))

    usage_caps.record_cost(db_session, OWNER, 0.5, session=session)

    [record] = records("usage.cost")
    assert record["gaik.session.id"] == sid and record["enduser.id"] == OWNER
    assert record["gaik.cost.usd"] == 0.5 and record["gaik.cost.session_total_usd"] == 0.5
    assert record["gaik.cost.user_total_usd"] >= 0.5
    assert record["gaik.cost.deployment_total_usd"] >= 0.5
