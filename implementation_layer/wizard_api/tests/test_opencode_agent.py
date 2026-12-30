"""The agent on OpenCode, for a user's own key of any provider (services/opencode_agent.py).

OpenCode runs as an ACP agent; ``OpenCodeClient`` turns what it says into the
Claude Agent SDK's messages, so the turn loop is the same for both harnesses.
Here a stand-in agent (fake_acp_agent.py) speaks the protocol. The guard decides
every tool call OpenCode makes, through ``POST /agent/guard`` with the agent's
own token; the key goes into the agent's environment and nowhere else.
"""

import asyncio
import contextlib
import json
import os
import sys
import time
from pathlib import Path

import pytest
from fastapi import HTTPException
from wizard_api import agent_bridge
from wizard_api.own_key import CLAUDE_CODE, OPENCODE, OwnAccount, key_digest, own_key
from wizard_api.services import agent_service, opencode_agent
from wizard_api.services.agent_tool_guard import ToolGuard

FAKE_AGENT = Path(__file__).with_name("fake_acp_agent.py")
OPENAI_KEY = "sk-proj-" + "Ab3_dE5-" * 6
ANTHROPIC_KEY = "sk-ant-api03-" + "a1B2_c3D-" * 6
ACCOUNT = OwnAccount("openai", OPENAI_KEY, None, OPENCODE)

needs_sdk = pytest.mark.skipif(
    not agent_service._SDK_AVAILABLE, reason="claude-agent-sdk not installed"
)


# --- the headers a message carries ------------------------------------------------------


def _headers(**given):
    names = ("anthropic", "provider", "key", "model", "harness", "resource")
    return own_key(
        **{
            f"x_wizard_{'anthropic_key' if n == 'anthropic' else 'agent_' + n}": given.get(n)
            for n in names
        }
    )


def test_a_message_without_a_key_runs_on_the_deployment() -> None:
    assert _headers() is None


def test_the_anthropic_key_header_alone_still_means_claude_code() -> None:
    account = _headers(anthropic=ANTHROPIC_KEY)
    assert account == OwnAccount("anthropic", ANTHROPIC_KEY)
    assert account.harness == CLAUDE_CODE


def test_another_provider_runs_on_opencode_with_its_default_model() -> None:
    account = _headers(provider="openai", key=OPENAI_KEY)
    assert account.harness == OPENCODE
    assert account.model_id == "gpt-6.2-sol"
    assert opencode_agent.model_ref(account) == "openai/gpt-6.2-sol"


def test_an_anthropic_key_may_run_on_opencode() -> None:
    account = _headers(
        provider="anthropic", key=ANTHROPIC_KEY, harness="opencode", model="claude-haiku-5-5"
    )
    assert account.on_opencode and account.model == "claude-haiku-5-5"


@pytest.mark.parametrize(
    "given",
    [
        {"provider": "acme", "key": OPENAI_KEY},
        {"provider": "openai", "key": "not-a-key"},
        {"provider": "openai", "key": OPENAI_KEY, "harness": "claude-code"},
        {"provider": "openai", "key": OPENAI_KEY, "harness": "codex"},
        {"provider": "openai", "key": OPENAI_KEY, "model": "gpt 6; rm -rf"},
        {"provider": "openai", "key": OPENAI_KEY + '"'},
        {"provider": "azure", "key": "a" * 32},
        {"provider": "azure", "key": "a" * 32, "resource": "evil.example.com/x"},
        {"anthropic": "not-a-key"},
    ],
    ids=[
        "unknown provider",
        "malformed key",
        "claude code off anthropic",
        "unknown harness",
        "malformed model",
        "quote in key",
        "azure without resource",
        "azure host as resource",
        "malformed anthropic key",
    ],
)
def test_a_malformed_account_is_refused(given) -> None:
    with pytest.raises(HTTPException) as refused:
        _headers(**given)
    assert refused.value.status_code == 400


def test_an_account_never_prints_its_key() -> None:
    assert OPENAI_KEY not in repr(ACCOUNT) and OPENAI_KEY not in str(ACCOUNT)


def test_the_digest_of_an_anthropic_key_is_what_it_was() -> None:
    assert key_digest(OwnAccount("anthropic", ANTHROPIC_KEY)) == key_digest(ANTHROPIC_KEY)
    assert key_digest(ACCOUNT) != key_digest(
        OwnAccount("openai", OPENAI_KEY, "gpt-6.1-terra", OPENCODE)
    )
    assert key_digest(OwnAccount("anthropic", ANTHROPIC_KEY, harness=OPENCODE)) != key_digest(
        ANTHROPIC_KEY
    )


# --- configuration and environment ----------------------------------------------------


def test_the_configuration_names_the_key_only_by_reference() -> None:
    config = opencode_agent.opencode_config(ACCOUNT, 40)
    text = json.dumps(config)
    assert OPENAI_KEY not in text
    assert config["provider"]["openai"]["options"]["apiKey"] == "{env:OPENCODE_WIZARD_KEY}"
    assert config["enabled_providers"] == ["openai"]
    assert config["model"] == config["small_model"] == "openai/gpt-6.2-sol"
    assert config["agent"]["build"]["steps"] == 40
    assert config["permission"]["*"] == "allow"
    for tool in ("webfetch", "websearch", "task", "skill", "question", "execute"):
        assert config["permission"][tool] == "deny"
    # The chosen model is listed, so OpenCode cannot fall back to another one.
    assert list(config["provider"]["openai"]["models"]) == ["gpt-6.2-sol"]
    # Nothing starts beside the agent outside the guard.
    assert config["formatter"] is False and config["lsp"] is False


def test_every_provider_has_its_package_and_address_pinned() -> None:
    """A catalog OpenCode fetches cannot send the key elsewhere or swap the package."""
    from wizard_api.own_key import PROVIDERS

    assert set(opencode_agent.PROVIDER_ENDPOINTS) == set(PROVIDERS)
    for name, (package, address) in opencode_agent.PROVIDER_ENDPOINTS.items():
        assert package.startswith(("@ai-sdk/", "@openrouter/")), name
        assert address.startswith("https://"), name
    config = opencode_agent.opencode_config(ACCOUNT, 40)["provider"]["openai"]
    assert config["npm"] == "@ai-sdk/openai"
    assert config["options"]["baseURL"] == "https://api.openai.com/v1"


def test_an_azure_deployment_is_named_with_its_resource() -> None:
    account = OwnAccount("azure", "a" * 32, "my-deployment", OPENCODE, "my-resource")
    config = opencode_agent.opencode_config(account, 10)
    assert config["provider"]["azure"]["options"]["resourceName"] == "my-resource"
    assert (
        config["provider"]["azure"]["options"]["baseURL"]
        == "https://my-resource.openai.azure.com/openai"
    )
    # Named by its owner, so OpenCode cannot look up what it reads: images and PDFs.
    model = config["provider"]["azure"]["models"]["my-deployment"]
    assert model["attachment"] is True
    assert model["modalities"]["input"] == ["text", "image", "pdf"]
    assert config["model"] == "azure/my-deployment"


#: What a GPT model's options add so that its reasoning reaches its next step.
CARRY = {"reasoningSummary": "auto", "include": ["reasoning.encrypted_content"]}
#: What keeps OpenCode from running every session at the model's weakest level.
NO_VARIANT = {"default": {}}


def test_without_a_reasoning_level_the_model_keeps_its_providers_default() -> None:
    config = opencode_agent.opencode_config(ACCOUNT, 40)
    assert config["provider"]["openai"]["models"] == {
        "gpt-6.2-sol": {"variants": NO_VARIANT, "options": CARRY}
    }
    claude = OwnAccount("anthropic", "k" * 40, "claude-sonnet-5-5", OPENCODE)
    assert opencode_agent.opencode_config(claude, 40)["provider"]["anthropic"]["models"] == {
        "claude-sonnet-5-5": {"variants": NO_VARIANT}
    }


BUDGET = {"type": "enabled", "budgetTokens": 16_000}


@pytest.mark.parametrize(
    ("provider", "model", "effort", "options"),
    [
        ("anthropic", "claude-opus-4-5", None, {"thinking": BUDGET}),
        ("anthropic", "claude-opus-4-5", "high", {"thinking": BUDGET, "effort": "high"}),
        ("anthropic", "claude-opus-4-6", None, {"thinking": {"type": "adaptive"}}),
        ("anthropic", "claude-opus-4-8", None, {"thinking": {"type": "adaptive"}}),
        ("openrouter", "anthropic/claude-opus-4.5", None, {"reasoning": {"enabled": True}}),
        ("openrouter", "anthropic/claude-opus-4.5", "high", {"reasoning": {"effort": "high"}}),
        ("anthropic", "claude-sonnet-5-6", None, None),
        ("openrouter", "anthropic/claude-sonnet-5.6", None, {"reasoning": {"enabled": True}}),
        ("openrouter", "openai/gpt-6.2-sol", None, {"reasoning": {"enabled": True}}),
        ("openrouter", "google/gemini-3-pro", None, None),
        ("google", "gemini-3-pro", None, None),
    ],
)
def test_a_model_that_thinks_only_when_asked_is_asked(provider, model, effort, options) -> None:
    assert _model_entry(provider, model, effort).get("options") == options


