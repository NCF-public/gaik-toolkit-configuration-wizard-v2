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

import math
import re
from dataclasses import dataclass, replace
from typing import Any

#: The most fields one example writes, a row's columns included, so that they all
#: fit on the PDF's one page (``poc_service._minimal_pdf_bytes``).
MAX_FIELDS = 30
#: The longest value written, so that a line stays on the PDF page.
MAX_VALUE_CHARS = 90
#: Where a row's line goes on to the next one, for the same reason.
ROW_LINE_CHARS = 95


@dataclass(frozen=True)
class SampleField:
    key: str
    label: str
    type: str = "str"
    description: str = ""
    allowed: tuple[str, ...] = ()
    #: The columns of one row, for a field that holds many (an order's lines).
    rows: tuple[SampleField, ...] = ()


def _label_of(key: str) -> str:
    return key.replace("_", " ").strip().capitalize() or key


def _text(value: Any, limit: int) -> str:
    return " ".join(str(value).split())[:limit] if isinstance(value, (str, int, float)) else ""


def _mapping(value: Any) -> dict[Any, Any]:
    return value if isinstance(value, dict) else {}


def _field_maps(spec: dict[str, Any]) -> tuple[dict, dict, dict]:
    """The types, descriptions and allowed values of a spec's fields, by field name."""
    return (
        _mapping(spec.get("field_types")),
        _mapping(spec.get("field_descriptions")),
        _mapping(spec.get("allowed_values")),
    )


def _field(
    key: str,
    label: str,
    ftype: str,
    description: str,
    allowed: Any,
    rows: tuple[SampleField, ...] = (),
) -> SampleField:
    values = [_text(a, MAX_VALUE_CHARS) for a in allowed] if isinstance(allowed, list) else []
    return SampleField(
        key=key,
        label=label or _label_of(key),
        type=_type_of(ftype),
        description=description,
        allowed=tuple(v for v in values if v),
        rows=rows,
    )


def _row_fields(row_spec: Any, limit: int) -> tuple[SampleField, ...]:
    """The columns of one row, from the block ``nested`` has for its field."""
    row_spec = _mapping(row_spec)
    types, descriptions, allowed_map = _field_maps(row_spec)
    names = row_spec.get("fields")
    columns = [n for n in names if isinstance(n, str)] if isinstance(names, list) else []
    return tuple(
        _field(
            _text(name, 100),
            "",
            _text(types.get(name) or "str", 40),
            _text(descriptions.get(name) or "", 500),
            allowed_map.get(name),
        )
        for name in dict.fromkeys(columns)
        if name.strip()
    )[:limit]


