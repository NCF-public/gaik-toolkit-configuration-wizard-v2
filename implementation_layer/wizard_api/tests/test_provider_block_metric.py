"""A model call the provider blocked is counted in ``wizard.provider.blocks``.

By where it was made (the agent's reply, the schema generator the agent runs, a
PoC run or a case run) and by provider: fixed names only, never a user, a
session or what was written. Other failures are not counted.
"""

from __future__ import annotations

import json

import pytest
from helpers import requires_postgres
from test_agent_budget_and_fallback import _result, _text, _turn, needs_sdk
from test_poc_endpoints import _RunnerOfOneSession
from test_provider_refusal import _declined, _declined_result
from wizard_api import ops_metrics

AZURE_FILTER = (
    "openai.BadRequestError: Error code: 400 - {'error': {'message': \"The response was "
    "filtered due to the prompt triggering Azure OpenAI's content management policy.\", "
    "'code': 'content_filter', 'innererror': {'code': 'ResponsibleAIPolicyViolation'}}}"
)


@pytest.fixture()
def blocks(monkeypatch):
    counted: list[dict] = []

    class _Counter:
        def add(self, amount, attributes=None):
            if amount:
                counted.append(dict(attributes or {}))

    monkeypatch.setattr(ops_metrics, "provider_blocks", _Counter())
    return counted


# --- what counts as a block ----------------------------------------------------------


@pytest.mark.parametrize(
    "text, provider",
    [
        (AZURE_FILTER, "azure"),
        ("Error code: 400 - {'error': {'code': 'content_policy_violation'}}", "openai"),
        ("API Error: the request appears to violate the Usage Policy.", "anthropic"),
        ("ValueError: response blocked, finish_reason: SAFETY", "google"),
        ("block_reason: PROHIBITED_CONTENT", "google"),
        (
            "openai.ContentFilterFinishReasonError: Could not parse response content as "
            "the request was rejected by the content filter",
            "unknown",
        ),
    ],
)
def test_a_providers_own_words_for_a_block_name_the_provider(text, provider) -> None:
    assert ops_metrics.provider_block_in(text) == provider


@pytest.mark.parametrize(
    "text",
    [
        "",
        None,
        "ModuleNotFoundError: No module named 'pandas'",
        "Error code: 429 - rate limit exceeded",
        "Error code: 500 - internal server error",
        "FileNotFoundError: policy.yaml was blocked by nothing",
    ],
)
def test_other_failures_are_not_a_block(text) -> None:
    assert ops_metrics.provider_block_in(text) is None


def test_only_fixed_labels_are_kept(blocks) -> None:
    ops_metrics.provider_block("o_someone", "my-own-endpoint")
    ops_metrics.provider_block("poc_run", "azure")

    assert blocks == [
        {"path": "unknown", "provider": "unknown"},
        {"path": "poc_run", "provider": "azure"},
    ]


@pytest.mark.parametrize(
    "env, provider",
    [
        ({}, "anthropic"),
        ({"CLAUDE_CODE_USE_FOUNDRY": "1"}, "foundry"),
        ({"CLAUDE_CODE_USE_BEDROCK": "true"}, "bedrock"),
        ({"CLAUDE_CODE_USE_VERTEX": "1"}, "vertex"),
        ({"CLAUDE_CODE_USE_FOUNDRY": "0"}, "anthropic"),
    ],
)
def test_the_agents_provider_is_the_switch_that_is_on(monkeypatch, env, provider) -> None:
    for name in ("CLAUDE_CODE_USE_FOUNDRY", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)

    assert ops_metrics.agent_provider() == provider


def test_the_blocks_start_at_zero_for_alerting(monkeypatch) -> None:
    primed: list[tuple[str, dict]] = []

    class _Counter:
        def __init__(self, name):
            self.name = name

        def add(self, amount, attributes=None):
            assert amount == 0
            primed.append((self.name, dict(attributes or {})))

    for name in ops_metrics._PRIMED:
        monkeypatch.setattr(ops_metrics, name, _Counter(name))
    monkeypatch.setattr(ops_metrics, "provider_blocks", _Counter("provider_blocks"))
    monkeypatch.setenv("CLAUDE_CODE_USE_FOUNDRY", "1")

    ops_metrics.prime()

    blocks = [attrs for name, attrs in primed if name == "provider_blocks"]
    assert {"path": "agent", "provider": "foundry"} in blocks
    assert {"path": "poc_run", "provider": "azure"} in blocks
    assert {"path": "schema", "provider": "openai"} in blocks
    assert {"path": "poc_case", "provider": "unknown"} in blocks


# --- the agent's reply ---------------------------------------------------------------


