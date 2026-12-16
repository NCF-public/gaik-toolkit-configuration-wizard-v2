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


def test_a_reference_list_reaches_the_model_with_every_column() -> None:
    assert "gives the model every column of every row" in SKILL
    assert "Do not write your own description of a category" in SKILL


def test_a_list_has_limits_for_length_and_personal_data() -> None:
    assert "is left out of what the model gets" in SKILL
    assert "Never cut the list at its first rows." in SKILL
    assert "`LIST <file>: <n> of <m> rows given`" in SKILL


def test_a_matched_line_takes_its_code_from_the_list() -> None:
    assert "takes its code, name and unit from that row, in every output" in SKILL


def test_a_settled_question_stays_on_the_record() -> None:
    assert "also when a file in the same run answers it" in SKILL
    assert "the final record keeps a `resolved_issues` list" in SKILL


def test_an_answer_in_a_file_does_not_pass_the_reviewer_by() -> None:
    assert "Where the solution has a review step, such an answer is a proposal" in SKILL
    assert "the reviewer's decision settles it" in SKILL


def test_a_summary_names_the_numbers_it_is_about() -> None:
    assert "A summary keeps the identifiers." in SKILL
    assert "by name, never only by a code from a list" in SKILL


def test_a_test_decision_never_overrules_a_right_result() -> None:
    assert "Never overrule a result that is right" in SKILL
    assert "corrects one field with an invented value" not in SKILL


def test_going_on_means_a_test_decision_and_nothing_else() -> None:
    assert '("go on", "you decide", "make assumptions") is the permission for a test' in SKILL
    assert "never for leaving the items undecided" in SKILL
    assert "They stay undecided only when the user says that in so many words" in SKILL


def test_a_choice_is_checked_against_the_list_itself() -> None:
    assert "a result another row describes better is `not met`" in SKILL