def sample_fields(draft: dict[str, Any] | None, descriptor: dict[str, Any]) -> list[SampleField]:
    """The output fields an example should carry values for.

    The draft blueprint's ``target_output_spec`` is the agreed spec, with each
    field's type, description and allowed values, and under ``nested`` the
    columns of a field that holds rows; the package's ``ui/solution.json`` lists
    the same fields as the PoC page labels them, and stands in when the draft
    has none.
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
    types, descriptions, allowed_map = _field_maps(spec)
    nested = _mapping(spec.get("nested"))

    fields: list[SampleField] = []
    seen: set[str] = set()
    written = 0

    def add(
        key: str, label: str, ftype: str, description: str, allowed: Any, row_spec: Any = None
    ) -> None:
        nonlocal written
        if not key or key in seen or written >= MAX_FIELDS:
            return
        seen.add(key)
        rows = _row_fields(row_spec, MAX_FIELDS - written)
        written += len(rows) or 1
        fields.append(_field(key, label, ftype, description, allowed, rows))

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
            nested.get(raw),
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
# A field's type, as the spec's free text gives it
# ---------------------------------------------------------------------------

_BOOL_TYPES = frozenset({"bool", "boolean"})
_WHOLE_TYPES = frozenset({"int", "integer"})
#: ``money`` and ``currency`` are numbers to the scaffolder too (its _TYPE_MAP).
_NUMBER_TYPES = frozenset({"float", "number", "decimal", "double", "money", "currency"})
_DATETIME_TYPES = frozenset({"datetime", "timestamp"})
_TEXT_TYPES = frozenset({"", "str", "string", "text", "enum", "any"})
_ONE_VALUE_TYPES = (
    _BOOL_TYPES
    | _WHOLE_TYPES
    | _NUMBER_TYPES
    | _DATETIME_TYPES
    | _TEXT_TYPES
    | frozenset({"date", "time"})
)
_OPTIONAL_RE = re.compile(r"optional\s*\[(?P<type>.*)\]")
_NO_VALUE_RE = re.compile(r"\s*\|\s*(?:none|null)\b|\b(?:none|null)\s*\|\s*")
_LIST_RE = re.compile(r"(?:list|array)\b(?:\s*\[|\s+of\b)?\s*(?P<item>\w*)")


def _type_of(ftype: str) -> str:
    """The type without what only says that the value may be missing: ``float`` for
    ``float | None`` and ``Optional[float]``."""
    name = " ".join((ftype or "str").lower().split())
    optional = _OPTIONAL_RE.fullmatch(name)
    if optional:
        name = optional.group("type")
    return _NO_VALUE_RE.sub("", name).strip() or "str"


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
#: "(for example a, b)", and the Finnish "esim." and "kuten". The list ends with
#: its sentence: a full stop inside a value ("1,250.00", "example.com") does not.
_EXAMPLES_RE = re.compile(
    r"(?:\be\.\s?g\.|\bfor example\b|\bfor instance\b|\bsuch as\b|\besim\.|\besimerkiksi\b"
    r"|\bkuten\b)[:,]?\s*(?P<list>(?:[^.;()]|\.(?!\s|$))+)",
    re.IGNORECASE,
)
_PARENTHESES_RE = re.compile(r"\((?P<list>[^()]*?(?:,| or | and | tai | ja )[^()]*)\)")
#: What the text before parentheses says when they list the field's values, as in
#: "The channel (email, phone, chat)". Any others hold a remark about the field:
#: "Name of the worker (first and last name)".
_CHOICE_RE = re.compile(
    r"\b(?:types?|kinds?|categor(?:y|ies)|class|status|state|levels?|priority|severity|urgency"
    r"|channels?|methods?|modes?|roles?|outcomes?|options?|values?|one of|either"
    r"|tyyppi|laji|luokka|tila|taso|kanava|tapa|rooli|vaihtoehdot)\b",
    re.IGNORECASE,
)
#: Between two examples. A comma inside a number ("1,250.00") and a slash inside a
#: unit or a date ("kg/m2", "14/03/2026") belong to the value.
_SPLIT_RE = re.compile(
    r",(?!\d)|\s+or\s+|\s+and\s+|\s+tai\s+|\s+ja\s+|(?<=[^\W\d_]{3})/(?=[^\W\d_]{3})"
)
#: Words of a rule about the field, which no value of it has: "null if missing".
_RULE_RE = re.compile(
    r"\b(?:null|if|when|never|always|required|optional|jos|kun|pakollinen|valinnainen)\b",
    re.IGNORECASE,
)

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
    (
        ("length", "width", "height", "thickness", "diameter", "pituus", "leveys", "korkeus"),
        (1200, 850, 600),
        True,
    ),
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
            if regex is _PARENTHESES_RE and not _CHOICE_RE.search(description[: match.start()]):
                continue
            for part in _SPLIT_RE.split(match.group("list")):
                value = part.strip().strip("\"'“”‘’`").strip(" .:")
                if _RULE_RE.search(value):
                    continue
                if value and len(value) <= 60 and value not in found:
                    found.append(value)
        if found:
            break
    return found


def _identifier(field: SampleField, row: int) -> str:
    stop = {
        "id",
        "identifier",
        "no",
        "nr",
        "number",
        "code",
        "ref",
        "reference",
        "tunnus",
        "numero",
    }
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


#: A whole date as a description writes its form, and not a part of a longer
#: code: "CASE-YYYY-NNN" is no date.
_DATE_FORMS = {
    "yyyy-mm-dd": "{y}-{m}-{d}",
    "dd/mm/yyyy": "{d}/{m}/{y}",
    "mm/dd/yyyy": "{m}/{d}/{y}",
    "dd.mm.yyyy": "{d}.{m}.{y}",
    "pp.kk.vvvv": "{d}.{m}.{y}",
    "dd-mm-yyyy": "{d}-{m}-{y}",
}
_DATE_FORM_RE = re.compile(
    rf"(?<![\w-])(?P<form>{'|'.join(map(re.escape, _DATE_FORMS))})"
    r"(?P<time>[ T]HH:MM)?(?![A-Z0-9-])",
    re.IGNORECASE,
)
#: A year alone: "Year as YYYY".
_YEAR_FORM_RE = re.compile(r"(?<![\w./-])(?:YYYY|vvvv)(?![\w/-]|\.\w)")


_YES_WORDS = frozenset({"true", "yes", "kyllä"})
_NO_WORDS = frozenset({"false", "no", "ei"})


def _typed(value: str, ftype: str) -> Any:
    """An allowed value as JSON carries it for the type: ``2`` for "2" where the type is
    a number, ``True`` for "yes" where it is a yes/no. Text that is neither stays text."""
    if ftype in _BOOL_TYPES and value.lower() in _YES_WORDS | _NO_WORDS:
        return value.lower() in _YES_WORDS
    if ftype in _WHOLE_TYPES | _NUMBER_TYPES:
        for read in (int, float) if ftype in _WHOLE_TYPES else (float,):
            try:
                number = read(value)
            except ValueError:
                continue
            if math.isfinite(number):
                return number
    return value


def _date(field: SampleField, row: int) -> str:
    year, month, day = _DATES[row % len(_DATES)].split("-")
    named = _DATE_FORM_RE.search(field.description)
    form = _DATE_FORMS[named.group("form").lower()] if named else "{y}-{m}-{d}"
    return form.format(y=year, m=month, d=day)


def _datetime(field: SampleField, row: int) -> str:
    return f"{_date(field, row)} {_TIMES[row % len(_TIMES)]}"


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
    "identifier",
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
    is_phone = _has(words, "phone", "puhelin", "mobile")
    is_email = _has(words, "email", "e-mail", "sähköposti")
    # What the name ends with says what it is: a delivery note's number is no note.
    if words.split()[-1] in _ID_WORDS and not (is_phone or is_email):
        return _identifier(field, row)
    if _has(words, *_FREE_TEXT_WORDS):
        return _FREE_TEXT[pick]
    if is_email:
        return ("alex.example", "robin.esimerkki", "kim.testinen")[pick] + "@example.com"
    if is_phone:
        return ("+358 40 000 0000", "+358 50 000 0001", "+358 44 000 0002")[pick]
    if _has(words, "address", "osoite"):
        return ("Esimerkkikatu 1, 00100 Helsinki", "Testitie 5, 33100 Tampere")[row % 2]
    if _has(words, "reference", "tunnus"):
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
    if any(_has(words, *names) for names, _values, _whole in _NUMBER_WORDS):
        # An amount or a quantity whose type the spec leaves out or gives as text.
        return as_text(_number(replace(field, description=""), row, whole=False))
    # Anything the name does not say more about reads as a short note.
    return _FREE_TEXT[pick]


def field_value(field: SampleField, row: int = 0, use_case: str = "") -> Any:
    """A made-up value for ``field`` in the ``row``-th example record.

    Typed as JSON would carry it: a number for a number field, a bool for a
    yes/no field, a list for a list field (two rows where it holds rows, as the
    PoC's records carry them), otherwise text.
    """
    if field.rows:
        return [
            {column.key: field_value(column, row * 2 + entry, use_case) for column in field.rows}
            for entry in range(2)
        ]
    ftype = field.type
    listed = _LIST_RE.match(ftype)
    item = listed.group("item") if listed else ""
    if item not in _ONE_VALUE_TYPES:
        item = item.removesuffix("s")  # "list of strings"
    if field.allowed:
        count = len(field.allowed)
        if listed:
            chosen = [_typed(field.allowed[(row + n) % count], item) for n in range(2)]
            return list(dict.fromkeys(chosen))
        return _typed(field.allowed[row % count], ftype)
    description = field.description
    examples = description_examples(description)
    if ftype in _BOOL_TYPES:
        return row % 2 == 0
    if listed:
        if item not in _ONE_VALUE_TYPES:
            # Rows whose columns the spec does not name.
            return [
                {"item": f"Item {row * 2 + 1}", "quantity": 2},
                {"item": f"Item {row * 2 + 2}", "quantity": 5},
            ]
        if item in _TEXT_TYPES:
            items = examples or [
                _text_value(field, row, use_case),
                _text_value(field, row + 1, use_case),
            ]
        else:
            one = replace(field, type=item)
            items = [field_value(one, row, use_case), field_value(one, row + 1, use_case)]
        return list(dict.fromkeys(items[:3]))
    year_only = _YEAR_FORM_RE.search(description) is not None
    if ftype in _WHOLE_TYPES:
        return 2026 if year_only else _number(field, row, whole=True)
    if ftype in _NUMBER_TYPES:
        return _number(field, row, whole=False)
    if ftype in _DATETIME_TYPES:
        return _datetime(field, row)
    form = _DATE_FORM_RE.search(description)
    if ftype == "date" or form:
        return _datetime(field, row) if form and form.group("time") else _date(field, row)
    if year_only:
        return "2026"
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
        # An allowed value keeps its decimals: 0.125 is not 0.12.
        return f"{value:.2f}" if round(value, 2) == value else str(value)
    if isinstance(value, list):
        return "; ".join(
            ", ".join(f"{k}: {v}" for k, v in item.items()) if isinstance(item, dict) else str(item)
            for item in value
        )
    return str(value)[:MAX_VALUE_CHARS]


def record(fields: list[SampleField], row: int = 0, use_case: str = "") -> dict[str, Any]:
    """One example record: each field's key and its made-up value."""
    return {field.key: field_value(field, row, use_case) for field in fields}


def record_lines(fields: list[SampleField], row: int = 0, use_case: str = "") -> list[str]:
    """The example record as ``Label: value`` lines.

    A field that holds rows comes after the plain ones, as two numbered rows, so
    that the extractor sees a table with its entries. A row too long for one line
    goes on in the next: every column has its value in the file.
    """
    lines = [f"{f.label}: {as_text(field_value(f, row, use_case))}" for f in fields if not f.rows]
    for field in fields:
        if not field.rows:
            continue
        lines.append(f"{field.label}:")
        for number, entry in enumerate(field_value(field, row, use_case), start=1):
            line = f"  {number}."
            for column in field.rows:
                # Not ";" between the columns: a value may hold one.
                cell = f" {column.label}: {as_text(entry[column.key])} |"
                if len(line) + len(cell) > ROW_LINE_CHARS and line.strip() != f"{number}.":
                    lines.append(line)
                    line = "    "
                line += cell
            lines.append(line.rstrip(" |"))
    return lines
