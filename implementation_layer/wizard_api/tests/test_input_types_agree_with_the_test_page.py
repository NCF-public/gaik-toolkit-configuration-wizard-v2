"""The PoC tab, the package's own test page and its run agree on the files of an input.

The scaffolder (solution_wizard/src/solution_wizard/scaffolder.py) decides which file
endings the downloaded test page offers for an input type (``_INPUT_KINDS``) and which
ones a generic package's loaders look for, and its page takes, for a file the blueprint
has the user upload (``_UPLOAD_KINDS``); ``input_content`` decides what the PoC tab
accepts for the same words. The table check reads the scaffolder's source, so it runs
without the solution_wizard package; the upload checks build the loaders and the page's
inputs with it.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from wizard_api.services import input_content

SCAFFOLDER = (
    Path(__file__).resolve().parents[2]
    / "solution_wizard"
    / "src"
    / "solution_wizard"
    / "scaffolder.py"
)


def _scaffolder_table_endings() -> dict[str, set[str]]:
    tree = ast.parse(SCAFFOLDER.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "_INPUT_KINDS" for t in node.targets)
            and isinstance(node.value, ast.Dict)
        ):
            out = {}
            for key, value in zip(node.value.keys, node.value.values):
                try:
                    kind, endings = ast.literal_eval(value)
                except ValueError:
                    continue  # a name such as _AUDIO_SUFFIXES: not a table
                if kind == "table":
                    out[ast.literal_eval(key)] = set(endings)
            return out
    raise AssertionError("_INPUT_KINDS not found in the scaffolder")


def test_each_table_word_takes_the_same_endings_on_both_pages():
    endings = _scaffolder_table_endings()
    assert {"csv", "xlsx", "excel"} <= set(endings)
    for word, page in endings.items():
        tab = {
            ext
            for kind in input_content._CONTRACT_WORDS[word]
            for ext in input_content.KINDS[kind].extensions
        }
        assert page == tab, word


# ---------------------------------------------------------------------------
# A file the blueprint has the user upload
# ---------------------------------------------------------------------------

WORDS = sorted(input_content._CONTRACT_WORDS)


def _draft(upload_types: list[str], input_types: list[str]) -> dict:
    return {
        "artifacts": {
            f"upload_{n}": {"type": word, "source": "user_upload"}
            for n, word in enumerate(upload_types)
        },
        "technical_spec": {"input_types": list(input_types)},
    }


def _blueprint(draft: dict):
    """What the scaffolder's input functions read of a blueprint, from the same draft."""
    return SimpleNamespace(
        artifacts={
            key: SimpleNamespace(type=a["type"], source=a["source"])
            for key, a in draft["artifacts"].items()
        },
        technical_spec=draft["technical_spec"],
    )


def _tab_endings(draft: dict) -> set[str]:
    """The endings the PoC tab accepts for the session because its contract names them."""
    return {
        ext
        for kind in input_content.contract_kinds(draft)
        for ext in input_content.KINDS[kind].extensions
    }


def _loader_endings(draft: dict) -> set[str]:
    """The endings the generated run_poc.py's loaders look for in sample_input/."""
    scaffolder = pytest.importorskip("solution_wizard.scaffolder")
    code = scaffolder._build_input_loaders(_blueprint(draft))
    found = re.findall(r"_find_input\(sample_dir, (\(.*?\)), hints=", code)
    assert len(found) == len(draft["artifacts"]), code
    return {ext for endings in found for ext in ast.literal_eval(endings)}


def _page_endings(draft: dict) -> set[str] | None:
    """The endings the package's test page takes; None when it takes any file."""
    scaffolder = pytest.importorskip("solution_wizard.scaffolder")
    inputs = scaffolder._page_inputs(_blueprint(draft), "_generic", "en")
    if any(not i["extensions"] for i in inputs):
        return None
    return {ext for i in inputs for ext in i["extensions"]}


def _input_kind(word: str) -> str | None:
    """The scaffolder's input kind for a word: audio, document, text, table or data."""
    scaffolder = pytest.importorskip("solution_wizard.scaffolder")
    known = scaffolder._upload_kind(word)
    return None if known is None else known[0]


def test_the_scaffolder_knows_every_word_the_tab_takes_for_an_upload():
    scaffolder = pytest.importorskip("solution_wizard.scaffolder")
    assert set(scaffolder._UPLOAD_KINDS) >= set(WORDS)


@pytest.mark.parametrize("word", WORDS)
def test_a_file_the_tab_takes_for_an_upload_is_one_its_loader_and_page_read(word):
    # A new generic package with one upload of this type: a "document" upload takes
    # notes.txt in the PoC tab, so the run must find it and the page must take it.
    draft = _draft([word], [word])
    tab = _tab_endings(draft)
    assert tab <= _loader_endings(draft), sorted(tab - _loader_endings(draft))
    page = _page_endings(draft)
    assert page is None or tab <= page, sorted(tab - page)


@pytest.mark.parametrize("upload", WORDS)
def test_a_declared_input_type_of_the_uploads_kind_is_read_by_its_loader(upload):
    # The tab accepts a file for the session: every type an upload or input_types
    # names. A PDF upload whose blueprint also declares images takes invoice.jpg in
    # the tab, so the upload's loader finds it. A declared type of another input kind
    # (a table or a text beside a PDF upload) has no loader of its own: the run reads
    # it only as the agent wires it, and it is not checked here.
    for declared in WORDS:
        if _input_kind(declared) != _input_kind(upload):
            continue
        draft = _draft([upload], [upload, declared])
        tab = _tab_endings(draft)
        loader = _loader_endings(draft)
        assert tab <= loader, (declared, sorted(tab - loader))
        page = _page_endings(draft)
        assert page is None or tab <= page, (declared, sorted(tab - page))


def test_the_page_of_an_upload_takes_no_ending_its_loader_does_not_look_for():
    for word in WORDS:
        draft = _draft([word], [word])
        assert _page_endings(draft) <= _loader_endings(draft), word


@pytest.mark.parametrize(
    "upload,input_types,name",
    [
        ("document", ["document"], "notes.txt"),
        ("document", ["document"], "notes.md"),
        ("pdf", ["pdf", "image"], "invoice.jpg"),
    ],
)
def test_a_file_the_tab_stored_is_found_by_the_run(upload, input_types, name):
    draft = _draft([upload], input_types)
    suffix = Path(name).suffix
    kind = input_content._BY_EXTENSION[suffix]
    assert kind in input_content.allowed_kinds(draft)
    assert suffix in _loader_endings(draft)
    assert suffix in _page_endings(draft)
