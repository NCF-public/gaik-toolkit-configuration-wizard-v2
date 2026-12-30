"""The identifiers of a session and its owner, taken out of text sent to AIOps.

The agent is told its output folder, ``<root>/<owner>/<session>``, so a model's
reasoning or a file it writes can repeat it. The collector pseudonymises both
identifiers where they are attributes, and does not look into text.
"""

from __future__ import annotations

import re
from typing import Any

#: What stands in the text in place of each.
FOLDER_MARKER = "[session folder]"
SESSION_MARKER = "[session id]"
OWNER_MARKER = "[user id]"

Names = tuple[tuple[re.Pattern[str], str], ...]


def _loose(name: str) -> str:
    """A pattern for ``name`` with up to two signs where it has a sign: a folder's
    name is made from an identifier with its signs replaced, and JSON escapes a slash."""
    parts = [re.escape(part) for part in re.split(r"[\W_]+", name) if part]
    return r"(?:[^\w\s]|_){0,2}".join(parts)


def _whole(pattern: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![^\W_]){pattern}(?![^\W_])", re.IGNORECASE)


def names_of(session: Any) -> Names:
    """What to take out of a text of ``session``, the longest first."""
    folder = str(getattr(session, "output_dir", None) or "")
    session_id = str(getattr(session, "id", None) or getattr(session, "session_id", None) or "")
    owner = str(getattr(session, "user_id", None) or "")
    found: list[tuple[re.Pattern[str], str]] = []
    for name, marker in (
        (folder, FOLDER_MARKER),
        (session_id, SESSION_MARKER),
        (owner, OWNER_MARKER),
    ):
        if _loose(name):
            lead = r"(?:\\?/)?" if name.startswith("/") else ""
            found.append((_whole(lead + _loose(name)), marker))
    return tuple(found)


def without_names(text: str, names: Names) -> str:
    """``text`` with each of ``names`` replaced by its marker."""
    for pattern, marker in names:
        text = pattern.sub(marker, text)
    return text
