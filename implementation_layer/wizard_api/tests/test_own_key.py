"""A chat message on the user's own Anthropic API key (X-Wizard-Anthropic-Key).

The web app sends the key of a user who added one with each of their messages.
The agent then calls Anthropic with it, on ANTHROPIC_MODEL, and nothing of the
deployment's own routing (Foundry) or credentials is left for it to use, also
in the agent container, whose own variables the bridge overrides. The usage
caps neither refuse nor count such a turn. A live agent on another key is
replaced by one on the message's key, and a key Anthropic refuses is said so in
the chat instead of a reference to the log.
"""

import asyncio
import dataclasses
import json
import logging
import time
import uuid

import pytest
from helpers import requires_postgres
from sqlalchemy.orm import sessionmaker
from wizard_api import agent_bridge
from wizard_api.db import get_db
from wizard_api.main import app
from wizard_api.models import WizardSession
from wizard_api.own_key import OWN_KEY_HEADER, key_digest
from wizard_api.services import agent_service, usage_caps
from wizard_api.services.agent_service import sse
from wizard_api.services.agent_tool_guard import ToolGuard

KEY = "sk-ant-api03-" + "a1B2_c3D-" * 6
OTHER_KEY = "sk-ant-api03-" + "z9Y8_x7W-" * 6

needs_sdk = pytest.mark.skipif(
    not agent_service._SDK_AVAILABLE, reason="claude-agent-sdk not installed"
)


@pytest.fixture
def deployment_on_foundry(monkeypatch):
    """The api's environment as in production: Foundry, its key and a model alias."""
    monkeypatch.setenv("CLAUDE_CODE_USE_FOUNDRY", "1")
    monkeypatch.setenv("ANTHROPIC_FOUNDRY_API_KEY", "deployment-secret")
    monkeypatch.setenv("ANTHROPIC_FOUNDRY_RESOURCE", "gaik-resource")
    monkeypatch.setenv("ANTHROPIC_DEFAULT_SONNET_MODEL", "deployment-name")
    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-haiku-5-5")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)


# --- the agent's environment -----------------------------------------------------------


def test_on_the_deployment_key_the_environment_is_left_as_it_is(deployment_on_foundry) -> None:
    env = agent_service._agent_env()

    assert env["CLAUDE_CODE_USE_FOUNDRY"] == "1"
    assert env["ANTHROPIC_FOUNDRY_API_KEY"] == "deployment-secret"
    assert "ANTHROPIC_API_KEY" not in env


def test_on_an_own_key_the_agent_calls_anthropic_with_it_and_nothing_else(
    deployment_on_foundry,
) -> None:
    env = agent_service._agent_env(KEY)

    assert env["ANTHROPIC_API_KEY"] == KEY
    assert env["ANTHROPIC_MODEL"] == "claude-haiku-5-5"
    for name in (
        "CLAUDE_CODE_USE_FOUNDRY",
        "CLAUDE_CODE_USE_BEDROCK",
        "CLAUDE_CODE_USE_VERTEX",
        "ANTHROPIC_FOUNDRY_API_KEY",
        "ANTHROPIC_FOUNDRY_RESOURCE",
        "ANTHROPIC_DEFAULT_SONNET_MODEL",
    ):
        assert env[name] == "", name


def test_the_bridge_overrides_the_agent_containers_own_foundry_settings(
    deployment_on_foundry, monkeypatch
) -> None:
    # The agent container has its own Foundry variables; the api's empty values
    # go over them, so the CLI there runs on the key alone.
    passed = agent_bridge.passed_env(agent_service._agent_env(KEY))
    container = {
        "CLAUDE_CODE_USE_FOUNDRY": "1",
        "ANTHROPIC_FOUNDRY_API_KEY": "deployment-secret",
        "ANTHROPIC_FOUNDRY_RESOURCE": "gaik-resource",
        "ANTHROPIC_DEFAULT_HAIKU_MODEL": "deployment-name",
        "ANTHROPIC_MODEL": "claude-haiku-5-5",
    }

    cli_env = {**container, **passed}

    assert cli_env["ANTHROPIC_API_KEY"] == KEY
    assert cli_env["CLAUDE_CODE_USE_FOUNDRY"] == ""
    assert cli_env["ANTHROPIC_FOUNDRY_API_KEY"] == ""
    assert cli_env["ANTHROPIC_DEFAULT_HAIKU_MODEL"] == ""
    assert cli_env["ANTHROPIC_MODEL"] == "claude-haiku-5-5"


@needs_sdk
def test_the_agents_options_carry_the_own_key(deployment_on_foundry, tmp_path) -> None:
    guard = ToolGuard(tmp_path, tmp_path)

    own = agent_service._build_options(tmp_path, tmp_path, guard=guard, own_key=KEY)
    deployment = agent_service._build_options(tmp_path, tmp_path, guard=guard)

    assert own.env["ANTHROPIC_API_KEY"] == KEY
    assert own.model == "claude-haiku-5-5"
    assert "ANTHROPIC_API_KEY" not in deployment.env


