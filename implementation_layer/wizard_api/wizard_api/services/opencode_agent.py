"""The wizard's agent on OpenCode, for a user's own key of any provider.

``own_key.PROVIDERS`` lists the providers. OpenCode runs as an ACP agent
(``opencode acp``): newline-delimited JSON-RPC 2.0 on its stdin and stdout, in
the agent container through the agent bridge (``agent_bridge``, ``cli: opencode``)
or as a child of this process where there is no bridge.

``OpenCodeClient`` offers the part of ``ClaudeSDKClient`` that ``agent_service``
uses (connect, query, receive_response, interrupt, disconnect) and yields the
Claude Agent SDK's own message classes, so the turn loop, its frames, the stop
path and the telemetry are the same for both harnesses.

Every tool call is decided by the session's ``ToolGuard``, as on Claude Code.
OpenCode asks through a plugin baked into the image (``wizard_api/opencode/``):
its ``tool.execute.before`` hook sends each call's tool and arguments to
``POST /agent/guard`` (``routers/agent_callbacks.py``) with the agent's token,
and a refusal comes back to the model as the tool's error. ``guard_calls``
translates a call into the tool names and inputs the guard knows. The wizard's
own tools (reopen_gate, offer_language, review_bpmn, read_history) are custom OpenCode tools
from the same folder that call ``POST /agent/tools/{name}``.

The user's key reaches OpenCode only in its environment (``KEY_ENV``), which its
configuration names; it is never written to disk, logged or put on a span.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import math
import os
import re
import secrets
import shutil
import signal
import tempfile
import time
import unicodedata
import uuid
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from wizard_api import agent_bridge, config
from wizard_api.own_key import OwnAccount
from wizard_api.services.agent_thinking import FULL

logger = logging.getLogger(__name__)

try:
    from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock, ToolUseBlock

    try:
        from claude_agent_sdk.types import StreamEvent
    except ImportError:  # pragma: no cover
        from claude_agent_sdk import StreamEvent  # type: ignore
except ImportError:  # pragma: no cover - the module still imports without the SDK
    AssistantMessage = ResultMessage = TextBlock = ToolUseBlock = StreamEvent = None  # type: ignore

#: Where the agent's environment carries the user's key; the configuration
#: refers to it as ``{env:OPENCODE_WIZARD_KEY}``.
KEY_ENV = "OPENCODE_WIZARD_KEY"

#: OpenCode's own tools the wizard never lets run. A denied tool is hidden from
#: the model; the guard would refuse a call to any of them anyway.
DENIED_TOOLS = (
    "webfetch",
    "websearch",
    "codesearch",
    "task",
    "skill",
    "question",
    "lsp",
    "execute",
    "plan_enter",
    "plan_exit",
    "batch",
)

#: Settings in the agent's environment that would send a provider's requests,
#: and with them the user's key, somewhere else than the provider's own API.
#: Emptied, which the AI SDK's providers read as unset.
BLANKED = agent_bridge.OPENCODE_BLANKED

#: The longest line the agent may write (a tool's whole output is one line).
_LINE_LIMIT = 64 * 1024 * 1024
_INIT_TIMEOUT_SECONDS = 60
_SESSION_TIMEOUT_SECONDS = 120
#: How long a new agent's guard plugin may take to report that it is loaded; an
#: agent without it is not used (``OpenCodeClient.connect``).
_GUARD_READY_SECONDS = 30
#: How long the guard holds its refusal of a call past a limit while OpenCode ends
#: the prompt: answered at once, OpenCode would send the refusal to one more model call.
_STOP_WAIT_SECONDS = 10
_EXIT_GRACE_SECONDS = 5

#: Tool calls one prompt may make for each model call ``agent.steps`` allows.
#: A backstop to the plugin's count of model calls (``OpenCodeClient._limit``):
#: at this many tool calls per allowed model call the prompt is ended. Every
#: model call but the last makes at least one tool call, and may make several.
_TOOL_CALLS_PER_STEP = 2


# ---------------------------------------------------------------------------
# Availability, configuration and environment
# ---------------------------------------------------------------------------


def opencode_cli() -> str | None:
    """The OpenCode binary in this container, or None where there is none."""
    explicit = os.getenv("WIZARD_OPENCODE_CLI", "").strip()
    if explicit:
        return explicit if Path(explicit).is_file() else None
    return shutil.which("opencode")


def available() -> bool:
    """Whether this deployment can run the agent on OpenCode: the binary and the
    wizard's guard plugin are both installed.

    The agent container runs the api's image, so what is found here is what the
    bridge starts there. ``WIZARD_OPENCODE_ENABLED=0`` turns it off.
    """
    if os.getenv("WIZARD_OPENCODE_ENABLED", "").strip() == "0":
        return False
    plugin = Path(config_home()) / "opencode" / "plugin" / "wizard-guard.ts"
    return opencode_cli() is not None and plugin.is_file()


def config_home() -> str:
    """XDG_CONFIG_HOME for OpenCode: the image's read-only folder with the wizard's
    plugin and tools and the packages they need, installed when the image was built."""
    return os.getenv("WIZARD_OPENCODE_CONFIG_HOME", "").strip() or "/opt/opencode/config"


def callback_url() -> str:
    """Where the agent reaches this API for its guard and tools. The agent
    container shares the pod's network, so it is this server on localhost; an agent
    in a pod of its own uses this stack's Service."""
    default = "http://127.0.0.1:8100"
    if config.agent_has_own_pod():
        instance = os.getenv("WIZARD_INSTANCE_NAME", "").strip() or "wizard-v2"
        default = f"http://{instance}-api:8100"
    return (os.getenv("WIZARD_AGENT_CALLBACK_URL", "").strip() or default).rstrip("/")


#: Each provider's AI SDK package and address, as OpenCode 1.19.6's catalog and
#: its bundled packages have them. They are set in every agent's configuration, so
#: the catalog OpenCode fetches from models.dev can neither send the user's key to
#: another address nor load another package. An Azure resource's address is made
#: from the resource's name, as the package makes it. The fetch itself stays on:
#: the catalog OpenCode bundles lacks OpenAI's and Azure's default model
#: (``own_key.PROVIDERS``), which would then have no price, so no spending limit.
PROVIDER_ENDPOINTS: dict[str, tuple[str, str]] = {
    "anthropic": ("@ai-sdk/anthropic", "https://api.anthropic.com/v1"),
    "openai": ("@ai-sdk/openai", "https://api.openai.com/v1"),
    "google": ("@ai-sdk/google", "https://generativelanguage.googleapis.com/v1beta"),
    "azure": ("@ai-sdk/azure", "https://{resource}.openai.azure.com/openai"),
    "openrouter": ("@openrouter/ai-sdk-provider", "https://openrouter.ai/api/v1"),
    "mistral": ("@ai-sdk/mistral", "https://api.mistral.ai/v1"),
    "groq": ("@ai-sdk/groq", "https://api.groq.com/openai/v1"),
    "xai": ("@ai-sdk/xai", "https://api.x.ai/v1"),
    "deepseek": ("@ai-sdk/openai-compatible", "https://api.deepseek.com"),
}


