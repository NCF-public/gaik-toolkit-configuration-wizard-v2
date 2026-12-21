"""Made-up field values for the PoC's "create an example file" action.

The example file is what the PoC's first test run reads, so each output field
needs a value the extractor can find: one that fits the field's type, its
allowed values and what its description asks for. Every value here is
invented and plainly so (``example.com`` addresses, "Example" surnames, the
``+358 40 000 0000`` number); nothing comes from a real person or a real
document. No model is called: the values come from the agreed output spec
alone, so the same spec always gives the same file.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

#: The most fields one example writes; a PDF page holds about 35 lines.
MAX_FIELDS = 30
#: The longest value written, so that a line stays on the PDF page.
MAX_VALUE_CHARS = 90


@dataclass(frozen=True)
class SampleField:
    key: str
    label: str
    type: str = "str"
    description: str = ""
    allowed: tuple[str, ...] = ()


def _label_of(key: str) -> str:
    return key.replace("_", " ").replace(".", " ").strip().capitalize() or key


def _text(value: Any, limit: int) -> str:
    return " ".join(str(value).split())[:limit] if isinstance(value, (str, int, float)) else ""


def sample_fields(draft: dict[str, Any] | None, descriptor: dict[str, Any]) -> list[SampleField]:
    """The output fields an example should carry values for.

    The draft blueprint's ``target_output_spec`` is the agreed spec, with each
    field's type, description and allowed values; the package's
    ``ui/solution.json`` lists the same fields as the PoC page labels them, and
    stands in when the draft has none.
    """
    page_fields = descriptor.get("output_fields") if isinstance(descriptor, dict) else None
    page: dict[str, dict[str, Any]] = {}
    for item in page_fields if isinstance(page_fields, list) else []:
        if isinstance(item, dict):
            key = _text(item.get("key") or item.get("label") or "", 100)
            if key:
                page.setdefault(key, item)

    spec = draft.get("target_output_spec") if isinstance(draft, dict) else None
    spec = spec if isinstance(spec, dict) else {}
    types = spec.get("field_types") if isinstance(spec.get("field_types"), dict) else {}
    descriptions = (
        spec.get("field_descriptions") if isinstance(spec.get("field_descriptions"), dict) else {}
    )
    allowed_map = spec.get("allowed_values") if isinstance(spec.get("allowed_values"), dict) else {}

    fields: list[SampleField] = []
    seen: set[str] = set()

    def add(key: str, label: str, ftype: str, description: str, allowed: Any) -> None:
        if not key or key in seen or len(fields) >= MAX_FIELDS:
            return
        seen.add(key)
        values = [_text(a, MAX_VALUE_CHARS) for a in allowed] if isinstance(allowed, list) else []
        fields.append(
            SampleField(
                key=key,
                label=label or _label_of(key),
                type=(ftype or "str").strip().lower(),
                description=description,
                allowed=tuple(v for v in values if v),
            )
        )

    for raw in spec.get("fields") or []:
        if isinstance(raw, dict):
            # A report's sections: {"id": ..., "title": ..., "instructions": ...}.
            key = _text(raw.get("id") or raw.get("name") or raw.get("title") or "", 100)
            label = _text(raw.get("title") or "", 200)
            description = _text(raw.get("instructions") or raw.get("description") or "", 500)
            add(key, label, "text", description, None)
            continue
        key = _text(raw, 100)
        shown = page.get(key, {})
        add(
            key,
            _text(shown.get("label") or "", 200),
            _text(types.get(raw) or shown.get("type") or "str", 40),
            _text(descriptions.get(raw) or shown.get("description") or "", 500),
            allowed_map.get(raw),
        )
    if not fields:
        for key, item in page.items():
            add(
                key,
                _text(item.get("label") or "", 200),
                _text(item.get("type") or "str", 40),
                _text(item.get("description") or "", 500),
                None,
            )
    return fields


# ---------------------------------------------------------------------------
# One field's value
# ---------------------------------------------------------------------------

_DATES = ("2026-03-14", "2026-03-17", "2026-03-21")
_TIMES = ("07:45", "10:30", "14:15")
_PEOPLE = ("Alex Example", "Robin Esimerkki", "Kim Testinen")
_ORGS = ("Example Logistics Oy", "Sample Trading Ltd", "Demo Services Oy")
_STATUSES = ("Open", "In progress", "Completed")
_LEVELS = ("High", "Medium", "Low")
_LOCATIONS = ("Zone B, aisle 14", "Zone A, dock 2", "Zone C, shelf 7")
_FREE_TEXT = (
    "Work went as planned; one item was moved to the next shift.",
    "Started 20 minutes late because the delivery arrived late.",
    "Checked and confirmed by the team lead at the end of the shift.",
)

#: Where a description names examples: "e.g. a, b or c", "such as a and b",
#: "(for example a, b)", and the Finnish "esim." and "kuten".
_EXAMPLES_RE = re.compile(
    r"(?:\be\.\s?g\.|\bfor example\b|\bfor instance\b|\bsuch as\b|\blike\b|\besim\.|\besimerkiksi\b"
    r"|\bkuten\b)[:,]?\s*(?P<list>[^.;()]+)",
    re.IGNORECASE,
)
_PARENTHESES_RE = re.compile(r"\((?P<list>[^()]*?(?:,| or | and | tai | ja )[^()]*)\)")
_SPLIT_RE = re.compile(r",|\s+or\s+|\s+and\s+|\s+tai\s+|\s+ja\s+|/")

_NUMBER_WORDS: tuple[tuple[tuple[str, ...], tuple[float, ...], bool], ...] = (
    # (words in the name or description, values by row, is a whole number)
    (("percent", "percentage", "rate", "%", "prosent"), (12.5, 8.0, 15.5), False),
    (("hour", "duration", "time spent", "tunti", "kesto"), (3.5, 6.0, 1.5), False),
    (("minute", "minuutti"), (45, 20, 90), True),
    (("weight", "kg", "paino"), (18.4, 7.2, 25.0), False),
    (
        ("amount", "price", "cost", "total", "sum", "fee", "eur", "value", "summa", "hinta"),
        (1245.50, 389.90, 72.00),
        False,
    ),
    (("score", "rating", "grade", "arvosana"), (4, 3, 5), True),
    (
        ("quantity", "qty", "count", "number of", "units", "items", "pieces", "lines", "määrä"),
        (24, 12, 36),
        True,
    ),
    (("age", "ikä"), (42, 35, 51), True),
)


def _words(field: SampleField) -> str:
    return f"{field.key} {field.label}".lower().replace("_", " ")


def _has(text: str, *words: str) -> bool:
    """Whether ``text`` names one of ``words`` as a word of its own (or its plural)."""
    return any(re.search(rf"(?<![a-zåäö]){re.escape(w)}(?:s|es)?(?![a-zåäö])", text) for w in words)


def description_examples(description: str) -> list[str]:
    """The example values a field's description names, in its order."""
    found: list[str] = []
    for regex in (_EXAMPLES_RE, _PARENTHESES_RE):
        for match in regex.finditer(description):
            for part in _SPLIT_RE.split(match.group("list")):
                value = part.strip().strip("\"'“”‘’`").strip(" .:")
                if value.lower().startswith(("e.g", "for example", "such as")):
                    continue
                if value and len(value) <= 60 and value not in found:
                    found.append(value)
        if found:
            break
    return found


