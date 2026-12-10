"""A user's own Anthropic API key, carried by a chat message.

The web app keeps the key of a user who added one (sealed in a cookie only its
server can open) and sends it with each of their chat messages in
``X-Wizard-Anthropic-Key``. The session's agent then runs on the user's own
Anthropic account: the key goes into the agent's environment and nowhere else,
not the database, the log or a trace, and the usage caps, which bound what this
deployment pays, do not count the turn.
"""

from __future__ import annotations

import hashlib
import re

from fastapi import Header

from wizard_api.errors import api_error

OWN_KEY_HEADER = "X-Wizard-Anthropic-Key"

#: The form of an Anthropic API key. The web app checks a key with Anthropic
#: before it keeps one; this only keeps anything else out of the agent's environment.
OWN_KEY_FORMAT = re.compile(r"sk-ant-[A-Za-z0-9_-]{20,250}")


def own_key(
    x_wizard_anthropic_key: str | None = Header(default=None, alias=OWN_KEY_HEADER),
) -> str | None:
    """Route dependency: the user's own key, or None when the message has none."""
    key = (x_wizard_anthropic_key or "").strip()
    if not key:
        return None
    if not OWN_KEY_FORMAT.fullmatch(key):
        raise api_error(400, "own_key_invalid", "That is not an Anthropic API key.")
    return key


def key_digest(key: str | None) -> str | None:
    """What a live agent keeps of the key it runs on, to tell a message on another key."""
    return hashlib.sha256(key.encode()).hexdigest() if key else None
