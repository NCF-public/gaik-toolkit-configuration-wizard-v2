"""The PoC's example file carries a made-up value for every agreed output field.

Seen on s4 (a warehouse-workload trial): the example was a form of "Task type:
Sample value 1" lines, the extractor found almost nothing in it, and the test
run said nothing about the solution.
"""

from __future__ import annotations

import csv
import io
import json
import re
from pathlib import Path

import pytest
from wizard_api.services import input_content, poc_service, sample_content

DRAFT = {
    "use_case": {
        "name": "Warehouse workload tracker",
        "description": "Log each warehouse task from the shift reports.",
    },
    "technical_spec": {"input_types": ["pdf", "txt", "md", "csv", "json"]},
    "target_output_spec": {
        "schema_name": "WarehouseTask",
        "fields": [
            "task_id",
            "task_type",
            "worker_name",
            "shift_date",
            "start_time",
            "order_lines",
            "duration_hours",
            "priority",
            "completed",
            "issues",
            "notes",
        ],
        "field_types": {
            "task_id": "str",
            "task_type": "str",
            "worker_name": "str",
            "shift_date": "date",
            "start_time": "str",
            "order_lines": "int",
            "duration_hours": "number",
            "priority": "str",
            "completed": "bool",
            "issues": "list[str]",
            "notes": "str",
        },
        "field_descriptions": {
            "task_type": "Kind of warehouse task, e.g. picking, packing or receiving",
            "shift_date": "Date of the shift as DD/MM/YYYY",
            "start_time": "When the task started, HH:MM",
            "issues": "Problems met, such as damaged pallet or missing label",
        },
        "allowed_values": {"priority": ["normal", "rush"]},
    },
}

LABELS = {
    "task_id": "Task id",
    "task_type": "Task type",
    "worker_name": "Worker name",
    "shift_date": "Shift date",
    "start_time": "Start time",
    "order_lines": "Order lines",
    "duration_hours": "Duration hours",
    "priority": "Priority",
    "completed": "Completed",
    "issues": "Issues",
    "notes": "Notes",
}

PLACEHOLDERS = re.compile(r"sample value|sample_\d+_[ab]|lorem|todo|xxx", re.IGNORECASE)


def _poc(tmp_path: Path, kind: str, extension: str) -> Path:
    poc = tmp_path / "poc"
    (poc / "ui").mkdir(parents=True)
    descriptor = {
        "name": "Warehouse workload tracker",
        "inputs": [{"kind": kind, "label": "Shift report", "extensions": [extension]}],
        # As the scaffolder writes them, without the allowed values.
        "output_fields": [
            {"key": key, "label": label, "type": DRAFT["target_output_spec"]["field_types"][key]}
            for key, label in LABELS.items()
        ],
    }
    (poc / "ui" / "solution.json").write_text(json.dumps(descriptor), encoding="utf-8")
    return poc


def _pdf_lines(data: bytes) -> list[str]:
    text = data.decode("cp1252")
    return [m.replace("\\(", "(").replace("\\)", ")") for m in re.findall(r"\((.*?)\) Tj", text)]


def _labelled(lines: list[str]) -> dict[str, str]:
    found = {}
    for line in lines:
        label, sep, value = line.partition(": ")
        if sep and label in LABELS.values():
            found[label] = value.strip()
    return found


@pytest.mark.parametrize(
    ("kind", "extension"), [("document", ".pdf"), ("document", ".txt"), ("document", ".md")]
)
def test_the_example_document_has_a_made_up_value_for_every_field(
    tmp_path: Path, kind: str, extension: str
):
    poc = _poc(tmp_path, kind, extension)

    created = poc_service.create_synthetic_sample(str(poc), DRAFT, kind=kind)

    data = (poc / "sample_input" / created["name"]).read_bytes()
    assert created["uploaded"] is False
    assert input_content.check(created["name"], data, input_content.allowed_kinds(DRAFT))
    lines = _pdf_lines(data) if extension == ".pdf" else data.decode("utf-8").splitlines()
    text = "\n".join(lines)
    assert not PLACEHOLDERS.search(text)
    assert "made up" in text and "synthetic" in text.lower()

    values = _labelled(lines)
    assert set(values) == set(LABELS.values())
    assert all(values.values())
    # Each value fits what the field asks for.
    assert values["Task type"] in {"picking", "packing", "receiving"}
    assert re.fullmatch(r"\d{2}/\d{2}/20\d{2}", values["Shift date"])
    assert re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", values["Start time"])
    assert values["Order lines"].isdigit()
    float(values["Duration hours"])
    assert values["Priority"] in {"normal", "rush"}
    assert values["Completed"] in {"Yes", "No"}
    assert "damaged pallet" in values["Issues"]
    assert re.fullmatch(r"TASK-\d{4}-\d{4}", values["Task id"])


