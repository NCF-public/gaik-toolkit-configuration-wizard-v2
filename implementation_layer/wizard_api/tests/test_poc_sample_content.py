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


def test_a_table_field_gets_rows_in_the_document_and_the_json():
    fields = sample_content.sample_fields(
        {
            "target_output_spec": {
                "fields": ["order_id", "line_item.sku", "line_item.quantity"],
                "field_types": {"line_item.quantity": "int"},
            }
        },
        {},
    )

    lines = sample_content.record_lines(fields)
    record = sample_content.record(fields)

    assert lines[1] == "Line item:"
    assert lines[2].startswith("  1. Sku: SKU-") and "Quantity: 24" in lines[2]
    assert [set(row) for row in record["line_item"]] == [{"sku", "quantity"}] * 2


@pytest.mark.parametrize(
    ("description", "expected"),
    [
        ("Kind of task, e.g. picking, packing or receiving", ["picking", "packing", "receiving"]),
        ("Tehtävän tyyppi, esim. keräily tai pakkaus", ["keräily", "pakkaus"]),
        ("The channel (email, phone, chat)", ["email", "phone", "chat"]),
        ("Free text describing what happened", []),
    ],
)
def test_the_examples_a_description_names(description, expected):
    assert sample_content.description_examples(description) == expected
