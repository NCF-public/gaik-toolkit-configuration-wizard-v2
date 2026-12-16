"""Gate 3 stays closed while the last test run waits for a person's decision.

A PoC with a human review step runs twice: the first run proposes and stops with
``pending_review.json`` (exit 0), the second applies the reviewer's decisions and
writes the result. The first run counted as "a successful run", so Gate 3 could be
approved with nothing saved or exported. Seen in the rerun of the maintainers' nine
test cases (15 Dec 2026): 9 of 15 sessions ended on a run that still waited.
"""

import json
import os
import uuid
from datetime import UTC, datetime

import pytest
from conftest import requires_postgres
from fastapi import HTTPException
from test_run_package import (  # noqa: F401
    _approve,
    _approve_gate_3,
    _session,
    _session_at_the_poc_step,
    _write_package,
    sandbox,
)
from wizard_api.db import SessionLocal
from wizard_api.routers import sessions as sessions_router
from wizard_api.schemas.session import SessionUpdate
from wizard_api.services import (
    agent_service,
    case_service,
    run_context,
    session_service,
    user_tiers,
)
from wizard_api.services.sandbox_runner import RunStatus

PASSED_PACKAGE = session_service.SUCCESSFUL_RUN_PACKAGE_KEY
RECORD = {"supplier": "Polar Bakery Oy", "total": "5001.00"}


def _log(*files) -> str:
    lines = ["starting", "=== POC OUTPUT BEGIN ==="]
    for name, body in files:
        lines += [f"--- output/{name} ---", body, ""]
    return "\n".join(lines + ["=== POC OUTPUT END ==="])


def _pending(*records) -> str:
    items = [
        {"item": f"invoice{n}.pdf", "proposed": record, "questions": [], "conflicts": []}
        for n, record in enumerate(records)
    ]
    return json.dumps({"review_step": "approve", "package": "abc", "items": items})


def _save_run(output_dir, run_id: str, log: str) -> dict:
    return run_context.save(
        str(output_dir), run_id, RunStatus(run_id, "succeeded", exit_code=0), log
    )


def _tested_session(tmp_path, run_id: str = "run-1"):
    poc = _write_package(str(tmp_path))
    tested = sessions_router._approved_package_digest(poc)
    return _session(tmp_path, last_successful_run=run_id, **{PASSED_PACKAGE: tested})


def test_a_saved_run_says_how_many_items_wait_for_a_decision(tmp_path) -> None:
    waiting = _save_run(tmp_path, "run-1", _log(("pending_review.json", _pending(RECORD, RECORD))))
    done = _save_run(tmp_path, "run-2", _log(("invoices.json", json.dumps([RECORD]))))

    assert waiting["pending_items"] == 2
    assert done["pending_items"] == 0
    assert run_context.saved(str(tmp_path), "run-1")["pending_items"] == 2


@pytest.mark.parametrize(("said", "waiting"), [("PENDING REVIEW: 60 item(s)", 60), ("done", 1)])
def test_a_review_file_cut_in_the_log_still_counts(tmp_path, said: str, waiting: int) -> None:
    """The printed copy is cut at 64 KB: it did not parse and counted as nothing waiting."""
    whole = _pending(*({**RECORD, "note": "x" * 2000} for _ in range(60)))
    cut = whole[: case_service.OUTPUT_FILE_LIMIT]
    saved = _save_run(tmp_path, "run-1", f"{said}\n" + _log(("pending_review.json", cut)))

    assert saved["pending_items"] == waiting


def test_the_whole_review_file_is_counted_when_the_printed_one_is_cut() -> None:
    whole = _pending(RECORD, RECORD)
    name = "pending_review.json"
    count = case_service.items_left_waiting("", {name: whole[:20]}, {name: whole.encode()}, {name})

    assert count == 2


@pytest.mark.parametrize(
    ("body", "said", "waiting"),
    [
        ([{"item": "a"}, {"item": "b"}], "PENDING REVIEW: 2 item(s)", 2),
        ({"pending": [{"item": "a"}] * 3}, "PENDING REVIEW: 3 item(s)", 3),
        ({"items": {"a": {}, "b": {}}}, "PENDING REVIEW: 2 item(s)", 2),
        # No line to go by: something waits, and one is the least it can be.
        ([{"item": "a"}, {"item": "b"}], "done", 1),
        # Nothing waits.
        ({"package": "abc", "items": []}, "done", 0),
        ([], "done", 0),
        ({"package": "abc", "pending": []}, "done", 0),
        ({"package": "abc", "pending": [{"item": "a"}], "items": []}, "done", 1),
        ({"package": "abc", "items": []}, "PENDING REVIEW: 0 item(s)", 0),
    ],
)
def test_a_review_file_in_another_shape_still_counts(tmp_path, body, said, waiting) -> None:
    log = f"{said}\n" + _log(("pending_review.json", json.dumps(body)))

    assert _save_run(tmp_path, "run-1", log)["pending_items"] == waiting


