"""A chat message on the user's own Anthropic API key (X-Wizard-Anthropic-Key).

The web app sends the key of a user who added one with each of their messages.
The agent then calls Anthropic with it, on the model the user chose or Anthropic's
default in own_key.PROVIDERS, and nothing of the
deployment's own routing (Foundry), endpoint or credentials is left for it to
use, also in the agent container, whose own variables the bridge overrides. The
usage caps neither refuse nor count such a turn. An idle live agent on another
key is replaced by one on the message's key, one in use is not used, and a key
Anthropic refuses is said so in the chat instead of a reference to the log.
Only a user whose usage tier has an own key may send one (services/user_tiers.py).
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
from wizard_api import own_key as own_key_module
from wizard_api.db import get_db
from wizard_api.main import app
from wizard_api.models import WizardSession
from wizard_api.own_key import OPENCODE, OWN_KEY_HEADER, OwnAccount, as_account, key_digest
from wizard_api.services import agent_service, org_settings, usage_caps
from wizard_api.services.agent_service import sse
from wizard_api.services.agent_tool_guard import ToolGuard

KEY = "sk-ant-api03-" + "a1B2_c3D-" * 6
OTHER_KEY = "sk-ant-api03-" + "z9Y8_x7W-" * 6

needs_sdk = pytest.mark.skipif(
    not agent_service._SDK_AVAILABLE, reason="claude-agent-sdk not installed"
)


@pytest.fixture(autouse=True)
def advanced_by_default(monkeypatch):
    """On the Advanced tier, whose caps these tests set; these users have no tier of their own."""
    monkeypatch.setenv("WIZARD_DEFAULT_TIER", "advanced")
    monkeypatch.delenv("WIZARD_OWN_KEYS", raising=False)


@pytest.fixture
def deployment_on_foundry(monkeypatch):
    """The api's environment as in production: Foundry, its key and a model alias."""
    monkeypatch.setenv("CLAUDE_CODE_USE_FOUNDRY", "1")
    monkeypatch.setenv("ANTHROPIC_FOUNDRY_API_KEY", "deployment-secret")
    monkeypatch.setenv("ANTHROPIC_FOUNDRY_RESOURCE", "gaik-resource")
    monkeypatch.setenv("ANTHROPIC_DEFAULT_SONNET_MODEL", "deployment-name")
    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-haiku-5-5")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_MAX_RETRIES", raising=False)


# --- the agent's environment -----------------------------------------------------------


def test_on_the_deployment_key_the_environment_is_left_as_it_is(deployment_on_foundry) -> None:
    env = agent_service._agent_env()

    assert env["CLAUDE_CODE_USE_FOUNDRY"] == "1"
    assert env["ANTHROPIC_FOUNDRY_API_KEY"] == "deployment-secret"
    assert "ANTHROPIC_API_KEY" not in env
    assert agent_service.OWN_KEY_ENV not in env
    assert "CLAUDE_CODE_MAX_RETRIES" not in env


def test_on_an_own_key_the_agent_calls_anthropic_with_it_and_nothing_else(
    deployment_on_foundry,
) -> None:
    env = agent_service._agent_env(KEY)

    assert env[agent_service.OWN_KEY_ENV] == KEY
    assert env["ANTHROPIC_MODEL"] == "claude-haiku-5-5"
    # A refused key is retried with the whole budget when it comes from
    # apiKeyHelper, so the own-key agent gets a small one.
    assert env["CLAUDE_CODE_MAX_RETRIES"] == "4"
    for name in (
        "ANTHROPIC_API_KEY",
        "CLAUDE_CODE_USE_FOUNDRY",
        "CLAUDE_CODE_USE_BEDROCK",
        "CLAUDE_CODE_USE_VERTEX",
        "CLAUDE_CODE_OAUTH_TOKEN",
        "ANTHROPIC_AUTH_TOKEN",
        "ANTHROPIC_BASE_URL",
        "ANTHROPIC_CUSTOM_HEADERS",
        "ANTHROPIC_FOUNDRY_API_KEY",
        "ANTHROPIC_FOUNDRY_RESOURCE",
        "ANTHROPIC_DEFAULT_SONNET_MODEL",
    ):
        assert env[name] == "", name


