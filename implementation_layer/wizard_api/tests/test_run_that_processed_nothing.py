"""A test run that skipped every input is a failed test, not a passed one.

A package skips an input it cannot process and goes on, so a run whose every
model call failed exits 0 with an empty result. It was recorded as passed and
opened Gate 3 (14 Dec 2026, two of the maintainers' nine cases).
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from conftest import requires_postgres
from test_poc_endpoints import _RunnerOfOneSession
from wizard_api.routers import sessions as sessions_router
from wizard_api.services import case_service, run_context, sandbox_runner

SKIPPED = [
    "SKIPPED email-1.txt: APIConnectionError",
    "SKIPPED email-2.txt: APIConnectionError",
    "REVIEW APPLIED: 0 approved, 0 corrected, 0 rejected, 0 pending",
    "INPUTS: processed 0 of 2",
    "  email-1.txt: skipped (APIConnectionError)",
]
BLOCKED = [
    "SKIPPED email-1.txt: ContentBlockedError: azure model m: the provider's content filter "
    "blocked the request or the reply (content_filter)",
    "INPUTS: processed 0 of 1",
]


@pytest.mark.parametrize(
    ("log", "expected"),
    [
        ("\n".join(SKIPPED), 2),
        ("INPUTS: processed 2 of 2", 0),
        ("INPUTS: processed 1 of 4", 0),
        # Nothing was given, so nothing was left out.
        ("INPUTS: processed 0 of 0", 0),
        # The fixed packages print no such line, and a RAG one words it its own way.
        ("done", 0),
        ("INPUTS: processed 3 document(s) and 4 question(s)", 0),
        # A test file that quotes the line, before the run's own.
        ("INPUTS: processed 0 of 3\nINPUTS: processed 3 of 3", 0),
        # The reviewer rejected both: the run did what it was told.
        (
            "REVIEW APPLIED: 0 approved, 0 corrected, 2 rejected, 0 pending\n"
            "INPUTS: processed 0 of 2",
            0,
        ),
        (
            "REVIEW APPLIED: 0 approved, 0 corrected, 1 rejected, 0 pending\n"
            "SKIPPED a.txt: rejected by the reviewer\nINPUTS: processed 0 of 1",
            0,
        ),
        # An optional service the run went on without is no failed input.
        (
            "SKIPPED Tavily web search: no key. The run goes on without it.\n"
            "REVIEW APPLIED: 0 approved, 0 corrected, 2 rejected, 0 pending\n"
            "INPUTS: processed 0 of 2",
            0,
        ),
        (
            "REVIEW APPLIED: 0 approved, 0 corrected, 1 rejected, 0 pending\n"
            "ERROR on my questions.txt:2: NotImplementedError\nINPUTS: processed 0 of 2",
            2,
        ),
        # One was rejected, and the other failed: the rejection does not hide that.
        (
            "REVIEW APPLIED: 0 approved, 0 corrected, 1 rejected, 0 pending\n"
            "SKIPPED a.txt: rejected\nSKIPPED b.txt: APIConnectionError\n"
            "INPUTS: processed 0 of 2",
            2,
        ),
        # An approved item it did not process is no result either.
        (
            "REVIEW APPLIED: 1 approved, 0 corrected, 1 rejected, 0 pending\n"
            "INPUTS: processed 0 of 2",
            2,
        ),
        # Text of the result is not the run's word.
        (f"INPUTS: processed 1 of 1\n{case_service.OUTPUT_BEGIN} r\nINPUTS: processed 0 of 9", 0),
    ],
)
def test_only_a_run_that_processed_none_of_its_inputs_counts(log: str, expected: int) -> None:
    assert case_service.inputs_not_processed(log) == expected


def test_the_wizard_is_told_the_run_failed_and_why(tmp_path) -> None:
    status = SimpleNamespace(phase="succeeded", exit_code=0, message=None)
    summary = run_context.save(str(tmp_path), "run-1", status, "\n".join(SKIPPED))

    assert summary["phase"] == "failed"
    assert summary["nothing_processed"] == 2
    told = run_context.line(summary)
    assert "run-1 failed" in told
    assert "processed none of its 2 test input(s)" in told
    assert "APIConnectionError" in told


def test_the_reason_told_is_the_failure_not_the_rejection() -> None:
    log = "SKIPPED a.txt: rejected\nSKIPPED b.txt: APIConnectionError"

    assert case_service.nothing_processed_message(2, log).endswith("b.txt: APIConnectionError")


class _Runner(_RunnerOfOneSession):
    lines = SKIPPED
    streamed = None

    def status(self, run_id, *, session_id=None):
        if session_id is not None:
            self._check(session_id)
        return sandbox_runner.RunStatus(run_id, "succeeded", exit_code=0, message=None)

    def stream_logs(self, run_id):
        yield from self.lines if self.streamed is None else self.streamed
        if self.streamed is not None:
            raise RuntimeError("watch closed")

    def read_log(self, run_id):
        return "\n".join(self.lines)


def _run(client, monkeypatch, **attributes) -> tuple[str, dict]:
    sid = client.post("/sessions", json={"user_id": "a@example.com", "title": "a"}).json()["id"]
    monkeypatch.setattr(
        sandbox_runner, "SandboxRunner", type("R", (_Runner,), {"owner": sid, **attributes})
    )
    text = client.get(f"/sessions/{sid}/runs/run-1/stream").text
    frames = [json.loads(f[6:]) for f in text.split("\n\n") if f.startswith("data: ")]
    return sid, next(f for f in frames if f.get("done"))


def _recorded(client, sid: str):
    return client.get(f"/sessions/{sid}").json()["metadata"].get("last_successful_run")


@requires_postgres
def test_a_run_that_processed_nothing_is_failed_and_proves_nothing(client, monkeypatch) -> None:
    sid, done = _run(client, monkeypatch)

    assert done["phase"] == "failed"
    assert done["nothing_processed"] == 2
    assert "processed none of its 2" in done["reason"]
    assert "provider_refused" not in done
    assert _recorded(client, sid) is None
    # A page loaded again asks for the run, whose Job still says it succeeded.
    again = client.get(f"/sessions/{sid}/runs/run-1").json()
    assert (again["phase"], again["nothing_processed"]) == ("failed", 2)
    assert again["reason"] == done["reason"]


@requires_postgres
def test_it_is_found_when_the_log_stream_broke_before_its_last_lines(client, monkeypatch) -> None:
    sid, done = _run(client, monkeypatch, streamed=["starting"])

    assert (done["phase"], done["nothing_processed"]) == ("failed", 2)
    assert "processed none of its 2" in done["reason"]
    assert _recorded(client, sid) is None


@requires_postgres
def test_a_run_whose_reviewer_rejected_everything_is_recorded(client, monkeypatch) -> None:
    lines = [
        "REVIEW APPLIED: 0 approved, 0 corrected, 60 rejected, 0 pending",
        *(f"SKIPPED email-{n}.txt: rejected" for n in range(60)),
        "INPUTS: processed 0 of 60",
    ]
    sid, done = _run(client, monkeypatch, lines=lines)

    assert done["phase"] == "succeeded"
    assert _recorded(client, sid) == "run-1"


@requires_postgres
def test_inputs_the_provider_declined_are_told_as_declined(client, monkeypatch) -> None:
    _, done = _run(client, monkeypatch, lines=BLOCKED)

    assert done["nothing_processed"] == 1
    assert done["provider_refused"] is True


@requires_postgres
@pytest.mark.parametrize("last", ["INPUTS: processed 2 of 2", "INPUTS: processed 1 of 2", "done"])
def test_any_other_run_is_recorded_as_before(client, monkeypatch, last: str) -> None:
    sid, done = _run(client, monkeypatch, lines=["starting", last])

    assert done["phase"] == "succeeded"
    assert "nothing_processed" not in done
    assert _recorded(client, sid) == "run-1"


@requires_postgres
def test_a_run_that_could_not_be_saved_does_not_open_gate_3(client, monkeypatch) -> None:
    """The count of items waiting for a decision is kept with the saved run."""

    def full(*_args, **_kwargs):
        raise OSError("no space left on device")

    declined = BLOCKED[0].replace("SKIPPED", "ERROR on")
    with monkeypatch.context() as broken:
        broken.setattr(run_context, "save", full)
        sid, done = _run(client, broken, lines=[declined, "PENDING REVIEW: 2 item(s)"])
        assert (done["phase"], done["reason"]) == ("failed", sessions_router.RUN_NOT_SAVED)
        # One input was declined, but that is not why the run counts as failed.
        assert "provider_refused" not in done
        assert _recorded(client, sid) is None

    # The Job is still there: reading its stream again saves the run and records it.
    monkeypatch.setattr(
        sandbox_runner, "SandboxRunner", type("R", (_Runner,), {"owner": sid, "lines": ["done"]})
    )
    client.get(f"/sessions/{sid}/runs/run-1/stream")
    assert _recorded(client, sid) == "run-1"


@requires_postgres
def test_a_second_tab_is_not_told_that_a_saved_run_was_lost(client, monkeypatch) -> None:
    """The first tab's stream saves the run and removes its Job, and its log with it."""
    sid, done = _run(client, monkeypatch, lines=["done"])
    assert done["phase"] == "succeeded"

    def gone(self, run_id):
        raise RuntimeError("the Job is gone")

    runner = type("R", (_Runner,), {"owner": sid, "lines": ["done"], "read_log": gone})
    monkeypatch.setattr(sandbox_runner, "SandboxRunner", runner)
    told = client.get(f"/sessions/{sid}/runs/run-1/stream").text
    assert '"phase": "succeeded"' in told
    assert sessions_router.RUN_NOT_SAVED not in told