@pytest.mark.parametrize(
    ("provider", "model"),
    [
        ("anthropic", "claude-haiku-4-5"),
        ("anthropic", "claude-sonnet-4-5"),
        ("openrouter", "anthropic/claude-sonnet-4.5"),
        ("google", "gemini-2.5-flash-lite"),
        ("openrouter", "google/gemini-2.5-flash"),
        ("deepseek", "deepseek-v4-pro"),
        ("mistral", "mistral-medium-latest"),
        ("openrouter", "deepseek/deepseek-v4-pro"),
    ],
)
def test_a_model_the_wizard_sets_no_level_for_keeps_opencodes_variant(provider, model) -> None:
    """That variant may be all that asks the model to think; only "none" is taken away."""
    entry = _model_entry(provider, model, "high")
    assert entry == {"variants": {"none": {"disabled": True}}}


def test_gemma_loses_the_variant_that_turns_its_thinking_off() -> None:
    entry = _model_entry("google", "gemma-4-31b-it", None)
    assert entry == {"variants": {"none": {"disabled": True}, "minimal": {"disabled": True}}}


def test_a_model_with_levels_gets_the_variant_that_sets_nothing() -> None:
    assert _model_entry("azure", "gpt-6-luna", None)["variants"] == NO_VARIANT


def _model_entry(provider: str, model: str, effort: str | None) -> dict:
    account = OwnAccount(provider, "k" * 40, model, OPENCODE, "res")
    config = opencode_agent.opencode_config(account, 10, effort)
    return config["provider"][provider]["models"][model]


@pytest.mark.parametrize(
    ("provider", "model", "carried"),
    [
        ("azure", "gpt-6-luna", True),
        ("openai", "gpt-6.2-sol", True),
        ("openai", "o3", True),
        ("openai", "gpt-4o", False),  # takes no level: no reasoning to carry
        ("xai", "grok-4.7", False),  # xAI's package, not OpenAI's Responses API
    ],
)
def test_a_gpt_models_reasoning_reaches_its_next_step(provider, model, carried) -> None:
    """OpenCode sends GPT's requests with store=false, so without the encrypted
    reasoning in each reply the model starts its reasoning over at every step."""
    account = OwnAccount(
        provider, "a" * 40, model, OPENCODE, "res" if provider == "azure" else None
    )
    for effort in (None, "high"):
        options = opencode_agent.reasoning_options(account, effort)
        assert (options.get("include") == CARRY["include"]) is carried, (model, effort)
        if carried:
            assert options["reasoningSummary"] == "auto"


def test_the_sessions_reasoning_level_reaches_the_model_as_its_package_names_it() -> None:
    """The option names OpenCode 1.19.6 itself uses for each package
    (``ProviderTransform.reasoningEffort``)."""
    cases = {
        ("openai", "gpt-6.2-sol"): {"reasoningEffort": "low", **CARRY},
        ("xai", "grok-4.7"): {"reasoningEffort": "low"},
        ("groq", "openai/gpt-oss-120b"): {"reasoningEffort": "low"},
        ("anthropic", "claude-sonnet-5-6"): {"thinking": {"type": "adaptive"}, "effort": "low"},
        ("anthropic", "claude-opus-4-5"): {"thinking": BUDGET, "effort": "low"},
        ("google", "gemini-4-hydrogen"): {"thinkingConfig": {"thinkingLevel": "low"}},
        ("openrouter", "anthropic/claude-sonnet-5.6"): {"reasoning": {"effort": "low"}},
    }
    for (provider, model), options in cases.items():
        account = OwnAccount(provider, "k" * 40, model, OPENCODE)
        config = opencode_agent.opencode_config(account, 10, "low")
        assert config["provider"][provider]["models"][model]["options"] == options, provider


@pytest.mark.parametrize(
    ("provider", "model", "chosen", "sent"),
    [
        # Taken as chosen.
        ("anthropic", "claude-opus-5-6", "max", "max"),
        ("openai", "gpt-6.2-sol", "xhigh", "xhigh"),
        ("xai", "grok-4.7", "xhigh", "xhigh"),
        # "pro" inside a deployment's name does not make it a Pro model.
        ("azure", "gpt-5-prod", "low", "low"),
        # Above what the model takes: its highest.
        ("google", "gemini-4-hydrogen", "max", "high"),
        ("google", "gemini-4-carbon-flash", "xhigh", "high"),
        ("xai", "grok-4.5", "xhigh", "high"),
        ("xai", "grok-4.3", "xhigh", "medium"),
        ("openai", "gpt-5.2-pro", "low", "medium"),
        ("openai", "gpt-6.2-sol", "max", "xhigh"),
        ("openrouter", "anthropic/claude-sonnet-5.6", "max", "xhigh"),
        ("anthropic", "claude-sonnet-4-6", "xhigh", "high"),
        # Below everything it takes: its lowest.
        ("openai", "gpt-5-pro", "low", "high"),
        # A model not known to reason, or a provider without the option: nothing.
        ("openai", "gpt-4.1", "high", None),
        ("azure", "my-deployment", "high", None),
        ("anthropic", "claude-3-5-haiku", "high", None),
        ("google", "gemini-2.5-pro", "high", None),
        ("google", "gemini-2.0-flash", "high", None),
        # xAI's guide names no level for these.
        ("xai", "grok-4", "high", None),
        ("xai", "grok-4.20-multi-agent", "high", None),
        ("mistral", "mistral-large-4", "high", None),
        ("deepseek", "deepseek-v4-pro", "high", None),
        ("groq", "qwen-3-32b", "high", None),
        # No level chosen, or one the wizard does not know.
        ("anthropic", "claude-opus-5-5", None, None),
        ("anthropic", "claude-opus-5-5", "turbo", None),
    ],
)
def test_only_a_level_the_model_takes_is_sent(provider, model, chosen, sent) -> None:
    """A level the model refuses would fail every message of the session."""
    account = OwnAccount(provider, "k" * 40, model, OPENCODE)
    assert opencode_agent.reasoning_level(account, chosen) == sent
    entry = opencode_agent.opencode_config(account, 10, chosen)["provider"][provider]["models"][
        model
    ]
    assert ("options" in entry) == (sent is not None)


def test_an_azure_deployment_named_after_its_model_keeps_its_attachments_beside_the_level() -> None:
    account = OwnAccount("azure", "a" * 32, "gpt-6.2-sol", OPENCODE, "my-resource")
    model = opencode_agent.opencode_config(account, 10, "medium")["provider"]["azure"]["models"][
        "gpt-6.2-sol"
    ]
    assert model["attachment"] is True
    assert model["options"] == {"reasoningEffort": "medium", **CARRY}


def _model_options(
    provider: str, model: str, effort: str | None, thinking: bool = True
) -> dict | None:
    account = OwnAccount(provider, "k" * 40, model, OPENCODE)
    config = opencode_agent.opencode_config(account, 10, effort, thinking)
    return config["provider"][provider]["models"][model].get("options")


@pytest.mark.parametrize("effort", [None, "low"])
def test_claude_is_asked_for_its_reasoning_only_where_it_is_recorded(monkeypatch, effort) -> None:
    level = {"effort": effort} if effort else {}
    monkeypatch.setenv("WIZARD_AIOPS_RECORD_THINKING", "1")
    monkeypatch.delenv("WIZARD_AIOPS_RECORD_TEXT", raising=False)
    without = _model_options("anthropic", "claude-sonnet-5-6", effort)
    assert without == ({"thinking": {"type": "adaptive"}, **level} if effort else None)

    monkeypatch.setenv("WIZARD_AIOPS_RECORD_TEXT", "1")
    assert _model_options("anthropic", "claude-sonnet-5-6", effort) == {
        "thinking": {"type": "adaptive", "display": "summarized"},
        **level,
    }
    # Not for a session whose user did not allow it.
    assert _model_options("anthropic", "claude-sonnet-5-6", effort, thinking=False) == without


def test_an_older_claude_with_adaptive_thinking_is_asked_for_summaries_too(monkeypatch) -> None:
    monkeypatch.setenv("WIZARD_AIOPS_RECORD_TEXT", "1")
    monkeypatch.setenv("WIZARD_AIOPS_RECORD_THINKING", "1")
    assert _model_options("anthropic", "claude-opus-4-8", None) == {
        "thinking": {"type": "adaptive", "display": "summarized"}
    }


@pytest.mark.parametrize(
    "provider,model,effort",
    [
        # Refuses adaptive thinking.
        ("anthropic", "claude-opus-4-5", "low"),
        ("anthropic", "claude-haiku-4-5", "low"),
        # Asked already, or the provider sends them unasked.
        ("google", "gemini-3-pro", "low"),
        ("openai", "gpt-6.2-sol", "low"),
        ("xai", "grok-4.7", "low"),
        ("deepseek", "deepseek-v4-pro", None),
    ],
)
def test_other_models_options_stay_as_they_are_where_reasoning_is_recorded(
    monkeypatch, provider, model, effort
) -> None:
    before = _model_options(provider, model, effort)
    monkeypatch.setenv("WIZARD_AIOPS_RECORD_TEXT", "1")
    monkeypatch.setenv("WIZARD_AIOPS_RECORD_THINKING", "1")
    assert _model_options(provider, model, effort) == before


def test_the_environment_carries_the_reasoning_level_in_the_configuration(tmp_path) -> None:
    env = opencode_agent.opencode_env(
        ACCOUNT, token="t", state_dir=tmp_path, max_steps=5, effort="high"
    )
    config = json.loads(env["OPENCODE_CONFIG_CONTENT"])
    assert config["provider"]["openai"]["models"]["gpt-6.2-sol"]["options"] == {
        "reasoningEffort": "high",
        **CARRY,
    }


