"""A user's own Anthropic API key, kept encrypted in the wizard's database.

An Advanced user saves it in the interface (``PUT /me/key``, after the web app
has checked it with Anthropic). Their sessions' agents then run on the user's
own Anthropic account: the key goes into the agent's environment and nowhere
else, not a response, the log or a trace, and the usage caps, which bound what
this deployment pays, do not count the turn.
"""

from __future__ import annotations

import hashlib
import re

#: The form of an Anthropic API key. The web app checks a key with Anthropic
#: before it sends one; this only keeps anything else out of the agent's environment.
OWN_KEY_FORMAT = re.compile(r"sk-ant-[A-Za-z0-9_-]{20,250}")


def key_digest(key: str | None) -> str | None:
    """What a live agent keeps of the key it runs on, to tell a message on another key."""
    return hashlib.sha256(key.encode()).hexdigest() if key else None