TEMPLATE = "review_decision.template.json"


def _unanswered(items: str = "[]", last: str = "", more: str = "") -> list[str]:
    """The HR policy case, 16 Dec 2026: every file read, no question answered."""
    return [
        "  leave-policy.pdf: 1 page(s) read",
        "ERROR on employee-questions.txt:1: NotImplementedError: no embeddings",
        "INPUTS: processed 5 of 5",
        "Questions processed: 0 of 4",
        *([last] if last else []),
        f"{case_service.OUTPUT_BEGIN} run-1",
        f"--- output/{TEMPLATE} --- run-1",
        f'{{"package": "x", "items": {items}}}',
        *([f"--- output/{more} --- run-1", "{}"] if more else []),
        f"{case_service.OUTPUT_END} run-1",
    ]


def _saved(tmp_path, lines: list[str]) -> dict:
    status = SimpleNamespace(phase="succeeded", exit_code=0, message=None)
    return run_context.save(str(tmp_path), "run-1", status, "\n".join(lines))


def test_a_run_that_read_its_files_and_answered_nothing_is_failed(tmp_path) -> None:
    summary = _saved(tmp_path, _unanswered())

    assert (summary["phase"], summary["nothing_processed"]) == ("failed", 5)
    assert "no embeddings" in summary["failure_reason"]


