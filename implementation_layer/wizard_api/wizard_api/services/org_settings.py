"""The organisation's settings, which an admin changes in the interface.

Each setting has an environment variable. The variable is the deployment's
default, and for a limit also its upper bound: an admin can only lower it.
``WIZARD_LOCKED_SETTINGS`` (names separated by commas, or ``all``) keeps a
setting at its variable's value. What an admin changed is stored in
``wizard_settings`` and laid over the environment in ``config`` (``refresh``),
so everything that reads a limit there follows it.

The model provider's key is write only: it is stored encrypted, never given
out, and its value is in no log and no audit record.
"""

from __future__ import annotations

import logging
import math
import os
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import cast, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from wizard_api import agent_pod, config, data_crypto, telemetry, user_token
from wizard_api.models import OrgSetting
from wizard_api.services import content_safety, malware_scan, personal_data

logger = logging.getLogger(__name__)

#: How long what was read from the database is used before it is read again. A
#: change made through this process is in use at once.
TTL_SECONDS = 10.0
_read_at: float | None = None

PROVIDER_KEY = "provider_key"
#: Not a setting of its own: the name that locks the caps of single users.
USER_CAPS = "user_caps"
#: One reading at a time, so that a slow one cannot put back what an admin's
#: change has just replaced.
_refreshing = threading.Lock()
#: ``deployment`` is the model account of the environment's own variables.
PROVIDERS = ("deployment", "anthropic", "foundry")

MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@/\[\]-]{0,119}")
#: Becomes a host name (``<resource>.services.ai.azure.com``), so nothing that
#: could name another host.
_RESOURCE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?", re.IGNORECASE)
_KEY = re.compile(r"[\x21-\x7e]{20,400}")
MAX_MODELS = 20


class SettingError(ValueError):
    """A value an admin gave is refused. ``code`` is for the page, ``name`` the setting."""

    def __init__(self, name: str, code: str, message: str, bound: Any = None):
        self.name = name
        self.code = code
        self.bound = bound
        super().__init__(message)


@dataclass(frozen=True)
class Setting:
    name: str
    env: str
    #: The value without an admin's change.
    default: Callable[[], Any]
    #: choice | model | models | usd | count | ratio | flag | text
    kind: str
    choices: tuple[str, ...] = ()
    #: The default is also the most an admin may set (None: no limit).
    bounded: bool = False


def _without_overrides(read: Callable[[], Any]) -> Callable[[], Any]:
    """``read`` as the environment alone has it."""

    def value() -> Any:
        with config.environment_only():
            return read()

    return value


def _env_model() -> str:
    from wizard_api.services import agent_service

    return agent_service._model()


def _env_allowed() -> list[str]:
    listed = config.env_list("WIZARD_ALLOWED_MODELS")
    return list(dict.fromkeys([_env_model(), *listed]))


def _env_normal() -> list[str]:
    listed = [m for m in config.env_list("WIZARD_NORMAL_MODELS") if m in _env_allowed()]
    return listed or [_env_model()]


def _env_effort_models() -> list[str]:
    if os.getenv("WIZARD_EFFORT_MODELS") is not None:
        return config.env_list("WIZARD_EFFORT_MODELS")
    # The Haiku models were made without a reasoning level; a deployment whose
    # model has one says so with the variable or the setting.
    return [m for m in _env_allowed() if "haiku" not in m.lower()]


def _input_mb() -> int:
    from wizard_api.services import case_service

    return case_service.max_session_input_bytes() // (1024 * 1024)


def _setting(name, env, read, kind, **kwargs) -> Setting:
    return Setting(name, env, _without_overrides(read), kind, **kwargs)