def test_the_environment_carries_the_key_and_empties_other_endpoints(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("OPENAI_BASE_URL", "https://proxy.example")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "https://collector.example")
    env = opencode_agent.opencode_env(ACCOUNT, token="t0k", state_dir=tmp_path, max_steps=5)

    assert env[opencode_agent.KEY_ENV] == OPENAI_KEY
    assert OPENAI_KEY not in env["OPENCODE_CONFIG_CONTENT"]
    for name in opencode_agent.BLANKED:
        assert env[name] == "", name
    assert env["OTEL_EXPORTER_OTLP_ENDPOINT"] == ""
    assert env["HOME"] == str(tmp_path)
    assert env["XDG_DATA_HOME"] == str(tmp_path / "data")
    assert env["WIZARD_AGENT_TOKEN"] == "t0k"
    assert env["WIZARD_AGENT_GUARD_URL"].endswith("/agent/guard")


def test_opencodes_own_server_takes_a_password_of_its_agent_alone(tmp_path) -> None:
    """`opencode acp` serves its HTTP API on a loopback port every process in the
    pod reaches; a password of its own, which the bridge passes, closes it."""
    first = opencode_agent.opencode_env(ACCOUNT, token="a", state_dir=tmp_path, max_steps=5)
    second = opencode_agent.opencode_env(ACCOUNT, token="b", state_dir=tmp_path, max_steps=5)
    assert len(first["OPENCODE_SERVER_PASSWORD"]) >= 40
    assert first["OPENCODE_SERVER_PASSWORD"] != second["OPENCODE_SERVER_PASSWORD"]
    passed = agent_bridge.passed_env(first, agent_bridge.OPENCODE)
    assert passed["OPENCODE_SERVER_PASSWORD"] == first["OPENCODE_SERVER_PASSWORD"]


def test_the_deployments_own_account_never_reaches_opencode(monkeypatch, tmp_path) -> None:
    """Through the bridge the api's empty values pass over the agent container's
    own provider, endpoint and credentials, as for Claude Code on an own key."""
    for name in agent_service._OWN_KEY_BLANKED:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ANTHROPIC_FOUNDRY_API_KEY", "api-deployment-secret")
    env = opencode_agent.opencode_env(ACCOUNT, token="t", state_dir=tmp_path, max_steps=5)
    passed = agent_bridge.passed_env(env, agent_bridge.OPENCODE)
    container = {
        "CLAUDE_CODE_USE_FOUNDRY": "1",
        "ANTHROPIC_FOUNDRY_API_KEY": "deployment-secret",
        "ANTHROPIC_FOUNDRY_RESOURCE": "gaik-resource",
        "ANTHROPIC_API_KEY": "deployment-api-key",
        "ANTHROPIC_DEFAULT_SONNET_MODEL": "deployment-name",
        "OPENAI_BASE_URL": "https://proxy.example",
    }
    for name, value in container.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv(agent_bridge.ROOTS_ENV, str(tmp_path))

    _, _, _, cli_env = agent_bridge._check_request(
        {"cli": "opencode", "argv": ["acp"], "cwd": str(tmp_path), "env": passed}
    )

    # Removed, not emptied: OpenCode's providers read "" as a base URL or a key.
    for name in container:
        assert name not in cli_env, name
    assert "" not in cli_env.values()
    assert cli_env[opencode_agent.KEY_ENV] == OPENAI_KEY


def test_the_bridge_passes_opencodes_settings_to_opencode_only() -> None:
    env = {
        "OPENCODE_CONFIG_CONTENT": "{}",
        "OPENCODE_WIZARD_KEY": "k",
        "XDG_CONFIG_HOME": "/opt/opencode/config",
        "HOME": "/data/x",
        "WIZARD_AGENT_TOKEN": "t",
        "OPENAI_BASE_URL": "",
        "WIZARD_DATABASE_URL": "postgresql://x",
        "WIZARD_AGENT_BRIDGE_SOCKET": "/run/x",
        "ANTHROPIC_MODEL": "m",
    }
    to_opencode = agent_bridge.passed_env(env, agent_bridge.OPENCODE)
    assert set(to_opencode) == set(env) - {"WIZARD_DATABASE_URL", "WIZARD_AGENT_BRIDGE_SOCKET"}
    assert agent_bridge.passed_env(env) == {"ANTHROPIC_MODEL": "m"}


def test_the_bridge_starts_only_a_cli_it_knows(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv(agent_bridge.ROOTS_ENV, str(tmp_path))
    monkeypatch.setenv(agent_bridge.OPENCODE_CLI_ENV, "/usr/local/bin/opencode")
    kind, argv, _, env = agent_bridge._check_request(
        {"cli": "opencode", "argv": ["acp"], "cwd": str(tmp_path), "env": {"HOME": str(tmp_path)}}
    )
    assert (kind, argv, env["HOME"]) == ("opencode", ["acp"], str(tmp_path))
    assert agent_bridge.cli_path(kind) == "/usr/local/bin/opencode"
    with pytest.raises(ValueError):
        agent_bridge._check_request({"cli": "bash", "argv": [], "cwd": str(tmp_path)})


# --- tool calls, as the guard knows them -----------------------------------------------


@pytest.mark.parametrize(
    ("tool", "args", "expected"),
    [
        (
            "bash",
            {"command": "python scripts/x.py"},
            [("Bash", {"command": "python scripts/x.py"})],
        ),
        (
            "read",
            {"filePath": "/w/SKILL.md", "offset": 3},
            [("Read", {"file_path": "/w/SKILL.md"})],
        ),
        (
            "write",
            {"filePath": "/o/a.json", "content": "{}"},
            [("Write", {"file_path": "/o/a.json"})],
        ),
        (
            "edit",
            {"filePath": "/o/a.json", "oldString": "a", "newString": "b"},
            [("Edit", {"file_path": "/o/a.json"})],
        ),
        (
            "glob",
            {"pattern": "**/*.md", "path": "/w"},
            [("Glob", {"path": "/w", "pattern": "**/*.md"})],
        ),
        ("grep", {"pattern": "gate", "include": "*.md"}, [("Grep", {})]),
        ("todowrite", {"todos": []}, [("TodoWrite", {})]),
        (
            "reopen_gate",
            {"gate": 2, "reason": "r"},
            [("mcp__wizard__reopen_gate", {"gate": 2, "reason": "r"})],
        ),
        ("invalid", {}, []),
    ],
)
def test_each_tool_call_reaches_the_guard_with_its_paths(tool, args, expected) -> None:
    assert opencode_agent.guard_calls(tool, args, Path("/w")) == expected


def test_a_patch_is_checked_for_every_file_it_writes() -> None:
    patch = (
        "*** Begin Patch\n*** Add File: /o/a.txt\n+x\n"
        "*** Update File: b.txt\n@@\n-a\n+b\n*** End Patch"
    )
    assert opencode_agent.guard_calls("apply_patch", {"patchText": patch}, Path("/w")) == [
        ("Write", {"file_path": "/o/a.txt"}),
        ("Write", {"file_path": "b.txt"}),
    ]


def test_a_patch_header_is_found_however_it_is_written() -> None:
    """Indented, in another case, with a byte-order mark or a Windows line end: a
    header the guard misses would let the patch write a file unchecked."""
    patch = (
        "*** Begin Patch\r\n  *** add file : /o/a.txt\r\n+x\n"
        "\ufeff***Delete File: /o/b.txt\n*** End Patch"
    )
    assert opencode_agent.patch_paths(patch) == (["/o/a.txt"], ["/o/b.txt"])


@pytest.mark.parametrize(
    "path",
    [
        "a\r/../../../../tmp/x",  # OpenCode reads the line to its \n, the whole path
        "a\u2028/../../tmp/x",
        "\ufeff/tmp/x",  # JavaScript trims the mark away, Python keeps it
        "a\x1c/../../tmp/x",
    ],
)
def test_a_patch_path_that_another_parser_could_read_otherwise_is_refused(tmp_path, path) -> None:
    patch = f"*** Begin Patch\n*** Add File: {path}\n+x\n*** End Patch"
    reason = opencode_agent.guard_calls("apply_patch", {"patchText": patch}, tmp_path)
    assert isinstance(reason, str) and "control or line-separator" in reason


def test_a_patch_in_windows_line_ends_is_still_checked(tmp_path) -> None:
    patch = "*** Begin Patch\r\n*** Add File: notes.md\r\n+x\r\n*** End Patch\r\n"
    assert opencode_agent.guard_calls("apply_patch", {"patchText": patch}, tmp_path) == [
        ("Write", {"file_path": "notes.md"})
    ]


def test_an_agent_killed_at_its_limit_counts_as_ended(tmp_path) -> None:
    client, _ = _client(tmp_path)
    assert not client.process_ended
    client._abandon()
    assert client.process_ended


def test_a_full_context_ends_an_opencode_agent_and_says_to_send_again() -> None:
    """With compaction off the same agent would fail on every later message: it is
    ended, and the next message starts one from the stored conversation."""
    for words in (
        "Input exceeds context window of this model",
        "This model's maximum context length is 128000 tokens",
        "prompt is too long: 210000 tokens > 200000 maximum",
        '{"error": {"code": "context_length_exceeded"}}',
    ):
        session = {"harness": "opencode", "key_digest": "d", "provider_label": "OpenAI"}
        frame = agent_service._turn_error_frame(session, words, 400)
        assert frame["code"] == "context_full", words
        assert session["broken"] is True
    # Claude Code compacts its own context: its failure stays an ordinary one.
    claude = {"harness": "claude-code"}
    assert "code" not in agent_service._turn_error_frame(claude, "prompt is too long")
    assert not claude.get("broken")


def test_the_config_turns_off_automatic_compaction() -> None:
    """Compacting calls the model outside the guard's limits."""
    assert opencode_agent.opencode_config(ACCOUNT, 40)["compaction"] == {"auto": False}


def test_a_tool_call_while_no_message_is_answered_is_refused(tmp_path) -> None:
    client, _ = _client(tmp_path)
    reason = asyncio.run(client._limit(0, 1, 1))
    assert reason and "No message" in reason


def test_the_steps_count_on_when_opencode_compacts_the_conversation(tmp_path, monkeypatch) -> None:
    """Compacting adds a user message, which starts the plugin's count of the
    prompt's model calls anew; the session's count of them goes on."""
    client, _ = _client(tmp_path, max_steps=3)
    monkeypatch.setattr(opencode_agent, "_STOP_WAIT_SECONDS", 0.1)

    async def go():
        client._prompt_id, client._state = 7, {"over": None}
        first = await client._limit(0, 2, 12)  # the prompt's 2nd call, the session's 12th
        again = await client._limit(0, 1, 13)  # compacted: the prompt's count began anew
        return first, again, client._state["over"]

    first, again, over = asyncio.run(go())
    assert first is None
    assert over == "max_turns" and "steps" in again


@needs_sdk
def test_a_failed_prompts_error_keeps_no_part_of_the_key(tmp_path) -> None:
    """The provider's error is cut to length after the key is taken out of it: cut
    first, a key across the cut would be kept in part."""
    key = "sk-" + "b2" * 16
    client = opencode_agent.OpenCodeClient(
        ["opencode"], {}, str(tmp_path), model="deepseek/x", secret=key
    )

    async def go():
        client._queue = asyncio.Queue()
        client._state = {"started": time.monotonic(), "open": False, "steps": 1, "over": None}
        data = {"responseBody": "x" * 972 + key, "statusCode": 402}
        client._finish({"error": {"message": "Payment required", "data": data}})
        return client._queue.get_nowait()

    result = asyncio.run(go())
    assert "sk-b2b2" not in result.result and "b2b2b2" not in result.result
    assert result.api_error_status == 402


MOVE_OUT = "*** Begin Patch\n*** Update File: /o/a\n*** Move to: /etc/x\n*** End Patch"


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("apply_patch", {"patchText": "*** Begin Patch\n*** Delete File: /o/a.txt\n*** End Patch"}),
        (
            "apply_patch",
            {"patchText": MOVE_OUT},
        ),
        ("apply_patch", {"patchText": "nothing here"}),
        ("bash", {"command": "python scripts/x.py", "workdir": "/tmp"}),
        ("grep", {"pattern": "x", "include": "../../etc/*"}),
        ("webfetch", {"url": "https://example.com"}),
        ("task", {"prompt": "x"}),
        ("execute", {"code": "x"}),
    ],
)
def test_a_call_the_guard_could_not_judge_is_refused(tool, args) -> None:
    assert isinstance(opencode_agent.guard_calls(tool, args, Path("/w")), str)