# --- a live agent on another key -----------------------------------------------------


class _Client:
    def __init__(self) -> None:
        self.disconnected = False

    async def disconnect(self) -> None:
        self.disconnected = True


def _live(key: str | None, *, busy: bool = False) -> dict:
    lock = asyncio.Lock()
    if busy:
        asyncio.run(lock.acquire())
    return {
        "client": _Client(),
        "lock": lock,
        "last_active": time.time(),
        "handed_at": 0.0,
        "user_id": "ann",
        "key_digest": key_digest(key),
    }


@pytest.fixture
def agents(monkeypatch):
    sessions: dict = {}
    started: list[str | None] = []
    monkeypatch.setattr(agent_service, "AGENT_SESSIONS", sessions)
    monkeypatch.setattr(agent_service, "_STARTING", {})
    monkeypatch.setattr(agent_service, "_START_LOCKS", {})
    monkeypatch.setattr(agent_service, "TURNS", {})
    monkeypatch.setattr(agent_service, "_SDK_AVAILABLE", True)

    async def fake_start(
        session_id,
        output_dir,
        locale,
        resume_id,
        transcript,
        user_id,
        budget_usd=None,
        own_key=None,
    ):
        started.append(own_key)
        sessions[session_id] = _live(own_key)
        return sessions[session_id]

    monkeypatch.setattr(agent_service, "_start_session", fake_start)
    return sessions, started


def _get(session_id: str, key: str | None) -> dict:
    return asyncio.run(
        agent_service.get_or_create_session(session_id, "/unused", user_id="ann", own_key=key)
    )


@pytest.mark.parametrize(
    ("before", "after"),
    [(None, KEY), (KEY, None), (KEY, OTHER_KEY)],
    ids=["key added", "key removed", "key changed"],
)
def test_an_idle_agent_on_another_key_is_replaced(agents, before, after) -> None:
    sessions, started = agents
    old = _live(before)
    sessions["s1"] = old

    agent = _get("s1", after)

    assert old["client"].disconnected
    assert started == [after]
    assert agent["key_digest"] == key_digest(after)


def test_an_agent_on_the_same_key_is_kept(agents) -> None:
    sessions, started = agents
    old = _live(KEY)
    sessions["s1"] = old

    assert _get("s1", KEY) is old
    assert started == []
    assert not old["client"].disconnected


def test_a_busy_agent_on_another_key_is_not_ended(agents) -> None:
    sessions, started = agents
    busy = _live(None, busy=True)
    sessions["s1"] = busy

    # The chat route refuses the message as busy when it meets this agent.
    assert _get("s1", KEY) is busy
    assert not busy["client"].disconnected
    assert started == []


# --- a key Anthropic refuses ---------------------------------------------------------


def _result(text: str):
    from claude_agent_sdk import ResultMessage

    return ResultMessage(
        subtype="success",
        duration_ms=1,
        duration_api_ms=1,
        is_error=True,
        num_turns=1,
        session_id="s",
        total_cost_usd=0,
        result=text,
    )


def _text(text: str):
    wanted = {f.name for f in dataclasses.fields(agent_service.StreamEvent)}
    kwargs = {
        "uuid": "u",
        "session_id": "s",
        "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": text}},
        "parent_tool_use_id": None,
    }
    return agent_service.StreamEvent(**{k: v for k, v in kwargs.items() if k in wanted})


class _TurnClient(_Client):
    def __init__(self, messages) -> None:
        super().__init__()
        self.messages = messages

    async def query(self, prompt, session_id="default") -> None:
        pass

    async def receive_response(self):
        for message in self.messages:
            yield message


def _turn(monkeypatch, messages, key):
    agent = {
        "client": _TurnClient(messages),
        "lock": asyncio.Lock(),
        "last_active": 0.0,
        "locale": "en",
        "key_digest": key_digest(key),
    }
    monkeypatch.setattr(agent_service, "AGENT_SESSIONS", {"sid": agent})

    async def run() -> list[str]:
        return [f async for f in agent_service.stream_turn_for(agent, "Hei", [])]

    return [json.loads(f.removeprefix("data: ").strip()) for f in asyncio.run(run())]


# What the CLI streams, then reports, when Anthropic refuses the key (Claude Code 2.1).
REFUSED = "Invalid API key · Fix external API key"


