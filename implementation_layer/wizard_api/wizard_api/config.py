import logging
import math
import os
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any
from urllib.parse import unquote
from uuid import UUID

from dotenv import load_dotenv

from wizard_api import agent_pod

load_dotenv()

# ---------------------------------------------------------------------------
# Secrets the API needs but no child process may inherit
# ---------------------------------------------------------------------------
#
# The wizard agent (Claude Agent SDK, ``services/agent_service.py``) is spawned
# from this process and inherits its whole environment: the SDK merges
# ``ClaudeAgentOptions.env`` *over* ``os.environ`` instead of replacing it, so
# an allowlist handed to the SDK removes nothing. The agent has a Bash tool,
# which puts every variable one ``env`` away from a prompt injection — and with
# the service token in hand the agent could call this API as any user.
#
# So the API-internal secrets are read *once*, taken out of ``os.environ`` and
# kept only in this module. The agent, its Bash tool and the V1 scripts it runs
# never see them. Everything the agent legitimately needs (Foundry / Azure /
# OpenAI provider variables for ``generate_schema.py``) is left untouched.
#
# Known limit: a same-UID process can still read this process's *initial*
# environment through ``/proc/<pid>/environ``. Only running the agent in its
# own pod (or restricting its Bash tool) closes that. This is defence in depth,
# not isolation.

#: The keys the database's user content is encrypted with (data_crypto).
DATA_KEYS_ENV = "WIZARD_DATA_KEYS"

#: The key of the upload content check's service (services/content_safety).
CONTENT_SAFETY_KEY_ENV = "WIZARD_CONTENT_SAFETY_KEY"

#: The web app's key for owner ids (owner_id), here for the check of users'
#: tokens (user_token) and the operator commands.
OWNER_KEY_ENVS = ("WIZARD_PSEUDONYM_KEY", "NEXT_SERVER_ACTIONS_ENCRYPTION_KEY")

HISTORY_HEADERS_ENV = "WIZARD_HISTORY_HEADERS"

API_SECRET_ENV = (
    HISTORY_HEADERS_ENV,
    "WIZARD_API_TOKEN",
    "WIZARD_DATABASE_URL",
    DATA_KEYS_ENV,
    CONTENT_SAFETY_KEY_ENV,
    *OWNER_KEY_ENVS,
)

_consumed: dict[str, str] = {}


def _consume_secret(name: str) -> str | None:
    """Return ``name``'s value, removing it from ``os.environ`` on first read.

    Later reads return the cached value. If the variable is set again after
    that (tests, reconfiguration) the new value is consumed the same way.
    """
    if name in os.environ:
        _consumed[name] = os.environ.pop(name)
    return _consumed.get(name)


def consume_api_secrets() -> None:
    """Take every API-internal secret out of the environment. Idempotent.

    Runs at import so the guarantee does not depend on which getter happens
    to be called before the first agent is spawned.
    """
    for name in API_SECRET_ENV:
        _consume_secret(name)


def forget_consumed_secret(name: str) -> None:
    """Drop the cached value so the next read starts from the environment.

    Exists for the test suite, which toggles secrets per test via monkeypatch;
    production never calls it.
    """
    _consumed.pop(name, None)


consume_api_secrets()


def get_data_keys_raw() -> str | None:
    """``WIZARD_DATA_KEYS`` as set; data_crypto parses it."""
    return _consume_secret(DATA_KEYS_ENV)


def get_owner_key() -> str | None:
    """The web app's key for owner ids, or None where this process has none."""
    for name in OWNER_KEY_ENVS:
        value = (_consume_secret(name) or "").strip()
        if value:
            return value
    return None


def get_content_safety_key() -> str:
    """The content check service's key; read when a file is sent."""
    return (_consume_secret(CONTENT_SAFETY_KEY_ENV) or "").strip()


def history_authorization() -> str | None:
    """The ``Authorization`` header for the history service (``services/session_history``).

    ``WIZARD_HISTORY_HEADERS`` is written as the OTLP header variables are, which is
    what the monitoring stack's key script prints: ``Authorization=Basic%20<value>``.
    """
    name, _, value = (_consume_secret(HISTORY_HEADERS_ENV) or "").strip().partition("=")
    return unquote(value).strip() or None if name.strip().lower() == "authorization" else None


def get_database_url() -> str:
    url = _consume_secret("WIZARD_DATABASE_URL")
    if url is not None:
        return url
    return "postgresql+psycopg://wizard:wizard@localhost:5432/wizard"


