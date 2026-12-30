"""The identifiers of a session and its owner, taken out of text sent to AIOps.

The agent is told its output folder, ``<root>/<owner>/<session>``, so a model's
reasoning or a file it writes can repeat it. The collector pseudonymises both
identifiers where they are attributes, and does not look into text.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from wizard_api.owner_id import is_owner_id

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


#: A word may begin here: at a sign, or right after an escape, whose last character is
#: a letter or a digit (``\\n`` in JSON, ``%2F`` in an address).
_START = r"(?:(?<![^\W_])|(?<=\\[abfnrtv])|(?<=%[0-9a-f]{2}))"


def _pattern(name: str, random: bool) -> re.Pattern[str]:
    """What finds ``name``: a long random identifier anywhere, another only as a word
    of its own, as it can be a common one."""
    lead = r"(?:\\?/)?" if name.startswith("/") else ""
    loose = lead + _loose(name)
    return re.compile(loose if random else rf"{_START}{loose}(?![^\W_])", re.IGNORECASE)


def names_of(session: Any) -> Names:
    """What to take out of a text of ``session``, the longest first."""
    folder = str(getattr(session, "output_dir", None) or "")
    session_id = str(getattr(session, "id", None) or getattr(session, "session_id", None) or "")
    owner = str(getattr(session, "user_id", None) or "")
    # A session moved to its owner's new identifier keeps its folder, named after the
    # old one (``session_service.move_owner``).
    first_owner = Path(folder).parent.name if session_id and folder.endswith(session_id) else ""
    found = [(folder, bool(session_id) and session_id in folder, FOLDER_MARKER)]
    found.append((session_id, True, SESSION_MARKER))
    found += [(one, is_owner_id(one), OWNER_MARKER) for one in dict.fromkeys((owner, first_owner))]
    return tuple((_pattern(name, random), marker) for name, random, marker in found if _loose(name))


def without_names(text: str, names: Names) -> str:
    """``text`` with each of ``names`` replaced by its marker."""
    for pattern, marker in names:
        text = pattern.sub(marker, text)
    return text
