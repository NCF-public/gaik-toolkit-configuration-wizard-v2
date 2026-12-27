"""The id that owns a user's sessions, in place of their e-mail address.

The web app sends ``o_`` + the first 32 hex chars of an HMAC-SHA256 over the
lowercased, trimmed address (``solution_wizard_v2/lib/owner-id.ts``), so the
session rows, the session folders and the sandbox Jobs never hold the address.
This module computes the same id for the operator commands in
``session_admin``: finding a person's sessions from their address and moving
the sessions made before owner ids. A shared test vector keeps the two in step.

The key is the web app's: ``WIZARD_PSEUDONYM_KEY``, else
``NEXT_SERVER_ACTIONS_ENCRYPTION_KEY``. The api has it where it checks users'
tokens itself (``user_token``); elsewhere an operator passes it for the one
command that needs it. Without a key the id is
a plain SHA-256, as in the web app's local runs.
"""

from __future__ import annotations

import hashlib
import hmac
import re

from wizard_api import config

DOMAIN = "gaik-wizard-owner-id-v1"
OWNER_ID_RE = re.compile(r"^o_[0-9a-f]{32}$")
ACCOUNT_DOMAIN = "gaik-wizard-owner-account-v1"
KEY_ENVS = config.OWNER_KEY_ENVS


def owner_key() -> str | None:
    return config.get_owner_key()


def owner_id(email: str, key: str | None) -> str:
    """The owner id the web app sends for ``email`` under ``key``."""
    return _digest_id(f"{DOMAIN}:{email.strip().lower()}", key)


def account_owner_id(account: str, key: str | None) -> str:
    """The owner id the web app sends for a sign-in service's ``account`` id."""
    return _digest_id(f"{ACCOUNT_DOMAIN}:{account}", key)


def _digest_id(text: str, key: str | None) -> str:
    data = text.encode()
    if key:
        digest = hmac.new(key.encode(), data, hashlib.sha256).hexdigest()
    else:
        digest = hashlib.sha256(data).hexdigest()
    return f"o_{digest[:32]}"


def is_owner_id(value: str) -> bool:
    # fullmatch, not match: "$" also matches before a trailing newline, which the
    # web app's pattern (JavaScript) refuses.
    return bool(OWNER_ID_RE.fullmatch(value))


def is_address(value: str) -> bool:
    """A user id saved before owner ids: an e-mail address."""
    return "@" in value and not is_owner_id(value)