def test_the_bridge_overrides_the_settings_only_the_agent_container_has(
    monkeypatch, tmp_path
) -> None:
    # The api has none of them; the agent container has its own provider,
    # endpoint and credentials. The bridge starts the CLI with the container's
    # variables under the api's, and the api's empty values win.
    for name in (*agent_service._OWN_KEY_BLANKED, "ANTHROPIC_MODEL", agent_service.OWN_KEY_ENV):
        monkeypatch.delenv(name, raising=False)
    passed = agent_bridge.passed_env(agent_service._agent_env(KEY))
    container = {
        "CLAUDE_CODE_USE_FOUNDRY": "1",
        "CLAUDE_CODE_USE_MANTLE": "1",
        "CLAUDE_CODE_OAUTH_TOKEN": "deployment-login",
        "ANTHROPIC_FOUNDRY_API_KEY": "deployment-secret",
        "ANTHROPIC_FOUNDRY_AUTH_TOKEN": "deployment-token",
        "ANTHROPIC_PROFILE": "deployment-profile",
        "ANTHROPIC_API_KEY": "deployment-api-key",
        "ANTHROPIC_AUTH_TOKEN": "deployment-token",
        "ANTHROPIC_BASE_URL": "https://proxy.example",
        "ANTHROPIC_CUSTOM_HEADERS": "X-Deployment: 1",
        "ANTHROPIC_DEFAULT_HAIKU_MODEL": "deployment-name",
    }
    for name, value in container.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-haiku-5-5")
    monkeypatch.setenv(agent_bridge.ROOTS_ENV, str(tmp_path))

    _, _, _, cli_env = agent_bridge._check_request(
        {"argv": ["claude"], "cwd": str(tmp_path), "env": passed}
    )

    assert cli_env[agent_service.OWN_KEY_ENV] == KEY
    for name in container:
        assert cli_env[name] == "", name
    assert cli_env["ANTHROPIC_MODEL"] == "claude-haiku-5-5"


@needs_sdk
def test_the_agents_options_carry_the_own_key(deployment_on_foundry, tmp_path) -> None:
    guard = ToolGuard(tmp_path, tmp_path)

    own = agent_service._build_options(tmp_path, tmp_path, guard=guard, own_key=KEY)
    deployment = agent_service._build_options(tmp_path, tmp_path, guard=guard)

    assert own.env[agent_service.OWN_KEY_ENV] == KEY
    assert own.model == "claude-haiku-5-5"
    assert agent_service.OWN_KEY_ENV not in deployment.env
    assert deployment.settings is None