def test_the_example_table_has_a_typed_value_in_every_cell(tmp_path: Path):
    poc = _poc(tmp_path, "table", ".csv")

    created = poc_service.create_synthetic_sample(str(poc), DRAFT, kind="table")

    data = (poc / "sample_input" / created["name"]).read_bytes()
    assert input_content.check(created["name"], data, input_content.allowed_kinds(DRAFT)) == "csv"
    rows = list(csv.DictReader(io.StringIO(data.decode("utf-8"))))
    assert len(rows) >= 2
    assert not PLACEHOLDERS.search(data.decode("utf-8"))
    for row in rows:
        assert set(row) == set(LABELS.values())
        assert all(row.values())
        assert row["Priority"] in {"normal", "rush"}
        assert row["Order lines"].isdigit()
    # The rows differ, so the run shows more than one copy of the same record.
    assert len({row["Task id"] for row in rows}) == len(rows)


def test_the_example_json_carries_each_field_with_its_type(tmp_path: Path):
    poc = _poc(tmp_path, "data", ".json")

    created = poc_service.create_synthetic_sample(str(poc), DRAFT, kind="data")

    sample = json.loads((poc / "sample_input" / created["name"]).read_text(encoding="utf-8"))
    assert sample["source"] == "synthetic_example"
    for item in sample["items"]:
        assert set(item) == set(LABELS)
        assert isinstance(item["order_lines"], int) and not isinstance(item["order_lines"], bool)
        assert isinstance(item["duration_hours"], float)
        assert isinstance(item["completed"], bool)
        assert isinstance(item["issues"], list) and item["issues"]
        assert item["priority"] in {"normal", "rush"}
    assert not PLACEHOLDERS.search(json.dumps(sample))


def test_without_a_draft_spec_the_page_fields_still_get_values(tmp_path: Path):
    poc = _poc(tmp_path, "document", ".txt")
    draft = {"technical_spec": {"input_types": ["txt"]}}

    created = poc_service.create_synthetic_sample(str(poc), draft, kind="document")

    lines = (poc / "sample_input" / created["name"]).read_text(encoding="utf-8").splitlines()
    values = _labelled(lines)
    assert set(values) == set(LABELS.values()) and all(values.values())
    assert not PLACEHOLDERS.search("\n".join(lines))


def test_no_real_looking_contact_details():
    fields = [
        sample_content.SampleField("contact_email", "Contact email"),
        sample_content.SampleField("phone", "Phone"),
        sample_content.SampleField("customer_name", "Customer name"),
    ]

    for row in range(3):
        record = sample_content.record(fields, row)
        assert record["contact_email"].endswith("@example.com")
        assert record["phone"].startswith("+358") and "000 000" in record["phone"]
        assert record["customer_name"] in {"Alex Example", "Robin Esimerkki", "Kim Testinen"}


#: The wizard's own way to describe repeated rows (solution_wizard/phases/1-requirements.md).
ORDER = {
    "technical_spec": {"input_types": ["pdf", "txt", "csv", "json"]},
    "target_output_spec": {
        "fields": ["po_number", "supplier_name", "line_items", "total"],
        "field_types": {"total": "money"},
        "nested": {
            "line_items": {
                "fields": ["item_number", "description", "quantity", "unit_price", "vat", "unit"],
                "field_types": {"quantity": "int", "unit_price": "decimal", "vat": "float | None"},
                "field_descriptions": {"unit": "Unit of measure, e.g. pcs, kg/m2"},
                "allowed_values": {"unit": []},
                "description": "One entry per order line",
            }
        },
    },
}
ROW_LABELS = ["Item number", "Description", "Quantity", "Unit price", "Vat", "Unit"]