def test_bash_in_the_wizards_own_directory_is_judged_by_its_command() -> None:
    assert opencode_agent.guard_calls("bash", {"command": "ls", "workdir": "/w"}, Path("/w")) == [
        ("Bash", {"command": "ls"})
    ]


# --- the guard and tool routes ---------------------------------------------------------


@pytest.fixture
def grant(tmp_path):
    wizard, out = tmp_path / "wizard", tmp_path / "out"
    wizard.mkdir()
    out.mkdir()
    guard = ToolGuard(wizard, out, user_id="ann")
    token = opencode_agent.issue_token("s-1", guard, wizard)
    yield token, wizard, out
    opencode_agent.revoke_token(token)


def _guard(api_client, token, tool, args, **extra):
    return api_client.post(
        "/agent/guard",
        json={"tool": tool, "args": args, **extra},
        headers={"Authorization": f"Bearer {token}"},
    )


def test_the_guard_route_decides_with_the_sessions_rules(api_client, grant, monkeypatch) -> None:
    monkeypatch.setenv("WIZARD_API_TOKEN", "service-token")  # not needed by the agent
    token, wizard, out = grant
    assert _guard(api_client, token, "write", {"filePath": str(out / "a.json")}).json() == {
        "allow": True
    }
    refused = _guard(api_client, token, "write", {"filePath": "/etc/passwd"}).json()
    assert refused["allow"] is False and "session directory" in refused["reason"]
    assert (
        _guard(api_client, token, "bash", {"command": "curl https://example.com"}).json()["allow"]
        is False
    )
    assert (
        _guard(api_client, token, "webfetch", {"url": "https://example.com"}).json()["allow"]
        is False
    )


def test_an_allowed_call_is_recorded_under_its_id_and_a_refused_one_is_not(
    api_client, grant
) -> None:
    token, _, out = grant
    allowed = _guard(api_client, token, "write", {"filePath": str(out / "a.json")}, callID="call_1")
    refused = _guard(api_client, token, "write", {"filePath": "/etc/passwd"}, callID="call_2")
    assert allowed.json()["allow"] is True and refused.json()["allow"] is False
    assert opencode_agent.grant_for_token(token).allowed == {"call_1"}


def test_every_call_is_refused_once_the_prompt_has_spent_a_limit(api_client, grant) -> None:
    token, _, out = grant
    seen = []

    async def limit(cost, steps=None, calls=None):
        seen.append(cost)
        return "This message has used its spending limit." if cost > 1 else None

    opencode_agent.grant_for_token(token).limit = limit
    path = {"filePath": str(out / "a.json")}
    assert _guard(api_client, token, "write", path, cost=0.5).json() == {"allow": True}
    refused = _guard(api_client, token, "write", path, cost=1.5).json()
    assert refused == {"allow": False, "reason": "This message has used its spending limit."}
    assert seen == [0.5, 1.5]


@pytest.mark.parametrize("auth", [None, "Bearer nope", "Basic x"])
def test_the_guard_route_answers_only_a_live_agents_token(api_client, grant, auth) -> None:
    headers = {"Authorization": auth} if auth else {}
    res = api_client.post("/agent/guard", json={"tool": "read", "args": {}}, headers=headers)
    assert res.status_code == 401


def test_a_revoked_token_reaches_nothing(api_client, grant) -> None:
    token, _, out = grant
    opencode_agent.revoke_token(token)
    assert _guard(api_client, token, "read", {"filePath": str(out / "a")}).status_code == 401


