"""A test run that skipped every input is a failed test, not a passed one.

A package skips an input it cannot process and goes on, so a run whose every
model call failed exits 0 with an empty result. It was recorded as passed and
opened Gate 3 (14 Dec 2026, two of the maintainers' nine cases).
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from tests.conftest import requires_postgres
from tests.test_poc_endpoints import _RunnerOfOneSession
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