def model_ref(account: OwnAccount) -> str:
    """The model as OpenCode names it: ``<provider>/<model>``."""
    return f"{account.provider}/{account.model_id}"


# The reasoning levels, weakest first, as the session names them (config.AGENT_EFFORTS).
LEVELS = ("low", "medium", "high", "xhigh", "max")
_COMMON = ("low", "medium", "high")
_CLAUDE_VERSION = re.compile(r"claude-(?:[a-z]+-)?(\d+)(?:[.-](\d{1,2}))?(?:[.@-]|$)")
_GPT_VERSION = re.compile(r"(?:^|/)gpt-(\d+)(?:[.-](\d+))?")
_O_SERIES = re.compile(r"(?:^|/)o\d(?:[.-]|$)")
_GPT_PRO = re.compile(r"(?:^|/)gpt-\d+[.-]?pro(?:[.-]|$)")
_GPT_VERSIONED_PRO = re.compile(r"(?:^|/)gpt-\d+[.-]\d+[.-]pro(?:[.-]|$)")
# xAI's reasoning guide names these alone; it says nothing of the level on other
# Grok models, so they are left to their default.
_GROK = {
    "grok-4.7": LEVELS[:4],
    "grok-4.6": LEVELS[:4],
    "grok-4.5": _COMMON,
    "grok-4.3": ("low", "medium"),
    "grok-3-mini": ("low", "high"),
}


def _claude_levels(model: str) -> tuple[str, ...]:
    if "opus-4-5" in model or "opus-4.5" in model:
        return _COMMON
    found = _CLAUDE_VERSION.search(model)
    if not found:
        return ()
    version = (int(found[1]), int(found[2] or 0))
    if version >= (4, 7):
        return LEVELS
    if version == (4, 6):
        return ("low", "medium", "high", "max")
    return ()


def thinks_by_default(model: str) -> bool:
    """Whether ``model`` is a Claude that thinks adaptively unless told otherwise:
    generation 5 and later."""
    found = _CLAUDE_VERSION.search(model.lower())
    return found is not None and int(found[1]) >= 5


def _gemini_levels(model: str) -> tuple[str, ...]:
    # Gemini 2.5 takes a token budget and Gemma only turns thinking on or off.
    if "gemini" not in model or "image" in model or re.search(r"gemini-2[.-]5", model):
        return ()
    if re.search(r"gemini-(?:(?:flash|pro)-)?[12](?:[.-]|$)", model):
        return ()  # Gemini 1.x and 2.0 do not think
    return _COMMON


def _gpt_levels(model: str) -> tuple[str, ...]:
    if "-chat" in model or "deep-research" in model:
        return ()
    if _O_SERIES.search(model):
        return () if "o1-mini" in model else _COMMON
    found = _GPT_VERSION.search(model)
    if not found or int(found[1]) < 5:
        return ()  # GPT-4 and earlier do not reason
    if _GPT_VERSIONED_PRO.search(model):
        return ("medium", "high", "xhigh")
    if _GPT_PRO.search(model):
        return ("high",)
    if (int(found[1]), int(found[2] or 0)) >= (5, 2):
        return ("low", "medium", "high", "xhigh")
    return _COMMON


def _grok_levels(model: str) -> tuple[str, ...]:
    name = model.rsplit("/", 1)[-1]
    for prefix, levels in _GROK.items():
        if name == prefix or name.startswith(prefix + "-"):
            return levels
    return ()


def _levels(provider: str, model: str) -> tuple[str, ...]:
    """The levels ``model`` on ``provider`` accepts, as OpenCode 1.19.6 offers
    them (its ``ProviderTransform.variants``) and, for Grok, as xAI's reasoning
    guide lists them: none for a model not known to take one. Re-check it when
    the Dockerfile's ``OPENCODE_VERSION`` changes."""
    model = model.lower()
    if provider == "anthropic":
        return _claude_levels(model)
    if provider == "google":
        return _gemini_levels(model)
    if provider in ("openai", "azure"):
        # An Azure deployment is known only by its name: one named after a model.
        return _gpt_levels(model)
    if provider == "xai":
        return _grok_levels(model)
    if provider == "groq":
        return _COMMON if "gpt-oss" in model else ()
    if provider == "openrouter":
        vendor, _, name = model.partition("/")
        inner = {"anthropic": "anthropic", "google": "google", "openai": "openai", "x-ai": "xai"}
        levels = _levels(inner[vendor], name) if vendor in inner else ()
        return tuple(level for level in levels if level != "max")  # OpenRouter has no max
    return ()  # Mistral and DeepSeek: left to the provider


def reasoning_level(account: OwnAccount, effort: str | None) -> str | None:
    """The level the agent's model runs at: ``effort`` if the model takes it,
    else the nearest one it takes below it (above it when there is none below),
    and None (the provider's default) for a model not known to reason.

    A level the model does not take would fail every request of the session,
    so the session's level is never sent as it is to a model that refuses it."""
    if effort not in LEVELS:
        return None
    levels = _levels(account.provider, account.model_id)
    if not levels or effort in levels:
        return effort if levels else None
    rank = LEVELS.index(effort)
    below = [level for level in levels if LEVELS.index(level) < rank]
    return below[-1] if below else levels[0]


#: The reply item that carries GPT's reasoning to its next request (OpenAI's
#: Responses API), as OpenCode's own variants include it.
_ENCRYPTED_REASONING = "reasoning.encrypted_content"


#: OpenCode's ACP server runs a new session on the first of the model's variants, its
#: weakest level ("none" for most GPT models), and a variant's options go over the
#: model's own: the session's level would never reach the model, and GPT would not
#: reason at all. It takes a variant called "default" before the first one, and this
#: one sets nothing, so ``reasoning_options`` stands. Only for a model whose level the
#: wizard sets (``_levels``).
_NO_VARIANT: dict[str, Any] = {"default": {}}
#: Any other model keeps the variant OpenCode gives it, which may be all that asks it to
#: think, but not the one that tells it not to: DeepSeek on OpenRouter and Mistral Medium
#: and Small have "none" first, and take the next one without it.
_NO_NONE_VARIANT: dict[str, Any] = {"none": {"disabled": True}}
#: Gemma only turns thinking on or off, and its first variant, "minimal", is off.
_GEMMA_VARIANT: dict[str, Any] = {**_NO_NONE_VARIANT, "minimal": {"disabled": True}}
#: What asks Claude Opus 4.5, which takes no adaptive thinking, to think: the budget of
#: OpenCode's own variants.
_THINKING_BUDGET = {"type": "enabled", "budgetTokens": 16_000}


def _thinks_when_asked(model: str) -> bool:
    """Whether ``model`` is a Claude with levels that does not think unasked."""
    return bool(_claude_levels(model.lower())) and not thinks_by_default(model)