def _identifier(field: SampleField, row: int) -> str:
    stop = {"id", "no", "nr", "number", "code", "ref", "reference", "tunnus", "numero"}
    column = field.key.lower().rsplit(".", 1)[-1]
    base = next((w for w in re.split(r"[_\s]+", column) if w and w not in stop), column)
    base = re.sub(r"[^a-z]", "", base)
    prefix = (base if len(base) <= 8 else base[:3]).upper() or "REF"
    return f"{prefix}-2026-{412 + row * 37:04d}"


def _number(field: SampleField, row: int, whole: bool) -> int | float:
    text = f"{_words(field)} {field.description.lower()}"
    for words, values, is_whole in _NUMBER_WORDS:
        if _has(text, *words):
            value = values[row % len(values)]
            return int(value) if whole or is_whole else float(value)
    return (7, 4, 11)[row % 3] if whole else (12.5, 8.25, 3.75)[row % 3]


def _date(field: SampleField, row: int) -> str:
    iso = _DATES[row % len(_DATES)]
    if "DD/MM/YYYY" in field.description:
        year, month, day = iso.split("-")
        return f"{day}/{month}/{year}"
    if "DD.MM.YYYY" in field.description or "pp.kk.vvvv" in field.description.lower():
        year, month, day = iso.split("-")
        return f"{day}.{month}.{year}"
    return iso


