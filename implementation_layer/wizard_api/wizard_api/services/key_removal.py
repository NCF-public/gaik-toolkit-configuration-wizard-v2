"""Take keys and passwords out of a file's text before it leaves for the AIOps stack.

The wizard keeps no environment file that holds keys (``poc_service.is_secret_name``),
but one can be written elsewhere: into a config file, into code, or into a log by an
error message. A filter for what is usual, not a guarantee. It takes out

- a private key block;
- a value with a known provider's prefix or shape, and what follows ``Bearer``;
- the password in a web or database address;
- the value given to a name that says it holds a credential (``api_key``,
  ``AZURE_API_KEY``, ``password``), in quotes or not.

A value that is plainly none is kept: a placeholder, a variable (``${API_KEY}``), a
lookup in code, the name of another variable. A name that only ends in ``key``
(``sort_key``) needs a long value with letters and digits.
"""

from __future__ import annotations

import re

from wizard_api.services.poc_service import _is_credential_name, _is_placeholder

#: What a key or a password is replaced by.
KEY_REMOVED = "[key removed]"

#: A file whose name says it holds a credential; it is never sent.
_CREDENTIAL_FILE = re.compile(
    r"(?:^|[._-])(?:credentials?|secrets?|service[._-]?account|id_(?:rsa|dsa|ecdsa|ed25519)"
    r"|api[._-]?keys?|passwords?|netrc|npmrc|pypirc)(?:[._-]|$)"
    r"|\.(?:pem|key|p12|pfx|jks|keystore|kdbx|ppk)$",
    re.IGNORECASE,
)

# To the end of the text where the block's end was cut off.
_PRIVATE_KEY = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.DOTALL
)
_KNOWN = re.compile(
    r"(?<![A-Za-z0-9])(?:"
    r"sk-[A-Za-z0-9_-]{20,}"
    r"|(?:AKIA|ASIA)[A-Z0-9]{16}"
    r"|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|glpat-[A-Za-z0-9_-]{20,}"
    r"|hf_[A-Za-z0-9]{20,}|xox[abprs]-[A-Za-z0-9-]{10,}"
    # Google: an AI Studio key, and a Google Cloud key bound to a service account.
    r"|AIza[A-Za-z0-9_-]{30,}|AQ\.[A-Za-z0-9_-]{30,}"
    r"|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}(?:\.[A-Za-z0-9_-]*)?"
    r")"
)
_BEARER = re.compile(r"(\bBearer\s+)[A-Za-z0-9._~+/=-]{16,}", re.IGNORECASE)
_ADDRESS_PASSWORD = re.compile(r"(\b[a-z][a-z0-9+.-]{1,30}://[^\s:/@\"']{0,100}:)[^\s@/\"']+(?=@)")
_GIVEN = re.compile(
    r"(?P<name>[A-Za-z_][A-Za-z0-9_-]{0,80})(?P<between>\\*[\"']?[ \t]*[:=][ \t]*)"
    r"(?:(?P<quote>\\*[\"'])(?P<quoted>[^\"'\\\r\n]+)|(?P<bare>[^\s\"'\\,;#(){}\[\]]+)(?![(\[{]))"
)
#: A name that can mean nothing but a credential.
_SURE_NAME = re.compile(r"(?:PASSWORD|SECRET|(?:API|ACCESS|ACCOUNT|PRIVATE|SECRET)_?KEY)$")
_VARIABLE_NAME = re.compile(r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+")


def names_a_credential(relative_path: str) -> bool:
    """Whether a file's name says it holds keys (``credentials.json``, ``server.pem``)."""
    name = relative_path.replace("\\", "/").rsplit("/", 1)[-1]
    return _CREDENTIAL_FILE.search(name) is not None


def remove_keys(text: str) -> str:
    """``text`` with each key and password it finds replaced by ``KEY_REMOVED``."""
    text = _PRIVATE_KEY.sub(KEY_REMOVED, text)
    text = _KNOWN.sub(KEY_REMOVED, text)
    text = _BEARER.sub(rf"\g<1>{KEY_REMOVED}", text)
    text = _ADDRESS_PASSWORD.sub(_address_without_password, text)
    return _GIVEN.sub(_without_value, text)


def _address_without_password(found: re.Match[str]) -> str:
    password = found[0][len(found[1]) :]
    return found[0] if password.startswith(("$", "{", "<")) else found[1] + KEY_REMOVED


def _without_value(given: re.Match[str]) -> str:
    name = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", given["name"]).replace("-", "_")
    value = given["quoted"] or given["bare"]
    if not _is_credential_name(name) or not _looks_like_a_value(name, value, given["bare"]):
        return given[0]
    return f"{given['name']}{given['between']}{given['quote'] or ''}{KEY_REMOVED}"


def _looks_like_a_value(name: str, value: str, bare: str | None) -> bool:
    if _is_placeholder(value) or value.startswith(("$", "{", "[key")):
        return False
    if _VARIABLE_NAME.fullmatch(value):
        return False  # the name of the variable that holds it
    digits = any(character.isdigit() for character in value)
    letters = any(character.isalpha() for character in value)
    if _SURE_NAME.search(name.upper()):
        # Without quotes it can be code or prose: ``password = settings.password``.
        return len(value) >= 4 and (bare is None or digits)
    return len(value) >= 20 and digits and letters and " " not in value