def reasoning_options(account: OwnAccount, effort: str | None) -> dict[str, Any]:
    """The model options that set the reasoning level (``reasoning_level``), or none.

    OpenCode merges a model's ``options`` into every request as the provider's
    AI SDK options (an Azure model's under both ``openai`` and ``azure``), and
    each package names the level its own way, as OpenCode's own variants name it.
    Without them the model reasons at its provider's default (Gemini:
    high; Claude Opus and Sonnet 5.6, GPT: medium), whatever level the session chose.
    """
    level = reasoning_level(account, effort)
    if account.provider in ("openai", "azure") and _levels(account.provider, account.model_id):
        # OpenCode sends GPT's requests with store=false, so the model's reasoning
        # reaches its next step only when the reply carries it, encrypted: without
        # it the model starts its reasoning over at every tool call. OpenCode's own
        # variants ask for it with the level; ask for it also at the default level.
        carry = {"reasoningSummary": "auto", "include": [_ENCRYPTED_REASONING]}
        return {"reasoningEffort": level, **carry} if level else carry
    if level is None:
        # A Claude before generation 5 thinks only when asked, at any level.
        if account.provider == "anthropic" and _thinks_when_asked(account.model_id):
            budget = _claude_levels(account.model_id.lower()) == _COMMON
            return {"thinking": _THINKING_BUDGET if budget else {"type": "adaptive"}}
        # OpenRouter's switch for reasoning at the model's own level: what a model does
        # there without it is not documented. OpenCode itself asks Gemini.
        if account.provider == "openrouter" and _levels(account.provider, account.model_id):
            if not account.model_id.lower().startswith("google/"):
                return {"reasoning": {"enabled": True}}
        return {}
    if account.provider == "anthropic":
        if _claude_levels(account.model_id.lower()) == _COMMON:
            return {"thinking": _THINKING_BUDGET, "effort": level}  # Opus 4.5
        # As OpenCode's own variants send it: adaptive thinking with the level. Claude
        # 5.1 and later think adaptively anyway; Opus 4.6 to 5 would not think without it.
        return {"thinking": {"type": "adaptive"}, "effort": level}
    if account.provider == "google":
        return {"thinkingConfig": {"thinkingLevel": level}}
    if account.provider == "openrouter":
        return {"reasoning": {"effort": level}}
    return {"reasoningEffort": level}


#: The Grok whose readable reasoning xAI's guide calls a summary. Of the others it
#: says that the reasoning comes encrypted.
_GROK_SUMMARIES = re.compile(r"grok-4[.-]7(?:-|$)")


def _returns_summaries(model: str) -> bool:
    """Whether what OpenCode passes on as ``model``'s (``<provider>/<model>``)
    reasoning is a summary. Others (DeepSeek, Groq, Mistral, a Gemma or gpt-oss model)
    can send the reasoning itself, which is read only for a user whose recording
    question named it (``agent_thinking.FULL``).

    An Azure deployment is known only by its name, so it is read when it is named after
    a GPT model that reasons, the same ones ``reasoning_options`` asks for a summary.
    OpenRouter passes on what the model's maker sends: a summary from GPT, Gemini and
    Claude of generation 5 and later.
    """
    provider, _, name = model.lower().partition("/")
    if provider == "openrouter":
        vendor, _, name = name.partition("/")
        if vendor == "anthropic":
            return thinks_by_default(name)
        return (vendor == "openai" and bool(_gpt_levels(name))) or (
            (vendor == "google" and "gemini" in name)
            or (vendor == "x-ai" and _GROK_SUMMARIES.match(name) is not None)
        )
    if provider == "azure":
        return bool(_gpt_levels(name))
    if provider == "xai":
        return _GROK_SUMMARIES.match(name) is not None
    return provider in ("anthropic", "openai") or (provider == "google" and "gemini" in name)


def _with_summaries(account: OwnAccount, options: dict[str, Any]) -> dict[str, Any]:
    """``options`` that also ask for summaries of the model's reasoning, where the
    deployment records them (``agent_thinking``).

    Only Claude needs asking here. OpenCode itself asks Gemini for them, a GPT model is
    asked in every session (``reasoning_options``), and OpenRouter sends them of a model
    that is asked to reason.
    """
    if not config.trace_thinking_enabled() or account.provider != "anthropic":
        return options
    if options.get("thinking") == _THINKING_BUDGET:
        return options  # Opus 4.5 refuses adaptive thinking
    if "thinking" not in options and not thinks_by_default(account.model_id):
        return options
    return {**options, "thinking": {"type": "adaptive", "display": "summarized"}}


def opencode_config(
    account: OwnAccount, max_steps: int, effort: str | None = None, thinking: bool = False
) -> dict[str, Any]:
    """OpenCode's whole configuration for one agent (``OPENCODE_CONFIG_CONTENT``).

    Only the user's provider is enabled, so OpenCode neither finds the
    deployment's own credentials in the environment nor offers its free
    models. The key is a reference to the environment, never the value.
    ``effort`` is the session's reasoning level (``reasoning_options``), and
    ``thinking`` whether its user allowed recording summaries of the reasoning.
    """
    # Lazy: only this needs the session services from here.
    from wizard_api.services import session_history

    # The image has every tool of the wizard's; this one is offered only where it can answer.
    denied = DENIED_TOOLS if session_history.url() else (*DENIED_TOOLS, "read_history")
    package, address = PROVIDER_ENDPOINTS[account.provider]
    options: dict[str, Any] = {
        "apiKey": "{env:" + KEY_ENV + "}",
        "baseURL": address.format(resource=account.resource),
    }
    # The chosen model is listed, so OpenCode runs that very model: one missing
    # from its catalog would otherwise give way to the provider's default without
    # a word, and an Azure deployment is named by its owner. A catalog model
    # listed here keeps its prices and limits.
    entry: dict[str, Any] = {}
    if account.provider == "azure":
        options["resourceName"] = account.resource
        # A deployment is named by its owner, so OpenCode cannot look up what it
        # reads; without this it would send none of the wizard's attachments.
        entry = {
            "attachment": True,
            "modalities": {"input": ["text", "image", "pdf"], "output": ["text"]},
        }
    reasoning = reasoning_options(account, effort)
    if thinking:
        reasoning = _with_summaries(account, reasoning)
    if _levels(account.provider, account.model_id):
        entry["variants"] = _NO_VARIANT
    else:
        gemma = "gemma" in account.model_id.lower()
        entry["variants"] = _GEMMA_VARIANT if gemma else _NO_NONE_VARIANT
    if reasoning:
        entry["options"] = reasoning
    provider: dict[str, Any] = {
        "npm": package,
        "options": options,
        "models": {account.model_id: entry},
    }
    model = model_ref(account)
    return {
        "$schema": "https://opencode.ai/config.json",
        "model": model,
        "small_model": model,
        "enabled_providers": [account.provider],
        "provider": {account.provider: provider},
        "permission": {"*": "allow", **{name: "deny" for name in denied}},
        # The title agent would name the session with one more model call, on
        # the user's key and outside the limits the guard keeps.
        "agent": {"build": {"steps": max_steps}, "title": {"disable": True}},
        # Compacting a full context calls the model with no tool call, so outside
        # the guard's step and spending limits: a turn that fills it fails instead.
        "compaction": {"auto": False},
        "autoupdate": False,
        "share": "disabled",
        "snapshot": False,
        "mcp": {},
        "instructions": [],
        # No formatter or language server: either would start, or be fetched,
        # outside the guard when the agent writes a file.
        "formatter": False,
        "lsp": False,
    }


