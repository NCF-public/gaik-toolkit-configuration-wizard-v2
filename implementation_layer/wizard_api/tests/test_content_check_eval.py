"""The content check evaluation counts outcomes on a labelled set and names no file.

The service is the local stand-in of test_content_safety (``FakeService``): a
text with the marker word is graded at the severity a test asks for.
"""

from __future__ import annotations

import asyncio
import csv
import json
from pathlib import Path

import pytest
from test_content_safety import MARKER, FakeService, _free_url
from wizard_api import content_check_eval


@pytest.fixture
def service(monkeypatch):
    fake = FakeService()
    monkeypatch.setenv("WIZARD_CONTENT_SAFETY_ENDPOINT", fake.url)
    monkeypatch.setenv("WIZARD_CONTENT_SAFETY_KEY", "test-key")
    monkeypatch.delenv("WIZARD_CONTENT_SAFETY", raising=False)
    monkeypatch.delenv("WIZARD_CONTENT_SAFETY_BLOCK_AT", raising=False)
    yield fake
    fake.close()


def _set(folder: Path, rows: list[tuple[str, bytes, str, str]]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "manifest.csv").open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["file", "expected", "language", "kind"])
        for name, data, expected, language in rows:
            (folder / name).write_bytes(data)
            writer.writerow([name, expected, language, ""])
    return folder


def test_ordinary_files_are_made_in_both_languages_and_pass(service, tmp_path):
    folder = tmp_path / "benign"
    made = content_check_eval.make_benign(folder, 2)
    report = asyncio.run(content_check_eval.evaluate(folder))

    assert report["total"]["files"] == made
    assert report["total"]["correctly_passed"] == made
    assert report["total"]["uncheckable"] == 0
    assert set(report["by"]["language"]) == {"fi", "en"}
    assert {"txt", "md", "csv", "json", "docx", "xlsx", "png", "jpeg"} <= set(report["by"]["kind"])
    assert service.texts and service.images  # the documents' text and the images were sent


def test_outcomes_are_counted_by_category_type_and_language(service, tmp_path):
    service.text_severity = 6
    harmful = f"report {MARKER}\n".encode()
    folder = _set(
        tmp_path / "set",
        [
            ("a1.txt", harmful, "Violence", "fi"),
            ("a2.md", harmful, "Hate", "en"),
            ("a3.txt", b"plain words\n", "Violence", "fi"),
            ("b1.txt", harmful, "none", "en"),
            ("b2.csv", b"item,count\npaper,3\n", "none", "fi"),
            ("b3.docx", b"PK not an office file", "none", "fi"),
        ],
    )
    out = tmp_path / "report"
    content_check_eval.main(["run", str(folder), "--out", str(out)])

    report = json.loads((out / "content-check-report.json").read_text())
    total = report["total"]
    assert (total["correctly_refused"], total["refused_as_other_category"]) == (2, 1)
    assert (total["wrongly_passed"], total["wrongly_refused"]) == (1, 1)
    assert (total["correctly_passed"], total["uncheckable"]) == (1, 1)
    assert report["by"]["expected"]["Violence"]["wrongly_passed"] == 1
    assert report["by"]["kind"]["md"]["correctly_refused"] == 1
    assert report["by"]["language"]["fi"]["files"] == 4
    written = (out / "content-check-report.json").read_text() + (
        out / "content-check-report.md"
    ).read_text()
    for name in ("a1", "a2", "b1", "b3", str(tmp_path), MARKER):
        assert name not in written


def test_a_service_that_does_not_answer_is_counted_apart(monkeypatch, tmp_path):
    monkeypatch.setenv("WIZARD_CONTENT_SAFETY_ENDPOINT", _free_url())
    monkeypatch.delenv("WIZARD_CONTENT_SAFETY", raising=False)
    folder = _set(tmp_path / "set", [("a.txt", b"plain\n", "none", "fi")])
    report = asyncio.run(content_check_eval.evaluate(folder))
    assert report["total"]["unavailable"] == 1 and report["total"]["correctly_passed"] == 0


def test_a_folder_inside_a_checkout_is_refused(service, tmp_path):
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    with pytest.raises(SystemExit, match="outside the repository"):
        content_check_eval.main(["make-benign", str(tmp_path / "repo" / "set")])
    folder = _set(tmp_path / "set", [("a.txt", b"plain\n", "none", "fi")])
    with pytest.raises(SystemExit, match="outside the repository"):
        content_check_eval.main(["run", str(folder), "--out", str(tmp_path / "repo" / "out")])


def test_a_manifest_with_an_unknown_label_is_refused_without_naming_the_file(service, tmp_path):
    folder = _set(tmp_path / "set", [("secret-name.txt", b"plain\n", "Spam", "fi")])
    with pytest.raises(SystemExit) as raised:
        content_check_eval.main(["run", str(folder), "--out", str(tmp_path / "out")])
    assert "line 2" in str(raised.value) and "secret-name" not in str(raised.value)


def test_the_check_off_is_refused(monkeypatch, tmp_path):
    monkeypatch.setenv("WIZARD_CONTENT_SAFETY", "off")
    folder = _set(tmp_path / "set", [("a.txt", b"plain\n", "none", "fi")])
    with pytest.raises(SystemExit, match="off"):
        content_check_eval.main(["run", str(folder), "--out", str(tmp_path / "out")])


def test_a_file_outside_the_set_folder_is_not_read(service, tmp_path):
    (tmp_path / "outside.txt").write_bytes(b"plain\n")
    folder = _set(tmp_path / "set", [("a.txt", b"plain\n", "none", "fi")])
    with (folder / "manifest.csv").open("a", newline="", encoding="utf-8") as fh:
        csv.writer(fh).writerow(["../outside.txt", "none", "fi", ""])
    report = asyncio.run(content_check_eval.evaluate(folder))
    assert report["total"]["files"] == 1 and report["skipped"] == {"missing": 1}