def test_a_run_that_stopped_for_review_keeps_gate_3_closed(tmp_path, sandbox) -> None:  # noqa: F811
    session = _tested_session(tmp_path)
    _save_run(tmp_path, "run-1", _log(("pending_review.json", _pending(RECORD))))

    with pytest.raises(HTTPException) as refused:
        _approve_gate_3(session)
    assert refused.value.status_code == 409
    assert refused.value.detail == {
        "error": "gate_not_ready",
        "gate": "gate_3",
        "missing": "a test run that applied the reviewer's decisions",
        "reason": "review_pending",
        "waiting": 1,
        "message": (
            "The last test run left 1 item(s) waiting for a person's decision. "
            "Give the decisions in the chat and run the test again, or "
            "approve with those items left undecided."
        ),
    }


def test_a_run_that_left_some_items_waiting_keeps_gate_3_closed_too(tmp_path, sandbox) -> None:  # noqa: F811
    """A second pass that applied one decision and still asks about another."""
    session = _tested_session(tmp_path)
    log = _log(
        ("invoices.json", json.dumps([RECORD])),
        ("pending_review.json", _pending({"supplier": "Other Oy"})),
    )
    _save_run(tmp_path, "run-1", log)

    with pytest.raises(HTTPException) as refused:
        _approve_gate_3(session)
    assert refused.value.detail["reason"] == "review_pending"


def test_the_run_that_applied_the_decisions_opens_gate_3(tmp_path, sandbox) -> None:  # noqa: F811
    session = _tested_session(tmp_path, run_id="run-2")
    _save_run(tmp_path, "run-1", _log(("pending_review.json", _pending(RECORD))))
    _save_run(tmp_path, "run-2", _log(("invoices.json", json.dumps([RECORD]))))

    _approve_gate_3(session)


def test_a_run_without_a_review_step_opens_gate_3_as_before(tmp_path, sandbox) -> None:  # noqa: F811
    session = _tested_session(tmp_path)
    _save_run(tmp_path, "run-1", _log(("invoices.json", json.dumps([RECORD]))))

    _approve_gate_3(session)


def test_a_run_that_was_not_saved_opens_gate_3_as_before(tmp_path, sandbox) -> None:  # noqa: F811
    _approve_gate_3(_tested_session(tmp_path))


def test_a_run_saved_before_the_count_was_kept_opens_gate_3_as_before(tmp_path, sandbox) -> None:  # noqa: F811
    session = _tested_session(tmp_path)
    _save_run(tmp_path, "run-1", _log(("pending_review.json", _pending(RECORD))))
    path = os.path.join(run_context.run_dir(str(tmp_path), "run-1"), "run.json")
    with open(path, encoding="utf-8") as fh:
        summary = json.load(fh)
    del summary["pending_items"]
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(summary, fh)

    _approve_gate_3(session)


def test_without_a_sandbox_the_gate_is_not_held_for_a_review(tmp_path, monkeypatch) -> None:
    """No sandbox means no test run to wait for: Gate 3 opens on the package alone."""
    from wizard_api.services import sandbox_runner

    monkeypatch.setattr(sandbox_runner, "kubernetes_available", lambda: False)
    monkeypatch.delenv("WIZARD_GATE_READINESS", raising=False)
    session = _tested_session(tmp_path)
    _save_run(tmp_path, "run-1", _log(("pending_review.json", _pending(RECORD))))

    _approve_gate_3(session)


def _approve_leaving(session, items: int) -> None:
    sessions_router._check_gate_readiness(
        session,
        SessionUpdate(gate_statuses={"gate_3": "approved"}, accept_waiting_items=items),
    )


def test_the_user_may_leave_the_waiting_items_undecided(tmp_path, sandbox) -> None:  # noqa: F811
    """16 of 27 sessions never got past Gate 3: the refusal had no way on."""
    session = _tested_session(tmp_path)
    _save_run(tmp_path, "run-1", _log(("pending_review.json", _pending(RECORD, RECORD))))

    _approve_leaving(session, 2)