def state_root() -> Path:
    """Where agents keep OpenCode's database, cache and home folder: per agent,
    outside every session's own folder, removed when the agent ends."""
    root = os.getenv("WIZARD_SESSION_OUTPUT_ROOT", "").strip()
    if root:
        return Path(root) / ".opencode-agent"
    return Path(tempfile.gettempdir()) / "wizard-opencode-agent"


def new_state_dir(session_id: str) -> Path:
    """A fresh folder for one agent of ``session_id``."""
    folder = state_root() / f"{session_id}-{uuid.uuid4().hex[:8]}"
    for part in ("data", "state", "cache"):
        (folder / part).mkdir(parents=True, exist_ok=True)
    return folder


def clear_state_root() -> None:
    """Remove every agent's folder: at startup no agent of this process is alive,
    and a folder left by one that ended with the process holds a conversation."""
    shutil.rmtree(state_root(), ignore_errors=True)


def remove_state_dir(folder: Path | None) -> None:
    """Remove an agent's folder; never raises."""
    if folder is None:
        return
    try:
        if state_root().resolve() in folder.resolve().parents:
            shutil.rmtree(folder, ignore_errors=True)
    except OSError:
        logger.warning("an OpenCode agent's folder could not be removed")


def opencode_env(
    account: OwnAccount,
    *,
    token: str,
    state_dir: Path,
    max_steps: int,
    effort: str | None = None,
    thinking: bool = False,
) -> dict[str, str]:
    """The agent's environment: this process's, with OpenCode's settings over it.

    Through the bridge only the names ``agent_bridge.passed_env`` lets through
    for OpenCode reach the agent; the rest comes from the agent container.
    """
    # Lazy: agent_service imports this module.
    from wizard_api.services.agent_service import _OWN_KEY_BLANKED

    env = dict(os.environ)
    # The deployment's own model account (Foundry, its key, its models) is not the
    # user's: emptied here, and through the bridge these empty values pass over the
    # agent container's own (agent_bridge.PASSED_PREFIXES), as for Claude Code on
    # an own key. Also what would send the provider's requests elsewhere, and the
    # api's tracing settings. OpenCode itself gets them removed
    # (agent_bridge.without_emptied).
    deployment = [n for n in env if n.startswith(("ANTHROPIC_", "CLAUDE_CODE_", "OTEL_"))]
    for name in {*BLANKED, *_OWN_KEY_BLANKED, *deployment}:
        env[name] = ""
    env.update(
        {
            "OTEL_SDK_DISABLED": "true",
            "OPENCODE_CONFIG_CONTENT": json.dumps(
                opencode_config(account, max_steps, effort, thinking)
            ),
            KEY_ENV: account.key,
            "OPENCODE_DISABLE_AUTOUPDATE": "1",
            "OPENCODE_DISABLE_PROJECT_CONFIG": "1",
            "XDG_CONFIG_HOME": config_home(),
            "XDG_DATA_HOME": str(state_dir / "data"),
            "XDG_STATE_HOME": str(state_dir / "state"),
            "XDG_CACHE_HOME": str(state_dir / "cache"),
            # OpenCode reads skills and instructions under the home folder too.
            "HOME": str(state_dir),
            "WIZARD_AGENT_GUARD_URL": f"{callback_url()}/agent/guard",
            "WIZARD_AGENT_TOOLS_URL": f"{callback_url()}/agent/tools",
            "WIZARD_AGENT_TOKEN": token,
            # `opencode acp` also serves its HTTP API on a loopback port, which
            # every process in the pod reaches: without a password it hands out
            # the agent's conversation and configuration. The agent's own
            # plugins are given it; nothing else needs it.
            "OPENCODE_SERVER_PASSWORD": secrets.token_urlsafe(32),
        }
    )
    return env


def agent_argv(wizard_dir: Path) -> list[str]:
    """The command that starts the agent: OpenCode itself, or the bridge's client."""
    args = ["acp", "--cwd", str(wizard_dir)]
    if config.agent_outside_api():
        found = shutil.which("wizard-agent-cli")
        if not found:
            raise RuntimeError(
                "the agent runs outside the api but wizard-agent-cli is not installed"
            )
        return [found, *args]
    binary = opencode_cli()
    if binary is None:
        raise RuntimeError("opencode is not installed")
    return [binary, *args]


# ---------------------------------------------------------------------------
# The agent's token, which its guard and tool calls carry
# ---------------------------------------------------------------------------


@dataclass(eq=False)
class AgentGrant:
    """What a live agent's token lets it reach: its session's guard and tools."""

    session_id: str
    guard: Any  # agent_tool_guard.ToolGuard
    cwd: Path
    #: OpenCode's ids of the tool calls the guard allowed during the prompt being
    #: answered. A call that ran without one was never checked (``OpenCodeClient``).
    allowed: set[str] = field(default_factory=set)
    #: Set by the agent's client: given what the session has cost so far and the
    #: model calls the prompt has made, the reason to refuse the next tool call
    #: because the prompt spent a limit.
    limit: Callable[[Any, Any, Any], Awaitable[str | None]] | None = None
    #: The guard plugin has loaded in the agent and reported so: before then the
    #: agent gets no prompt.
    ready: bool = False


#: sha256 of a live agent's token -> what it may reach. Registered before the
#: agent starts (its first turn already calls the guard), revoked when it ends.
_TOKENS: dict[str, AgentGrant] = {}


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def issue_token(session_id: str, guard: Any, cwd: Path) -> str:
    """A new token for an agent of ``session_id``: 256 random bits."""
    token = secrets.token_urlsafe(32)
    _TOKENS[_digest(token)] = AgentGrant(session_id, guard, cwd)
    return token


def revoke_token(token: str | None) -> None:
    if token:
        _TOKENS.pop(_digest(token), None)


def grant_for_token(token: str | None) -> AgentGrant | None:
    """What a live agent's token grants, or None for any other string."""
    if not token or len(token) > 200:
        return None
    return _TOKENS.get(_digest(token))


# ---------------------------------------------------------------------------
# Tool calls, as the guard knows them
# ---------------------------------------------------------------------------

#: The wizard's own tools, by OpenCode's name for them.
WIZARD_TOOLS = {
    "reopen_gate": "mcp__wizard__reopen_gate",
    "offer_language": "mcp__wizard__offer_language",
    "review_bpmn": "mcp__wizard__review_bpmn",
    "read_history": "mcp__wizard__read_history",
}

#: Claude Code's names for OpenCode's tools, for the chat's progress line.
_CLAUDE_NAMES = {
    "bash": "Bash",
    "shell": "Bash",
    "read": "Read",
    "write": "Write",
    "edit": "Edit",
    "multiedit": "Edit",
    "apply_patch": "Edit",
    "patch": "Edit",
    "glob": "Glob",
    "grep": "Grep",
    "list": "LS",
    "ls": "LS",
    "todowrite": "TodoWrite",
    "todoread": "TodoWrite",
    "todo": "TodoWrite",
    "webfetch": "WebFetch",
    "websearch": "WebSearch",
    **WIZARD_TOOLS,
}