SETTINGS: dict[str, Setting] = {
    s.name: s
    for s in (
        _setting(
            "gate_approval",
            "WIZARD_GATE_APPROVAL",
            config.gate_approval,
            "choice",
            choices=config.GATE_APPROVAL_MODES,
        ),
        _setting(
            "provider", "WIZARD_MODEL_PROVIDER", lambda: "deployment", "choice", choices=PROVIDERS
        ),
        _setting("provider_resource", "ANTHROPIC_FOUNDRY_RESOURCE", lambda: "", "text"),
        _setting("allowed_models", "WIZARD_ALLOWED_MODELS", _env_allowed, "models"),
        _setting("normal_models", "WIZARD_NORMAL_MODELS", _env_normal, "models"),
        _setting("effort_models", "WIZARD_EFFORT_MODELS", _env_effort_models, "models"),
        _setting("default_model", "ANTHROPIC_MODEL", _env_model, "model"),
        _setting(
            "fallback_model",
            "WIZARD_AGENT_FALLBACK_MODEL",
            lambda: config.agent_fallback_model() or "",
            "model",
        ),
        _setting(
            "agent_effort",
            "WIZARD_AGENT_EFFORT",
            lambda: config.agent_effort() or "",
            "choice",
            choices=("", *config.AGENT_EFFORTS),
        ),
        _setting("own_keys", "WIZARD_OWN_KEYS", config.own_keys_allowed, "flag", bounded=True),
        _setting(
            "web_search", "WIZARD_WEB_SEARCH", config.web_search_allowed, "flag", bounded=True
        ),
        # On where the installation names the check's service; an admin can turn it off.
        _setting(
            "content_check", "WIZARD_CONTENT_SAFETY", content_safety.enabled, "flag", bounded=True
        ),
        _setting(
            "personal_data_check",
            "WIZARD_PERSONAL_DATA_CHECK",
            personal_data.enabled,
            "flag",
            bounded=True,
        ),
        _setting(
            "deployment_cap_usd",
            "WIZARD_DEPLOYMENT_MAX_COST_USD",
            config.deployment_max_cost_usd,
            "usd",
            bounded=True,
        ),
        _setting(
            "user_cap_usd",
            "WIZARD_USER_MAX_COST_USD",
            config.user_max_cost_usd,
            "usd",
            bounded=True,
        ),
        _setting(
            "session_cap_usd",
            "WIZARD_SESSION_MAX_COST_USD",
            config.session_max_cost_usd,
            "usd",
            bounded=True,
        ),
        _setting(
            "advanced_user_cap_usd",
            "WIZARD_ADVANCED_USER_MAX_COST_USD",
            config.advanced_user_max_cost_usd,
            "usd",
            bounded=True,
        ),
        _setting(
            "advanced_session_cap_usd",
            "WIZARD_ADVANCED_SESSION_MAX_COST_USD",
            config.advanced_session_max_cost_usd,
            "usd",
            bounded=True,
        ),
        _setting(
            "cap_reset",
            "WIZARD_CAP_RESET",
            config.cap_reset,
            "choice",
            choices=config.CAP_RESETS,
        ),
        _setting(
            "cap_reset_weekday",
            "WIZARD_CAP_RESET_WEEKDAY",
            config.cap_reset_weekday,
            "choice",
            choices=config.CAP_RESET_WEEKDAYS,
        ),
        _setting(
            "cap_reset_day",
            "WIZARD_CAP_RESET_DAY",
            config.cap_reset_day,
            "choice",
            choices=config.CAP_RESET_DAYS,
        ),
        _setting(
            "agent_budget_usd",
            "WIZARD_AGENT_MAX_BUDGET_USD",
            config.agent_max_budget_usd,
            "usd",
            bounded=True,
        ),
        _setting("cost_warn_ratio", "WIZARD_COST_WARN_RATIO", config.cost_warn_ratio, "ratio"),
        _setting(
            "chat_turns_per_minute",
            "WIZARD_MAX_CHAT_TURNS_PER_MINUTE",
            lambda: config.max_chat_turns_per_minute() or None,
            "count",
            bounded=True,
        ),
        _setting(
            "metered_calls_per_hour",
            "WIZARD_MAX_METERED_CALLS_PER_USER_PER_HOUR",
            lambda: config.max_metered_calls_per_user_per_hour() or None,
            "count",
            bounded=True,
        ),
        _setting(
            "sessions_per_user",
            "WIZARD_MAX_SESSIONS_PER_USER",
            config.max_sessions_per_user,
            "count",
            bounded=True,
        ),
        _setting(
            "live_agents_per_user",
            "WIZARD_MAX_LIVE_AGENTS_PER_USER",
            config.max_live_agents_per_user,
            "count",
            bounded=True,
        ),
        _setting(
            "session_input_mb", "WIZARD_MAX_SESSION_INPUT_MB", _input_mb, "count", bounded=True
        ),
    )
}


