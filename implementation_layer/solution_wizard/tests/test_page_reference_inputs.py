"""Lookup files on the package's test page.

A wired pattern's fixed run reads only its primary document or recording, so its
page offers no lookup file, declared or not (#409). A package that marks an
input "reference" in ui/solution.json gets one beside its primary input, and
the page's server handles it as the tests below the first ones check.
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).parent))

from solution_wizard.blueprint import Artifact, Blueprint  # noqa: E402
from test_package_test_page import EXAMPLES, Page, _scaffold  # noqa: E402

PATTERNS = [
    ("document_extraction_blueprint.json", "invoice.pdf"),
    ("incident_reporting_blueprint.json", "report.wav"),
    ("rag_workflow_blueprint.json", "policy.pdf"),
]


def blueprint(example, declaration="input_types", kind="csv"):
    bp = Blueprint.from_file(EXAMPLES / example)
    if declaration == "input_types":
        bp.technical_spec["input_types"] = [*bp.technical_spec["input_types"], kind, kind]
    else:
        bp.artifacts["client_reference"] = Artifact(type=kind, source="user_upload", optional=False)
    return bp


def _with_lookup(tmp_path, example):
    """A wired package whose page marks a table as a lookup beside its primary input."""
    poc = _scaffold(tmp_path, blueprint(example))
    path = poc / "ui/solution.json"
    described = json.loads(path.read_text(encoding="utf-8"))
    described["inputs"].append(
        {
            "kind": "table",
            "label": "A table file",
            "extensions": [".csv"],
            "multiple": True,
            "reference": True,
        }
    )
    path.write_text(json.dumps(described), encoding="utf-8")
    return poc


@pytest.mark.parametrize("example,primary", PATTERNS)
@pytest.mark.parametrize("declaration", ["input_types", "artifact"])
@pytest.mark.parametrize("kind,extension", [("csv", ".csv"), ("xlsx", ".xlsx"), ("json", ".json")])
def test_a_wired_page_offers_no_lookup_file_its_run_never_reads(
    tmp_path, example, primary, declaration, kind, extension
):
    poc = _scaffold(tmp_path, blueprint(example, declaration, kind))
    described = json.loads((poc / "ui/solution.json").read_text(encoding="utf-8"))
    assert len(described["inputs"]) == 1
    assert extension not in described["inputs"][0]["extensions"]
    assert primary.rsplit(".", 1)[-1] in {
        ext.lstrip(".") for ext in described["inputs"][0]["extensions"]
    }
    assert not any(i.get("reference") for i in described["inputs"])


@pytest.mark.parametrize("example,primary", PATTERNS)
def test_a_marked_lookup_reaches_the_run_beside_its_primary_input(tmp_path, example, primary):
    served = Page(_with_lookup(tmp_path, example))
    (served.poc / "run_poc.py").write_text(
        "import csv, json\n"
        "from pathlib import Path\n"
        "with Path('sample_input/clients.csv').open() as source:\n"
        "    client = next(csv.DictReader(source))\n"
        f"assert Path('sample_input/{primary}').read_bytes() == b'primary input'\n"
        "Path('output/client_result.json').write_text(json.dumps(client))\n",
        encoding="utf-8",
    )
    try:
        status, answer = served.run(
            files=[(primary, b"primary input"), ("clients.csv", b"id,name\nC17,Example Client\n")],
            question="Find client C17",
        )
        assert status == 200 and answer["ok"], answer
        assert answer["result"] == {"id": "C17", "name": "Example Client"}
        status, refused = served.run(
            files=[(primary, b"primary input"), ("payload.exe", b"refused")]
        )
        assert status == 400 and refused["error"]["code"] == "bad_extension"
    finally:
        served.close()


@pytest.mark.parametrize("example,primary", PATTERNS)
@pytest.mark.parametrize("declared", [False, True])
def test_a_lookup_file_the_page_does_not_offer_is_refused(tmp_path, example, primary, declared):
    bp = blueprint(example) if declared else Blueprint.from_file(EXAMPLES / example)
    served = Page(_scaffold(tmp_path, bp))
    try:
        status, answer = served.run(files=[(primary, b"primary"), ("clients.csv", b"id,name\n")])
        assert status == 400 and answer["error"]["code"] == "bad_extension"
    finally:
        served.close()


def test_generated_lookup_shaped_outputs_and_unknown_types_do_not_widen_uploads(tmp_path):
    bp = Blueprint.from_file(EXAMPLES / "document_extraction_blueprint.json")
    bp.technical_spec["input_types"].append("custom_unknown_type")
    bp.artifacts["generated_table"] = Artifact(
        type="csv", source="generated", produced_by=bp.workflow.steps[-1].id, optional=False
    )
    described = json.loads(
        (_scaffold(tmp_path, bp) / "ui/solution.json").read_text(encoding="utf-8")
    )
    assert all(i["extensions"] for i in described["inputs"])
    assert ".csv" not in {ext for i in described["inputs"] for ext in i["extensions"]}


@pytest.mark.parametrize("example,primary", PATTERNS)
def test_a_lookup_file_alone_is_refused(tmp_path, example, primary):
    served = Page(_with_lookup(tmp_path, example))
    try:
        status, refused = served.run(
            files=[("clients.csv", b"id,name\n")], question="Find client C17"
        )
        assert status == 400 and refused["error"]["code"] == "no_primary", refused
    finally:
        served.close()


def test_an_example_lookup_is_no_document_to_ask_of(tmp_path):
    poc = _with_lookup(tmp_path, "rag_workflow_blueprint.json")
    (poc / "sample_input").mkdir(exist_ok=True)
    for path in (poc / "sample_input").iterdir():
        path.unlink()
    (poc / "sample_input" / "clients.csv").write_text("id,name\n", encoding="utf-8")
    served = Page(poc)
    try:
        status, refused = served.run(question="Find client C17")
        assert status == 400 and refused["error"]["code"] == "no_documents", refused
    finally:
        served.close()


@pytest.mark.parametrize("example,primary", PATTERNS[:2])
def test_a_second_main_file_is_refused_where_the_run_reads_one(tmp_path, example, primary):
    served = Page(_with_lookup(tmp_path, example))
    try:
        second = f"b_{primary}"
        status, refused = served.run(
            files=[(primary, b"first"), (second, b"second"), ("clients.csv", b"id\n")]
        )
        assert status == 400 and refused["error"]["code"] == "one_file", refused
        assert primary in refused["error"]["message"] and second in refused["error"]["message"]
        # Several lookups beside one main file are taken.
        status, answer = served.run(
            files=[(primary, b"first"), ("a.csv", b"id\n"), ("b.csv", b"id\n")]
        )
        assert status == 200, answer
    finally:
        served.close()


def test_an_input_that_takes_any_file_takes_a_second_one_too(tmp_path):
    poc = _scaffold(tmp_path, blueprint("document_extraction_blueprint.json"))
    path = poc / "ui/solution.json"
    described = json.loads(path.read_text(encoding="utf-8"))
    described["inputs"].append({"kind": "file", "label": "Any", "extensions": [], "multiple": True})
    path.write_text(json.dumps(described), encoding="utf-8")
    served = Page(poc)
    try:
        # The page keeps both, as two inputs take a .pdf: the server takes both too.
        status, answer = served.run(files=[("a.pdf", b"one"), ("b.pdf", b"two")])
        assert status == 200, answer
    finally:
        served.close()


def test_an_input_of_any_file_that_takes_one_refuses_a_second(tmp_path):
    poc = _scaffold(tmp_path, blueprint("document_extraction_blueprint.json"))
    path = poc / "ui/solution.json"
    described = json.loads(path.read_text(encoding="utf-8"))
    described["inputs"] = [{"kind": "file", "label": "Any", "extensions": [], "multiple": False}]
    path.write_text(json.dumps(described), encoding="utf-8")
    served = Page(poc)
    try:
        # The page keeps the last one: the server refuses two.
        status, refused = served.run(files=[("a.pdf", b"one"), ("b.txt", b"two")])
        assert status == 400 and refused["error"]["code"] == "one_file", refused
    finally:
        served.close()


def test_a_search_still_takes_several_documents(tmp_path):
    served = Page(_with_lookup(tmp_path, "rag_workflow_blueprint.json"))
    try:
        status, answer = served.run(
            files=[("a.pdf", b"%PDF"), ("b.pdf", b"%PDF"), ("clients.csv", b"id\n")],
            question="Find client C17",
        )
        assert status == 200, answer
        assert {"a.pdf", "b.pdf", "clients.csv"} <= set(answer["result"]["seen"])
    finally:
        served.close()


def test_the_original_is_shown_also_with_a_lookup_beside_it(tmp_path):
    served = Page(_with_lookup(tmp_path, "document_extraction_blueprint.json"))
    try:
        status, answer = served.run(files=[("invoice.pdf", b"%PDF"), ("clients.csv", b"id,name\n")])
        assert status == 200, answer
        assert [i["name"] for i in answer["inputs"]] == ["invoice.pdf"]
    finally:
        served.close()


def _generic(input_types):
    from test_hybrid_generic import _hybrid_blueprint

    bp = _hybrid_blueprint()
    bp.technical_spec["input_types"] = input_types
    bp.technical_spec["ui"] = {"include": True}
    bp.artifacts["client_reference"] = Artifact(type="csv", source="user_upload", optional=False)
    return bp


def test_a_lookup_artifact_does_not_narrow_a_generic_package_to_lookup_files(tmp_path):
    poc = _scaffold(tmp_path, _generic([]))
    described = json.loads((poc / "ui/solution.json").read_text(encoding="utf-8"))
    # No input type is declared: any file, so the package's own document is taken.
    assert [i["extensions"] for i in described["inputs"]] == [[]]


def test_a_generic_page_takes_a_table_without_the_other_uploads(tmp_path):
    # The page does not check that every file the blueprint uploads is there: the
    # run reads what it was given and says what it misses.
    poc = _scaffold(tmp_path, _generic(["pdf"]))
    described = json.loads((poc / "ui/solution.json").read_text(encoding="utf-8"))
    assert {i["kind"] for i in described["inputs"]} == {"document", "audio", "table"}
    # A pipeline the agent wires decides itself what it needs: nothing is a mere lookup.
    served = Page(poc)
    try:
        status, answer = served.run(files=[("clients.csv", b"id,name")])
        assert status == 200, answer
    finally:
        served.close()


@pytest.mark.parametrize("declared", [["text"], ["csv"], ["pdf"]])
def test_a_generic_package_takes_every_file_it_has_the_user_upload(tmp_path, declared):
    # The blueprint has the user upload a recording, a PDF and a table; input_types
    # names only some of them. The page still takes its own document and recording.
    poc = _scaffold(tmp_path, _generic(declared))
    described = json.loads((poc / "ui/solution.json").read_text(encoding="utf-8"))
    offered = {ext for i in described["inputs"] for ext in i["extensions"]}
    assert {".pdf", ".wav", ".csv"} <= offered
    served = Page(poc)
    try:
        for name in ("contract.pdf", "call.wav"):
            status, answer = served.run(files=[(name, b"primary input")])
            assert status == 200, (name, answer)
        status, refused = served.run(files=[("payload.exe", b"refused")])
        assert status == 400 and refused["error"]["code"] == "bad_extension", refused
    finally:
        served.close()


def test_a_generic_package_of_tables_only_still_says_so(tmp_path):
    bp = _generic([])
    bp.artifacts = {"client_reference": bp.artifacts["client_reference"]}
    described = json.loads(
        (_scaffold(tmp_path, bp) / "ui/solution.json").read_text(encoding="utf-8")
    )
    assert [i["extensions"] for i in described["inputs"]] == [[".csv"]]


def test_typed_text_goes_with_a_lookup_file(tmp_path):
    poc = _scaffold(tmp_path, _generic(["text"]))
    path = poc / "ui/solution.json"
    described = json.loads(path.read_text(encoding="utf-8"))
    for item in described["inputs"]:
        item["reference"] = item["kind"] == "table"
    path.write_text(json.dumps(described), encoding="utf-8")
    served = Page(poc)
    try:
        status, answer = served.run(files=[("clients.csv", b"id,name")], text="Client C17")
        assert status == 200, answer
        status, refused = served.run(files=[("clients.csv", b"id,name")])
        assert status == 400 and refused["error"]["code"] == "no_primary", refused
    finally:
        served.close()


def _served_run(poc, files):
    served = Page(poc)
    try:
        return served.run(files=files)
    finally:
        served.close()


@pytest.mark.parametrize("unknown", ["sensor_feed", "html", "url", "embeddings"])
def test_an_upload_type_the_page_does_not_know_takes_no_file(tmp_path, unknown):
    bp = _generic(["pdf"])
    bp.artifacts["other_upload"] = Artifact(type=unknown, source="user_upload", optional=False)
    poc = _scaffold(tmp_path, bp)
    described = json.loads((poc / "ui/solution.json").read_text(encoding="utf-8"))
    assert all(i["extensions"] for i in described["inputs"]), described["inputs"]
    status, refused = _served_run(poc, [("payload.exe", b"refused")])
    assert status == 400 and refused["error"]["code"] == "bad_extension", refused


def test_a_structured_json_upload_is_a_json_file(tmp_path):
    bp = _generic(["pdf"])
    bp.artifacts["settings"] = Artifact(
        type="structured_json", source="user_upload", optional=False
    )
    described = json.loads(
        (_scaffold(tmp_path, bp) / "ui/solution.json").read_text(encoding="utf-8")
    )
    assert [".json"] in [i["extensions"] for i in described["inputs"]]


def test_a_second_file_of_one_upload_is_refused(tmp_path):
    # The generic run's loader reads the first of several files of one upload.
    poc = _scaffold(tmp_path, _generic(["audio", "pdf"]))
    status, refused = _served_run(
        poc, [("a.wav", b"one"), ("b.wav", b"two"), ("contract.pdf", b"%PDF")]
    )
    assert status == 400 and refused["error"]["code"] == "one_file", refused


def test_a_pdf_upload_takes_the_pdf_its_loader_reads(tmp_path):
    poc = _scaffold(tmp_path, _generic(["audio"]))
    status, refused = _served_run(poc, [("call.wav", b"audio"), ("contract.docx", b"PK")])
    assert status == 400 and refused["error"]["code"] == "bad_extension", refused
    status, answer = _served_run(poc, [("call.wav", b"audio"), ("contract.pdf", b"%PDF")])
    assert status == 200, answer


def test_the_generic_loader_looks_for_the_endings_the_page_takes():
    from solution_wizard.scaffolder import _build_input_loaders

    loaders = _build_input_loaders(_generic(["pdf"]))
    assert '_find_input(sample_dir, (".csv",)' in loaders
    assert '_find_input(sample_dir, (".pdf",)' in loaders


def test_a_pdf_upload_reads_the_image_its_blueprint_also_declares(tmp_path):
    # The wizard API takes invoice.jpg for a session whose input types are PDF and
    # image, so the one document upload finds it and the page takes it.
    from solution_wizard.scaffolder import _build_input_loaders

    bp = _generic(["audio", "pdf", "image"])
    loaders = _build_input_loaders(bp)
    assert '_find_input(sample_dir, (".pdf", ".jpg", ".jpeg", ".png",' in loaders
    assert '_find_input(sample_dir, (".csv",)' in loaders
    poc = _scaffold(tmp_path, bp)
    status, answer = _served_run(poc, [("call.wav", b"audio"), ("invoice.jpg", b"\xff\xd8")])
    assert status == 200, answer
    status, refused = _served_run(poc, [("call.wav", b"audio"), ("contract.docx", b"PK")])
    assert status == 400 and refused["error"]["code"] == "bad_extension", refused


def test_a_document_upload_reads_the_text_files_the_wizard_takes_for_it():
    from solution_wizard.scaffolder import _build_input_loaders

    bp = _generic(["document"])
    bp.artifacts = {"notes": Artifact(type="document", source="user_upload", optional=False)}
    loaders = _build_input_loaders(bp)
    assert '".txt", ".md"' in loaders and '".pdf", ".docx"' in loaders


def test_a_promoted_hybrid_page_takes_one_recording_and_one_pdf(tmp_path, monkeypatch):
    from solution_wizard import scaffolder

    pattern = "hybrid_dataextractor_pymupdfparser_transcriber_831947a5"
    monkeypatch.setattr(scaffolder, "_derive_pattern_key", lambda blueprint: pattern)
    poc = _scaffold(tmp_path, _generic(["audio", "pdf"]))
    described = json.loads((poc / "ui/solution.json").read_text(encoding="utf-8"))
    assert described["pattern"] == pattern
    assert [(i["kind"], i["multiple"]) for i in described["inputs"]] == [
        ("audio", False),
        ("document", False),
    ]
    assert described["inputs"][1]["extensions"] == [".pdf"]
    for files, code in (
        ([("call.wav", b"a"), ("clients.csv", b"id\n")], "bad_extension"),
        ([("call.wav", b"a"), ("contract.docx", b"PK")], "bad_extension"),
        ([("a.wav", b"a"), ("b.wav", b"b")], "one_file"),
    ):
        status, refused = _served_run(poc, files)
        assert status == 400 and refused["error"]["code"] == code, (files, refused)