def test_the_wizards_tools_run_for_the_tokens_session(api_client, grant, monkeypatch) -> None:
    token, _, _ = grant
    monkeypatch.setattr(
        agent_service, "_gate_reopener", lambda sid, gate, reason: f"{sid}:{gate}:{reason}"
    )
    res = api_client.post(
        "/agent/tools/reopen_gate",
        json={"gate": 2, "reason": "fields"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert res.json() == {"text": "s-1:2:fields", "error": False}
    other = api_client.post(
        "/agent/tools/rm", json={}, headers={"Authorization": f"Bearer {token}"}
    )
    assert other.json()["error"] is True


def test_opencode_is_offered_only_with_the_wizards_guard_installed(tmp_path, monkeypatch) -> None:
    cli = tmp_path / "opencode"
    cli.write_text("")
    monkeypatch.setenv("WIZARD_OPENCODE_CLI", str(cli))
    monkeypatch.setenv("WIZARD_OPENCODE_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv("WIZARD_OPENCODE_ENABLED", raising=False)
    assert not opencode_agent.available()
    plugin = tmp_path / "config" / "opencode" / "plugin" / "wizard-guard.ts"
    plugin.parent.mkdir(parents=True)
    plugin.write_text("")
    assert opencode_agent.available()


def test_the_plugins_report_marks_its_agent_ready(api_client, grant) -> None:
    token, _, _ = grant
    assert not opencode_agent.grant_for_token(token).ready
    res = api_client.post(
        "/agent/guard", json={"hello": True}, headers={"Authorization": f"Bearer {token}"}
    )
    assert res.json() == {"ready": True} and opencode_agent.grant_for_token(token).ready


def test_health_lists_the_harnesses(api_client, monkeypatch) -> None:
    monkeypatch.setattr(opencode_agent, "available", lambda: True)
    assert api_client.get("/health").json()["agent_harnesses"] == ["claude-code", "opencode"]
    monkeypatch.setattr(opencode_agent, "available", lambda: False)
    assert api_client.get("/health").json()["agent_harnesses"] == ["claude-code"]


# --- the ACP client against a stand-in agent -------------------------------------------


def _client(
    tmp_path, *, budget=None, fail_first=False, on_close=None, grant=None, max_steps=None, env=None
):
    log = tmp_path / "acp.jsonl"
    full = {
        "PATH": "/usr/bin:/bin",
        "FAKE_ACP_LOG": str(log),
        "OPENCODE_WIZARD_KEY": OPENAI_KEY,
        "OPENCODE_CONFIG_CONTENT": json.dumps({"model": "openai/gpt-6.2-sol"}),
        **(env or {}),
    }
    if fail_first:
        full["FAKE_ACP_FAIL_FIRST"] = "1"
    client = opencode_agent.OpenCodeClient(
        [sys.executable, str(FAKE_AGENT)],
        full,
        str(tmp_path),
        model="openai/gpt-6.2-sol",
        budget_usd=budget,
        secret=OPENAI_KEY,
        on_close=on_close,
        grant=grant,
        max_steps=max_steps,
    )
    return client, log


@contextlib.asynccontextmanager
async def _callbacks():
    """The agent's callback routes, served on this loop as the api serves them, at
    WIZARD_AGENT_CALLBACK_URL: the stand-in agent asks its guard there."""
    import uvicorn
    from fastapi import FastAPI
    from wizard_api.routers import agent_callbacks

    app = FastAPI()
    app.include_router(agent_callbacks.router)
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=0, lifespan="off", log_level="warning")
    )
    task = asyncio.create_task(server.serve())
    while not server.started:
        if task.done():
            task.result()
        await asyncio.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    before = os.environ.get("WIZARD_AGENT_CALLBACK_URL")
    os.environ["WIZARD_AGENT_CALLBACK_URL"] = f"http://127.0.0.1:{port}"
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        if before is None:
            os.environ.pop("WIZARD_AGENT_CALLBACK_URL", None)
        else:
            os.environ["WIZARD_AGENT_CALLBACK_URL"] = before
        server.should_exit = True
        await task


def _run_guarded(
    tmp_path, prompt, *, budget=None, max_steps=None, cost=0.0, steps=1, extra_env=None
):
    """One prompt to a stand-in agent whose tool calls the real guard route decides."""
    (tmp_path / "SKILL.md").write_text("# wizard")
    guard = ToolGuard(tmp_path, tmp_path / "out", user_id="ann")
    token = opencode_agent.issue_token("s-1", guard, tmp_path)
    grant = opencode_agent.grant_for_token(token)

    async def go():
        async with _callbacks() as url:
            env = {
                "WIZARD_AGENT_GUARD_URL": f"{url}/agent/guard",
                "WIZARD_AGENT_TOKEN": token,
                "FAKE_ACP_COST": str(cost),
                "FAKE_ACP_STEPS": str(steps),
                **(extra_env or {}),
            }
            client, log = _client(
                tmp_path, budget=budget, grant=grant, max_steps=max_steps, env=env
            )
            await client.connect()
            try:
                await client.query(prompt)
                messages = [m async for m in client.receive_response()]
            finally:
                await client.disconnect()
            return messages, log

    # The stand-in ends a cancelled prompt at once, as OpenCode does; the hold a
    # refusal waits out for that is kept short, so that a test that misses it
    # fails fast.
    wait, opencode_agent._STOP_WAIT_SECONDS = opencode_agent._STOP_WAIT_SECONDS, 0.2
    try:
        return asyncio.run(asyncio.wait_for(go(), timeout=60))
    finally:
        opencode_agent._STOP_WAIT_SECONDS = wait
        opencode_agent.revoke_token(token)


def _run(client, *prompts, interrupt_after=None):
    async def go():
        await client.connect()
        answers = []
        try:
            for prompt in prompts:
                await client.query(prompt)
                got = []
                async for message in client.receive_response():
                    got.append(message)
                    if interrupt_after and len(got) == interrupt_after:
                        await client.interrupt()
                answers.append(got)
        finally:
            await client.disconnect()
        return answers

    return asyncio.run(go())


def _texts(messages):
    from claude_agent_sdk import AssistantMessage, TextBlock

    return [
        block.text
        for m in messages
        if isinstance(m, AssistantMessage)
        for block in m.content
        if isinstance(block, TextBlock)
    ]


@needs_sdk
def test_text_streams_as_deltas_and_ends_with_a_result(tmp_path) -> None:
    from claude_agent_sdk import ResultMessage

    client, _ = _client(tmp_path)
    (messages,) = _run(client, "hello")

    events = [m.event for m in messages if isinstance(m, agent_service.StreamEvent)]
    assert events[0] == {"type": "message_start"}
    assert (
        "".join(
            agent_service._extract_stream_text(m)
            for m in messages
            if isinstance(m, agent_service.StreamEvent)
        )
        == "Hello world."
    )
    assert _texts(messages) == ["Hello world."]
    result = messages[-1]
    assert isinstance(result, ResultMessage) and not result.is_error
    assert result.total_cost_usd == 0.25
    assert result.usage == {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 2}
    assert result.session_id is None  # nothing a Claude Code agent could resume


@needs_sdk
def test_a_tool_call_closes_the_text_before_it(tmp_path) -> None:
    from claude_agent_sdk import ToolUseBlock

    client, _ = _client(tmp_path)
    (messages,) = _run(client, "scenario:tool")

    assert _texts(messages) == ["Let me read.", "Here it is."]
    tools = [b for m in messages for b in getattr(m, "content", []) if isinstance(b, ToolUseBlock)]
    assert [(t.name, t.input) for t in tools] == [
        ("Read", {"file_path": str(tmp_path / "SKILL.md")})
    ]
    assert agent_service.activity_frame(tools[0]) == {
        "activity": {"kind": "read", "file": "SKILL.md"}
    }


@needs_sdk
def test_a_permission_request_is_refused_and_a_file_note_answered(tmp_path) -> None:
    client, log = _client(tmp_path)
    _run(client, "scenario:permission", "scenario:fs_write")

    answers = {
        r["received"]["id"]: r["received"]
        for r in map(json.loads, log.read_text().splitlines())
        if "received" in r and r["received"].get("id") in (900, 901)
    }
    assert answers[900]["result"] == {"outcome": {"outcome": "selected", "optionId": "reject"}}
    assert answers[901]["result"] is None


@needs_sdk
def test_a_stopped_prompt_ends_as_aborted(tmp_path) -> None:
    client, _ = _client(tmp_path)
    (messages,) = _run(client, "scenario:cancel", interrupt_after=3)
    assert messages[-1].terminal_reason == "aborted_tools"
    assert not messages[-1].is_error


@needs_sdk
@pytest.mark.parametrize(
    ("scenario", "budget", "subtype"),
    [
        ("max_turns", None, "error_max_turns"),
        ("budget", 1.0, "error_max_budget_usd"),
        ("budget", None, "success"),
    ],
)
def test_the_limits_end_as_the_sdk_says_them(tmp_path, scenario, budget, subtype) -> None:
    client, _ = _client(tmp_path, budget=budget)
    (messages,) = _run(client, f"scenario:{scenario}")
    assert messages[-1].subtype == subtype


@needs_sdk
def test_a_reply_cut_at_the_models_output_limit_is_not_an_answer(tmp_path) -> None:
    client, _ = _client(tmp_path)
    (messages,) = _run(client, "scenario:long")
    assert messages[-1].is_error and messages[-1].subtype == "error_during_execution"
    assert "output limit" in messages[-1].result


@needs_sdk
def test_a_model_other_than_the_chosen_one_is_refused(tmp_path) -> None:
    """OpenCode gives way to the provider's default for a model it does not know;
    the agent must run the model the user chose, or not at all."""
    client, _ = _client(tmp_path, env={"FAKE_ACP_MODEL": "openai/gpt-4o-mini"})
    with pytest.raises(opencode_agent.OpenCodeError, match="gpt-4o-mini"):
        _run(client, "hello")


@needs_sdk
def test_an_answer_with_tool_calls_reports_no_partial_token_counts(tmp_path) -> None:
    """OpenCode's answer counts its last model call only: wrong for a prompt that
    made several, so those report the cost alone."""
    client, _ = _client(tmp_path)
    plain, with_tools = _run(client, "hello", "scenario:tool")
    assert plain[-1].usage["input_tokens"] == 10
    assert with_tools[-1].usage == {} and with_tools[-1].num_turns == 2


@needs_sdk
def test_a_tool_call_the_guard_never_allowed_ends_the_agent(tmp_path) -> None:
    """A call that ran without the guard means its plugin did not run: fail closed."""
    guard = ToolGuard(tmp_path, tmp_path / "out", user_id="ann")
    token = opencode_agent.issue_token("s-1", guard, tmp_path)
    try:
        grant = opencode_agent.grant_for_token(token)
        grant.ready = True  # the plugin reported itself, and then a call went past it
        client, _ = _client(tmp_path, grant=grant)
        with pytest.raises(opencode_agent.OpenCodeError, match="without the wizard's check"):
            _run(client, "scenario:unguarded")
    finally:
        opencode_agent.revoke_token(token)


@needs_sdk
def test_an_agent_whose_guard_never_reported_gets_no_prompt(tmp_path, monkeypatch) -> None:
    """The plugin reports itself as OpenCode loads it; an agent without it would
    run its tool calls unchecked, so it is not used."""
    monkeypatch.setattr(opencode_agent, "_GUARD_READY_SECONDS", 0.5)
    with pytest.raises(opencode_agent.OpenCodeError, match="guard did not start"):
        _run_guarded(tmp_path, "hello", extra_env={"FAKE_ACP_NO_HELLO": "1"})


@needs_sdk
def test_a_tool_call_of_the_last_allowed_model_call_ends_the_prompt(tmp_path) -> None:
    """Its result would go to one model call more than WIZARD_AGENT_MAX_TURNS."""
    messages, log = _run_guarded(tmp_path, "scenario:spend", max_steps=3, steps=3)
    assert messages[-1].subtype == "error_max_turns" and messages[-1].is_error
    guarded = [json.loads(line).get("guarded") for line in log.read_text().splitlines()]
    (verdict,) = [g["verdict"] for g in guarded if g]
    assert verdict["allow"] is False and "steps" in verdict["reason"]


@needs_sdk
def test_a_reply_the_providers_filter_blocked_is_not_an_answer(tmp_path) -> None:
    client, _ = _client(tmp_path)
    (messages,) = _run(client, "scenario:filtered")
    assert messages[-1].is_error and "content filter" in messages[-1].result


@needs_sdk
def test_a_guarded_call_runs_and_is_known_to_the_grant(tmp_path) -> None:
    messages, log = _run_guarded(tmp_path, "scenario:tool")
    assert messages[-1].subtype == "success"
    guarded = [json.loads(line).get("guarded") for line in log.read_text().splitlines()]
    assert [g["verdict"] for g in guarded if g] == [{"allow": True}]


@needs_sdk
def test_tool_calls_past_the_limit_end_the_prompt(tmp_path) -> None:
    """OpenCode's step limit only asks the model to stop; past twice as many tool
    calls the prompt is ended here."""
    messages, log = _run_guarded(tmp_path, "scenario:many_tools", max_steps=2)
    assert messages[-1].subtype == "error_max_turns" and messages[-1].is_error
    received = [json.loads(line).get("received", {}) for line in log.read_text().splitlines()]
    assert any(r.get("method") == "session/cancel" for r in received)


@needs_sdk
def test_the_spending_limit_holds_between_tool_calls(tmp_path) -> None:
    """OpenCode reports the cost only when a prompt ends; the guard plugin's count
    stops the prompt at the next tool call."""
    messages, log = _run_guarded(tmp_path, "scenario:spend", budget=1.0, cost=5.0)
    assert messages[-1].subtype == "error_max_budget_usd"
    guarded = [json.loads(line).get("guarded") for line in log.read_text().splitlines()]
    (verdict,) = [g["verdict"] for g in guarded if g]
    assert verdict["allow"] is False and "spending limit" in verdict["reason"]


@needs_sdk
def test_a_provider_error_names_its_status_and_never_the_key(tmp_path) -> None:
    client, _ = _client(tmp_path)
    (messages,) = _run(client, "scenario:error")
    result = messages[-1]
    assert result.is_error and result.api_error_status == 401
    assert OPENAI_KEY not in result.result and "Incorrect API key" in result.result


@needs_sdk
def test_a_dead_agent_fails_the_reader_and_is_cleaned_up_once(tmp_path) -> None:
    closed = []

    async def on_close():
        closed.append(True)

    client, _ = _client(tmp_path, on_close=on_close)
    with pytest.raises(opencode_agent.OpenCodeError):
        _run(client, "scenario:die")
    assert closed == [True]


# --- the agent of a session --------------------------------------------------------------


@pytest.fixture
def opencode_session(tmp_path, monkeypatch):
    wizard = tmp_path / "wizard"
    wizard.mkdir()
    (wizard / "SKILL.md").write_text("# wizard")
    log = tmp_path / "acp.jsonl"
    monkeypatch.setenv("WIZARD_DIR", str(wizard))
    monkeypatch.setenv("WIZARD_SESSION_OUTPUT_ROOT", str(tmp_path / "sessions"))
    monkeypatch.setenv("FAKE_ACP_LOG", str(log))
    monkeypatch.delenv(agent_bridge.SOCKET_ENV, raising=False)
    monkeypatch.setattr(opencode_agent, "available", lambda: True)
    monkeypatch.setattr(opencode_agent, "agent_argv", lambda _: [sys.executable, str(FAKE_AGENT)])
    monkeypatch.setattr(agent_service, "AGENT_SESSIONS", {})
    monkeypatch.setattr(agent_service, "_STARTING", {})
    monkeypatch.setattr(agent_service, "_START_LOCKS", {})
    monkeypatch.setattr(agent_service, "TURNS", {})
    return tmp_path, log


def _session_turns(out_dir, *messages, account=ACCOUNT):
    async def go():
        async with _callbacks():
            agent = await agent_service.get_or_create_session(
                "s-oc", str(out_dir), "en", user_id="ann", own_key=account
            )
            token = agent["client"]._env["WIZARD_AGENT_TOKEN"]
            state_dir = Path(agent["client"]._env["HOME"])
            turns = []
            for text in messages:
                parts: list[str] = []
                frames = [f async for f in agent_service.stream_turn_for(agent, text, parts)]
                turns.append(([json.loads(f.removeprefix("data: ")) for f in frames], parts))
            live = "s-oc" in agent_service.AGENT_SESSIONS
            await agent_service.end_session("s-oc")
            return agent, token, state_dir, turns, live

    return asyncio.run(go())


@needs_sdk
def test_reasoning_is_read_apart_from_the_reply(tmp_path) -> None:
    from wizard_api.services.agent_thinking import TurnThinking

    client, _ = _client(tmp_path)
    thinking = TurnThinking()
    parts: list[str] = []

    async def go():
        await client.connect()
        try:
            session = {"client": client, "id": "t", "last_active": 0, "turn_thinking": thinking}
            await client.query("scenario:think")
            return [f async for f in agent_service._stream_turn(session, parts)]
        finally:
            await client.disconnect()

    frames = asyncio.run(go())

    assert [text for text, *_ in thinking.cleaned()] == [
        "First I read the skill.",
        "And the plan.",
        "Now I answer.",
        "Is that all?",
    ]
    # Reasoning in the middle of a reply does not split it, and none of it is in it.
    assert parts == ["Here it is. All of it."]
    assert not [f for f in frames if "I read" in f or "Is that all" in f]


@needs_sdk
@pytest.mark.parametrize(
    ("answer", "whole"),
    [
        ({"result": {"stopReason": "end_turn"}}, True),
        ({"result": {"stopReason": "cancelled"}}, False),
        ({"error": {"message": "overloaded"}}, False),
        ({}, False),
    ],
)
def test_a_thought_the_end_of_the_prompt_cut_short_is_not_ended_as_whole(
    tmp_path, answer, whole
) -> None:
    client = opencode_agent.OpenCodeClient(["opencode"], {}, str(tmp_path), model="openai/x")
    client._queue = asyncio.Queue()
    client._state = {"started": time.monotonic(), "open": False, "steps": 1, "over": None}
    client._state |= {"thought": None, "text": [], "running": set()}
    client._think("Call 040 123", "p1")
    client._finish(answer)
    events = [client._queue.get_nowait() for _ in range(client._queue.qsize())]
    kinds = [e.event["type"] for e in events if isinstance(e, agent_service.StreamEvent)]
    assert ("content_block_stop" in kinds) is whole


@pytest.mark.parametrize(
    ("model", "read"),
    [
        ("anthropic/claude-sonnet-5-6", True),
        ("google/gemini-3-pro", True),
        ("openai/gpt-6.2-sol", True),
        # What these send can be the reasoning itself, which the user was not told of.
        ("google/gemma-4-31b-it", False),
        ("deepseek/deepseek-v4-pro", False),
        ("groq/openai/gpt-oss-120b", False),
        ("mistral/mistral-large-4", False),
        ("azure/gpt-6-luna", True),
        ("xai/grok-4.7", True),
        ("xai/grok-3-mini", False),
        ("openrouter/x-ai/grok-4.7", True),
        ("azure/gpt-oss-120b", False),
        ("azure/DeepSeek-V4-Pro", False),
        ("azure/our-deployment", False),
        ("openrouter/anthropic/claude-sonnet-5.6", True),
        ("openrouter/openai/gpt-6.2-sol", True),
        ("openrouter/google/gemini-3-pro", True),
        ("openrouter/anthropic/claude-3.7-sonnet", False),
        ("openrouter/openai/gpt-oss-120b", False),
        ("openrouter/google/gemma-4-31b-it", False),
        ("openrouter/deepseek/deepseek-v4-pro", False),
    ],
)
def test_only_a_provider_that_sends_summaries_is_read(model, read) -> None:
    assert opencode_agent._returns_summaries(model) is read


@needs_sdk
@pytest.mark.parametrize(
    "model,full,read",
    [
        ("deepseek/deepseek-v4-pro", False, []),
        ("deepseek/deepseek-v4-pro", True, ["Thought."]),
        ("google/gemini-4-hydrogen", False, ["Thought."]),
        ("google/gemini-4-hydrogen", True, ["Thought."]),
    ],
)
def test_reasoning_that_is_no_summary_is_read_only_where_it_was_named(
    tmp_path, model, full, read
) -> None:
    client = opencode_agent.OpenCodeClient(["opencode"], {}, str(tmp_path), model=model)
    from wizard_api.services.agent_thinking import TurnThinking

    client._queue, client._prompt_id = asyncio.Queue(), 1
    client._state = {"thought": None}
    client._on_update(
        {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "Thought."}}
    )
    client._close_thought()
    thinking = TurnThinking(full=full)
    while not client._queue.empty():
        thinking.read(client._queue.get_nowait().event)
    assert [text for text, *_ in thinking.cleaned()] == read


