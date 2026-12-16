"""What SKILL.md says so that a reviewer's correction reaches the final output.

Each rule comes from a fault seen in the maintainers' case 3 (16 Dec 2026): a corrected
measurement and a status in the reviewer's own words had no field, and a serial number nobody
had kept the report from being finished.
"""

from pathlib import Path

SKILL = " ".join(
    (Path(__file__).resolve().parents[1] / "SKILL.md").read_text(encoding="utf-8").split()
)


def test_the_output_has_room_for_a_correction() -> None:
    assert "a correction can only be written to a field that exists" in SKILL
    assert "(`measured_value`) beside its result" in SKILL
    assert "optional `reviewer_notes` field (text), shown in every output a person reads" in SKILL


def test_an_assumed_status_list_is_not_closed() -> None:
    assert "only when the user gave the list or a later step branches on the value" in SKILL
    assert "so the reviewer can write the status in their own words" in SKILL


def test_a_correction_without_a_field_goes_into_the_notes() -> None:
    assert "goes into `reviewer_notes` where the schema has it, never only into `comment`" in SKILL


def test_a_corrected_value_is_not_worked_out_again() -> None:
    assert "except a field the person corrected: that one keeps the person's value" in SKILL


def test_a_value_nobody_has_does_not_hold_the_item_forever() -> None:
    assert 'the answer `"not available"` in `answers` leaves the field empty' in SKILL
    assert (
        "Only the person gives it, or a test decision they permitted (Phase 11.2), never the run"
        in SKILL
    )


def test_a_file_of_corrections_belongs_to_the_review() -> None:
    assert "is the reviewer's answer at the review, not an input of the draft" in SKILL
    assert "The draft is made without it, so the review shows what is missing" in SKILL


def test_no_correction_is_silently_left_out() -> None:
    assert "A correction that no field takes is `not met`, not a side remark" in SKILL
    assert "Never make the second pass with a correction silently left out." in SKILL


def test_an_input_never_writes_the_reviewer_notes() -> None:
    assert "code empties it after the extraction, before anything is proposed" in SKILL


def test_a_customers_reply_stays_an_input() -> None:
    assert "A file from anyone else (a customer's reply, agreed details" in SKILL


def test_not_available_is_never_written_as_a_value() -> None:
    assert "this one answer is never written into the record, also with `correct`" in SKILL


def test_a_test_decision_does_not_invent_a_value_nobody_has() -> None:
    assert 'a value no input has gets the answer "not available" (Phase 10)' in SKILL


def test_going_on_adds_the_missing_field() -> None:
    assert '"go on" is a yes, and the changed fields still go to Gate 1' in SKILL


def test_the_schema_generator_does_not_close_an_assumed_list() -> None:
    assert 'Introduce them with "for example" there and in `extraction_requirements.md`' in SKILL
    assert "generated field is `str` and not a `Literal`" in SKILL


def test_a_report_gets_no_section_for_the_reviewer() -> None:
    assert "not a report, whose `fields` are its sections: add none of these there" in SKILL


def test_the_first_pass_empties_the_reviewer_notes() -> None:
    first_pass = SKILL[SKILL.index("1. **First pass, no decision yet.**") :]
    first_pass = first_pass[: first_pass.index("2. **The decision**")]
    assert "the code empties it before `proposed` is written" in first_pass


def test_a_reader_sees_that_a_value_is_not_available() -> None:
    assert (
        "make the PDF from a copy of the record with those words in the field, never the result JSON"
        in SKILL
    )


def test_a_value_is_worked_out_again_without_a_model() -> None:
    assert "is worked out again in code after the corrections, never by a new model call" in SKILL


def test_only_a_persons_decision_makes_a_report_reviewed() -> None:
    assert "gets `reviewed=True` in `write_pdf_report`" in SKILL
    assert "approved or corrected by the person, never for a `TEST DECISION`" in SKILL


def test_the_generated_pdf_call_is_told_of_the_review() -> None:
    assert "its `write_pdf_report` call gets `reviewed` (Phase 10)" in SKILL


def test_the_reviewer_is_told_that_not_available_is_an_answer() -> None:
    rule = SKILL[SKILL.index('the answer `"not available"` in `answers`') :]
    assert rule.index("The question says that this answer is possible") < rule.index(
        "reviewed=True"
    )
