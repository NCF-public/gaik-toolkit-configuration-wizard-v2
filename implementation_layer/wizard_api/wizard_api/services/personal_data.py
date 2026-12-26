"""Whether an uploaded file seems to hold personal data, so the person can be told.

Everything is read here: no file and no text leaves the api for this. The result is
advice, not a refusal. The page says what was found, and the person takes the file
off or goes on.

Found by their form: Finnish personal identity codes and e-mail addresses
(``contact_details``, whose docstring says what those two miss), bank account numbers
(IBAN) and payment card numbers, the last two by their check digits, and phone numbers.

A phone number here is one that is sure to be one, unlike in ``contact_details``, which
takes out too much rather than too little: a warning on every price list is soon not
read. Counted are Finnish mobile numbers (``0401234567``, ``050 123 4567``), Finnish
landline numbers with the area code apart (``09 123 4567``, ``(019) 123 456``) and
numbers with ``+`` or ``00`` and a country code. Missed are a landline number in one run
(``091234567``), a number without its first ``0`` (as a sheet keeps one that was typed as
a number), companies' numbers (``0800``, ``010``, ``020``, ``029``) and a foreign number
without its country code. A code that has the form of a mobile number is counted as one.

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
    r"(?<![0-9A-Za-z.+-])(?<![0-9],)(?:"
    r"(?:4[0-9]{3}|5[1-5][0-9]{2}|2[2-7][0-9]{2}|6(?:011|5[0-9]{2}))(?:[ \u00a0-]?[0-9]{4}){3}"
    r"|3[47][0-9]{2}[ \u00a0-]?[0-9]{6}[ \u00a0-]?[0-9]{5}"
    # Not an amount (,50); the next field of a row may follow the comma.
    r")(?![0-9A-Za-z]|[.-][0-9]|,[0-9]{1,2}(?![0-9]))"
)
# The separators inside a phone number, never a line's end.
_SPACE = "[ \u00a0\u2009\u202f\u2010\u2011\u2013-]"
# The country codes in use, with the length of the number after them where it is fixed.
_COUNTRY = (
    r"(?:1|7|2[07]|3[0-469]|4[013-9]|5[1-8]|6[0-6]|8[1246]|9[0-58]"
    r"|2[1-689][0-9]|3[578][0-9]|42[0-9]|50[0-9]|59[0-9]|6[789][0-9]"
    r"|8[058][0-9]|9[679][0-9])"
)
# Where a phone number may start, up to its first separator. Not inside a word, a number
# or an identifier (PO-0401234567, 06:52:04.92, #0401234567), nor a decimal's end
# (1,0401234567; ``_fields_apart`` has parted the fields of a comma-separated file).
_PHONE = re.compile(
    rf"(?<![\w+#])(?<!\w[-/])(?<![0-9][.,:])(?:"
    rf"\(?(?P<plus>\+|00{_SPACE}?)(?P<abroad>[1-9][0-9]*)\)?"
    r"|(?P<mobile>0(?:4[0-9]|50)[0-9]*)"
    r"|(?P<bracket>\()?(?P<area>0(?:[235689]|1[3-9]))(?(bracket)\)|(?![0-9]))"
    r")"
)
_PHONE_GROUP = re.compile(rf"{_SPACE}?\(0?\){_SPACE}?([0-9]+)|{_SPACE}([0-9]+)")
_AFTER_AREA = re.compile(rf"{_SPACE}?([0-9]+)")
_YEAR = re.compile(r"(?:19|20)[0-9]{2}")
_AFTER_AMOUNT = re.compile(rf"{_SPACE}?(?:€|%|eur|euro|kpl|kg|mk)", re.IGNORECASE)
_MARKERS = {
    "identity_code": contact_details.IDENTITY_CODE_REMOVED,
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


def _rest_of_phone(text: str, end: int, digits: str, enough: int, most: int) -> tuple[int, str]:
    """The groups after ``digits``, until there are ``enough`` of them; never over ``most``."""
    while len(digits) < enough and (group := _PHONE_GROUP.match(text, end)) is not None:
        found = group.group(1) or group.group(2)
        # One digit alone is another number, except right after a country code (+358 9 ...).
        if len(digits) + len(found) > most or (len(found) == 1 and digits):
            break
        end, digits = group.end(), digits + found
    return end, digits


def _phone_end(text: str, match: re.Match[str]) -> int:
    """Where the phone number that may start at ``match`` ends; 0 when it is none."""
    end = match.end()
    if match["mobile"]:
        end, digits = _rest_of_phone(text, end, match["mobile"], 10, 11)
        fits = 9 <= len(digits) <= 11
    elif match["area"]:
        first = _AFTER_AREA.match(text, end)
        if first is None or _YEAR.fullmatch(first.group(1)):
            return 0
        end, digits = _rest_of_phone(text, first.end(), first.group(1), 7, 8)
        fits = 6 <= len(digits) <= 8 and digits[0] not in "01"
    else:
        code = re.match(_COUNTRY, match["abroad"])
        if code is None:
            return 0
        code, digits = code.group(), match["abroad"][code.end() :]
        if match["plus"] == "00" and digits and code != "358":
            return 0  # one run of digits: a code with leading zeros, or an OVT identifier
        fewest, most = {"1": (10, 10), "358": (5, 10)}.get(code, (7, 12))
        enough = {"1": 10, "358": 9}.get(code, 9)
        end, digits = _rest_of_phone(text, end, digits, enough, most)
        # A national number does not start with 0, except in Italy. +1 000 000 is an amount.
        fits = fewest <= len(digits) <= most and (digits[0] != "0" or code == "39")
        fits = fits and not digits.endswith("000")
        if code == "1":
            fits = fits and digits[0] in "23456789"
    follows = text[end : end + 2]
    if not fits or follows[:1].isalnum() or follows[:1] == "_":
        return 0
    if follows[:1] in (".", ":") and follows[1:].isdigit():
        return 0
    return 0 if _AFTER_AMOUNT.match(text, end) else end


def _phones(text: str) -> int:
    count = start = 0
    while (match := _PHONE.search(text, start)) is not None:
        end = _phone_end(text, match)
        count += end > 0
        start = end or match.end()
    return count


# A quoted field, whose commas are its own, or the comma between two fields.
_QUOTED_OR_COMMA = re.compile(r'"(?:[^"]|"")*+"|,')


def _fields_apart(text: str) -> str:
    """A comma-separated file with a bar between its fields, so that two of them are not
    read as one number. In a file with semicolons or tabs a comma is a decimal's own."""
    header = text.lstrip().split("\n", 1)[0]
    if "," not in header or ";" in header or "\t" in header:
        return text
    return _QUOTED_OR_COMMA.sub(lambda m: " | " if m.group() == "," else m.group(), text)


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
    cleaned = contact_details.without_addresses_and_identity_codes(text)
    for kind, marker in _MARKERS.items():
        counts[kind] = cleaned.count(marker) - text.count(marker)
    counts["phone"] = _phones(cleaned)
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
            if kind == "csv":
                text = _fields_apart(text)
        except Exception as exc:  # noqa: BLE001 - advice only, whatever the file holds
            logger.info("upload not read for personal data: %s", type(exc).__name__)
    return {"checked": checked, "found": find(f"{filename}\n{text}")}


async def report_in_pool(db: Session, kind: str, data: bytes, filename: str = "") -> dict[str, Any]:
    """:func:`report` in the input checks' own threads. The last thing an upload does:
    the commit gives its database connection back while the file waits for a thread."""
    db.commit()
    return await input_content.in_check_pool(report, kind, data, filename)