def locked(name: str) -> bool:
    names = config.env_list("WIZARD_LOCKED_SETTINGS")
    if "all" in names or name in names:
        return True
    # The provider is one choice: its key and resource are locked with it. So is
    # the reset: its day decides when the users' spend starts again.
    part_of = {
        "provider_resource": "provider",
        PROVIDER_KEY: "provider",
        "cap_reset_weekday": "cap_reset",
        "cap_reset_day": "cap_reset",
    }
    return part_of.get(name) in names


def refresh(db: Session, *, force: bool = False) -> None:
    """Lay the stored settings over the environment, reading them at most every ``TTL_SECONDS``."""

    def fresh() -> bool:
        return not force and _read_at is not None and time.monotonic() - _read_at < TTL_SECONDS

    if fresh():
        return
    with _refreshing:
        if not fresh():
            _read(db)


def _read(db: Session) -> None:
    global _read_at
    # Not the key: it is opened only when an agent starts on it.
    rows = db.execute(select(OrgSetting.name, OrgSetting.value)).all()
    config.set_overrides(
        {
            name: value
            for name, value in rows
            if name in SETTINGS and value is not None and not locked(name)
        }
    )
    _read_at = time.monotonic()


def forget() -> None:
    """Drop what was read, so that the next ``refresh`` reads the database (tests)."""
    global _read_at
    _read_at = None
    config.set_overrides({})


def value_of(name: str) -> Any:
    """A setting's value in force; a limit never above its variable's."""
    setting = SETTINGS[name]
    default = setting.default()
    chosen = config.override(name)
    if chosen is None:
        return default
    if setting.bounded:
        if setting.kind == "flag":
            return bool(chosen) and bool(default)
        return chosen if default is None else min(chosen, default)
    return chosen


# --- the models ----------------------------------------------------------------


def _within_bound(models: list[str]) -> list[str]:
    """Those the deployment's list allows now; it may have been cut since they were chosen."""
    bound = config.env_list("WIZARD_ALLOWED_MODELS")
    return [m for m in models if m in {_env_model(), *bound}] if bound else models


def default_model() -> str:
    return next(iter(_within_bound([value_of("default_model")])), _env_model())


def allowed_models() -> list[str]:
    """The models an Advanced user may choose; the default is always one of them."""
    return list(dict.fromkeys([default_model(), *_within_bound(value_of("allowed_models"))]))


def normal_models() -> list[str]:
    allowed = allowed_models()
    return [m for m in value_of("normal_models") if m in allowed] or [default_model()]


def takes_effort(model: str) -> bool:
    return model in value_of("effort_models")


def gets_default_effort(model: str) -> bool:
    """Whether the organisation's reasoning level is sent with ``model``.

    The environment's own model gets the environment's level whatever its name,
    as before the models could be chosen, until an admin says which models take one.
    """
    if takes_effort(model):
        return True
    return model == _env_model() and config.override("effort_models") is None


@dataclass(frozen=True)
class Provider:
    """The model account an admin chose instead of the environment's."""

    kind: str
    key: str = field(repr=False)
    resource: str = ""


class ProviderKeyError(RuntimeError):
    """An admin chose a provider whose stored key is missing or cannot be opened."""


def provider(db: Session) -> Provider | None:
    """The admin's model account, or None for the environment's own.

    A chosen account without a usable key is an error, never a quiet return to
    the environment's account: the admin decided where the messages go.
    """
    kind = value_of("provider")
    if kind == "deployment":
        return None
    try:
        row = db.execute(
            select(OrgSetting.secret, OrgSetting.value).where(OrgSetting.name == PROVIDER_KEY)
        ).first()
    except data_crypto.DataKeyError as exc:
        raise ProviderKeyError("the model provider's key cannot be opened") from exc
    resource = value_of("provider_resource")
    # A key saved for another provider is not sent to this one.
    key = row.secret if row is not None and row.value == kind else None
    if not key or (kind == "foundry" and not resource):
        raise ProviderKeyError("the model provider is not set up")
    return Provider(kind, key, resource)


