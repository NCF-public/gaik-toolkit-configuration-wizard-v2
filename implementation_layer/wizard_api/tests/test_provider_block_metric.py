"""A model call the provider blocked is counted in ``wizard.provider.blocks``.

By where it was made (the agent's reply, the schema generator the agent runs, a
PoC run or a case run) and by provider: fixed names only, never a user, a
session or what was written. Other failures are not counted, and a run is
counted once however often it is read.

The error texts are what gaik 0.12 lets through today (Azure's content filter,
in the openai SDK's words) and what gaik 0.13's ContentBlockedError says.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from helpers import requires_postgres
from test_agent_budget_and_fallback import _Client, _result, _text, _turn, needs_sdk
from test_cases import _session_with_package, _submitted_case
from test_poc_endpoints import _RunnerOfOneSession
from test_provider_refusal import _declined, _declined_result
from wizard_api import ops_metrics
from wizard_api.services import agent_service, case_service

# The openai SDK's error for a prompt Azure's content filter stopped (gaik 0.12),
# as a traceback's last line and as the PoC templates print it.
AZURE_FILTER_BODY = (
    "Error code: 400 - {'error': {'message': \"The response was filtered due to the prompt "
    "triggering Azure OpenAI's content management policy. Please modify your prompt and "
    "retry. To learn more about our content filtering policies please read our "
    "documentation: https://go.microsoft.com/fwlink/?linkid=2198766\", 'type': None, "
    "'param': 'prompt', 'code': 'content_filter', 'status': 400, 'innererror': {'code': "
    "'ResponsibleAIPolicyViolation', 'content_filter_result': {'jailbreak': {'filtered': "
    "True, 'detected': True}}}}}"
)
AZURE_FILTER = "openai.BadRequestError: " + AZURE_FILTER_BODY
AZURE_FILTER_PRINTED = "ERROR: BadRequestError: " + AZURE_FILTER_BODY
# The openai SDK's own error for a reply the content filter stopped (Azure or OpenAI).
REPLY_FILTERED = (
    "openai.ContentFilterFinishReasonError: Could not parse response content as the "
    "request was rejected by the content filter"
)
# gaik 0.13 (ContentBlockedError), for every provider.
GAIK_013_GOOGLE = (
    "gaik.software_components.llm.blocked.ContentBlockedError: google model "
    "gemini-2.5-flash: the provider's content filter blocked the request or the reply (SAFETY)"
)
GAIK_013_ANTHROPIC_PRINTED = (
    "ERROR: ContentBlockedError: anthropic model claude-sonnet-4-6: "
    "the model declined to answer (refusal)"
)


@pytest.fixture()
def blocks(monkeypatch):
    counted: list[dict] = []

    class _Counter:
        def add(self, amount, attributes=None):
            if amount:
                counted.append(dict(attributes or {}))

    monkeypatch.setattr(ops_metrics, "provider_blocks", _Counter())
    monkeypatch.setattr(ops_metrics, "_COUNTED_RUNS", {})
    return counted


# --- what counts as a block ----------------------------------------------------------


@pytest.mark.parametrize(
    "text, provider",
    [
        (AZURE_FILTER, "azure"),
        (AZURE_FILTER_PRINTED, "azure"),
        (REPLY_FILTERED, "unknown"),
        (GAIK_013_GOOGLE, "google"),
        (GAIK_013_ANTHROPIC_PRINTED, "anthropic"),
        (
            "ContentBlockedError: azure model gpt-4.1: the provider's content filter "
            "blocked the request or the reply (content_filter)",
            "azure",
        ),
        (
            "ContentBlockedError: vertex model gemini-2.5-pro: the provider's content "
            "filter blocked the request or the reply (PROHIBITED_CONTENT)",
            "google",
        ),
        (
            "ContentBlockedError: litellm model my-model: the model declined to answer (refusal)",
            "unknown",
        ),
    ],
)
def test_a_providers_error_for_a_block_names_the_provider(text, provider) -> None:
    assert ops_metrics.provider_block_in(text) == provider


@pytest.mark.parametrize(
    "text",
    [
        "",
        None,
        "ModuleNotFoundError: No module named 'pandas'",
        "openai.RateLimitError: Error code: 429 - {'error': {'code': '429'}}",
        "openai.InternalServerError: Error code: 500",
        # gaik 0.12's generic error for an OpenAI parse refusal: not told apart.
        "ValueError: OpenAI parse() returned None — check the model/schema.",
    ],
)
def test_other_failures_are_not_a_block(text) -> None:
    assert ops_metrics.provider_block_in(text) is None


def test_only_the_error_lines_before_the_output_are_read() -> None:
    log = "\n".join(
        [
            "Reading the document: Azure OpenAI's content management policy",
            "Traceback (most recent call last):",
            '  File "run_poc.py", line 3, in <module>',
            "KeyError: 'total'",
            "=== POC OUTPUT BEGIN === run-1",
            AZURE_FILTER_PRINTED,
        ]
    )

    assert case_service.failure_lines(log) == ["KeyError: 'total'"]
    assert ops_metrics.provider_block_in("\n".join(case_service.failure_lines(log))) is None


def test_only_fixed_labels_are_kept(blocks) -> None:
    ops_metrics.provider_block("o_someone", "my-own-endpoint")
    ops_metrics.provider_block("poc_run", "azure")

    assert blocks == [
        {"path": "unknown", "provider": "unknown"},
        {"path": "poc_run", "provider": "azure"},
    ]


def test_a_run_is_counted_once(blocks) -> None:
    for _ in range(3):
        ops_metrics.provider_block_of_run("run-1", "poc_run", [AZURE_FILTER_PRINTED])
    ops_metrics.provider_block_of_run("run-2", "poc_run", ["KeyError: 'total'"])
    ops_metrics.provider_block_of_run("run-2", "poc_run", [AZURE_FILTER_PRINTED])

    assert blocks == [{"path": "poc_run", "provider": "azure"}] * 2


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


@pytest.fixture()
def no_provider_switch(monkeypatch):
    for name in ("CLAUDE_CODE_USE_FOUNDRY", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX"):
        monkeypatch.delenv(name, raising=False)


@needs_sdk
def test_a_reply_the_provider_declined_is_counted_on_the_agent_path(
    monkeypatch, blocks, no_provider_switch
) -> None:
    monkeypatch.setenv("CLAUDE_CODE_USE_FOUNDRY", "1")

    _turn(monkeypatch, [_text("Here is "), _declined(), _declined_result()])

    assert blocks == [{"path": "agent", "provider": "foundry"}]


@needs_sdk
def test_a_declined_reply_is_counted_when_the_stream_ends_without_a_result(
    monkeypatch, blocks, no_provider_switch
) -> None:
    _turn(monkeypatch, [_declined()])

    assert blocks == [{"path": "agent", "provider": "anthropic"}]


@needs_sdk
def test_a_declined_reply_is_counted_when_the_users_stop_lands_first(
    monkeypatch, blocks, no_provider_switch
) -> None:
    agent: dict = {"lock": asyncio.Lock(), "last_active": 0.0, "locale": "en"}

    class _StoppedClient(_Client):
        async def receive_response(self):
            yield _declined()
            agent["stop_requested"] = True  # the user's stop reaches the agent next
            yield _result("error_during_execution", True)

    agent["client"] = _StoppedClient([])
    monkeypatch.setattr(agent_service, "AGENT_SESSIONS", {"sid": agent})
    monkeypatch.setattr(agent_service, "_START_LOCKS", {})

    async def run() -> list[str]:
        return [f async for f in agent_service.stream_turn_for(agent, "Q1", [])]

    payloads = [json.loads(f.removeprefix("data: ").strip()) for f in asyncio.run(run())]

    assert payloads[-1].get("stopped") is True
    assert blocks == [{"path": "agent", "provider": "anthropic"}]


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
TRACEBACK = 'Traceback (most recent call last):\n  File "generate_schema.py", line 370\n'


@needs_sdk
@pytest.mark.parametrize("error, provider", [(AZURE_FILTER, "azure"), (GAIK_013_GOOGLE, "google")])
def test_a_schema_generation_the_provider_blocked_is_counted(
    monkeypatch, blocks, error, provider
) -> None:
    _, _, payloads, _ = _turn(
        monkeypatch,
        [
            _tool_call("t1", SCHEMA),
            _tool_result("t1", TRACEBACK + error),
            _text("The schema could not be made."),
            _result(),
        ],
    )

    assert blocks == [{"path": "schema", "provider": provider}]
    # The turn itself goes on as before: the agent tells the user.
    assert payloads[-1] == {"done": True}
    assert not any(error in json.dumps(p) for p in payloads)


@needs_sdk
@pytest.mark.parametrize(
    "command, text, is_error",
    [
        (SCHEMA, TRACEBACK + "ModuleNotFoundError: No module named 'gaik'", True),
        (SCHEMA, "Schema written to: schemas/output_schema.py", False),
        # Words in the output that are not an error line.
        (SCHEMA, "Provider: azure\nAzure OpenAI's content management policy", True),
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


def _stream(client, monkeypatch, **overrides):
    from wizard_api.services import sandbox_runner

    sid = client.post("/sessions", json={"user_id": "a@example.com", "title": "a"}).json()["id"]
    runner = type("R", (_RunnerBlocked,), {"owner": sid, **overrides})
    monkeypatch.setattr(sandbox_runner, "SandboxRunner", runner)
    return sid


@requires_postgres
def test_a_run_that_failed_on_a_provider_block_is_counted_once(client, monkeypatch, blocks) -> None:
    sid = _stream(client, monkeypatch)

    first = client.get(f"/sessions/{sid}/runs/run-1/stream")
    again = client.get(f"/sessions/{sid}/runs/run-1/stream")  # a reload, a second tab

    assert '"phase": "failed"' in first.text and '"phase": "failed"' in again.text
    assert blocks == [{"path": "poc_run", "provider": "azure"}]


@requires_postgres
def test_a_long_output_after_the_error_does_not_hide_it(client, monkeypatch, blocks) -> None:
    lines = (
        AZURE_FILTER_PRINTED,
        "=== POC OUTPUT BEGIN === run-1",
        *(f"line {i}" for i in range(1000)),
        "=== POC OUTPUT END === run-1",
    )
    sid = _stream(client, monkeypatch, lines=lines)

    assert client.get(f"/sessions/{sid}/runs/run-1/stream").status_code == 200
    assert blocks == [{"path": "poc_run", "provider": "azure"}]


@requires_postgres
@pytest.mark.parametrize(
    "overrides",
    [
        # A failure of another kind.
        {"lines": ("Traceback (most recent call last):", "KeyError: 'total'")},
        # The words in the run's output, not in an error line before it.
        {
            "lines": (
                "ERROR: KeyError: 'total'",
                "=== POC OUTPUT BEGIN === run-1",
                AZURE_FILTER_PRINTED,
                "=== POC OUTPUT END === run-1",
            )
        },
        {"lines": ("Reading: Azure OpenAI's content management policy", "KeyError: 'x'")},
        # A run that succeeded, whatever its output says.
        {"phase": "succeeded"},
        # A preflight calls no model.
        {"kind": "check"},
    ],
)
def test_other_run_results_are_not_counted(client, monkeypatch, blocks, overrides) -> None:
    sid = _stream(client, monkeypatch, **overrides)

    assert client.get(f"/sessions/{sid}/runs/run-1/stream").status_code == 200
    assert blocks == []


# --- case runs (settled by the case route, never streamed) ---------------------------


def _settle_case(client, db_session, monkeypatch, log: str):
    from wizard_api.services.sandbox_runner import RunStatus, SandboxRunner

    sid = _session_with_package(client, db_session)
    case = _submitted_case(client, sid, monkeypatch)
    monkeypatch.setattr(
        SandboxRunner,
        "status",
        lambda self, run_id, **k: RunStatus(run_id, "failed", exit_code=1),
    )
    monkeypatch.setattr(SandboxRunner, "read_log", lambda self, run_id: log)
    monkeypatch.setattr(SandboxRunner, "delete_run", lambda self, run_id: None)
    first = client.get(f"/sessions/{sid}/cases/{case['id']}").json()
    again = client.get(f"/sessions/{sid}/cases/{case['id']}").json()
    return first, again


@requires_postgres
def test_a_case_run_that_failed_on_a_provider_block_is_counted_once(
    client, db_session, monkeypatch, blocks
) -> None:
    log = "Traceback (most recent call last):\n" + GAIK_013_ANTHROPIC_PRINTED

    first, again = _settle_case(client, db_session, monkeypatch, log)

    assert first["status"] == "failed" and again["status"] == "failed"
    assert blocks == [{"path": "poc_case", "provider": "anthropic"}]


@requires_postgres
@pytest.mark.parametrize(
    "log",
    [
        "Traceback (most recent call last):\nKeyError: 'total'",
        "Reading: Azure OpenAI's content management policy\nKeyError: 'x'",
    ],
)
def test_other_case_run_failures_are_not_counted(
    client, db_session, monkeypatch, blocks, log
) -> None:
    first, _ = _settle_case(client, db_session, monkeypatch, log)

    assert first["status"] == "failed"
    assert blocks == []


# --- the run's done frame tells a provider block apart (T46) ---------------------------


def _done_frame(text: str) -> dict:
    import json

    frames = [json.loads(f[6:]) for f in text.split("\n\n") if f.startswith("data: ")]
    return [f for f in frames if f.get("done")][-1]


@requires_postgres
def test_a_run_the_provider_blocked_says_so_in_its_done_frame(client, monkeypatch, blocks) -> None:
    sid = _stream(client, monkeypatch)

    done = _done_frame(client.get(f"/sessions/{sid}/runs/run-1/stream").text)

    assert done["phase"] == "failed"
    assert done["provider_refused"] is True
    assert done["reason"]  # the reason from the log stays beside the flag


@requires_postgres
@pytest.mark.parametrize(
    "overrides",
    [
        {"lines": ("Traceback (most recent call last):", "KeyError: 'total'")},
        {
            "lines": (
                "ERROR: KeyError: 'total'",
                "=== POC OUTPUT BEGIN === run-1",
                AZURE_FILTER_PRINTED,
                "=== POC OUTPUT END === run-1",
            )
        },
        {"phase": "succeeded"},
        {"kind": "check"},
    ],
)
def test_other_run_results_are_not_called_a_provider_block(
    client, monkeypatch, blocks, overrides
) -> None:
    sid = _stream(client, monkeypatch, **overrides)

    done = _done_frame(client.get(f"/sessions/{sid}/runs/run-1/stream").text)

    assert "provider_refused" not in done