@needs_sdk
def test_the_agents_options_carry_the_sessions_choice(
    deployment_on_foundry, tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("WIZARD_AGENT_EFFORT", "low")
    guard = ToolGuard(tmp_path, tmp_path, user_id="ann")
    choice = agent_service.AgentChoice("claude-opus-5-5", "high")

    options = agent_service._build_options(tmp_path, tmp_path, guard=guard, choice=choice)
    assert (options.model, options.effort) == ("claude-opus-5-5", "high")
    assert options.env["ANTHROPIC_FOUNDRY_API_KEY"] == "deployment-secret"

    # A model without a level gets none, whatever the deployment's is.
    plain = agent_service.AgentChoice("claude-haiku-5-5")
    options = agent_service._build_options(tmp_path, tmp_path, guard=guard, choice=plain)
    assert options.effort is None

    # The admin's provider; a user's own key, and the model they chose for it, go before it.
    theirs = agent_service.AgentChoice(
        "claude-opus-5-5", None, org_settings.Provider("anthropic", OTHER_KEY)
    )
    options = agent_service._build_options(tmp_path, tmp_path, guard=guard, choice=theirs)
    assert options.env[agent_service.OWN_KEY_ENV] == OTHER_KEY
    assert json.loads(options.settings) == {"apiKeyHelper": agent_service.OWN_KEY_HELPER}
    options = agent_service._build_options(
        tmp_path, tmp_path, guard=guard, own_key=KEY, model="claude-haiku-5-5", choice=theirs
    )
    assert (options.model, options.env[agent_service.OWN_KEY_ENV]) == ("claude-haiku-5-5", KEY)


def test_on_an_own_account_its_model_goes_before_the_sessions_choice() -> None:
    choice = agent_service.AgentChoice("claude-opus-5-5", "high")
    assert agent_service.model_run(None, choice) == "claude-opus-5-5"
    assert agent_service.model_run(KEY, choice) == "claude-haiku-5-5"
    chosen = OwnAccount("anthropic", KEY, model="claude-sonnet-5-5")
    assert agent_service.model_run(chosen, choice) == "claude-sonnet-5-5"


@needs_sdk
def test_the_own_key_reaches_the_cli_through_its_key_helper_alone(
    deployment_on_foundry, tmp_path
) -> None:
    # In ANTHROPIC_API_KEY the key would make the CLI fetch and apply the
    # server-managed settings of the key's organization; from apiKeyHelper it
    # does not. The command line carries the helper, never the key.
    guard = ToolGuard(tmp_path, tmp_path)

    own = agent_service._build_options(tmp_path, tmp_path, guard=guard, own_key=KEY)

    assert own.env["ANTHROPIC_API_KEY"] == ""
    assert json.loads(own.settings) == {"apiKeyHelper": f"printenv {agent_service.OWN_KEY_ENV}"}
    assert KEY not in own.settings


@needs_sdk
def test_on_an_own_key_the_deployments_model_names_are_not_used(
    deployment_on_foundry, monkeypatch, tmp_path
) -> None:
    # Without ANTHROPIC_MODEL the deployment runs on its Foundry deployment
    # name, and its fallback may be one too: neither is a model of Anthropic's API.
    monkeypatch.delenv("ANTHROPIC_MODEL")
    monkeypatch.setenv("WIZARD_AGENT_FALLBACK_MODEL", "fallback-deployment")
    guard = ToolGuard(tmp_path, tmp_path)

    own = agent_service._build_options(tmp_path, tmp_path, guard=guard, own_key=KEY)
    deployment = agent_service._build_options(tmp_path, tmp_path, guard=guard)

    assert own.model == agent_service.DEFAULT_MODEL
    assert own.fallback_model is None
    assert deployment.model == "deployment-name"
    assert deployment.fallback_model == "fallback-deployment"


@needs_sdk
def test_an_anthropic_key_without_a_model_runs_on_anthropics_default_model(
    deployment_on_foundry, monkeypatch, tmp_path
) -> None:
    # An account from before models could be chosen names none: it runs on the
    # model the dialog shows for it, as on OpenCode, not on the deployment's.
    from claude_agent_sdk import ResultMessage

    monkeypatch.setenv("ANTHROPIC_MODEL", "deployment-model")
    built: dict = {}

    class _Client:
        def __init__(self, *args, **kwargs):
            pass

        async def connect(self):
            pass

        async def query(self, text):
            pass

        async def receive_response(self):
            yield ResultMessage(
                subtype="success",
                duration_ms=1,
                duration_api_ms=1,
                is_error=False,
                num_turns=1,
                session_id="s",
                total_cost_usd=0.0,
                result="ok",
            )

    (tmp_path / "SKILL.md").write_text("skill")
    monkeypatch.setattr(agent_service, "resolve_wizard_dir", lambda: tmp_path)
    monkeypatch.setattr(agent_service, "_build_options", lambda *a, **k: built.update(k))
    monkeypatch.setattr(agent_service, "ClaudeSDKClient", _Client)
    monkeypatch.setattr(agent_service, "AGENT_SESSIONS", {})
    account = OwnAccount("anthropic", KEY)

    agent = asyncio.run(
        agent_service._start_session(
            "s-1", str(tmp_path / "out"), "fi", None, None, "ann", None, account
        )
    )

    assert built["model"] == agent["model"] == "claude-haiku-5-5"
    assert agent_service.turn_model(account) == "claude-haiku-5-5"
    chosen = OwnAccount("anthropic", KEY, "claude-opus-5-5")
    assert agent_service.turn_model(chosen) == "claude-opus-5-5"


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
        choice=None,
        thinking=False,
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
    # The header's key reaches the agent as an Anthropic account on Claude Code.
    assert started == [as_account(after)]
    assert agent["key_digest"] == key_digest(after)


@pytest.mark.parametrize("to_opencode", [True, False], ids=["to OpenCode", "to Claude Code"])
def test_the_same_key_on_another_harness_gets_a_new_agent(agents, to_opencode) -> None:
    sessions, started = agents
    on_claude_code, on_opencode = as_account(KEY), OwnAccount("anthropic", KEY, harness=OPENCODE)
    before, after = (on_claude_code, on_opencode) if to_opencode else (on_opencode, on_claude_code)
    old = _live(before)
    sessions["s1"] = old

    agent = _get("s1", after)

    assert old["client"].disconnected
    assert started == [after]
    assert agent["key_digest"] == key_digest(after) != key_digest(before)


def test_an_agent_on_the_same_key_is_kept(agents) -> None:
    sessions, started = agents
    old = _live(KEY)
    sessions["s1"] = old

    assert _get("s1", KEY) is old
    assert started == []
    assert not old["client"].disconnected


def test_a_busy_agent_on_another_key_is_neither_ended_nor_used(agents) -> None:
    sessions, started = agents
    busy = _live(None, busy=True)
    sessions["s1"] = busy

    with pytest.raises(agent_service.AgentKeyBusyError):
        _get("s1", KEY)
    assert not busy["client"].disconnected
    assert started == []


def test_an_agent_started_on_another_key_while_waiting_is_not_used(agents) -> None:
    sessions, started = agents

    async def run() -> None:
        lock = agent_service._START_LOCKS.setdefault("s1", asyncio.Lock())
        await lock.acquire()  # another request is starting the session's agent
        waiting = asyncio.create_task(
            agent_service.get_or_create_session("s1", "/unused", user_id="ann", own_key=KEY)
        )
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        sessions["s1"] = _live(None)  # ... on the deployment's key, for itself
        lock.release()
        with pytest.raises(agent_service.AgentKeyBusyError):
            await waiting

    asyncio.run(run())
    assert started == []
    assert not sessions["s1"]["client"].disconnected


# --- a key Anthropic refuses ---------------------------------------------------------


def _result(text: str, status: int | None = None):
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
        api_error_status=status,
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
    live = {"sid": agent}
    monkeypatch.setattr(agent_service, "AGENT_SESSIONS", live)
    monkeypatch.setattr(agent_service, "_START_LOCKS", {})

    async def run() -> list[str]:
        return [f async for f in agent_service.stream_turn_for(agent, "Hei", [])]

    frames = asyncio.run(run())
    return [json.loads(f.removeprefix("data: ").strip()) for f in frames], live


# What the CLI streams, then reports, when Anthropic refuses the key (Claude Code 2.1).
REFUSED = "Invalid API key · Fix external API key"


@needs_sdk
@pytest.mark.parametrize(
    ("said", "status"),
    [
        (REFUSED, 401),
        ("API Error: 403 permission denied", 403),
        ("API Error: 404 model not found", 404),
        (REFUSED, None),
        ("Credit balance is too low", None),
        ("Payment required", 402),
        ("Insufficient Balance", None),
        ("There's an issue with the selected model", None),
    ],
)
def test_a_refused_own_key_is_named_in_the_chat_and_its_agent_ended(
    monkeypatch, caplog, said, status
) -> None:
    caplog.set_level(logging.WARNING, logger="wizard_api.services.agent_service")
    said = f"{said} ({KEY})"  # what the CLI said is never logged, nor the key

    payloads, live = _turn(monkeypatch, [_text(said), _result(said, status)], KEY)

    assert payloads[-1] == agent_service.OWN_KEY_REFUSED_FRAME
    assert "refused a user's own API key" in caplog.text
    assert KEY not in caplog.text
    # The next message starts an agent on the key it carries.
    assert live == {}


@needs_sdk
def test_on_the_deployment_key_the_same_failure_is_a_plain_error(monkeypatch) -> None:
    payloads, _ = _turn(monkeypatch, [_text(REFUSED), _result(REFUSED, 401)], None)

    assert payloads[-1]["error"] is True
    assert payloads[-1].get("code") != "own_key_refused"
    assert "reference" in payloads[-1]["message"]


@needs_sdk
@pytest.mark.parametrize(
    ("said", "status"),
    [
        ("Overloaded", 529),
        ("Overloaded", None),
        ("[Errno 13] Permission denied: '/sessions/x'", None),
        ("API key helper failed", None),
    ],
)
def test_another_failure_on_an_own_key_is_a_plain_error(monkeypatch, said, status) -> None:
    payloads, live = _turn(monkeypatch, [_result(said, status)], KEY)

    assert payloads[-1].get("code") != "own_key_refused"
    assert "sid" in live


def test_an_account_without_its_provider_is_refused() -> None:
    """Not served on the deployment's own account, as a message without one is."""
    with pytest.raises(Exception) as refused:
        own_key_module.own_key(None, None, "sk-" + "a1" * 16, None, None, None)
    assert getattr(refused.value, "status_code", None) == 400
    assert own_key_module.own_key(None, None, None, None, None, None) is None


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
    # These users are on the Advanced tier (advanced_by_default), which has caps of its own.
    monkeypatch.setenv("WIZARD_ADVANCED_SESSION_MAX_COST_USD", "5")
    monkeypatch.setenv("WIZARD_ADVANCED_USER_MAX_COST_USD", "10")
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
@pytest.mark.parametrize("tier, own_keys", [("lite", None), ("normal", "0"), ("advanced", "0")])
def test_a_key_from_a_user_whose_tier_has_none_is_refused_before_an_agent_is_woken(
    turn_client, monkeypatch, tier, own_keys
) -> None:
    async def no_agent(*args, **kwargs):
        raise AssertionError("no agent may be started")

    monkeypatch.setattr(agent_service, "get_or_create_session", no_agent)
    monkeypatch.setenv("WIZARD_DEFAULT_TIER", tier)
    if own_keys is not None:
        monkeypatch.setenv("WIZARD_OWN_KEYS", own_keys)
    sid = turn_client.post("/sessions", json={"user_id": "ann", "title": "S"}).json()["id"]

    res = turn_client.post(
        f"/sessions/{sid}/chat", json={"message": "Hei"}, headers={OWN_KEY_HEADER: KEY}
    )

    assert res.status_code == 403
    assert res.json()["detail"]["error"] == "own_key_not_allowed"
    assert KEY not in res.text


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

    assert given[-1]["own_key"] == as_account(KEY)
    assert given[-1]["budget_usd"] is None
    detail = turn_client.get(f"/sessions/{sid}").json()
    assert detail["metadata"][usage_caps.SESSION_COST_KEY] == pytest.approx(5.0)
    assert "ann" not in usage_caps._RESERVED  # noqa: SLF001 - nothing was held


@requires_postgres
def test_on_an_own_key_the_deployments_reached_cap_still_refuses_the_turn(
    turn_client, monkeypatch
) -> None:
    """The agent runs on the user's account, the wizard's scripts on the deployment's."""

    async def no_agent(*args, **kwargs):
        raise AssertionError("no agent may be started")

    monkeypatch.setattr(agent_service, "get_or_create_session", no_agent)
    monkeypatch.setenv("WIZARD_DEPLOYMENT_MAX_COST_USD", "0.001")
    sid = turn_client.post("/sessions", json={"user_id": "ann", "title": "S"}).json()["id"]

    res = turn_client.post(
        f"/sessions/{sid}/chat", json={"message": "Hei"}, headers={OWN_KEY_HEADER: KEY}
    )

    assert res.status_code == 402
    assert KEY not in res.text


@requires_postgres
def test_a_message_that_meets_an_agent_in_use_on_another_key_is_refused_as_busy(
    turn_client, monkeypatch
) -> None:
    async def other_key(*args, **kwargs):
        raise agent_service.AgentKeyBusyError("The wizard is still responding.")

    monkeypatch.setattr(agent_service, "get_or_create_session", other_key)
    sid = turn_client.post("/sessions", json={"user_id": "ann", "title": "S"}).json()["id"]

    res = turn_client.post(
        f"/sessions/{sid}/chat", json={"message": "Hei"}, headers={OWN_KEY_HEADER: KEY}
    )

    assert res.status_code == 409
    assert not agent_service.is_busy(sid)


@requires_postgres
def test_a_refused_turn_does_not_replace_the_remembered_conversation(
    turn_client, monkeypatch
) -> None:
    agent = {"lock": asyncio.Lock(), "sdk_session_id": "refused-setup"}

    async def fake_agent(session_id, output_dir, locale=None, **kwargs):
        return agent

    async def stream(_agent, message, parts):
        yield sse(agent_service.OWN_KEY_REFUSED_FRAME)

    monkeypatch.setattr(agent_service, "get_or_create_session", fake_agent)
    monkeypatch.setattr(agent_service, "stream_turn_for", stream)
    sid = turn_client.post("/sessions", json={"user_id": "ann", "title": "S"}).json()["id"]

    res = turn_client.post(
        f"/sessions/{sid}/chat", json={"message": "Hei"}, headers={OWN_KEY_HEADER: KEY}
    )
    assert res.status_code == 200
    _wait_for(lambda: not agent_service.is_busy(sid))

    metadata = turn_client.get(f"/sessions/{sid}").json()["metadata"]
    assert metadata.get("agent_sdk_session_id") != "refused-setup"


@requires_postgres
def test_a_refused_turn_after_a_restart_keeps_neither_the_notice_nor_the_message(
    turn_client, monkeypatch
) -> None:
    """The restart notice is said in the chat, but the agent never saw the message:
    the transcript does not take the notice for its reply."""
    agent = {"lock": asyncio.Lock(), "sdk_session_id": None, "notice_pending": True}

    async def fake_agent(session_id, output_dir, locale=None, **kwargs):
        return agent

    async def stream(_agent, message, parts):
        yield sse(agent_service.OWN_KEY_REFUSED_FRAME)

    monkeypatch.setattr(agent_service, "get_or_create_session", fake_agent)
    monkeypatch.setattr(agent_service, "stream_turn_for", stream)
    sid = turn_client.post("/sessions", json={"user_id": "ann", "title": "S"}).json()["id"]

    res = turn_client.post(
        f"/sessions/{sid}/chat", json={"message": "Hei"}, headers={OWN_KEY_HEADER: KEY}
    )
    assert res.status_code == 200
    _wait_for(lambda: not agent_service.is_busy(sid))

    metadata = turn_client.get(f"/sessions/{sid}").json()["metadata"]
    assert not metadata.get("messages")


OPENAI_HEADERS = {
    "X-Wizard-Agent-Provider": "openai",
    "X-Wizard-Agent-Key": "sk-proj-" + "Ab3_dE5-" * 6,
}


@requires_postgres
def test_a_turn_on_opencode_forgets_the_stored_claude_code_conversation(
    turn_client, monkeypatch
) -> None:
    """Claude Code resumed later would not know what was said on OpenCode: the next
    agent on Claude Code starts from the stored transcript instead."""
    agents = [
        {"lock": asyncio.Lock(), "sdk_session_id": "cc-1"},
        {"lock": asyncio.Lock(), "sdk_session_id": None, "harness": "opencode"},
    ]

    async def fake_agent(session_id, output_dir, locale=None, **kwargs):
        return agents.pop(0)

    async def stream(_agent, message, parts):
        parts.append("Valmis.")
        yield sse({"delta": "Valmis."})
        yield sse({"done": True})

    monkeypatch.setattr(agent_service, "get_or_create_session", fake_agent)
    monkeypatch.setattr(agent_service, "stream_turn_for", stream)
    sid = turn_client.post("/sessions", json={"user_id": "ann", "title": "S"}).json()["id"]

    for headers in ({OWN_KEY_HEADER: KEY}, OPENAI_HEADERS):
        res = turn_client.post(f"/sessions/{sid}/chat", json={"message": "Hei"}, headers=headers)
        assert res.status_code == 200
        _wait_for(lambda: not agent_service.is_busy(sid))
        if headers is not OPENAI_HEADERS:
            stored = turn_client.get(f"/sessions/{sid}").json()["metadata"]
            assert stored["agent_sdk_session_id"] == "cc-1"

    metadata = turn_client.get(f"/sessions/{sid}").json()["metadata"]
    assert metadata.get("agent_sdk_session_id") is None
    # Still known as the session's own, so removing the session removes it.
    assert "cc-1" in metadata["agent_sdk_session_ids"]
    # Each reply names the model it was written on, for the AI marker.
    replies = [m for m in metadata["messages"] if m["role"] == "assistant"]
    assert [m.get("model") for m in replies] == ["claude-haiku-5-5", "openai/gpt-6.2-sol"]


@requires_postgres
def test_a_key_that_needs_opencode_where_there_is_none_says_so(turn_client, monkeypatch) -> None:
    async def no_opencode(session_id, output_dir, locale=None, **kwargs):
        raise agent_service.OwnKeyHarnessError("OpenAI")

    monkeypatch.setattr(agent_service, "get_or_create_session", no_opencode)
    sid = turn_client.post("/sessions", json={"user_id": "ann", "title": "S"}).json()["id"]

    res = turn_client.post(f"/sessions/{sid}/chat", json={"message": "Hei"}, headers=OPENAI_HEADERS)

    assert res.status_code == 503
    detail = res.json()["detail"]
    assert detail["error"] == "own_key_unavailable"
    assert "OpenAI key" in detail["message"] and "account menu" in detail["message"]


@requires_postgres
def test_a_stale_resume_is_retried_on_the_messages_own_key(turn_client, monkeypatch) -> None:
    given: list[dict] = []
    streams: list[int] = []

    async def fake_agent(session_id, output_dir, locale=None, **kwargs):
        given.append(kwargs)
        return {"lock": asyncio.Lock(), "resumed": "sdk"}

    async def stream(_agent, message, parts):
        streams.append(1)
        if len(streams) == 1:
            yield sse({"error": True, "message": "No conversation found"})
            return
        parts.append("Valmis.")
        yield sse({"delta": "Valmis."})
        yield sse({"done": True})

    monkeypatch.setattr(agent_service, "get_or_create_session", fake_agent)
    monkeypatch.setattr(agent_service, "stream_turn_for", stream)
    sid = turn_client.post("/sessions", json={"user_id": "ann", "title": "S"}).json()["id"]

    res = turn_client.post(
        f"/sessions/{sid}/chat", json={"message": "Hei"}, headers={OWN_KEY_HEADER: KEY}
    )
    assert res.status_code == 200
    _wait_for(lambda: not agent_service.is_busy(sid))

    assert len(streams) == 2
    assert [call["own_key"] for call in given] == [as_account(KEY)] * 2
