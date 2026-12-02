"""The PoC tab and the package's own test page take the same table files.

The scaffolder (solution_wizard/src/solution_wizard/scaffolder.py, ``_INPUT_KINDS``)
decides which file endings the downloaded test page offers for an input type;
``input_content`` decides what the PoC tab accepts for the same word. Read from
the scaffolder's source, so this runs without the solution_wizard package.
"""

from __future__ import annotations

import ast
from pathlib import Path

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