def get_service_token() -> str | None:
    """Shared secret the web app must present on every call (#132).

    Unset means service auth is OFF, so local dev, the docker stack and the
    test suite keep working untouched. `main.py` logs a loud warning in that
    case — a deployed environment is expected to set it. Read at call time,
    not import time, so tests can toggle it via monkeypatch. Each read consumes
    the variable from the environment (see above), so the wizard agent never
    inherits it.
    """
    token = (_consume_secret("WIZARD_API_TOKEN") or "").strip()
    return token or None


def service_auth_enabled() -> bool:
    return get_service_token() is not None


def user_header_required() -> bool:
    """When set, every call must name the user it acts for (X-Wizard-User-Id).

    Off by default: the sandbox Job's init container and the stack E2E helpers
    still call the API with the service token alone. Ownership is enforced
    whenever the header IS present regardless of this flag.
    """
    return os.getenv("WIZARD_REQUIRE_USER_HEADER", "").strip() == "1"


def trace_text_enabled() -> bool:
    """When set, a chat turn's message and reply text go on its spans (WP5).

    Off by default, so an environment stores text only once it is switched on.
    The session has the last word: its user must have allowed storing under a
    notice that names the text (``session_state.text_may_be_stored``).
    """
    # The deployment's alone, set once by whoever installs the wizard: no admin
    # setting changes it either way (an admin can read the monitoring stack).
    return os.getenv("WIZARD_AIOPS_RECORD_TEXT", "").strip() == "1"


def trace_thinking_enabled() -> bool:
    """When set, the agent's reasoning, as a rule its summary, goes on spans of their own (WP5).

    The agent of a session that records them is then started so that its model
    returns them. Off by default, and on only beside ``trace_text_enabled``. The
    session has the last word here too:
    its user must have allowed storing under the notice that names the reasoning
    (``session_state.thinking_may_be_stored``).
    """
    return trace_text_enabled() and os.getenv("WIZARD_AIOPS_RECORD_THINKING", "").strip() == "1"


def trace_file_content_enabled() -> bool:
    """When set, the text of the session's files goes on their spans too (WP5).

    The files are the approved blueprint, the test files, a test run's log and
    output files, the package's files and a reviewer's decisions
    (``services/aiops_files``). Off by default, and on only beside
    ``trace_text_enabled``. The session has the last word here too: its user must
    have allowed storing under a notice that names the files
    (``session_state.files_may_be_stored``). Without it a file's span carries its
    kind, size and hash, never its text.
    """
    return trace_text_enabled() and os.getenv("WIZARD_AIOPS_RECORD_FILE_CONTENT", "").strip() == "1"


#: What an admin changed in the interface, by setting name, as last read from the
#: database (services/org_settings.py). The functions below read it over their
#: environment variable, which stays the default and the upper bound.
_overrides: dict[str, Any] = {}


def set_overrides(values: dict[str, Any]) -> None:
    global _overrides
    _overrides = dict(values)


#: Set while the environment's own values are asked for. A context variable, so
#: a request on another thread keeps the admin's settings meanwhile.
_environment_only: ContextVar[bool] = ContextVar("environment_only", default=False)


@contextmanager
def environment_only() -> Iterator[None]:
    token = _environment_only.set(True)
    try:
        yield
    finally:
        _environment_only.reset(token)


def override(name: str) -> Any:
    """The admin's value of a setting, or None when the environment's holds."""
    return None if _environment_only.get() else _overrides.get(name)


def _lower(name: str, bound: Any) -> Any:
    """The admin's value where it is below ``bound``, else ``bound``; None is no limit."""
    value = override(name)
    if value is None:
        return bound
    return value if bound is None else min(value, bound)


def _int_env(name: str, default: int) -> int:
    try:
        value = int(os.getenv(name, "").strip() or default)
    except ValueError:
        return default
    return value if value > 0 else default


def max_chat_message_chars() -> int:
    """The longest chat message accepted, in characters (cost and memory bound)."""
    return _int_env("WIZARD_MAX_CHAT_MESSAGE_CHARS", 20_000)


def max_live_agents() -> int:
    """How many agent processes may run at once in this API process."""
    return _int_env("WIZARD_MAX_LIVE_AGENTS", 20)


def max_live_agents_per_user() -> int:
    """How many of those agent processes one user may hold at once.

    Without it one user opening sessions in several tabs could take every slot
    of ``WIZARD_MAX_LIVE_AGENTS``. Named like ``WIZARD_MAX_ACTIVE_RUNS_PER_USER``.
    """
    return _lower("live_agents_per_user", _int_env("WIZARD_MAX_LIVE_AGENTS_PER_USER", 2))


