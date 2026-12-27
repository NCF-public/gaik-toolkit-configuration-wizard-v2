"""The wizard's whole instructions as one text, for tests that check what they say.

SKILL.md is the hub the agent always reads; the steps' own instructions are in
`phases/`, read in the order of their file names. A test that looks for a rule
reads them all, so it does not care which file the rule is in.
"""

from __future__ import annotations

from pathlib import Path

WIZARD = Path(__file__).resolve().parents[1]


def instruction_files() -> list[Path]:
    """SKILL.md, then every phase file in order."""
    return [WIZARD / "SKILL.md", *sorted((WIZARD / "phases").glob("*.md"))]


def instructions_text() -> str:
    """The text of SKILL.md and every phase file, one after the other."""
    return "\n".join(path.read_text(encoding="utf-8") for path in instruction_files())
