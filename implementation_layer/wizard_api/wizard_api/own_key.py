"""A user's own model provider and API key, carried by a chat message.

The web app keeps the provider, key and model of a user who added one (sealed
in a cookie only its server can open) and sends them with each of their chat
messages. The session's agent then runs on the user's own account: the key goes
into the agent's environment and nowhere else, not the database, the log or a
trace, and the user's and the session's usage caps do not count the turn. The
deployment's cap still refuses it, as the wizard's own scripts bill the deployment.

Two harnesses run the agent. Claude Code (the Claude Agent SDK) runs on an
Anthropic key; OpenCode (``services/opencode_agent.py``) runs on a key of any
provider in ``PROVIDERS``, Anthropic included.

Headers: ``X-Wizard-Agent-Provider``, ``-Key``, ``-Model``, ``-Harness`` and, for
Azure OpenAI, ``-Resource``. ``X-Wizard-Anthropic-Key`` alone still means an
Anthropic key on Claude Code.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass

from fastapi import Header

from wizard_api.errors import api_error

OWN_KEY_HEADER = "X-Wizard-Anthropic-Key"
PROVIDER_HEADER = "X-Wizard-Agent-Provider"
KEY_HEADER = "X-Wizard-Agent-Key"
MODEL_HEADER = "X-Wizard-Agent-Model"
HARNESS_HEADER = "X-Wizard-Agent-Harness"
RESOURCE_HEADER = "X-Wizard-Agent-Resource"

CLAUDE_CODE = "claude-code"
OPENCODE = "opencode"
HARNESSES = frozenset({CLAUDE_CODE, OPENCODE})

#: The form of an Anthropic API key. The web app checks a key with its provider
#: before it keeps one; these only keep anything else out of the agent's
#: environment. No key may hold a quote or a backslash: OpenCode puts the key
#: into its JSON configuration by text substitution.
OWN_KEY_FORMAT = re.compile(r"sk-ant-[A-Za-z0-9_-]{20,250}")


@dataclass(frozen=True)
class Provider:
    """One provider a user's own key can be for, as OpenCode names it."""

    label: str
    key_format: re.Pattern[str]
    default_model: str


#: The providers a user can bring a key for. Their ids are OpenCode's (and
#: models.dev's; ``aitta`` is the wizard's own, at an address fixed in
#: ``opencode_agent.PROVIDER_ENDPOINTS``); the web app has the same table
#: (lib/providers.ts). A provider with a base URL of the user's choosing is left
#: out on purpose: the agent container would then send the key, and the
#: conversation, anywhere.
PROVIDERS: dict[str, Provider] = {
    "anthropic": Provider("Anthropic", OWN_KEY_FORMAT, "claude-haiku-5-5"),
    "openai": Provider("OpenAI", re.compile(r"sk-[A-Za-z0-9_-]{20,250}"), "gpt-6.2-sol"),
    "google": Provider("Google", re.compile(r"[A-Za-z0-9_-]{30,250}"), "gemini-4-hydrogen"),
    "azure": Provider("Azure OpenAI", re.compile(r"[A-Za-z0-9]{32,128}"), "gpt-6.2-sol"),
    "openrouter": Provider(
        "OpenRouter", re.compile(r"sk-or-[A-Za-z0-9_-]{20,250}"), "anthropic/claude-sonnet-5.5"
    ),
    "mistral": Provider("Mistral", re.compile(r"[A-Za-z0-9]{24,128}"), "mistral-large-4"),
    "groq": Provider("Groq", re.compile(r"gsk_[A-Za-z0-9]{20,250}"), "openai/gpt-oss-120b"),
    "xai": Provider("xAI", re.compile(r"xai-[A-Za-z0-9_-]{20,250}"), "grok-4.7"),
    "deepseek": Provider("DeepSeek", re.compile(r"sk-[A-Za-z0-9_-]{20,250}"), "deepseek-v4-pro"),
    # CSC's OpenAI-compatible endpoint on LUMI. Its token is a JWT (an RS256 one is
    # about 1700 characters), short enough for the web app's sealed cookie.
    "aitta": Provider(
        "CSC Aitta",
        re.compile(r"eyJ[A-Za-z0-9_-]{10,200}\.[A-Za-z0-9_-]{50,1600}\.[A-Za-z0-9_-]{40,700}"),
        "openai/gpt-oss-120b",
    ),
}

#: A model id as the providers write them ("gpt-6.2-sol", "openai/gpt-oss-120b",
#: "deepseek/deepseek-v4-pro:free"); an Azure deployment name too.
MODEL_FORMAT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}")
#: An Azure OpenAI resource name, the first label of <name>.openai.azure.com.
RESOURCE_FORMAT = re.compile(r"[a-z0-9][a-z0-9-]{1,62}")