def max_chat_turns_per_minute() -> int:
    """Chat messages one user may send per minute; 0 (the default) means no limit.

    Counted in this API process, so with several replicas each counts its own.
    """
    try:
        value = int(os.getenv("WIZARD_MAX_CHAT_TURNS_PER_MINUTE", "").strip() or 0)
    except ValueError:
        value = 0
    return _lower("chat_turns_per_minute", max(value, 0) or None) or 0


def max_ratings_per_minute() -> int:
    """Test run ratings one user may give per minute (default 10); 0 turns the limit off.

    A person rates a result after reading it, so a few a minute is plenty; the limit
    keeps a script from filling the sessions' rating lists and the AIOps traces.
    Counted in this API process, so with several replicas each counts its own.
    """
    raw = os.getenv("WIZARD_MAX_RATINGS_PER_MINUTE", "").strip()
    try:
        value = int(raw) if raw else 10
    except ValueError:
        value = 10
    return max(value, 0)


def agent_bridge_socket() -> str | None:
    """The agent container's socket, when the agent runs there (agent_bridge.py)."""
    return os.getenv("WIZARD_AGENT_BRIDGE_SOCKET", "").strip() or None


def agent_has_own_pod() -> bool:
    """Whether each session's agent runs in a pod of its own (agent_pod.py)."""
    return agent_pod.image() is not None


def agent_outside_api() -> bool:
    """Whether the agent runs outside this container, reached with wizard-agent-cli."""
    return agent_has_own_pod() or agent_bridge_socket() is not None


def agent_max_turns() -> int:
    """Model calls the agent may make for one query before it stops.

    A chat message is one query, plus up to two quiet "Please continue." nudges
    when the reply comes back empty, so one message stays under three times this.
    """
    return _int_env("WIZARD_AGENT_MAX_TURNS", 100)


def agent_max_budget_usd() -> float | None:
    """Estimated USD one agent may spend from its start or resume; None means no limit.

    The agent SDK's ``max_budget_usd``. Its CLI counts the spend of the whole
    agent process, across messages, from its own price table, so this is not a
    limit per message and not a bill (README, "Agent and chat limits"). Unset,
    0, a negative, an unreadable or an infinite value is off, the default.
    """
    try:
        value = float(os.getenv("WIZARD_AGENT_MAX_BUDGET_USD", "").strip() or 0)
    except ValueError:
        value = 0.0
    return _lower("agent_budget_usd", value if 0 < value < math.inf else None)


def _usd_cap_env(name: str, default: float) -> float | None:
    """A spend cap in estimated USD. Unset is ``default``; ``0`` turns the cap off.

    A negative, unreadable or infinite value is the default, so a typo does not
    lift the cap.
    """
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    if value == 0:
        return None
    return value if 0 < value < math.inf else default


def usd_eur_rate() -> float | None:
    """Euros per US dollar for the cost on traces (``gaik.cost.eur``); None leaves it off.

    The agent SDK prices its queries in USD. ``WIZARD_USD_EUR_RATE`` is a fixed rate set
    per deployment and changed by hand, so a trace's euros never depend on a network
    call; each span also keeps the rate it used. Unset, unreadable, zero, negative or
    infinite leaves the traces in USD only.
    """
    raw = os.getenv("WIZARD_USD_EUR_RATE", "").strip()
    try:
        value = float(raw)
    except ValueError:
        return None
    return value if 0 < value < math.inf else None


def session_max_cost_usd() -> float | None:
    """Estimated USD one session may spend in all, across agent restarts; None is off.

    Counted from the agent's own cost estimate after each chat message and kept
    in the session (services/usage_caps.py). The default is about 5 euros.
    """
    return _lower("session_cap_usd", _usd_cap_env("WIZARD_SESSION_MAX_COST_USD", 5.4))


def user_max_cost_usd() -> float | None:
    """Estimated USD one user may spend in one period (``cap_reset``); None is off.

    Deleting a session does not give its spend back. The default is about 10 euros.
    """
    return _lower("user_cap_usd", _usd_cap_env("WIZARD_USER_MAX_COST_USD", 10.8))


def advanced_session_max_cost_usd() -> float | None:
    """``session_max_cost_usd`` for the Advanced tier. The default is about 20 euros.

    Never below what the other tiers have, and off where theirs is off.
    """
    return _advanced_cap(
        "advanced_session_cap_usd",
        "WIZARD_ADVANCED_SESSION_MAX_COST_USD",
        21.6,
        _usd_cap_env("WIZARD_SESSION_MAX_COST_USD", 5.4),
    )