def test_leaving_fewer_items_than_wait_now_is_refused(tmp_path, sandbox) -> None:  # noqa: F811
    """A page read before the latest run never approves items it did not show."""
    session = _tested_session(tmp_path)
    _save_run(tmp_path, "run-1", _log(("pending_review.json", _pending(RECORD, RECORD))))

    with pytest.raises(HTTPException) as refused:
        _approve_leaving(session, 1)
    assert refused.value.detail["waiting"] == 2


def test_leaving_items_undecided_does_not_approve_a_changed_package(tmp_path, sandbox) -> None:  # noqa: F811
    session = _tested_session(tmp_path)
    _save_run(tmp_path, "run-1", _log(("pending_review.json", _pending(RECORD))))
    with open(os.path.join(str(tmp_path), "poc", "run_poc.py"), "a", encoding="utf-8") as fh:
        fh.write("# changed\n")

    with pytest.raises(HTTPException) as refused:
        _approve_leaving(session, 1)
    assert refused.value.detail["reason"] == "package_changed"


def test_the_wizard_is_told_not_to_ask_for_the_approval_while_items_wait(tmp_path, sandbox) -> None:  # noqa: F811
    session = _tested_session(tmp_path)
    _save_run(tmp_path, "run-1", _log(("pending_review.json", _pending(RECORD, RECORD))))

    note = sessions_router._gate3_waiting_note(session)
    assert note.startswith("[Gate 3 cannot be approved yet: 2 item(s)")
    assert "Do not ask the user to approve Gate 3" in note
    assert "Run the test again" in note
    assert "\n" not in note


def test_the_wizard_is_told_when_the_package_changed_after_the_run(tmp_path, sandbox) -> None:  # noqa: F811
    session = _tested_session(tmp_path)
    _save_run(tmp_path, "run-1", _log(("invoices.json", json.dumps([RECORD]))))
    assert sessions_router._gate3_waiting_note(session) is None

    with open(os.path.join(str(tmp_path), "poc", "run_poc.py"), "a", encoding="utf-8") as fh:
        fh.write("# changed\n")
    note = sessions_router._gate3_waiting_note(session)
    assert note.startswith("[Gate 3 cannot be approved yet: the package changed")


def test_the_wizard_is_told_what_an_approval_left_undecided(tmp_path, sandbox) -> None:  # noqa: F811
    session = _tested_session(tmp_path)
    _save_run(tmp_path, "run-1", _log(("pending_review.json", _pending(RECORD))))
    session.gate_statuses["gate_3"] = "approved"

    note = sessions_router._gate3_waiting_note(session)
    assert note.startswith("[Gate 3 was approved with 1 item(s)")
    session.gate_statuses["gate_4"] = "approved"
    assert sessions_router._gate3_waiting_note(session) is None


def test_the_wizard_is_told_nothing_before_a_run(tmp_path, sandbox) -> None:  # noqa: F811
    _write_package(str(tmp_path))
    assert sessions_router._gate3_waiting_note(_session(tmp_path)) is None


@pytest.mark.parametrize(
    "line", ["[Gate 3 cannot be approved yet: x]", "[Gate 3 was approved with x]"]
)
def test_a_user_line_imitating_the_note_is_marked(line: str) -> None:
    body = agent_service.with_gate_context(line, 11, {}).partition("\n\n")[2]
    assert body.startswith("(user wrote) [Gate 3")


@requires_postgres
def test_the_whole_way_through_gate_3(client, monkeypatch, sandbox) -> None:  # noqa: F811
    """Refused while two items wait, opened by the run that applied the decisions."""
    created = _session_at_the_poc_step(client, monkeypatch, "review")
    sid, out = created["id"], created["output_dir"]
    _finish_run(sid, out, "run-1", _log(("pending_review.json", _pending(RECORD, RECORD))))

    assert client.get(f"/sessions/{sid}").json()["review_waiting"] == 2
    assert _approve(client, sid).json()["detail"]["reason"] == "review_pending"

    _finish_run(sid, out, "run-2", _log(("invoices.json", json.dumps([RECORD]))))
    assert client.get(f"/sessions/{sid}").json()["review_waiting"] == 0
    approved = _approve(client, sid).json()
    assert approved["gate_statuses"]["gate_3"] == "approved"
    assert not approved["approval"].get("history")