_FREE_TEXT_WORDS = (
    "description",
    "summary",
    "note",
    "notes",
    "comment",
    "remarks",
    "details",
    "explanation",
    "reason",
    "observation",
    "finding",
    "kuvaus",
    "yhteenveto",
    "huomio",
    "lisätiedot",
)
_PERSON_WORDS = (
    "person",
    "employee",
    "worker",
    "operator",
    "author",
    "owner",
    "assignee",
    "reviewer",
    "inspector",
    "driver",
    "manager",
    "requester",
    "technician",
    "contact",
    "customer name",
    "henkilö",
    "työntekijä",
)
_ID_WORDS = (
    "id",
    "no",
    "nr",
    "number",
    "code",
    "reference",
    "ref",
    "sku",
    "ean",
    "barcode",
    "serial",
    "tunnus",
    "numero",
)


def _text_value(field: SampleField, row: int, use_case: str) -> str:
    words = _words(field)
    pick = row % 3
    if _has(words, *_FREE_TEXT_WORDS):
        return _FREE_TEXT[pick]
    if _has(words, "email", "e-mail", "sähköposti"):
        return ("alex.example", "robin.esimerkki", "kim.testinen")[pick] + "@example.com"
    if _has(words, "phone", "puhelin", "mobile"):
        return ("+358 40 000 0000", "+358 50 000 0001", "+358 44 000 0002")[pick]
    if _has(words, "address", "osoite"):
        return ("Esimerkkikatu 1, 00100 Helsinki", "Testitie 5, 33100 Tampere")[row % 2]
    if words.split()[-1] in _ID_WORDS or _has(words, "reference", "tunnus"):
        return _identifier(field, row)
    if _has(words, "status", "tila"):
        return _STATUSES[pick]
    if _has(words, "priority", "severity", "urgency", "risk level", "prioriteetti"):
        return _LEVELS[pick]
    if _has(words, *_PERSON_WORDS) or field.key.lower() in {
        "name",
        "full_name",
        "first_name",
        "last_name",
        "nimi",
    }:
        return _PEOPLE[pick]
    if _has(words, "company", "organisation", "organization", "supplier", "vendor", "carrier"):
        return _ORGS[pick]
    if _has(words, "name", "nimi"):
        # "project name", "product name": a made-up name of that thing.
        thing = next(
            (w for w in words.split() if w not in {"name", "nimi", "of", "the"}), "item"
        ).capitalize()
        return f"{thing} {('Alpha', 'Beta', 'Gamma')[pick]}"
    if _has(
        words,
        "location",
        "site",
        "zone",
        "area",
        "warehouse",
        "aisle",
        "shelf",
        "room",
        "place",
        "sijainti",
        "paikka",
        "varasto",
    ):
        return _LOCATIONS[pick]
    if _has(words, "department", "team", "osasto", "tiimi"):
        return ("Outbound team", "Inbound team", "Returns team")[pick]
    if _has(words, "shift", "vuoro"):
        return ("Morning shift 06:00-14:00", "Evening shift 14:00-22:00")[row % 2]
    if _has(words, "currency", "valuutta"):
        return "EUR"
    if _has(words, "country"):
        return "Finland"
    if _has(words, "city", "kaupunki"):
        return ("Helsinki", "Tampere", "Oulu")[pick]
    if _has(words, "language", "kieli"):
        return ("Finnish", "English", "Swedish")[pick]
    if _has(words, "type", "category", "kind", "class", "tyyppi", "luokka", "laji"):
        return ("Standard", "Urgent", "Other")[pick]
    if _has(words, "title", "subject", "otsikko", "aihe"):
        return f"{use_case or 'Example'} - case {row + 1}"[:MAX_VALUE_CHARS]
    # Anything the name does not say more about reads as a short note.
    return _FREE_TEXT[pick]


