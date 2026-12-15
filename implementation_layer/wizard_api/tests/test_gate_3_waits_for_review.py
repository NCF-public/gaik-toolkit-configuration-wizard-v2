"""Gate 3 stays closed while the last test run waits for a person's decision.

A PoC with a human review step runs twice: the first run proposes and stops with
``pending_review.json`` (exit 0), the second applies the reviewer's decisions and
writes the result. The first run counted as "a successful run", so Gate 3 could be
approved with nothing saved or exported. Seen in the rerun of the maintainers' nine
test cases (15 Dec 2026): 9 of 15 sessions ended on a run that still waited.
"""

import json
import os

import pytest
from fastapi import HTTPException
from test_run_package import _approve_gate_3, _session, _write_package, sandbox  # noqa: F401
from wizard_api.routers import sessions as sessions_router
from wizard_api.services import run_context, session_service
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
        "message": (
            "The last test run stopped for a person's decision. "
            "Give the decisions in the chat and run the test again, then approve."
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