@pytest.mark.parametrize(
    "lines",
    [
        # It wrote a result beside the template, or left an item to decide.
        _unanswered(more="answers.json"),
        _unanswered(items='[{"item": "a"}]'),
        # The reviewer rejected everything: nothing is exported, as agreed.
        _unanswered(last="REVIEW APPLIED: 0 approved, 0 corrected, 2 rejected, 0 pending"),
        # It gave up on nothing it was asked.
        [ln for ln in _unanswered() if not ln.startswith("ERROR")],
    ],
)
def test_a_run_with_a_result_or_nothing_to_give_is_not(tmp_path, lines: list[str]) -> None:
    summary = _saved(tmp_path, lines)

    assert (summary["phase"], summary["nothing_processed"]) == ("succeeded", 0)


@requires_postgres
def test_the_unanswered_run_does_not_prove_the_package(client, monkeypatch) -> None:
    counted = []
    counter = SimpleNamespace(add=lambda n, attributes: counted.append(attributes))
    monkeypatch.setattr(sessions_router.ops_metrics, "sandbox_runs", counter)
    sid, done = _run(client, monkeypatch, lines=_unanswered())

    assert (done["phase"], done["nothing_processed"]) == ("failed", 5)
    # Monitoring says what the user was told.
    assert counted == [{"kind": "run", "phase": "failed"}]
    assert _recorded(client, sid) is None