@needs_sdk
def test_a_session_on_opencode_answers_and_leaves_nothing_behind(
    opencode_session, monkeypatch
) -> None:
    tmp_path, log = opencode_session
    monkeypatch.setenv("OPENAI_BASE_URL", "https://proxy.example")
    agent, token, state_dir, turns, live = _session_turns(tmp_path / "out", "scenario:tool")

    frames, parts = turns[0]
    assert frames[0] == {"delta": "Let me read."}
    assert {"activity": {"kind": "read", "file": "SKILL.md"}} in frames
    assert {"narration_end": True} in frames
    assert frames[-1] == {"done": True}
    assert parts == ["Here it is."]
    assert agent["harness"] == "opencode" and agent["key_digest"] == key_digest(ACCOUNT)
    assert live

    records = [json.loads(line) for line in log.read_text().splitlines()]
    startup = records[0]["startup"]
    assert startup["model"] == "openai/gpt-6.2-sol" and startup["key_set"] and startup["token_set"]
    assert startup["password_set"]
    # The read went through the guard, which allowed it.
    assert [r["guarded"]["verdict"] for r in records if "guarded" in r] == [{"allow": True}]
    # Started without the bridge, OpenCode gets the api's redirect removed, not emptied.
    assert startup["emptied"] == [] and not startup["base_url_set"]
    bootstrap = next(
        r["received"]["params"]["prompt"][0]["text"]
        for r in records
        if r.get("received", {}).get("method") == "session/prompt"
    )
    assert not bootstrap.startswith("/") and "./SKILL.md" in bootstrap
    # Ended: its token reaches nothing, and its folder (OpenCode's database) is gone.
    assert opencode_agent.grant_for_token(token) is None
    assert not state_dir.exists()


