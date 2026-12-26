"""Whether an uploaded file seems to hold personal data, so the person can be told.

Everything is read here: no file and no text leaves the api for this. The result is
advice, not a refusal. The page says what was found, and the person takes the file
off or goes on.

Found by their form: Finnish personal identity codes, phone numbers and e-mail
addresses (``contact_details``, whose docstring says what those two miss), bank
account numbers (IBAN) and payment card numbers, the last two by their check digits.

Not found: names, street addresses, health and other information that has no form of
its own, and anything in a picture, a scanned page or a recording. So "nothing found"
never means that a file is free of personal data.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Iterator
from typing import Any

from sqlalchemy.orm import Session

from wizard_api import config
from wizard_api.services import contact_details, content_safety, input_content

logger = logging.getLogger(__name__)

#: What is looked for, in the order the page names them.
KINDS = ("identity_code", "bank_account", "payment_card", "phone", "email")
#: How much text is searched at a time.
PIECE_CHARS = 50_000

# An IBAN: country, two check digits and 11 to 30 letters or digits, in one run or in
# groups of four. The check digits decide; the pattern only finds candidates.
_IBAN = re.compile(
    r"(?<![A-Za-z0-9])[A-Z]{2}[0-9]{2}"
    r"(?:[A-Z0-9]{11,30}|(?:[ \u00a0][A-Z0-9]{4}){2,7}(?:[ \u00a0][A-Z0-9]{1,3})?)"
    r"(?![A-Za-z0-9])"
)
# A payment card: the number ranges of the large schemes, whole or in their groups.
_CARD = re.compile(
    r"(?<![0-9A-Za-z.,+-])(?:"
    r"(?:4[0-9]{3}|5[1-5][0-9]{2}|2[2-7][0-9]{2}|6(?:011|5[0-9]{2}))(?:[ \u00a0-]?[0-9]{4}){3}"
    r"|3[47][0-9]{2}[ \u00a0-]?[0-9]{6}[ \u00a0-]?[0-9]{5}"
    r")(?![0-9A-Za-z]|[.,-][0-9])"
)
# A cell of a table that holds only 0. Next to other numbers it reads as the start of a
# phone number, and no number is written so.
_ZERO_CELL = re.compile(r"(?<!\S)0(?!\S)")
# 2026-04 and 2026-04-01: the month would read as the start of one too.
_DATE = re.compile(r"(?<![0-9-])(?:19|20)[0-9]{2}-[01][0-9](?:-[0-3][0-9])?(?![0-9-])")
_MARKERS = {
    "identity_code": contact_details.IDENTITY_CODE_REMOVED,
    "phone": contact_details.PHONE_REMOVED,
    "email": contact_details.EMAIL_REMOVED,
}


def enabled() -> bool:
    """On unless the deployment (``WIZARD_PERSONAL_DATA_CHECK=0``) or an admin turns it off."""
    allowed = os.getenv("WIZARD_PERSONAL_DATA_CHECK", "").strip() != "0"
    return allowed and config.override("personal_data_check") is not False


def _iban_fits(text: str) -> bool:
    number = re.sub(r"\s", "", text)
    if not 15 <= len(number) <= 34:
        return False
    return int("".join(str(int(c, 36)) for c in number[4:] + number[:4])) % 97 == 1


def _card_fits(text: str) -> bool:
    digits = [int(c) for c in text if c.isdigit()][::-1]
    doubled = (sum(divmod(2 * d, 10)) for d in digits[1::2])
    return (sum(digits[::2]) + sum(doubled)) % 10 == 0


def find(text: str) -> dict[str, int]:
    """How many of each kind ``text`` holds; a kind with none is left out."""
    counts = dict.fromkeys(KINDS, 0)
    # Piece by piece: no other thread runs while one expression is at work.
    for piece in _pieces(text):
        for kind, count in _find_in(piece).items():
            counts[kind] += count
    return {kind: count for kind, count in counts.items() if count > 0}


def _pieces(text: str) -> Iterator[str]:
    """``text`` in pieces of at most ``PIECE_CHARS``, cut at a line's end, else at a space."""
    start = 0
    while len(text) - start > PIECE_CHARS:
        end = start + PIECE_CHARS
        cut = max(text.rfind("\n", start, end), text.rfind("|", start, end))
        if cut <= start:
            cut = text.rfind(" ", start, end)
        if cut <= start:
            cut = end - 1
        yield text[start : cut + 1]
        start = cut + 1
    yield text[start:]


def _find_in(text: str) -> dict[str, int]:
    counts = dict.fromkeys(KINDS, 0)

    def take(kind: str, fits):
        def replace(match: re.Match[str]) -> str:
            if not fits(match.group()):
                return match.group()
            counts[kind] += 1
            return " | "

        return replace

    # Taken out before the phone numbers: a group of theirs can read as one.
    text = _IBAN.sub(take("bank_account", _iban_fits), text)
    text = _CARD.sub(take("payment_card", _card_fits), text)
    text = _DATE.sub("|", _ZERO_CELL.sub("|", text))
    cleaned = contact_details.remove_contact_details(text)
    for kind, marker in _MARKERS.items():
        counts[kind] = cleaned.count(marker) - text.count(marker)
    return counts


def report(kind: str, data: bytes, filename: str = "") -> dict[str, Any]:
    """``checked``: whether text was read from the file; ``found``: ``find``'s counts.

    The file's name is looked at too, also where the content cannot be read. Never
    raises: the upload has passed its checks, and this is only advice about it."""
    if not enabled():
        return {"checked": False, "found": {}}
    text, checked = "", False
    if kind in content_safety.TEXT_KINDS:
        try:
            text = content_safety.whole_text(kind, data)
            checked = bool(text)
        except Exception as exc:  # noqa: BLE001 - advice only, whatever the file holds
            logger.info("upload not read for personal data: %s", type(exc).__name__)
    return {"checked": checked, "found": find(f"{filename}\n{text}")}


async def report_in_pool(db: Session, kind: str, data: bytes, filename: str = "") -> dict[str, Any]:
    """:func:`report` in the input checks' own threads. The last thing an upload does:
    the commit gives its database connection back while the file waits for a thread."""
    db.commit()
    return await input_content.in_check_pool(report, kind, data, filename)