def field_value(field: SampleField, row: int = 0, use_case: str = "") -> Any:
    """A made-up value for ``field`` in the ``row``-th example record.

    Typed as JSON would carry it: a number for a number field, a bool for a
    yes/no field, a list for a list field, otherwise text.
    """
    if field.allowed:
        return field.allowed[row % len(field.allowed)]
    ftype = field.type
    description = field.description
    examples = description_examples(description)
    if ftype in {"bool", "boolean"}:
        return row % 2 == 0
    if ftype.startswith(("list", "array")):
        if "dict" in ftype or "object" in ftype:
            return [
                {"item": f"Item {row * 2 + 1}", "quantity": 2},
                {"item": f"Item {row * 2 + 2}", "quantity": 5},
            ]
        items = examples or [
            _text_value(field, row, use_case),
            _text_value(field, row + 1, use_case),
        ]
        return list(dict.fromkeys(items[:3]))
    if ftype in {"int", "integer"}:
        return _number(field, row, whole=True)
    if ftype in {"float", "number", "decimal", "double"}:
        return _number(field, row, whole=False)
    if ftype in {"date"} or "YYYY" in description or "pp.kk.vvvv" in description.lower():
        return _date(field, row)
    if ftype in {"datetime", "timestamp"}:
        return f"{_DATES[row % len(_DATES)]} {_TIMES[row % len(_TIMES)]}"
    if ftype == "time" or "HH:MM" in description:
        return _TIMES[row % len(_TIMES)]
    if examples:
        return examples[row % len(examples)]
    words = _words(field)
    if _has(words, "date", "päivämäärä", "pvm"):
        return _date(field, row)
    if _has(words, "time", "kellonaika"):
        return _TIMES[row % len(_TIMES)]
    return _text_value(field, row, use_case)


def as_text(value: Any) -> str:
    """A value as one line of the example document."""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, float):
        return f"{value:.2f}"
    if isinstance(value, list):
        return "; ".join(
            ", ".join(f"{k}: {v}" for k, v in item.items()) if isinstance(item, dict) else str(item)
            for item in value
        )
    return str(value)[:MAX_VALUE_CHARS]


def record(fields: list[SampleField], row: int = 0, use_case: str = "") -> dict[str, Any]:
    """One example record: each field's key and its made-up value.

    A table's columns (``line_item.quantity``) become two rows under the
    table's name (``line_item``), as the PoC's records carry them.
    """
    out: dict[str, Any] = {}
    for field in fields:
        if "." not in field.key:
            out[field.key] = field_value(field, row, use_case)
    for table, columns in _tables(fields).items():
        out[table] = [
            {c.key.split(".", 1)[1]: field_value(c, row * 2 + entry, use_case) for c in columns}
            for entry in range(2)
        ]
    return out


def _tables(fields: list[SampleField]) -> dict[str, list[SampleField]]:
    tables: dict[str, list[SampleField]] = {}
    for field in fields:
        if "." in field.key:
            tables.setdefault(field.key.split(".", 1)[0], []).append(field)
    return tables


def record_lines(fields: list[SampleField], row: int = 0, use_case: str = "") -> list[str]:
    """The example record as ``Label: value`` lines.

    A table's columns (``line_item.quantity``) come after the plain fields as
    two numbered rows, so that the extractor sees a table with its entries.
    """
    plain = [f for f in fields if "." not in f.key]
    tables = _tables(fields)
    lines = [f"{f.label}: {as_text(field_value(f, row, use_case))}" for f in plain]
    for table, columns in tables.items():
        lines.append(f"{_label_of(table)}:")
        for entry in range(2):
            cells = "; ".join(
                f"{_label_of(c.key.split('.', 1)[1])}: "
                f"{as_text(field_value(c, row * 2 + entry, use_case))}"
                for c in columns
            )
            lines.append(f"  {entry + 1}. {cells}"[: MAX_VALUE_CHARS + 40])
    return lines
