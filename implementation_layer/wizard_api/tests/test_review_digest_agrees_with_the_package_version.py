"""The package's own digest of itself agrees with the server on what a download adds.

A PoC's review step ties a person's decision to ``package_digest`` (the scaffolded
``input_bundle.py``). The sandbox fetches a new zip of the package for each run, so a
file the server writes anew into each download must not be part of that digest, or the
second run never finds its decision.
"""

from pathlib import Path

import pytest

from wizard_api.services import poc_service

TEMPLATE = (
    Path(__file__).resolve().parents[2]
    / "solution_wizard"
    / "templates"
    / "poc"
    / "_common"
    / "input_bundle.py.tmpl"
)


@pytest.fixture
def helper():
    namespace: dict = {"__name__": "input_bundle"}
    exec(compile(TEMPLATE.read_text(encoding="utf-8"), "input_bundle.py", "exec"), namespace)
    return namespace


@pytest.mark.parametrize(
    "name",
    [poc_service.AI_MARKER_NAME, poc_service.MANIFEST_NAME, poc_service.UPLOADED_NAMES_FILE],
)
def test_a_file_the_server_writes_beside_the_package_is_not_in_its_digest(helper, tmp_path, name):
    assert not poc_service._in_version([name])
    (tmp_path / "run_poc.py").write_text("print(1)", encoding="utf-8")
    (tmp_path / name).write_text("first download", encoding="utf-8")
    first = helper["package_digest"](tmp_path)
    (tmp_path / name).write_text("second download", encoding="utf-8")

    assert helper["package_digest"](tmp_path) == first


def test_a_file_a_run_reads_is_in_both(helper, tmp_path):
    assert poc_service._in_version(["labels.json"])
    (tmp_path / "labels.json").write_text("{}", encoding="utf-8")
    first = helper["package_digest"](tmp_path)
    (tmp_path / "labels.json").write_text('{"a": 1}', encoding="utf-8")

    assert helper["package_digest"](tmp_path) != first