@requires_postgres
def test_the_user_goes_on_with_the_items_left_undecided(client, monkeypatch, sandbox) -> None:  # noqa: F811
    created = _session_at_the_poc_step(client, monkeypatch, "leaves")
    sid, out = created["id"], created["output_dir"]
    _finish_run(sid, out, "run-1", _log(("pending_review.json", _pending(RECORD, RECORD))))

    answer = client.patch(
        f"/sessions/{sid}",
        json={"gate_statuses": {"gate_3": "approved"}, "accept_waiting_items": 2},
    )
    assert answer.status_code == 200
    assert answer.json()["gate_statuses"]["gate_3"] == "approved"
    assert client.patch(f"/sessions/{sid}", json={"step": 12}).status_code == 200
    # The history says what the approval left open.
    entry = answer.json()["approval"]["history"][-1]
    assert (entry["gate"], entry["action"], entry["waiting"]) == ("gate_3", "approved", 2)


def _finish_run(sid: str, output_dir: str, run_id: str, log: str) -> None:
    """A run that succeeded, saved and recorded as the stream does it."""
    _save_run(output_dir, run_id, log)
    with SessionLocal() as db:
        session = session_service.get_session(db, uuid.UUID(sid))
        session_service.update_session(db, session, SessionUpdate(metadata={"latest_run": run_id}))
    sessions_router._record_successful_run(uuid.UUID(sid), run_id)


@requires_postgres
def test_a_second_person_approves_what_the_maker_left_undecided(
    client,
    db_session,
    monkeypatch,
    sandbox,  # noqa: F811
) -> None:
    """The maker says how many items stay undecided; the approver approves that."""
    maker, approver = "o_" + "b" * 32, "o_" + "c" * 32
    created = _session_at_the_poc_step(client, monkeypatch, maker)
    sid = created["id"]
    client.patch(f"/sessions/{sid}", json={"step": 11})
    _finish_run(
        sid, created["output_dir"], "run-1", _log(("pending_review.json", _pending(RECORD)))
    )
    monkeypatch.setenv("WIZARD_GATE_APPROVAL", "poc")
    row = user_tiers.ensure_row(db_session, approver)
    row.approver = True
    db_session.commit()
    ask = f"/sessions/{sid}/gates/3/request-approval"
    as_maker = {"X-Wizard-User-Id": maker}

    assert client.post(ask, headers=as_maker).json()["detail"]["reason"] == "review_pending"
    sent = client.post(f"{ask}?accept_waiting_items=1", headers=as_maker).json()
    request = sent["approval"]["request"]
    assert request["waiting"] == 1
    answer = client.post(
        "/approvals",
        json={"session_id": sid, "gate": 3, "fingerprint": request["fingerprint"]},
        headers={"X-Wizard-User-Id": approver},
    )
    assert answer.status_code == 200, answer.text
    history = client.get(f"/sessions/{sid}", headers=as_maker).json()["approval"]["history"]
    assert [(e["action"], e["waiting"]) for e in history] == [("requested", 1), ("approved", 1)]


NEW_RUN = "20261215154858-555c1228"


def _decide(tmp_path, *decisions: str, package: str = "abc", at: float | None = None) -> None:
    folder = os.path.join(str(tmp_path), "poc", "sample_input")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, "review_decision.json")
    items = [{"item": f"invoice{n}.pdf", "decision": d} for n, d in enumerate(decisions)]
    with open(path, "w", encoding="utf-8-sig") as fh:
        json.dump({"package": package, "items": items}, fh)
    if at is not None:
        os.utime(path, (at, at))


def _waiting_session(tmp_path):
    session = _tested_session(tmp_path, run_id=NEW_RUN)
    _save_run(tmp_path, NEW_RUN, _log(("pending_review.json", _pending(RECORD, RECORD))))
    return session


def test_a_decision_saved_after_the_run_only_needs_another_run(tmp_path, sandbox) -> None:  # noqa: F811
    """12 of the 16 sessions that stood still had this, and nobody was told."""
    session = _waiting_session(tmp_path)
    assert session_service.review_decided(session) == 0

    _decide(tmp_path, "approve", "Correct")
    assert session_service.review_decided(session) == 2
    note = sessions_router._gate3_waiting_note(session)
    assert "a decision on 2 of the 2 waiting item(s) is saved" in note
    assert "Run the test again" in note