# --- an admin's change -----------------------------------------------------------


def _models(name: str, value: Any) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(m, str) for m in value):
        raise SettingError(name, "invalid", f"{name} must be a list of model names")
    models = list(dict.fromkeys(m.strip() for m in value if m.strip()))
    if len(models) > MAX_MODELS or not all(MODEL_ID.fullmatch(m) for m in models):
        raise SettingError(name, "model_name", f"{name} has a name that is not a model's")
    return models


def _clean(setting: Setting, value: Any) -> Any:
    """``value`` as it is stored, or SettingError."""
    name, kind = setting.name, setting.kind
    if kind == "choice":
        if value not in setting.choices:
            raise SettingError(name, "invalid", f"{name} is not one of its choices")
        return value
    if kind == "flag":
        if not isinstance(value, bool):
            raise SettingError(name, "invalid", f"{name} must be true or false")
        if value and not setting.default():
            raise SettingError(name, "above_bound", f"{name} is off in this deployment", False)
        return value
    if kind == "models":
        return _models(name, value)
    if kind == "model":
        if value == "" and name == "fallback_model":
            return ""
        if not isinstance(value, str) or not MODEL_ID.fullmatch(value.strip()):
            raise SettingError(name, "model_name", f"{name} is not a model's name")
        return value.strip()
    if kind == "text":
        if not isinstance(value, str) or not (value == "" or _RESOURCE.fullmatch(value.strip())):
            raise SettingError(name, "invalid", f"{name} is not a resource's name")
        return value.strip()
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise SettingError(name, "number", f"{name} must be a number")
    if kind == "ratio":
        if not 0 < value < 1:
            raise SettingError(name, "number", f"{name} must be between 0 and 1")
        return float(value)
    if value <= 0 or (kind == "count" and value != int(value)):
        # 0 would read as "no limit" in the environment's variables; here a
        # setting is reset instead, so nobody lifts a limit by mistake.
        raise SettingError(name, "number", f"{name} must be a number above 0")
    bound = setting.default()
    if bound is not None and value > bound:
        raise SettingError(name, "above_bound", f"{name} can be at most {bound:g}", bound)
    return int(value) if kind == "count" else float(value)


MODEL_SETTINGS = {
    "allowed_models",
    "normal_models",
    "effort_models",
    "default_model",
    "fallback_model",
}


def _check_models(values: dict[str, Any]) -> None:
    """The model settings as they would be after the change must fit each other."""

    def after(name: str) -> Any:
        value = values.get(name, config.override(name))
        return SETTINGS[name].default() if value is None else value

    if not MODEL_SETTINGS & set(values):
        return
    allowed = after("allowed_models")
    bound = config.env_list("WIZARD_ALLOWED_MODELS")
    if bound and (extra := [m for m in allowed if m not in {_env_model(), *bound}]):
        raise SettingError(
            "allowed_models", "above_bound", f"not allowed in this deployment: {', '.join(extra)}"
        )
    for name in ("default_model", "fallback_model"):
        model = after(name)
        if not model or model in allowed or not {name, "allowed_models"} & set(values):
            continue
        if name == "fallback_model" and not values.get(name) and not config.override(name):
            continue  # the deployment's own fallback need not be one that users choose
        raise SettingError(
            "allowed_models", "model_in_use", f"{model} is the {name.replace('_', ' ')}"
        )
    for name in ("normal_models", "effort_models"):
        if values.get(name) and (extra := [m for m in values[name] if m not in allowed]):
            raise SettingError(name, "not_allowed", f"not allowed: {', '.join(extra)}")