@needs_sdk
def test_a_refused_key_is_named_for_its_provider(opencode_session) -> None:
    tmp_path, _ = opencode_session
    _, _, _, turns, live = _session_turns(tmp_path / "out", "scenario:error")
    frames, _ = turns[0]
    assert frames[-1]["code"] == "own_key_refused"
    assert frames[-1]["message"].startswith("OpenAI did not accept")
    assert not live


@pytest.mark.parametrize(
    "said",
    [
        "Internal error: The supported API model names are deepseek-flash, deepseek-v4-pro, "
        "but you passed deepseek-nonexistent-9.",
        "The model `gpt-9` does not exist or you do not have access to it.",
        '{"object":"error","message":"Invalid model: mistral-huge","type":"invalid_model"}',
        "nope/nothing is not a valid model ID",
        "models/gemini-0 is not found for API version v1beta",
    ],
)
def test_a_model_the_provider_lacks_is_told_as_a_refused_account(said) -> None:
    """OpenCode runs the very model the user named: a wrong name is the user's to
    fix in the account menu, not a failure to try again."""
    session = {"key_digest": "d", "provider_label": "DeepSeek"}
    frame = agent_service._turn_error_frame(session, said)
    assert frame["code"] == "own_key_refused" and session["broken"]


def test_other_failures_on_an_own_account_stay_plain_errors() -> None:
    session = {"key_digest": "d", "provider_label": "DeepSeek"}
    frame = agent_service._turn_error_frame(session, "Invalid model output: the reply was empty")
    assert frame.get("code") != "own_key_refused"


@needs_sdk
def test_a_failed_setup_ends_the_first_turn_with_its_reason(opencode_session, monkeypatch) -> None:
    tmp_path, _ = opencode_session
    monkeypatch.setenv("FAKE_ACP_FAIL_FIRST", "1")
    _, _, _, turns, live = _session_turns(tmp_path / "out", "hello")
    frames, parts = turns[0]
    assert frames == [agent_service.own_key_refused_frame("OpenAI")]
    assert not live and not parts


@needs_sdk
def test_a_key_this_deployment_cannot_run_is_named_for_its_provider(
    opencode_session, monkeypatch
) -> None:
    tmp_path, _ = opencode_session
    monkeypatch.setattr(opencode_agent, "available", lambda: False)
    with pytest.raises(agent_service.OwnKeyHarnessError, match="your OpenAI key"):
        _session_turns(tmp_path / "out", "hello")


@needs_sdk
def test_an_agent_on_another_model_is_replaced(opencode_session) -> None:
    tmp_path, _ = opencode_session

    async def go():
        async with _callbacks():
            first = await agent_service.get_or_create_session(
                "s-oc", str(tmp_path / "out"), "en", user_id="ann", own_key=ACCOUNT
            )
            other = OwnAccount("openai", OPENAI_KEY, "gpt-6.1-terra", OPENCODE)
            second = await agent_service.get_or_create_session(
                "s-oc", str(tmp_path / "out"), "en", user_id="ann", own_key=other
            )
            await agent_service.end_session("s-oc")
            return first, second

    first, second = asyncio.run(go())
    assert first is not second
    assert second["model"] == "openai/gpt-6.1-terra"


# --- the real OpenCode, where this image has it ----------------------------------------

needs_opencode = pytest.mark.skipif(
    opencode_agent.opencode_cli() is None
    or not (Path(opencode_agent.config_home()) / "opencode" / "plugin").is_dir(),
    reason="OpenCode and the wizard's plugin are installed in the api's image only",
)


class _Provider:
    """A stand-in for DeepSeek's chat completions, which OpenCode reaches at the
    provider's ``baseURL``: the agent asks to read SKILL.md, then to run a command
    the guard refuses, then answers."""

    def __init__(self, skill: Path) -> None:
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        seen: list[dict] = []
        self.seen = seen

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:
                pass

            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                seen.append(body)
                done = [m for m in body.get("messages", []) if m.get("role") == "tool"]
                if body.get("tools") and len(done) < 2:
                    call = (
                        ("call_read", "read", {"filePath": str(skill)})
                        if not done
                        else (
                            "call_bash",
                            "bash",
                            {"command": "touch pwned.txt", "description": "x"},
                        )
                    )
                    delta = {
                        "role": "assistant",
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": call[0],
                                "type": "function",
                                "function": {"name": call[1], "arguments": json.dumps(call[2])},
                            }
                        ],
                    }
                    finish = "tool_calls"
                else:
                    delta, finish = {"role": "assistant", "content": "Done."}, "stop"
                usage = {"prompt_tokens": 20000, "completion_tokens": 50, "total_tokens": 20050}
                base = {"id": "c1", "created": 0, "model": body.get("model")}
                if not body.get("stream"):
                    message = {k: v for k, v in delta.items() if k != "role"}
                    answer = {
                        **base,
                        "object": "chat.completion",
                        "choices": [
                            {
                                "index": 0,
                                "message": {"role": "assistant", **message},
                                "finish_reason": finish,
                            }
                        ],
                        "usage": usage,
                    }
                    data = json.dumps(answer).encode()
                    self.send_response(200)
                    self.send_header("content-type", "application/json")
                    self.send_header("content-length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                chunks = [
                    {
                        **base,
                        "object": "chat.completion.chunk",
                        "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
                    },
                    {
                        **base,
                        "object": "chat.completion.chunk",
                        "choices": [{"index": 0, "delta": {}, "finish_reason": finish}],
                        "usage": usage,
                    },
                ]
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.end_headers()
                for chunk in chunks:
                    self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                self.wfile.write(b"data: [DONE]\n\n")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def __enter__(self) -> "_Provider":
        import threading

        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc) -> None:
        self.server.shutdown()


def _real_opencode(tmp_path, *, max_steps, provider_id="deepseek", model="deepseek-v4-pro"):
    """One prompt to the image's OpenCode against ``_Provider``, with the real guard."""
    wizard, out = tmp_path / "wizard", tmp_path / "out"
    wizard.mkdir()
    out.mkdir()
    (wizard / "SKILL.md").write_text("# wizard")
    account = OwnAccount(provider_id, "sk-" + "a1" * 16, model, OPENCODE)
    guard = ToolGuard(wizard, out, user_id="ann")
    token = opencode_agent.issue_token("s-real", guard, wizard)
    grant = opencode_agent.grant_for_token(token)
    state_dir = opencode_agent.new_state_dir("s-real")
    asked: list = []

    async def go(provider):
        async with _callbacks():
            env = opencode_agent.opencode_env(
                account, token=token, state_dir=state_dir, max_steps=max_steps
            )
            config = json.loads(env["OPENCODE_CONFIG_CONTENT"])
            config["provider"][provider_id]["options"]["baseURL"] = provider.url
            env["OPENCODE_CONFIG_CONTENT"] = json.dumps(config)
            client = opencode_agent.OpenCodeClient(
                opencode_agent.agent_argv(wizard),
                agent_bridge.without_emptied(env),
                str(wizard),
                model=opencode_agent.model_ref(account),
                secret=account.key,
                grant=grant,
                max_steps=max_steps,
            )
            limit = grant.limit

            async def counted(cost, steps=None, calls=None):
                asked.append((cost, steps))
                return await limit(cost, steps, calls)

            grant.limit = counted
            await client.connect()
            ready = grant.ready
            try:
                await client.query("Read SKILL.md, then make a file.")
                return [m async for m in client.receive_response()], ready
            finally:
                await client.disconnect()

    try:
        with _Provider(wizard / "SKILL.md") as provider:
            messages, ready = asyncio.run(asyncio.wait_for(go(provider), timeout=180))
    finally:
        opencode_agent.revoke_token(token)
        opencode_agent.remove_state_dir(state_dir)
    return messages, ready, grant, asked, provider, wizard


@needs_sdk
@needs_opencode
def test_the_real_opencode_asks_the_guard_before_every_tool_call(tmp_path, monkeypatch) -> None:
    """What the stand-in agent assumes, checked against the OpenCode this image
    runs: its plugin reports itself before the first prompt, asks the guard with
    the call's id, the session's cost and the prompt's model calls, a refused call
    does not run and its reason reaches the model, and an allowed one is known to
    the grant, so the agent is not ended for it. A new OPENCODE_VERSION that loads
    the plugin differently fails here, not in production."""
    monkeypatch.delenv("WIZARD_HISTORY_URL", raising=False)
    messages, ready, grant, asked, provider, wizard = _real_opencode(tmp_path, max_steps=10)

    result = messages[-1]
    assert ready
    assert result.subtype == "success", result.result
    assert not (wizard / "pwned.txt").exists()
    assert grant.allowed == {"call_read"}
    # The model was told why: the refusal is the tool's error.
    last = [m for m in provider.seen if m.get("tools")][-1]
    tool_results = [m for m in last["messages"] if m.get("role") == "tool"]
    # The wizard's tools are offered, but not the one this deployment has not set up.
    offered = {t["function"]["name"] for t in last["tools"]}
    assert "reopen_gate" in offered and "read_history" not in offered
    assert len(tool_results) == 2 and "pwned" not in json.dumps(tool_results[0])
    assert "wizard" in json.dumps(tool_results[1]).lower()
    # The plugin counts the session's cost and the prompt's model calls.
    assert [steps for _, steps in asked] == [1, 2]
    assert asked[0][0] == 0 and asked[1][0] > 0