@pytest.mark.parametrize("extension", [".pdf", ".txt"])
def test_the_example_document_has_every_column_of_a_fields_rows(tmp_path: Path, extension: str):
    poc = _poc(tmp_path, "document", extension)

    created = poc_service.create_synthetic_sample(str(poc), ORDER, kind="document")

    data = (poc / "sample_input" / created["name"]).read_bytes()
    lines = _pdf_lines(data) if extension == ".pdf" else data.decode("utf-8").splitlines()
    start = lines.index("Line items:")
    assert any(line.startswith("Total: ") for line in lines[:start])
    # The page is about 100 characters wide, and a row goes on in the next line.
    assert all(len(line) <= 100 for line in lines[start:])
    first, second = re.split(r"\s2\. ", " ".join(" ".join(lines[start + 1 :]).split()))
    for entry in (first, second):
        cells = dict(cell.split(": ", 1) for cell in entry.removeprefix("1. ").split(" | "))
        assert list(cells) == ROW_LABELS and all(cells.values())
        assert cells["Item number"].startswith("ITEM-2026-")
        assert cells["Quantity"].isdigit()
        assert float(cells["Unit price"]) and float(cells["Vat"])
    assert first != second


def test_the_example_json_carries_a_fields_rows(tmp_path: Path):
    poc = _poc(tmp_path, "data", ".json")

    created = poc_service.create_synthetic_sample(str(poc), ORDER, kind="data")

    sample = json.loads((poc / "sample_input" / created["name"]).read_text(encoding="utf-8"))
    for item in sample["items"]:
        assert isinstance(item["total"], float)
        assert len(item["line_items"]) == 2
        for entry in item["line_items"]:
            assert list(entry) == ORDER["target_output_spec"]["nested"]["line_items"]["fields"]
            assert isinstance(entry["quantity"], int) and isinstance(entry["vat"], float)


def test_the_largest_example_fits_on_the_pdf_page():
    columns = [f"notes_{i}" for i in range(28)]
    spec = {"fields": ["title", "entries"], "nested": {"entries": {"fields": columns}}}
    fields = sample_content.sample_fields({"target_output_spec": spec}, {})
    lines = [""] * 5 + sample_content.record_lines(fields)

    data = poc_service._minimal_pdf_bytes("Title", lines)

    assert [line for line in _pdf_lines(data)[1:] if line] == [line for line in lines if line]
    steps = [int(dy) for dy in re.findall(rb"^0 (-?\d+) Td", data, re.MULTILINE)]
    assert 770 + sum(steps) > 30


@pytest.mark.parametrize(
    ("ftype", "kind"),
    [
        ("float | None", float),
        ("Optional[int]", int),
        ("null | bool", bool),
        ("money", float),
        ("currency", float),
        ("list[str] | None", list),
        ("str | null", str),
    ],
)
def test_a_type_that_may_be_missing_or_is_money_gets_its_kind_of_value(ftype, kind):
    spec = {"fields": ["amount"], "field_types": {"amount": ftype}}
    (field,) = sample_content.sample_fields({"target_output_spec": spec}, {})

    assert type(sample_content.field_value(field)) is kind


@pytest.mark.parametrize(
    ("ftype", "expected"),
    [("list[date]", "2026-03-14"), ("list[LineItem]", {"item": "Item 1", "quantity": 2})],
)
def test_a_list_holds_what_its_type_says(ftype, expected):
    spec = {"fields": ["entries"], "field_types": {"entries": ftype}}
    (field,) = sample_content.sample_fields({"target_output_spec": spec}, {})

    assert sample_content.field_value(field)[0] == expected