def advanced_user_max_cost_usd() -> float | None:
    """``user_max_cost_usd`` for the Advanced tier. The default is about 50 euros."""
    return _advanced_cap(
        "advanced_user_cap_usd",
        "WIZARD_ADVANCED_USER_MAX_COST_USD",
        54.0,
        _usd_cap_env("WIZARD_USER_MAX_COST_USD", 10.8),
    )


def _advanced_cap(setting: str, env: str, default: float, basic: float | None) -> float | None:
    if basic is None:
        return _lower(setting, None)
    own = _usd_cap_env(env, default)
    return _lower(setting, None if own is None else max(own, basic))


def deployment_max_cost_usd() -> float | None:
    """Estimated USD the whole deployment may spend in one calendar month (UTC); None is off.

    Below the model provider's own monthly cap, which stays the hard limit: this
    one is the API's estimate, not the bill.
    """
    return _lower("deployment_cap_usd", _usd_cap_env("WIZARD_DEPLOYMENT_MAX_COST_USD", 2000.0))


def max_sessions_per_user() -> int | None:
    """Sessions one user may have in progress at a time; None (``0``) means no limit.

    A session with all four gates approved is done and holds no place; a removed one
    gives its place back. A negative or unreadable value is the default, 3.
    """
    raw = os.getenv("WIZARD_MAX_SESSIONS_PER_USER", "").strip()
    try:
        value = int(raw or 3)
    except ValueError:
        value = 3
    if value < 0:
        value = 3
    return _lower("sessions_per_user", value or None)


def cost_warn_ratio() -> float:
    """The share of a session's or user's cap after which the chat says so once.

    Between 0 and 1, both left out; anything else is the default, 0.8.
    """
    try:
        value = float(override("cost_warn_ratio") or os.getenv("WIZARD_COST_WARN_RATIO") or 0.8)
    except ValueError:
        return 0.8
    return value if 0 < value < 1 else 0.8


def agent_fallback_model() -> str | None:
    """The model the agent switches to when its own fails or is unavailable; None is off."""
    value = override("fallback_model")
    if value is not None:
        # "" is the admin's "none".
        return value or None
    return os.getenv("WIZARD_AGENT_FALLBACK_MODEL", "").strip() or None


#: The reasoning levels the agent SDK's ``effort`` option takes.
AGENT_EFFORTS = ("low", "medium", "high", "xhigh", "max")


#: The mistyped values already warned of, so each is logged once.
_warned_efforts: set[str] = set()


def agent_effort() -> str | None:
    """How hard the agent reasons (the agent SDK's ``effort``); None leaves the model's default.

    ``WIZARD_AGENT_EFFORT`` is one of ``AGENT_EFFORTS``. Anything else is None, so a
    mistyped value changes nothing instead of failing every session; it is warned
    of once, as sessions would otherwise be labelled ``default`` without a word.
    """
    chosen = override("agent_effort")
    if chosen is not None:
        return chosen or None
    effort = os.getenv("WIZARD_AGENT_EFFORT", "").strip().lower()
    if effort in AGENT_EFFORTS:
        return effort
    if effort and effort not in _warned_efforts:
        _warned_efforts.add(effort)
        logging.getLogger(__name__).warning(
            "WIZARD_AGENT_EFFORT is not one of %s; it is ignored", ", ".join(AGENT_EFFORTS)
        )
    return None


def max_metered_calls_per_turn() -> int:
    """Metered tool calls the agent may make for one chat message.

    Metered are the calls that reach a model or the web other than the agent's
    own model calls, which ``WIZARD_AGENT_MAX_TURNS`` counts: a wizard script
    that calls a model, web search and fetch, and the tools of an MCP server
    other than the wizard's own (``agent_tool_guard``). A cap like
    ``WIZARD_AGENT_MAX_TURNS``: 0, a negative or an unreadable value is the default.
    """
    return _int_env("WIZARD_MAX_METERED_CALLS_PER_TURN", 10)


def max_metered_calls_per_user_per_hour() -> int:
    """Metered tool calls one user's agents may make in a sliding hour; 0 means no limit.

    Counted across all of the user's sessions, in this API process, like
    ``WIZARD_MAX_CHAT_TURNS_PER_MINUTE``. A negative or unreadable value is the
    default, so a typo does not lift the limit.
    """
    try:
        value = int(os.getenv("WIZARD_MAX_METERED_CALLS_PER_USER_PER_HOUR", "").strip() or 60)
    except ValueError:
        value = 60
    if value < 0:
        value = 60
    return _lower("metered_calls_per_hour", value or None) or 0