def change(db: Session, values: dict[str, Any], admin: str | None) -> list[str]:
    """Store ``values`` (None puts a setting back to its variable) and take them into use.

    All or nothing. Returns the names that changed. Raises SettingError.
    """
    refresh(db, force=True)
    cleaned: dict[str, Any] = {}
    for name, value in values.items():
        setting = SETTINGS.get(name)
        if setting is None:
            raise SettingError(name, "unknown", "there is no such setting")
        if locked(name):
            raise SettingError(name, "locked", f"{name} is locked by the deployment")
        cleaned[name] = None if value is None else _clean(setting, value)
    _check_models(cleaned)
    changed = [n for n, v in cleaned.items() if v != config.override(n)]
    if "provider_resource" in changed and value_of("provider_resource"):
        # The key was given for the resource of before; another one gets its own.
        db.query(OrgSetting).filter(
            OrgSetting.name == PROVIDER_KEY, OrgSetting.value == cast("foundry", JSONB)
        ).delete(synchronize_session=False)
    for name in changed:
        row = db.get(OrgSetting, name)
        if cleaned[name] is None:
            if row is not None:
                db.delete(row)
            continue
        if row is None:
            row = OrgSetting(name=name)
            db.add(row)
        row.value = cleaned[name]
        row.updated_by = admin
    db.commit()
    refresh(db, force=True)
    return changed


def set_provider_key(
    db: Session, key: str | None, admin: str | None, kind: str | None = None
) -> None:
    """Store the key of the provider ``kind`` encrypted, or remove it with None."""
    if locked(PROVIDER_KEY):
        raise SettingError(PROVIDER_KEY, "locked", "the provider is locked by the deployment")
    if key is not None:
        if not _KEY.fullmatch(key):
            raise SettingError(PROVIDER_KEY, "invalid", "that is not an API key")
        if not data_crypto.secrets_can_be_stored():
            raise SettingError(
                PROVIDER_KEY, "no_data_key", "keys cannot be stored: the deployment has no data key"
            )
    # Without reading the stored value, which a lost data key could make unreadable.
    db.query(OrgSetting).filter(OrgSetting.name == PROVIDER_KEY).delete()
    if key is not None:
        db.add(OrgSetting(name=PROVIDER_KEY, value=kind, secret=key, updated_by=admin))
    db.commit()


def provider_key_for(db: Session) -> str | None:
    """The provider a key is stored for, or None."""
    return db.execute(
        select(OrgSetting.value).where(OrgSetting.name == PROVIDER_KEY)
    ).scalar_one_or_none()


def security_state() -> dict[str, Any]:
    """The protections the installation has set, for the admin to see and not to change.

    What is configured: whether the platform enforces its network rules is seen
    only from outside (deploy/SECURITY-SETUP.md, "Check the result").
    """
    if config.agent_has_own_pod():
        agent = "pod"
        network = "listed" if os.getenv(agent_pod.PROXY_ENV, "").strip() else "public"
    else:
        # In the api's pod, so with the api's network rules.
        agent = "container" if config.agent_outside_api() else "api"
        network = "shared"
    return {
        "agent": agent,
        "agent_network": network,
        "malware_scan": malware_scan.enabled(),
        "content_check": content_safety.enabled(),
        "data_encrypted": data_crypto.data_keys() is not None and not data_crypto.plain_writes(),
        "user_token": user_token.enabled(),
        "test_runs": _test_runs(),
        "monitoring": telemetry.enabled(),
        "monitoring_text": telemetry.enabled() and config.trace_text_enabled(),
    }


def _test_runs() -> str:
    """Whether PoC test runs have a sandbox set, and whose model key they use."""
    from wizard_api.services import sandbox_runner

    if not (
        sandbox_runner.kubernetes_available()
        and sandbox_runner.sandbox_namespace()
        and sandbox_runner.runner_image()
    ):
        return "off"
    return "shared_key" if sandbox_runner.runs_use_shared_key() else "own_key"


def view(db: Session) -> dict[str, Any]:
    """Every setting for the admin's page: its value, default, bound and whether it is locked."""
    refresh(db, force=True)
    settings = []
    for setting in SETTINGS.values():
        default = setting.default()
        settings.append(
            {
                "name": setting.name,
                "env": setting.env,
                "kind": setting.kind,
                "choices": list(setting.choices),
                "value": value_of(setting.name),
                "default": default,
                "bound": default if setting.bounded else None,
                "changed": config.override(setting.name) is not None,
                "locked": locked(setting.name),
            }
        )
    return {
        "settings": settings,
        "provider_key_for": provider_key_for(db),
        "keys_can_be_stored": data_crypto.secrets_can_be_stored(),
        "security": security_state(),
    }