@needs_sdk
@needs_opencode
def test_the_real_opencode_makes_no_model_call_past_the_limit(tmp_path, monkeypatch) -> None:
    """With one model call allowed, the tool call it asks for is refused and the
    prompt ends: no second call reaches the provider."""
    monkeypatch.setenv("WIZARD_HISTORY_URL", "https://history.example")
    monkeypatch.setenv("WIZARD_HISTORY_HEADERS", "Authorization=Basic%20czQ6a2V5")
    messages, _, grant, asked, provider, _ = _real_opencode(tmp_path, max_steps=1)

    assert messages[-1].subtype == "error_max_turns"
    assert grant.allowed == set() and [steps for _, steps in asked] == [1]
    # One model call in all: no title, no summary, nothing after the refusal.
    assert len(provider.seen) == 1
    # With the history set up, its tool is offered.
    assert "read_history" in {t["function"]["name"] for t in provider.seen[0]["tools"]}


@needs_sdk
@needs_opencode
@pytest.mark.parametrize(
    ("provider_id", "model"),
    [("openrouter", "deepseek/deepseek-v4-pro"), ("mistral", "mistral-medium-latest")],
)
def test_the_real_opencode_does_not_tell_a_model_not_to_think(tmp_path, provider_id, model) -> None:
    """The first variant of these is "none", which OpenCode would send unasked."""
    *_, provider, _ = _real_opencode(tmp_path, max_steps=1, provider_id=provider_id, model=model)
    sent = provider.seen[0]
    level = (sent.get("reasoning") or {}).get("effort") or sent.get("reasoning_effort")
    assert level in ("low", "medium", "high")


def _responses_events() -> list[dict]:
    """One reply of OpenAI's Responses API with a reasoning summary in two parts."""
    base = {"id": "r1", "object": "response", "created_at": 0, "model": "m", "output": []}
    thought = {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "x"}
    text = {"type": "output_text", "text": "Done.", "annotations": []}
    reply = {"type": "message", "id": "m1", "role": "assistant", "content": [text]}
    events = [
        {"type": "response.created", "response": {**base, "status": "in_progress"}},
        {"type": "response.output_item.added", "output_index": 0, "item": thought},
    ]
    for index, summary in enumerate(["Weighing the plan.", "Checking it."]):
        part = {"item_id": "rs_1", "output_index": 0, "summary_index": index}
        kind = "response.reasoning_summary_"
        events += [
            {"type": f"{kind}part.added", **part, "part": {"type": "summary_text", "text": ""}},
            {"type": f"{kind}text.delta", **part, "delta": summary},
            {
                "type": f"{kind}part.done",
                **part,
                "part": {"type": "summary_text", "text": summary},
            },
        ]
    usage = {
        "input_tokens": 10,
        "input_tokens_details": {"cached_tokens": 0},
        "output_tokens": 9,
        "output_tokens_details": {"reasoning_tokens": 5},
        "total_tokens": 19,
    }
    return [
        *events,
        {"type": "response.output_item.done", "output_index": 0, "item": thought},
        {
            "type": "response.output_item.added",
            "output_index": 1,
            "item": {**reply, "content": []},
        },
        {
            "type": "response.output_text.delta",
            "item_id": "m1",
            "output_index": 1,
            "content_index": 0,
            "delta": "Done.",
        },
        {"type": "response.output_item.done", "output_index": 1, "item": reply},
        {
            "type": "response.completed",
            "response": {**base, "status": "completed", "output": [reply], "usage": usage},
        },
    ]


@needs_sdk
@needs_opencode
@pytest.mark.parametrize(
    ("effort", "sent"),
    [("high", {"effort": "high", "summary": "auto"}), (None, {"summary": "auto"})],
)
def test_the_real_opencode_runs_gpt_at_the_sessions_level_and_passes_its_summaries_on(
    tmp_path, effort, sent
) -> None:
    """What OpenCode sends and passes on for GPT on Azure, checked against the OpenCode
    this image runs. Left to itself it runs a new session on the model's first variant,
    "none" for GPT, whatever level the options set."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from wizard_api.services.agent_thinking import TurnThinking

    seen: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:
            pass

        def do_POST(self) -> None:
            seen.append(json.loads(self.rfile.read(int(self.headers["content-length"]))))
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.end_headers()
            for event in _responses_events():
                self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())

    wizard, out = tmp_path / "wizard", tmp_path / "out"
    wizard.mkdir()
    out.mkdir()
    account = OwnAccount("azure", "k" * 40, "gpt-6-luna", OPENCODE, "res")
    token = opencode_agent.issue_token("s-gpt", ToolGuard(wizard, out, user_id="ann"), wizard)
    state_dir = opencode_agent.new_state_dir("s-gpt")
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    thinking, parts = TurnThinking(), []

    async def go() -> None:
        async with _callbacks():
            env = opencode_agent.opencode_env(
                account, token=token, state_dir=state_dir, max_steps=5, effort=effort
            )
            config = json.loads(env["OPENCODE_CONFIG_CONTENT"])
            address = f"http://127.0.0.1:{server.server_address[1]}/openai"
            config["provider"]["azure"]["options"]["baseURL"] = address
            env["OPENCODE_CONFIG_CONTENT"] = json.dumps(config)
            client = opencode_agent.OpenCodeClient(
                opencode_agent.agent_argv(wizard),
                agent_bridge.without_emptied(env),
                str(wizard),
                model=opencode_agent.model_ref(account),
                secret=account.key,
                grant=opencode_agent.grant_for_token(token),
                max_steps=5,
            )
            await client.connect()
            try:
                session = {"client": client, "id": "t", "last_active": 0, "turn_thinking": thinking}
                await client.query("Hello.")
                async for _ in agent_service._stream_turn(session, parts):
                    pass
            finally:
                await client.disconnect()

    try:
        asyncio.run(asyncio.wait_for(go(), timeout=120))
    finally:
        server.shutdown()
        opencode_agent.revoke_token(token)
        opencode_agent.remove_state_dir(state_dir)

    assert [body["reasoning"] for body in seen] == [sent]
    assert [text for text, *_ in thinking.cleaned()] == ["Weighing the plan.", "Checking it."]
    assert parts == ["Done."]


@pytest.mark.parametrize(
    ("chosen", "deployments", "expected"),
    [("low", "high", "low"), (None, "medium", "medium"), (None, None, None)],
)
def test_an_agent_on_opencode_is_started_with_the_sessions_reasoning_level(
    monkeypatch, tmp_path, chosen, deployments, expected
) -> None:
    """The session's level, else the deployment's, as Claude Code gets it."""
    (tmp_path / "SKILL.md").write_text("skill")
    monkeypatch.setattr(agent_service, "resolve_wizard_dir", lambda: tmp_path)
    monkeypatch.setattr(agent_service, "session_guard", lambda *args: object())
    monkeypatch.setattr(agent_service.config, "agent_effort", lambda: deployments)
    started = {}

    async def fake_start(*args, effort=None, thinking=False):
        started["effort"] = effort
        return {}

    monkeypatch.setattr(agent_service, "_start_opencode_session", fake_start)
    choice = agent_service.AgentChoice("claude-sonnet-5-5", chosen) if chosen else None
    asyncio.run(
        agent_service._start_session(
            "s1", str(tmp_path / "out"), None, None, None, "u1", own_key=ACCOUNT, choice=choice
        )
    )
    assert started["effort"] == expected


def test_the_start_hands_the_level_on_to_opencodes_configuration(monkeypatch, tmp_path) -> None:
    """``_start_opencode_session`` passes ``effort`` to ``opencode_env``."""
    seen = {}

    class StopError(Exception):
        pass

    def fake_env(account, **kwargs):
        seen.update(kwargs)
        raise StopError

    monkeypatch.setattr(opencode_agent, "available", lambda: True)
    monkeypatch.setattr(opencode_agent, "issue_token", lambda *args: "t")
    monkeypatch.setattr(opencode_agent, "grant_for_token", lambda token: None)
    monkeypatch.setattr(opencode_agent, "new_state_dir", lambda session_id: tmp_path)
    monkeypatch.setattr(opencode_agent, "opencode_env", fake_env)
    with pytest.raises(StopError):
        asyncio.run(
            agent_service._start_opencode_session(
                "s1",
                tmp_path,
                tmp_path,
                None,
                None,
                "u1",
                None,
                ACCOUNT,
                object(),
                effort="low",
                thinking=True,
            )
        )
    assert seen["effort"] == "low"
    assert seen["thinking"] is True


def test_telemetry_names_the_level_opencode_runs_at() -> None:
    from wizard_api import telemetry

    class Span:
        def __init__(self):
            self.attributes = {}

        def is_recording(self):
            return True

        def set_attribute(self, key, value):
            self.attributes[key] = value

    span = Span()
    telemetry.name_agent_reasoning("high", span)
    assert span.attributes == {telemetry.AGENT_REASONING: "high"}
    telemetry.name_agent_reasoning(None, span)
    assert span.attributes == {telemetry.AGENT_REASONING: telemetry.DEFAULT_REASONING}