@needs_sdk
def test_a_reply_the_provider_declined_is_counted_on_the_agent_path(monkeypatch, blocks) -> None:
    monkeypatch.setenv("CLAUDE_CODE_USE_FOUNDRY", "1")

    _turn(monkeypatch, [_text("Here is "), _declined(), _declined_result()])

    assert blocks == [{"path": "agent", "provider": "foundry"}]


@needs_sdk
def test_an_agent_failure_of_another_kind_is_not_counted(monkeypatch, blocks) -> None:
    _turn(monkeypatch, [_result("error_during_execution", True)])

    assert blocks == []


# --- the schema generator the agent runs ---------------------------------------------


def _tool_call(tool_id: str, command: str):
    from claude_agent_sdk import AssistantMessage, ToolUseBlock

    return AssistantMessage(
        content=[ToolUseBlock(id=tool_id, name="Bash", input={"command": command})], model="m"
    )


def _tool_result(tool_id: str, text: str, is_error: bool = True):
    from claude_agent_sdk import ToolResultBlock, UserMessage

    return UserMessage(
        content=[
            ToolResultBlock(
                tool_use_id=tool_id, content=[{"type": "text", "text": text}], is_error=is_error
            )
        ]
    )


SCHEMA = "python scripts/generate_schema.py --provider azure --requirements req.md --output-dir ."


@needs_sdk
def test_a_schema_generation_the_provider_blocked_is_counted(monkeypatch, blocks) -> None:
    _, _, payloads, _ = _turn(
        monkeypatch,
        [
            _tool_call("t1", SCHEMA),
            _tool_result("t1", "Traceback (most recent call last):\n" + AZURE_FILTER),
            _text("The schema could not be made."),
            _result(),
        ],
    )

    assert blocks == [{"path": "schema", "provider": "azure"}]
    # The turn itself goes on as before: the agent tells the user.
    assert payloads[-1] == {"done": True}
    assert not any(AZURE_FILTER in json.dumps(p) for p in payloads)


@needs_sdk
@pytest.mark.parametrize(
    "command, text, is_error",
    [
        (SCHEMA, "ModuleNotFoundError: No module named 'gaik'", True),
        (SCHEMA, "Schema written to: schemas/output_schema.py", False),
        # Another command whose output has the same words is not the schema generator.
        ("cat notes.md", AZURE_FILTER, True),
    ],
)
def test_other_tool_results_are_not_counted(monkeypatch, blocks, command, text, is_error) -> None:
    _turn(
        monkeypatch,
        [_tool_call("t1", command), _tool_result("t1", text, is_error), _text("ok"), _result()],
    )

    assert blocks == []


# --- PoC runs ------------------------------------------------------------------------


class _RunnerBlocked(_RunnerOfOneSession):
    """A run that ends in the provider's content filter, or in ``lines``."""

    phase = "failed"
    lines = ("Traceback (most recent call last):", AZURE_FILTER)

    def status(self, run_id, *, session_id=None):
        from wizard_api.services.sandbox_runner import RunStatus

        if session_id is not None:
            self._check(session_id)
        return RunStatus(run_id, self.phase, exit_code=0 if self.phase == "succeeded" else 1)

    def stream_logs(self, run_id):
        yield from self.lines


@requires_postgres
@pytest.mark.parametrize("kind, path", [(None, "poc_run"), ("case", "poc_case")])
def test_a_run_that_failed_on_a_provider_block_is_counted(
    client, monkeypatch, blocks, kind, path
) -> None:
    from wizard_api.services import sandbox_runner

    sid = client.post("/sessions", json={"user_id": "a@example.com", "title": "a"}).json()["id"]
    runner = type("R", (_RunnerBlocked,), {"owner": sid, "kind": kind})
    monkeypatch.setattr(sandbox_runner, "SandboxRunner", runner)

    res = client.get(f"/sessions/{sid}/runs/run-1/stream")

    assert res.status_code == 200 and '"phase": "failed"' in res.text
    assert blocks == [{"path": path, "provider": "azure"}]


@requires_postgres
@pytest.mark.parametrize(
    "overrides",
    [
        # A failure of another kind.
        {"lines": ("Traceback (most recent call last):", "KeyError: 'total'")},
        # A run that succeeded, whatever its output says.
        {"phase": "succeeded"},
        # A preflight calls no model.
        {"kind": "check"},
    ],
)
def test_other_run_results_are_not_counted(client, monkeypatch, blocks, overrides) -> None:
    from wizard_api.services import sandbox_runner

    sid = client.post("/sessions", json={"user_id": "a@example.com", "title": "a"}).json()["id"]
    runner = type("R", (_RunnerBlocked,), {"owner": sid, **overrides})
    monkeypatch.setattr(sandbox_runner, "SandboxRunner", runner)

    assert client.get(f"/sessions/{sid}/runs/run-1/stream").status_code == 200
    assert blocks == []