@dataclass(frozen=True)
class OwnAccount:
    """The provider, key and model a message asks its agent to run on."""

    provider: str
    key: str
    model: str | None = None
    harness: str = CLAUDE_CODE
    resource: str | None = None

    @property
    def label(self) -> str:
        return PROVIDERS[self.provider].label

    @property
    def model_id(self) -> str:
        """The model to use: the one the user chose, else the provider's default."""
        return self.model or PROVIDERS[self.provider].default_model

    @property
    def on_opencode(self) -> bool:
        return self.harness == OPENCODE

    def __repr__(self) -> str:  # never the key, wherever the account is printed
        return (
            f"OwnAccount(provider={self.provider!r}, model={self.model!r}, "
            f"harness={self.harness!r}, resource={self.resource!r})"
        )

    __str__ = __repr__


def as_account(value: OwnAccount | str | None) -> OwnAccount | None:
    """An account from what a caller holds: a plain string is an Anthropic key on Claude Code."""
    if value is None or isinstance(value, OwnAccount):
        return value
    return OwnAccount("anthropic", value) if value else None


def _clean(value: str | None) -> str:
    return (value or "").strip()


def own_key(
    x_wizard_anthropic_key: str | None = Header(default=None, alias=OWN_KEY_HEADER),
    x_wizard_agent_provider: str | None = Header(default=None, alias=PROVIDER_HEADER),
    x_wizard_agent_key: str | None = Header(default=None, alias=KEY_HEADER),
    x_wizard_agent_model: str | None = Header(default=None, alias=MODEL_HEADER),
    x_wizard_agent_harness: str | None = Header(default=None, alias=HARNESS_HEADER),
    x_wizard_agent_resource: str | None = Header(default=None, alias=RESOURCE_HEADER),
) -> OwnAccount | None:
    """Route dependency: the user's own account, or None when the message has none."""
    provider = _clean(x_wizard_agent_provider).lower()
    if not provider:
        others = (x_wizard_agent_key, x_wizard_agent_model, x_wizard_agent_harness)
        if any(_clean(value) for value in (*others, x_wizard_agent_resource)):
            # An account without its provider is a client's mistake, not a message
            # for the deployment's own account to answer.
            raise api_error(400, "own_key_invalid", "The model provider is missing.")
        key = _clean(x_wizard_anthropic_key)
        if not key:
            return None
        if not OWN_KEY_FORMAT.fullmatch(key):
            raise api_error(400, "own_key_invalid", "That is not an Anthropic API key.")
        return OwnAccount("anthropic", key)
    entry = PROVIDERS.get(provider)
    if entry is None:
        raise api_error(400, "own_key_invalid", "That model provider is not supported.")
    key = _clean(x_wizard_agent_key) or (
        _clean(x_wizard_anthropic_key) if provider == "anthropic" else ""
    )
    if not entry.key_format.fullmatch(key):
        raise api_error(400, "own_key_invalid", f"That is not a {entry.label} API key.")
    model = _clean(x_wizard_agent_model) or None
    if model is not None and not MODEL_FORMAT.fullmatch(model):
        raise api_error(400, "own_key_invalid", "That is not a model name.")
    harness = _clean(x_wizard_agent_harness).lower() or (
        CLAUDE_CODE if provider == "anthropic" else OPENCODE
    )
    if harness not in HARNESSES or (harness == CLAUDE_CODE and provider != "anthropic"):
        raise api_error(400, "own_key_invalid", "That agent harness is not available.")
    resource = _clean(x_wizard_agent_resource).lower() or None
    if provider == "azure":
        if resource is None or not RESOURCE_FORMAT.fullmatch(resource):
            raise api_error(400, "own_key_invalid", "That is not an Azure OpenAI resource name.")
    else:
        resource = None
    return OwnAccount(provider, key, model, harness, resource)


def key_digest(account: OwnAccount | str | None) -> str | None:
    """What a live agent keeps of the account it runs on, to tell a message on another one.

    An Anthropic key on Claude Code with the default model is the key's own
    digest, as it was before other providers were added.
    """
    account = as_account(account)
    if account is None:
        return None
    if account == OwnAccount("anthropic", account.key):
        return hashlib.sha256(account.key.encode()).hexdigest()
    whole = json.dumps(
        [account.provider, account.key, account.model, account.harness, account.resource]
    )
    return hashlib.sha256(whole.encode()).hexdigest()
