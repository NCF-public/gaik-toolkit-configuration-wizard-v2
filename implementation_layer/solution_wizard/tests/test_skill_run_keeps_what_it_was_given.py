"""What SKILL.md says a package does with the material it was given.

Each rule comes from a fault seen in the maintainers' cases (16 Dec 2026).
"""

from pathlib import Path

SKILL = " ".join(
    (Path(__file__).resolve().parents[1] / "SKILL.md").read_text(encoding="utf-8").split()
)


def test_saved_records_are_written_where_the_page_lists_them() -> None:
    assert "Every file the user should see lies directly in `output/`." in SKILL


def test_a_question_file_with_no_answer_is_not_processed() -> None:
    assert "counts as processed only when at least one of them got a result" in SKILL