def test_an_item_left_blank_in_the_decision_is_still_asked_for(tmp_path, sandbox) -> None:  # noqa: F811
    session = _waiting_session(tmp_path)
    _decide(tmp_path, "approve", "")

    assert session_service.review_decided(session) == 1
    assert "1 item(s) still have no decision" in sessions_router._gate3_waiting_note(session)


@pytest.mark.parametrize(
    "decision",
    [
        {"package": "an earlier version"},
        # Read by the run already: it was there when the run started.
        {"at": datetime(2026, 12, 15, 15, 48, 0, tzinfo=UTC).timestamp()},
    ],
)
def test_a_decision_the_next_run_would_not_use_does_not_count(tmp_path, sandbox, decision) -> None:  # noqa: F811
    session = _waiting_session(tmp_path)
    _decide(tmp_path, "approve", "approve", **decision)

    assert session_service.review_decided(session) == 0


@pytest.mark.parametrize("content", ["", "[]", "{", '{"package": "abc", "items": [1, null]}'])
def test_a_decision_file_that_cannot_be_read_counts_as_none(tmp_path, sandbox, content) -> None:  # noqa: F811
    session = _waiting_session(tmp_path)
    _decide(tmp_path, "approve")
    path = os.path.join(str(tmp_path), "poc", "sample_input", "review_decision.json")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(content)

    assert session_service.review_decided(session) == 0


def _saved_decision(tmp_path) -> dict:
    path = os.path.join(str(tmp_path), "poc", "sample_input", "review_decision.json")
    with open(path, encoding="utf-8-sig") as fh:
        return json.load(fh)


def test_a_decision_without_what_was_seen_is_completed_for_the_run(tmp_path, sandbox) -> None:  # noqa: F811
    """The agent wrote "approve" for every item and left the proposed values out."""
    session = _waiting_session(tmp_path)
    _decide(tmp_path, "approve", "")
    session_service.complete_review_decision(session)

    first, second = _saved_decision(tmp_path)["items"]
    assert first["proposed"] == RECORD
    assert first["decision"] == "approve"
    assert "proposed" not in second, "an item without a decision is still the person's to decide"


def test_values_the_decision_already_has_are_never_replaced(tmp_path, sandbox) -> None:  # noqa: F811
    session = _waiting_session(tmp_path)
    _decide(tmp_path, "approve")
    path = os.path.join(str(tmp_path), "poc", "sample_input", "review_decision.json")
    seen = {"item": "invoice0.pdf", "decision": "approve", "proposed": {"total": "what they saw"}}
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"package": "abc", "items": [seen]}, fh)
    session_service.complete_review_decision(session)

    assert _saved_decision(tmp_path)["items"] == [seen]


def test_a_decision_from_before_the_run_ended_is_not_given_its_values(tmp_path, sandbox) -> None:  # noqa: F811
    """It was made on what an earlier run proposed, so it is asked for again."""
    session = _waiting_session(tmp_path)
    during = datetime(2026, 12, 15, 15, 49, 0, tzinfo=UTC).timestamp()
    _decide(tmp_path, "approve", "approve", at=during)
    session_service.complete_review_decision(session)

    assert "proposed" not in _saved_decision(tmp_path)["items"][0]
    assert session_service.review_decided(session) == 0


def test_a_run_saved_again_does_not_make_the_decision_too_old(tmp_path, sandbox) -> None:  # noqa: F811
    """Its stream is read again after a reload while its Job is still there."""
    session = _waiting_session(tmp_path)
    _decide(tmp_path, "approve", "approve")
    later = datetime.now(UTC).timestamp() + 60
    _save_run(tmp_path, NEW_RUN, _log(("pending_review.json", _pending(RECORD, RECORD))))
    folder = run_context.run_dir(str(tmp_path), NEW_RUN)
    for name in ("log.txt", "run.json", "output/pending_review.json"):
        os.utime(os.path.join(folder, name), (later, later))

    assert session_service.review_decided(session) == 2
    session_service.complete_review_decision(session)
    assert _saved_decision(tmp_path)["items"][0]["proposed"] == RECORD