#: A header of OpenCode's patch format. Leading whitespace, a byte-order mark,
#: spaces around the colon and another case are allowed: a line taken for a
#: header that OpenCode would not take for one is only checked, never missed.
_PATCH_FILE = re.compile(
    r"^[\s\ufeff]*\*\*\*\s*(add file|update file|delete file|move to)\s*:(.*)$", re.IGNORECASE
)


def patch_paths(patch_text: str) -> tuple[list[str], list[str]]:
    """The files a patch adds or updates, and the ones it would delete or move.

    Every line that starts like one of OpenCode's patch headers counts, wherever
    it is, so nothing the patch tool would act on is missed. Lines end at \n
    alone, as in OpenCode's parser: a path that holds another line end is read
    whole, and guard_calls refuses it.
    """
    written: list[str] = []
    other: list[str] = []
    for line in patch_text.split("\n"):
        match = _PATCH_FILE.match(line)
        if not match:
            continue
        path = match.group(2).strip()
        kind = match.group(1).lower()
        (written if kind in ("add file", "update file") else other).append(path)
    return written, other


def _odd_path(path: str) -> bool:
    """Whether a path holds a control, format or line-separator character.

    OpenCode trims a patch path's ends by JavaScript's rules, which differ from
    Python's (a byte-order mark, for one), so such a path could name another
    file to OpenCode than to the guard.
    """
    return any(unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") for c in path)


def _text(args: dict[str, Any], name: str) -> str | None:
    value = args.get(name)
    return value if isinstance(value, str) and value else None


def guard_calls(tool: str, args: dict[str, Any], cwd: Path) -> list[tuple[str, dict]] | str:
    """The guard's (tool name, input) for one OpenCode tool call, or why it is refused.

    Every path the call acts on is in what the guard is given; a call whose
    effect the guard could not judge is refused here.
    """
    if tool in ("bash", "shell"):
        workdir = _text(args, "workdir")
        if workdir is not None:
            where = Path(workdir) if os.path.isabs(workdir) else cwd / workdir
            if Path(os.path.realpath(where)) != Path(os.path.realpath(cwd)):
                return "Commands run only in the wizard's own directory: leave out workdir."
        return [("Bash", {"command": args.get("command") or ""})]
    if tool == "read":
        return [("Read", {"file_path": _text(args, "filePath") or ""})]
    if tool in ("write", "edit", "multiedit"):
        return [
            ("Write" if tool == "write" else "Edit", {"file_path": _text(args, "filePath") or ""})
        ]
    if tool in ("apply_patch", "patch"):
        written, other = patch_paths(str(args.get("patchText") or ""))
        if any(_odd_path(path) for path in written + other):
            return "A patch's file paths may not hold control or line-separator characters."
        if other:
            return "A patch may add and update files only: it may not delete or move one."
        if not written:
            return "The patch names no file to add or update."
        return [("Write", {"file_path": path}) for path in written]
    if tool in ("glob", "grep", "list", "ls"):
        name = {"glob": "Glob", "grep": "Grep"}.get(tool, "LS")
        guard_input: dict[str, Any] = {}
        if _text(args, "path"):
            guard_input["path"] = args["path"]
        if name == "Glob" and isinstance(args.get("pattern"), str):
            guard_input["pattern"] = args["pattern"]
        if name == "Grep":
            include = _text(args, "include")
            if include and (".." in include or os.path.isabs(include) or include.startswith("~")):
                return "Grep's include filter must be a plain file pattern."
        return [(name, guard_input)]
    if tool in ("todowrite", "todoread", "todo"):
        return [("TodoWrite", {})]
    if tool in WIZARD_TOOLS:
        return [(WIZARD_TOOLS[tool], args)]
    if tool == "invalid":
        # OpenCode's answer to a malformed tool call: it runs nothing.
        return []
    return f"The {tool} tool is not available in the wizard."


# ---------------------------------------------------------------------------
# The ACP client
# ---------------------------------------------------------------------------


class OpenCodeError(RuntimeError):
    """The agent process failed: it died, wrote what is not JSON-RPC, or refused to start."""


class _Failed:
    def __init__(self, error: BaseException) -> None:
        self.error = error


_STATUS = re.compile(r"\b(40[0-9]|429|5[0-9]{2})\b")


def _status_of(data: Any, text: str) -> int | None:
    """The provider's HTTP status in a failed prompt: the one the error's data
    names, else a status-like number in its text."""
    for found in (data, data.get("data") if isinstance(data, dict) else None):
        if isinstance(found, dict):
            for key in ("statusCode", "status"):
                value = _count(found.get(key))
                if value is not None and 400 <= value < 600:
                    return value
    match = _STATUS.search(text)
    return int(match.group(1)) if match else None


def _count(value: Any) -> int | None:
    """A count the guard plugin sent, or None for anything else."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _amount(value: Any) -> float | None:
    """An amount of US dollars OpenCode or its plugin sent, or None for anything else."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) and value >= 0 else None


class OpenCodeClient:
    """One OpenCode agent process and its one ACP session."""

    def __init__(
        self,
        argv: list[str],
        env: dict[str, str],
        cwd: str,
        *,
        model: str,
        budget_usd: float | None = None,
        secret: str | None = None,
        on_close: Any = None,
        grant: AgentGrant | None = None,
        max_steps: int | None = None,
    ) -> None:
        self._argv = argv
        #: The agent's token's grant: which calls the guard allowed, and where the
        #: guard asks whether a limit is spent (``_limit``).
        self._grant = grant
        if grant is not None:
            grant.limit = self._limit
        self._max_steps = max_steps
        self._max_tool_calls = max_steps * _TOOL_CALLS_PER_STEP if max_steps else None
        #: Called once when the agent is ended (its token and folder go then).
        self._on_close = on_close
        self._env = env
        self._cwd = cwd
        self.model = model
        self._budget = budget_usd
        self._secret = secret
        self._proc: asyncio.subprocess.Process | None = None
        self._tasks: list[asyncio.Task] = []
        self._pending: dict[int, asyncio.Future] = {}
        self._next_id = 0
        self._write_lock = asyncio.Lock()
        self.session_id: str | None = None
        self._stderr: deque[str] = deque(maxlen=20)
        #: What the ACP session has cost so far, as OpenCode reports it.
        self.cost_usd = 0.0
        self._queue: asyncio.Queue | None = None
        self._prompt_id: int | None = None
        self._killed = False
        self._state: dict[str, Any] = {}
        self._dead: BaseException | None = None

    # -- the process --------------------------------------------------------

    async def connect(self, prompt: Any = None) -> None:
        kwargs: dict[str, Any] = {}
        if os.name == "posix":
            kwargs["start_new_session"] = True  # its commands end with it
        self._proc = await asyncio.create_subprocess_exec(
            *self._argv,
            cwd=self._cwd,
            env=self._env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=_LINE_LIMIT,
            **kwargs,
        )
        self._tasks = [
            asyncio.create_task(self._read_stdout()),
            asyncio.create_task(self._read_stderr()),
        ]
        try:
            await self._request(
                "initialize",
                {
                    "protocolVersion": 1,
                    "clientCapabilities": {
                        "fs": {"readTextFile": False, "writeTextFile": False},
                        "terminal": False,
                    },
                },
                timeout=_INIT_TIMEOUT_SECONDS,
            )
            result = await self._request(
                "session/new",
                {"cwd": self._cwd, "mcpServers": []},
                timeout=_SESSION_TIMEOUT_SECONDS,
            )
        except BaseException:
            await self.disconnect()
            raise
        session_id = result.get("sessionId") if isinstance(result, dict) else None
        if not isinstance(session_id, str) or not session_id:
            await self.disconnect()
            raise OpenCodeError("OpenCode did not start a session")
        chosen = _chosen_model(result)
        if chosen is not None and chosen != self.model:
            await self.disconnect()
            raise OpenCodeError(f"OpenCode chose the model {chosen}, not {self.model}")
        if self._grant is not None:
            # The plugin reports itself when OpenCode loads it: an agent whose
            # tool calls would not reach the guard gets no prompt.
            deadline = time.monotonic() + _GUARD_READY_SECONDS
            while not self._grant.ready and time.monotonic() < deadline:
                await asyncio.sleep(0.05)
            if not self._grant.ready:
                await self.disconnect()
                raise OpenCodeError("the wizard's tool guard did not start in OpenCode")
        self.session_id = session_id

    async def disconnect(self) -> None:
        proc, self._proc = self._proc, None
        try:
            if proc is not None and proc.returncode is None:
                with contextlib.suppress(Exception):
                    if proc.stdin is not None:
                        proc.stdin.close()
                self._signal(proc, signal.SIGTERM)
                try:
                    await asyncio.wait_for(proc.wait(), timeout=_EXIT_GRACE_SECONDS)
                except TimeoutError:
                    self._signal(proc, signal.SIGKILL)
                    with contextlib.suppress(Exception):
                        await asyncio.wait_for(proc.wait(), timeout=_EXIT_GRACE_SECONDS)
        finally:
            # Also when the wait is cancelled: the agent is killed and its token
            # and folder go, so nothing it holds outlives it.
            if proc is not None and proc.returncode is None:
                self._signal(proc, signal.SIGKILL)
            for task in self._tasks:
                task.cancel()
            self._fail(OpenCodeError("the agent was ended"))
            on_close, self._on_close = self._on_close, None
            if on_close is not None:
                try:
                    await on_close()
                except Exception:  # noqa: BLE001 - ending the agent never fails on its cleanup
                    logger.warning("an OpenCode agent's cleanup failed", exc_info=True)

    @staticmethod
    def _signal(proc: asyncio.subprocess.Process, sig: int) -> None:
        with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
            if os.name == "posix":
                os.killpg(proc.pid, sig)
            else:  # pragma: no cover - the agent runs on Linux
                proc.kill() if sig != signal.SIGTERM else proc.terminate()

    def _scrub(self, text: str) -> str:
        return text.replace(self._secret, "***") if self._secret else text

    def _fail(self, error: BaseException) -> None:
        if self._dead is None:
            self._dead = error
        for future in self._pending.values():
            if not future.done():
                future.set_exception(error)
        self._pending.clear()
        if self._queue is not None and self._prompt_id is not None:
            self._queue.put_nowait(_Failed(error))
            self._prompt_id = None

    # -- JSON-RPC -----------------------------------------------------------

    async def _write(self, message: dict) -> None:
        if self._proc is None or self._proc.stdin is None:
            raise OpenCodeError("the agent is not running")
        data = (json.dumps(message) + "\n").encode()
        async with self._write_lock:
            self._proc.stdin.write(data)
            await self._proc.stdin.drain()

    def _start_request(self, method: str, params: dict) -> tuple[int, asyncio.Future]:
        if self._dead is not None:
            raise OpenCodeError(f"the agent has stopped: {self._dead}")
        self._next_id += 1
        future = asyncio.get_running_loop().create_future()
        self._pending[self._next_id] = future
        return self._next_id, future

    async def _request(self, method: str, params: dict, *, timeout: float) -> Any:
        request_id, future = self._start_request(method, params)
        await self._write({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        return await asyncio.wait_for(future, timeout=timeout)

    async def _read_stdout(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        stdout = self._proc.stdout
        try:
            while True:
                line = await stdout.readline()
                if not line:
                    break
                try:
                    message = json.loads(line)
                except ValueError:
                    continue  # a stray line is not the protocol; skip it
                if isinstance(message, dict):
                    await self._dispatch(message)
        except Exception as exc:  # noqa: BLE001 - every reader of the agent hears of it
            self._fail(OpenCodeError(f"the agent's output could not be read: {exc!r}"))
            return
        tail = self._scrub(" | ".join(self._stderr))[-500:]
        self._fail(OpenCodeError(f"the agent process ended ({tail or 'no output'})"))

    async def _read_stderr(self) -> None:
        assert self._proc is not None and self._proc.stderr is not None
        with contextlib.suppress(Exception):
            while line := await self._proc.stderr.readline():
                # Scrubbed before it is cut, so no part of the key is kept.
                self._stderr.append(self._scrub(line.decode(errors="replace").rstrip())[:300])

    async def _dispatch(self, message: dict) -> None:
        method = message.get("method")
        if isinstance(method, str) and "id" in message:
            await self._answer(message["id"], method, message.get("params") or {})
        elif isinstance(method, str):
            if method == "session/update":
                self._on_update((message.get("params") or {}).get("update") or {})
        elif "id" in message:
            self._on_response(message)

    async def _answer(self, request_id: Any, method: str, params: dict) -> None:
        """Answer a request of the agent's. Nothing it asks for is done here."""
        if method == "session/request_permission":
            # OpenCode asks only when its own rules say ask, and they say allow
            # or deny: the guard has already decided the call. Refused anyway.
            options = params.get("options") or []
            reject = next(
                (o for o in options if isinstance(o, dict) and o.get("kind") == "reject_once"),
                None,
            )
            logger.warning("the OpenCode agent asked for a permission; refused")
            outcome = (
                {"outcome": "selected", "optionId": reject.get("optionId")}
                if reject
                else {"outcome": "cancelled"}
            )
            await self._write({"jsonrpc": "2.0", "id": request_id, "result": {"outcome": outcome}})
        elif method == "fs/write_text_file":
            # OpenCode has written the file itself and only tells an editor of it.
            await self._write({"jsonrpc": "2.0", "id": request_id, "result": None})
        else:
            await self._write(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "error": {"code": -32601, "message": f"{method} is not supported"},
                }
            )

    def _on_response(self, message: dict) -> None:
        request_id = message.get("id")
        if request_id == self._prompt_id and self._queue is not None:
            self._prompt_id = None
            self._finish(message)
            return
        future = self._pending.pop(request_id, None) if isinstance(request_id, int) else None
        if future is None or future.done():
            return
        if "error" in message:
            error = message.get("error") or {}
            future.set_exception(OpenCodeError(self._scrub(str(error.get("message") or error))))
        else:
            future.set_result(message.get("result"))

    # -- a prompt -----------------------------------------------------------

    async def query(self, prompt: str, session_id: str = "default") -> None:
        """Send one prompt; ``receive_response`` reads what it brings."""
        if self._prompt_id is not None:
            raise OpenCodeError("the agent is still answering the previous prompt")
        if self.session_id is None:
            raise OpenCodeError("the agent is not connected")
        self._queue = asyncio.Queue()
        if self._grant is not None:
            self._grant.allowed.clear()
        self._state = {
            "started": time.monotonic(),
            "text": [],
            "open": False,
            "message_id": None,
            # The reasoning summary being written, by its id (``_think``).
            "thought": None,
            "tools": {},
            "shown": set(),
            "running": set(),
            "steps": 1,
            "final": "",
            # The limit outside the model that ended the prompt: "max_turns" or
            # "budget" (``_stop``).
            "over": None,
        }
        if self._dead is not None:
            raise OpenCodeError(f"the agent has stopped: {self._dead}")
        # Its answer is read by _on_response and ends receive_response.
        self._next_id += 1
        request_id = self._prompt_id = self._next_id
        await self._write(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": "session/prompt",
                "params": {
                    "sessionId": self.session_id,
                    "prompt": [{"type": "text", "text": prompt}],
                },
            }
        )

    async def receive_response(self) -> AsyncIterator[Any]:
        """The messages of the prompt sent last, ending with its ResultMessage."""
        queue = self._queue
        if queue is None:
            return
        while True:
            item = await queue.get()
            if isinstance(item, _Failed):
                raise item.error
            yield item
            if ResultMessage is not None and isinstance(item, ResultMessage):
                return

    async def interrupt(self) -> None:
        """Ask the agent to stop the prompt it is answering."""
        if self.session_id is not None:
            await self._write(
                {
                    "jsonrpc": "2.0",
                    "method": "session/cancel",
                    "params": {"sessionId": self.session_id},
                }
            )

    # -- limits the model does not keep ----------------------------------------

    async def _limit(self, cost: Any, steps: Any = None, calls: Any = None) -> str | None:
        """Asked by the guard before every tool call: the reason to refuse it when
        no prompt is being answered or the one that is has spent a limit, else None.

        ``cost`` is what the session has cost so far, ``steps`` the model calls the
        prompt has made and ``calls`` the session's, as the guard plugin counts them;
        OpenCode reports the cost only when the prompt has ended, and its own step
        limit only asks the model to stop. A tool call of the last allowed model
        call is refused, as its result would go to one more.
        """
        prompt = self._prompt_id
        if prompt is None:
            # OpenCode runs a tool only while it answers a prompt.
            return "No message is being answered, so the wizard did not run this tool call."
        amount = _amount(cost)
        if amount is not None:
            self.cost_usd = max(self.cost_usd, amount)
        state = self._state
        steps, calls = _count(steps), _count(calls)
        if steps is not None and calls is not None:
            # The plugin counts the prompt's model calls from its user message, which
            # OpenCode adds anew when it compacts the conversation; the session's
            # count goes on, from where it stood when this prompt began.
            if state.get("calls_base") is None:
                state["calls_base"] = calls - steps
            steps = max(steps, calls - state["calls_base"])
        if self._budget is not None and self.cost_usd > self._budget:
            self._stop("budget")
        if self._max_steps and steps is not None and steps >= self._max_steps:
            self._stop("max_turns")
        over = state.get("over")
        if over is None:
            return None
        # The refusal waits for the prompt to end, so that no model call follows it.
        deadline = time.monotonic() + _STOP_WAIT_SECONDS
        while self._prompt_id == prompt and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        if self._prompt_id == prompt:
            # OpenCode did not end the prompt when asked: the agent is ended
            # instead, so that the refusal cannot go to another model call.
            logger.error("an OpenCode agent did not stop at its limit; ended")
            self._abandon()
        if over == "budget":
            return "This message has used its spending limit, so the wizard stopped it."
        return "This message has used the steps it may take, so the wizard stopped it."

    def _stop(self, kind: str) -> None:
        """End the prompt being answered: a limit outside the model is spent."""
        if self._prompt_id is None or self._state.get("over"):
            return
        self._state["over"] = kind
        logger.warning("an OpenCode agent's message was stopped at its limit (%s)", kind)

        async def cancel() -> None:
            with contextlib.suppress(Exception):
                await self.interrupt()

        self._tasks.append(asyncio.get_running_loop().create_task(cancel()))

    @property
    def process_ended(self) -> bool:
        """Whether its OpenCode process was killed or has exited: an agent that
        answers no more, which agent_service ends after the turn."""
        proc = self._proc
        return self._killed or (proc is not None and proc.returncode is not None)

    def _abandon(self) -> None:
        """Kill the agent and end the prompt being answered with its limit."""
        self._killed = True
        if self._proc is not None:
            self._signal(self._proc, signal.SIGKILL)
        if self._prompt_id is not None and self._queue is not None:
            self._prompt_id = None
            self._finish({})

    def _unguarded(self, call_id: str) -> None:
        """A tool call ran that the guard never allowed: its plugin did not run.
        The agent is ended at once; nothing it does is trusted any more."""
        logger.error("an OpenCode agent ran a tool call its guard never allowed; ended")
        self._killed = True
        if self._proc is not None:
            self._signal(self._proc, signal.SIGKILL)
        self._fail(OpenCodeError("a tool call ran without the wizard's check"))

    def _emit(self, item: Any) -> None:
        if self._queue is not None:
            self._queue.put_nowait(item)

    def _event(self, event: dict) -> None:
        self._emit(StreamEvent(uuid=uuid.uuid4().hex, session_id="", event=event))

    def _close_text(self) -> None:
        state = self._state
        if state.get("open"):
            text = "".join(state["text"])
            state["text"] = []
            state["open"] = False
            if text.strip():
                state["final"] = text
            self._emit(AssistantMessage(content=[TextBlock(text=text)], model=self.model))

    def _think(self, text: str, thought_id: Any) -> None:
        """Pass on a piece of the model's reasoning as the Messages API streams it."""
        state = self._state
        thought_id = thought_id or "thought"
        if state["thought"] != thought_id:
            self._close_thought()
            state["thought"] = thought_id
            self._event(
                {
                    "type": "content_block_start",
                    "index": 0,
                    "content_block": {
                        "type": "thinking",
                        "thinking": "",
                        **({} if _returns_summaries(self.model) else {FULL: True}),
                    },
                }
            )
        self._event(
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "thinking_delta", "thinking": text},
            }
        )

    def _close_thought(self) -> None:
        if self._state.get("thought") is not None:
            self._state["thought"] = None
            self._event({"type": "content_block_stop", "index": 0})

    def _on_update(self, update: dict) -> None:
        kind = update.get("sessionUpdate")
        if kind == "usage_update":
            # The session's running cost, whenever it comes.
            cost = update.get("cost")
            amount = _amount(cost.get("amount")) if isinstance(cost, dict) else None
            if amount is not None:
                # It only grows: a lower figure does not undo what was spent.
                self.cost_usd = max(self.cost_usd, amount)
            return
        if self._queue is None or self._prompt_id is None:
            return  # nothing is being answered (a replay, a late note)
        state = self._state
        if kind == "agent_message_chunk":
            content = update.get("content") or {}
            text = content.get("text") if isinstance(content, dict) else None
            if not isinstance(text, str) or not text:
                return
            self._close_thought()
            message_id = update.get("messageId")
            if state["open"] and message_id and message_id != state["message_id"]:
                self._close_text()
            if not state["open"]:
                state["open"] = True
                state["message_id"] = message_id
                self._event({"type": "message_start"})
            state["text"].append(text)
            self._event(
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "text_delta", "text": text},
                }
            )
        elif kind == "agent_thought_chunk":
            content = update.get("content") or {}
            text = content.get("text") if isinstance(content, dict) else None
            if isinstance(text, str) and text:
                self._think(text, update.get("messageId"))
        elif kind in ("tool_call", "tool_call_update"):
            self._close_thought()
            call_id = update.get("toolCallId")
            if not isinstance(call_id, str):
                return
            tools: dict[str, str] = state["tools"]
            if kind == "tool_call" and call_id not in tools:
                # While a call is pending its title is the tool's name.
                tools[call_id] = str(update.get("title") or update.get("kind") or "")
            status = update.get("status")
            raw = update.get("rawInput")
            raw = raw if isinstance(raw, dict) else {}
            if call_id not in state["shown"] and (
                raw or status in ("in_progress", "completed", "failed")
            ):
                state["shown"].add(call_id)
                state["steps"] += 1
                # steps counts the first model call too; this is the tool calls.
                if self._max_tool_calls is not None and state["steps"] - 1 > self._max_tool_calls:
                    self._stop("max_turns")
                self._close_text()
                self._emit(
                    AssistantMessage(
                        content=[_tool_block(call_id, tools.get(call_id, ""), raw)],
                        model=self.model,
                    )
                )
            running: set[str] = state["running"]
            if status == "in_progress":
                running.add(call_id)
            elif status in ("completed", "failed"):
                running.discard(call_id)
            if (
                status == "completed"
                and self._grant is not None
                and call_id[:200] not in self._grant.allowed
            ):
                self._unguarded(call_id)

    def _finish(self, message: dict) -> None:
        """The prompt's answer came: close its text and end it with a ResultMessage."""
        state = self._state
        answer = message.get("result")
        if isinstance(answer, dict) and answer.get("stopReason") == "end_turn":
            # Ended any other way, a thought still open was cut short (``agent_thinking``).
            self._close_thought()
        self._close_text()
        elapsed = int((time.monotonic() - state["started"]) * 1000)
        common = {
            "duration_ms": elapsed,
            "duration_api_ms": elapsed,
            "num_turns": state["steps"],
            "session_id": None,
            "total_cost_usd": self.cost_usd,
        }
        over = state.get("over")
        if over is not None:
            # Ended here at a limit; OpenCode answers the cancel as it likes.
            subtype = "error_max_turns" if over == "max_turns" else "error_max_budget_usd"
            self._emit(ResultMessage(subtype=subtype, is_error=True, **common))
            return
        if "error" in message:
            error = message.get("error") or {}
            text = self._scrub(str(error.get("message") or "the agent failed"))
            data = error.get("data")
            if data is not None:
                # Scrubbed before it is cut, so no part of the key is kept.
                text = f"{text} {self._scrub(json.dumps(data))[:1000]}"
            status = _status_of(data, text)
            self._emit(
                ResultMessage(
                    subtype="error_during_execution",
                    is_error=True,
                    result=text,
                    api_error_status=status,
                    **common,
                )
            )
            return
        result = message.get("result") or {}
        reason = result.get("stopReason") if isinstance(result, dict) else None
        usage = result.get("usage") if isinstance(result, dict) else None
        usage = usage if isinstance(usage, dict) else {}
        if state["steps"] > 1:
            # The answer's usage is its last model call's only; with tool calls
            # there were more. No count beats a low one (the cost is the whole).
            usage = {}
        sdk_usage = {
            "input_tokens": usage.get("inputTokens"),
            "output_tokens": usage.get("outputTokens"),
            "cache_read_input_tokens": usage.get("cachedReadTokens"),
            "cache_creation_input_tokens": usage.get("cachedWriteTokens"),
        }
        tokens = {
            "inputTokens": usage.get("inputTokens"),
            "outputTokens": usage.get("outputTokens"),
        }
        extra: dict[str, Any] = {
            "usage": {k: v for k, v in sdk_usage.items() if isinstance(v, int)},
            "model_usage": {self.model: {k: v for k, v in tokens.items() if isinstance(v, int)}},
            "stop_reason": reason,
            "result": state.get("final") or "",
        }
        if reason == "cancelled":
            terminal = "aborted_tools" if state["running"] else "aborted_streaming"
            self._emit(
                ResultMessage(
                    subtype="success", is_error=False, terminal_reason=terminal, **common, **extra
                )
            )
        elif reason == "max_turn_requests":
            self._emit(ResultMessage(subtype="error_max_turns", is_error=True, **common, **extra))
        elif reason in ("max_tokens", "refusal"):
            # The model's reply was cut at its output limit, or the provider's
            # content filter blocked it: not an answer.
            extra["result"] = (
                "the model's reply reached its output limit"
                if reason == "max_tokens"
                else "the provider's content filter blocked the reply"
            )
            self._emit(
                ResultMessage(subtype="error_during_execution", is_error=True, **common, **extra)
            )
        elif self._budget is not None and self.cost_usd > self._budget:
            self._emit(
                ResultMessage(subtype="error_max_budget_usd", is_error=True, **common, **extra)
            )
        else:
            self._emit(ResultMessage(subtype="success", is_error=False, **common, **extra))


def _chosen_model(result: Any) -> str | None:
    """The model a new ACP session runs on, as OpenCode lists it in its options."""
    options = result.get("configOptions") if isinstance(result, dict) else None
    for option in options if isinstance(options, list) else []:
        if isinstance(option, dict) and option.get("id") == "model":
            value = option.get("currentValue")
            return value if isinstance(value, str) else None
    return None


def _tool_block(call_id: str, tool: str, raw: dict) -> Any:
    """The call as a ToolUseBlock, under Claude Code's name for the tool, so the chat
    can say what the agent is doing (``agent_service.activity_frame``)."""
    name = _CLAUDE_NAMES.get(tool, tool or "tool")
    tool_input: dict[str, Any] = {}
    path = raw.get("filePath")
    if not isinstance(path, str) and tool in ("apply_patch", "patch"):
        written, _ = patch_paths(str(raw.get("patchText") or ""))
        path = written[0] if written else None
    if isinstance(path, str):
        tool_input["file_path"] = path
    return ToolUseBlock(id=call_id, name=name, input=tool_input)