@pytest.mark.parametrize(
    ("key", "ftype", "description", "expected"),
    [
        ("shift_date", "str", "Date of the shift as DD.MM.YYYY", "14.03.2026"),
        ("shift_date", "date", "MM/DD/YYYY", "03/14/2026"),
        ("started_at", "datetime", "Start as YYYY-MM-DD HH:MM", "2026-03-14 07:45"),
        ("started_at", "str", "YYYY-MM-DDTHH:MM", "2026-03-14 07:45"),
        ("season", "str", "Year as YYYY", "2026"),
        ("season", "int", "Year as YYYY", 2026),
        ("case_number", "str", "Case number in the form CASE-YYYY-NNN", "CASE-2026-0412"),
        # What a name ends with goes before a word in it.
        ("delivery_note_number", "str", "", "DELIVERY-2026-0412"),
        ("reason_code", "str", "", "REASON-2026-0412"),
        ("contact_phone_number", "str", "", "+358 40 000 0000"),
        # An amount the spec types as text, or not at all.
        ("total_amount", "str", "", "1245.50"),
        ("quantity", "str | null", "", "24"),
        # A remark about the field is not its value.
        ("worker_name", "str", "Name of the worker (first and last name)", "Alex Example"),
        ("invoice_number", "str", "Null if missing (never guessed, or null)", "INVOICE-2026-0412"),
    ],
)
def test_a_value_fits_the_name_and_the_described_form(key, ftype, description, expected):
    spec = {
        "fields": [key],
        "field_types": {key: ftype},
        "field_descriptions": {key: description},
    }
    (field,) = sample_content.sample_fields({"target_output_spec": spec}, {})

    assert sample_content.field_value(field) == expected


@pytest.mark.parametrize(
    ("ftype", "allowed", "expected"),
    [
        ("list[str]", ["a", "b", "c"], [["a", "b"], ["b", "c"]]),
        ("list of integers", ["1", "2"], [[1, 2], [2, 1]]),
        ("list[str]", ["only"], [["only"], ["only"]]),
        ("int", [1, 2, 3], [1, 2]),
        ("int | null", ["1", "2"], [1, 2]),
        ("number", [0.125, 2], [0.125, 2.0]),
        ("bool", [True, False], [True, False]),
        ("bool", ["no", "yes"], [False, True]),
        ("str", ["1", "2"], ["1", "2"]),
        # An allowed value the type does not fit is still the agreed one.
        ("bool", ["Pass", "Fail"], ["Pass", "Fail"]),
        ("int", ["low", "high"], ["low", "high"]),
        ("number", ["nan", "inf"], ["nan", "inf"]),
    ],
)
def test_an_allowed_value_has_the_fields_type(ftype, allowed, expected):
    spec = {"fields": ["f"], "field_types": {"f": ftype}, "allowed_values": {"f": allowed}}
    (field,) = sample_content.sample_fields({"target_output_spec": spec}, {})

    values = [sample_content.field_value(field, row) for row in range(2)]
    # The types too: 1 == True in Python, and not in the example JSON.
    assert json.dumps(values) == json.dumps(expected)


def test_an_allowed_number_is_written_with_all_its_decimals():
    assert [sample_content.as_text(v) for v in (0.125, 0.5, 12.0)] == ["0.125", "0.50", "12.00"]


@pytest.mark.parametrize(
    ("description", "expected"),
    [
        ("Kind of task, e.g. picking, packing or receiving", ["picking", "packing", "receiving"]),
        ("Tehtävän tyyppi, esim. keräily tai pakkaus", ["keräily", "pakkaus"]),
        ("The channel (email, phone, chat)", ["email", "phone", "chat"]),
        ("Free text describing what happened", []),
        # A value keeps its own full stops, commas and slashes.
        ("Amount with currency, e.g. 1,250.00 EUR or 80 EUR", ["1,250.00 EUR", "80 EUR"]),
        ("Sender, e.g. info@example.com. Never a phone number.", ["info@example.com"]),
        ("Unit of measure, such as kg/m2, pcs", ["kg/m2", "pcs"]),
        ("Kind of task (picking/packing or receiving)", ["picking", "packing", "receiving"]),
        # Remarks and rules about the field.
        ("Street address (street, postal code, city)", []),
        ("What the customer would like to change", []),
        ("Worker name, like on the roster", []),
        ("Contact e-mail, e.g. alex@firm.fi", ["alex@firm.fi"]),
        ("Status (open, closed, or null if missing)", ["open", "closed"]),
    ],
)
def test_the_examples_a_description_names(description, expected):
    assert sample_content.description_examples(description) == expected