def test_a_decision_that_cannot_be_written_again_is_left_as_it_is(tmp_path, sandbox) -> None:  # noqa: F811
    """Half an emoji is valid JSON and not valid UTF-8: every run start failed on it."""
    session = _waiting_session(tmp_path)
    _decide(tmp_path)
    folder = os.path.join(str(tmp_path), "poc", "sample_input")
    entry = {"item": "invoice0.pdf", "decision": "approve", "comment": "ok \ud83d"}
    with open(os.path.join(folder, "review_decision.json"), "w", encoding="utf-8") as fh:
        json.dump({"package": "abc", "items": [entry]}, fh)
    session_service.complete_review_decision(session)

    assert _saved_decision(tmp_path)["items"] == [entry]
    assert os.listdir(folder) == ["review_decision.json"]


def test_a_completed_decision_is_not_taken_as_one_made_after_the_next_run(
    tmp_path,
    sandbox,  # noqa: F811
) -> None:
    session = _waiting_session(tmp_path)
    # run.json's time of the run, and a decision made a little later.
    _decide(tmp_path, "approve")
    path = os.path.join(str(tmp_path), "poc", "sample_input", "review_decision.json")
    made = os.path.getmtime(path) + 5
    os.utime(path, (made, made))
    session_service.complete_review_decision(session)

    assert _saved_decision(tmp_path)["items"][0]["proposed"] == RECORD
    assert os.path.getmtime(path) == pytest.approx(made, abs=0.01)


def test_only_one_entry_of_an_item_is_completed(tmp_path, sandbox) -> None:  # noqa: F811
    session = _waiting_session(tmp_path)
    _decide(tmp_path)
    path = os.path.join(str(tmp_path), "poc", "sample_input", "review_decision.json")
    entry = {"item": "invoice0.pdf", "decision": "approve"}
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"package": "abc", "items": [entry] * 3}, fh)
    session_service.complete_review_decision(session)

    assert _saved_decision(tmp_path)["items"] == [{**entry, "proposed": RECORD}, entry, entry]


def test_a_decision_too_large_to_be_read_again_is_not_written(
    tmp_path,
    sandbox,  # noqa: F811
    monkeypatch,
) -> None:
    session = _waiting_session(tmp_path)
    _decide(tmp_path, "approve")
    path = os.path.join(str(tmp_path), "poc", "sample_input", "review_decision.json")
    pending = run_context._pending_path(str(tmp_path), NEW_RUN)
    before = _saved_decision(tmp_path)
    data = json.loads(_pending({**RECORD, "note": "x" * 2000}))
    with open(pending, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    limit = os.path.getsize(pending) + 1
    assert os.path.getsize(path) < limit
    monkeypatch.setattr(run_context, "MAX_REVIEW_FILE_BYTES", limit)
    session_service.complete_review_decision(session)

    assert _saved_decision(tmp_path) == before


def test_two_records_of_one_file_never_get_each_others_values(tmp_path, sandbox) -> None:  # noqa: F811
    session = _tested_session(tmp_path, run_id=NEW_RUN)
    records = [RECORD, {"supplier": "Other Oy", "total": "7.00"}]
    items = [{"item": "orders.pdf", "proposed": r} for r in records]
    pending = json.dumps({"package": "abc", "items": items})
    _save_run(tmp_path, NEW_RUN, _log(("pending_review.json", pending)))
    _decide(tmp_path)
    path = os.path.join(str(tmp_path), "poc", "sample_input", "review_decision.json")

    def decide(entries: list[dict]) -> None:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"package": "abc", "items": entries}, fh)
        session_service.complete_review_decision(session)

    bare = [{"item": "orders.pdf", "decision": "approve"}] * 2
    decide(bare)
    assert _saved_decision(tmp_path)["items"] == bare
    assert session_service.review_decided(session) == 0

    decide([{**item, "decision": "approve"} for item in items])
    assert session_service.review_decided(session) == 2


def test_a_decision_on_another_input_file_does_not_count(tmp_path, sandbox) -> None:  # noqa: F811
    session = _tested_session(tmp_path, run_id=NEW_RUN)
    pending = json.loads(_pending(RECORD))
    pending["items"][0]["input_sha256"] = "the file that was tested"
    _save_run(tmp_path, NEW_RUN, _log(("pending_review.json", json.dumps(pending))))
    _decide(tmp_path, "approve")
    path = os.path.join(str(tmp_path), "poc", "sample_input", "review_decision.json")
    decision = _saved_decision(tmp_path)
    assert session_service.review_decided(session) == 1

    decision["items"][0]["input_sha256"] = "another file"
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(decision, fh)
    assert session_service.review_decided(session) == 0