@needs_sdk
@pytest.mark.parametrize(
    "said", [REFUSED, "Credit balance is too low", "There's an issue with the selected model"]
)
def test_a_refused_own_key_is_named_in_the_chat(monkeypatch, caplog, said) -> None:
    caplog.set_level(logging.WARNING, logger="wizard_api.services.agent_service")

    payloads = _turn(monkeypatch, [_text(said), _result(said)], KEY)

    assert payloads[-1] == agent_service.OWN_KEY_REFUSED_FRAME
    assert KEY not in caplog.text


@needs_sdk
def test_on_the_deployment_key_the_same_failure_is_a_plain_error(monkeypatch) -> None:
    payloads = _turn(monkeypatch, [_text(REFUSED), _result(REFUSED)], None)

    assert payloads[-1]["error"] is True
    assert payloads[-1].get("code") != "own_key_refused"
    assert "reference" in payloads[-1]["message"]


@needs_sdk
def test_another_failure_on_an_own_key_is_a_plain_error(monkeypatch) -> None:
    payloads = _turn(monkeypatch, [_result("Overloaded")], KEY)

    assert payloads[-1].get("code") != "own_key_refused"


def test_the_refusal_frame_is_told_from_other_errors() -> None:
    assert agent_service.frame_is_own_key_refusal(sse(agent_service.OWN_KEY_REFUSED_FRAME))
    assert not agent_service.frame_is_own_key_refusal(sse({"error": True, "message": "x"}))
    assert not agent_service.frame_is_own_key_refusal("data: not json\n\n")


# --- the chat route ------------------------------------------------------------------


@pytest.fixture
def turn_client(client, db_engine, monkeypatch):
    """A database session per request, as the chat's own turn opens one; caps on."""
    factory = sessionmaker(autocommit=False, autoflush=False, bind=db_engine)

    def own_session():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = own_session
    monkeypatch.setenv("WIZARD_SESSION_MAX_COST_USD", "5")
    monkeypatch.setenv("WIZARD_USER_MAX_COST_USD", "10")
    monkeypatch.setenv("WIZARD_DEPLOYMENT_MAX_COST_USD", "100")
    return client


def _wait_for(condition, seconds: float = 5.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.02)


@requires_postgres
def test_a_message_with_a_malformed_key_is_refused_before_an_agent_is_woken(
    turn_client, monkeypatch
) -> None:
    async def no_agent(*args, **kwargs):
        raise AssertionError("no agent may be started")

    monkeypatch.setattr(agent_service, "get_or_create_session", no_agent)
    sid = turn_client.post("/sessions", json={"user_id": "ann", "title": "S"}).json()["id"]

    res = turn_client.post(
        f"/sessions/{sid}/chat", json={"message": "Hei"}, headers={OWN_KEY_HEADER: "not-a-key"}
    )

    assert res.status_code == 400
    assert res.json()["detail"]["error"] == "own_key_invalid"
    assert "not-a-key" not in res.text


@requires_postgres
def test_on_an_own_key_a_reached_cap_neither_refuses_nor_counts_the_turn(
    turn_client, db_engine, monkeypatch
) -> None:
    sdk = pytest.importorskip("claude_agent_sdk")
    given: list[dict] = []
    agent = {"lock": asyncio.Lock()}

    async def fake_agent(session_id, output_dir, locale=None, **kwargs):
        given.append(kwargs)
        return agent

    async def stream(_agent, message, parts):
        result = sdk.ResultMessage(
            subtype="success",
            duration_ms=1,
            duration_api_ms=1,
            is_error=False,
            num_turns=1,
            session_id="s",
            total_cost_usd=3.0,
        )
        agent["turn_results"] = [("turn", result)]
        parts.append("Valmis.")
        yield sse({"delta": "Valmis."})
        yield sse({"done": True})

    monkeypatch.setattr(agent_service, "get_or_create_session", fake_agent)
    monkeypatch.setattr(agent_service, "stream_turn_for", stream)
    sid = turn_client.post("/sessions", json={"user_id": "ann", "title": "S"}).json()["id"]
    db = sessionmaker(bind=db_engine)()
    try:
        usage_caps.record_cost(db, "ann", 5.0, session=db.get(WizardSession, uuid.UUID(sid)))
    finally:
        db.close()

    # The session's cap is full: on the deployment's key the message is refused.
    refused = turn_client.post(f"/sessions/{sid}/chat", json={"message": "Hei"})
    assert refused.status_code == 402

    res = turn_client.post(
        f"/sessions/{sid}/chat", json={"message": "Hei"}, headers={OWN_KEY_HEADER: KEY}
    )
    assert res.status_code == 200
    _wait_for(lambda: not agent_service.is_busy(sid))

    assert given[-1]["own_key"] == KEY
    assert given[-1]["budget_usd"] is None
    detail = turn_client.get(f"/sessions/{sid}").json()
    assert detail["metadata"][usage_caps.SESSION_COST_KEY] == pytest.approx(5.0)
    assert "ann" not in usage_caps._RESERVED  # noqa: SLF001 - nothing was held