def turn_timeout_seconds() -> int:
    """How long one chat turn may take before it is ended.

    A turn runs as its own task, so nothing the user does ends one that hangs
    (a reload used to). Generating a package takes minutes, so the limit is
    generous: it is for a turn that will never finish, not a slow one.
    """
    return _int_env("WIZARD_TURN_TIMEOUT_SECONDS", 45 * 60)


def get_session_output_root() -> Path:
    return Path(os.getenv("WIZARD_SESSION_OUTPUT_ROOT", "/tmp/wizard-sessions"))


def build_session_output_dir(user_id: str, session_id: UUID) -> str:
    """Per-session artefact path (S1-5 convention stub)."""
    safe_user = user_id.replace("/", "_")
    return str(get_session_output_root() / safe_user / str(session_id))


#: Who approves a gate (services/gate_approval.py): the session's maker, a second
#: person at every gate, or a second person at the PoC's gate (Gate 3) alone.
GATE_APPROVAL_MODES = ("self", "second", "poc")


def gate_approval() -> str:
    """``WIZARD_GATE_APPROVAL``; unset is ``self``, as before approvers.

    A value it does not know asks for a second person: a typo must not let
    makers approve their own gates where the deployment meant otherwise.
    """
    value = override("gate_approval")
    if value is None:
        value = os.getenv("WIZARD_GATE_APPROVAL", "").strip().lower() or "self"
    return value if value in GATE_APPROVAL_MODES else "second"


#: How often the users' spend starts again from zero (services/usage_caps.py).
CAP_RESETS = ("weekly", "monthly", "quarterly", "never")
#: Monday is 1. A month's day stops at 28, which every month has.
CAP_RESET_WEEKDAYS = tuple(str(day) for day in range(1, 8))
CAP_RESET_DAYS = tuple(str(day) for day in range(1, 29))


def _one_of(name: str, env: str, choices: tuple[str, ...], default: str) -> str:
    value = override(name)
    if value is None:
        value = os.getenv(env, "").strip().lower()
    return value if value in choices else default


def cap_reset() -> str:
    """``WIZARD_CAP_RESET``: how often users' caps start again; unset or unknown is monthly."""
    return _one_of("cap_reset", "WIZARD_CAP_RESET", CAP_RESETS, "monthly")


def cap_reset_weekday() -> str:
    """``WIZARD_CAP_RESET_WEEKDAY``: the day of a weekly reset, 1 (Monday, default) to 7."""
    return _one_of("cap_reset_weekday", "WIZARD_CAP_RESET_WEEKDAY", CAP_RESET_WEEKDAYS, "1")


def cap_reset_day() -> str:
    """``WIZARD_CAP_RESET_DAY``: the day of the month of a monthly or quarterly reset, 1 to 28.

    A quarter starts again on that day of January, April, July and October.
    """
    return _one_of("cap_reset_day", "WIZARD_CAP_RESET_DAY", CAP_RESET_DAYS, "1")


def own_keys_allowed() -> bool:
    """Whether the tiers in ``OWN_KEY_TIERS`` may use an own API key (``WIZARD_OWN_KEYS=0``: no)."""
    allowed = os.getenv("WIZARD_OWN_KEYS", "").strip() != "0"
    return allowed and override("own_keys") is not False


def web_search_allowed() -> bool:
    """Whether the Advanced tier's agent may search the web (``WIZARD_WEB_SEARCH=1``: may).

    Off unless the deployment turns it on: a search query leaves for the model
    provider's search service. An admin can then turn it off again.
    """
    allowed = os.getenv("WIZARD_WEB_SEARCH", "").strip() == "1"
    return allowed and override("web_search") is not False


TIERS = ("advanced", "normal", "lite")
#: The tiers whose users may run the agent on an API key of their own.
OWN_KEY_TIERS = ("advanced", "normal")


def default_tier() -> str:
    """The tier of a user the admin has given none (``WIZARD_DEFAULT_TIER``); ``normal``."""
    value = os.getenv("WIZARD_DEFAULT_TIER", "").strip().lower()
    return value if value in TIERS else "normal"


def env_list(name: str) -> list[str]:
    """A comma-separated variable, in order and without repeats."""
    return list(dict.fromkeys(v.strip() for v in os.getenv(name, "").split(",") if v.strip()))
