"""SKILL.md is a hub; each phase's instructions are in one file under phases/.

The agent reads SKILL.md and then the file its table names for the phase it is
in. These tests keep the table and the files in step: a file the table names
exists, every phase file is in the table, and each phase and gate heading is in
exactly one file, so no phase is lost or found in two places.
"""

from __future__ import annotations

import re

from wizard_instructions import WIZARD, instruction_files

SKILL = (WIZARD / "SKILL.md").read_text(encoding="utf-8")
PHASE_FILES = sorted((WIZARD / "phases").glob("*.md"))


def _table_files() -> list[str]:
    table = SKILL[SKILL.index("## Where each phase's instructions are") :]
    return re.findall(r"`(phases/[^`]+\.md)`", table.split("\n---", 1)[0])


def test_the_table_names_every_phase_file_and_only_those() -> None:
    named = _table_files()
    assert named, "SKILL.md has no table of phase files"
    assert sorted(named) == [f"phases/{p.name}" for p in PHASE_FILES]


def test_the_table_lists_the_phases_in_the_order_they_run() -> None:
    assert _table_files() == sorted(_table_files())


def test_each_phase_and_gate_heading_is_in_exactly_one_file() -> None:
    headings = [
        "## Phase 1:",
        "## Phase 2:",
        "## Phase 3:",
        "## Gate 1:",
        "## Phase 3.5:",
        "## Phase 4:",
        "## Phase 5:",
        "## Phase 6:",
        "## Gate 2:",
        "## Phase 10:",
        "## Phase 11:",
        "## Phase 12:",
        "## Phase 13:",
    ]
    for heading in headings:
        holders = [
            path.name
            for path in instruction_files()
            if any(
                line.startswith(heading) for line in path.read_text(encoding="utf-8").split("\n")
            )
        ]
        assert len(holders) == 1, (heading, holders)
    assert not any(line.startswith("## Phase ") for line in SKILL.split("\n")), (
        "a phase's instructions belong in its file under phases/, not in SKILL.md"
    )


def test_every_phase_file_sends_the_reader_to_skill_md_first() -> None:
    for path in PHASE_FILES:
        start = " ".join(path.read_text(encoding="utf-8").split("\n\n", 2)[1].split())
        assert "SKILL.md comes first" in start, path.name


def test_skill_md_says_to_read_a_phase_file_whole_before_acting() -> None:
    table = " ".join(SKILL[SKILL.index("## Where each phase's instructions are") :].split())
    assert "Read a phase's file, the whole file, before you act in that phase" in table
    assert "read that file before you follow it" in table
    assert "A session that resumes after a restart" in table
