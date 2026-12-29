"""What SKILL.md says about a PoC's answers: a human review step is built one fixed way,
the test run uses every test file, and the run is checked against what was agreed before
Gate 3.

These tests check the skill's text, not what an agent does with it."""

from wizard_instructions import instructions_text


def _section(start: str, end: str) -> str:
    text = instructions_text()
    return " ".join(text[text.index(start) : text.index(end, text.index(start))].split())


def test_a_human_review_step_has_one_fixed_file_contract() -> None:
    phase_10 = _section("## Phase 10", "## Phase 11")

    assert "A human review step is built one fixed way." in phase_10
    for name in (
        "output/pending_review.json",
        "output/review_decision.template.json",
        "sample_input/review_decision.json",
        "--decision <path>",
    ):
        assert name in phase_10
    for decision in ('"approve"', '"correct"', '"reject"'):
        assert decision in phase_10
    assert "PENDING REVIEW: <n> item(s)" in phase_10
    assert "REVIEW APPLIED:" in phase_10


def test_a_decision_file_alone_is_never_an_approval() -> None:
    phase_10 = _section("## Phase 10", "## Phase 11")

    assert "the file being there is never an approval" in phase_10
    assert "the run never answers its own question" in phase_10
    assert "No step after the review has run" in phase_10
    assert "writes every correction and answer into the record first" in phase_10
    assert "every output the blueprint names is written" in phase_10


def test_a_decision_from_the_chat_is_written_as_the_person_gave_it() -> None:
    phase_10 = _section("## Phase 10", "## Phase 11")
    rule = phase_10[phase_10.index("Write a decision from the chat as the person gave it") :]
    rule = rule[: rule.index("**Never change the package")]

    assert "are `approve` with empty `corrections` and `answers`" in rule
    assert "`correct` is only for a change the person asked for" in rule
    assert "never a value you worked out, found in an input or think they meant" in rule
    # A missing required field is the person's to settle: asked for, not filled in.
    # It comes first: an agent that read the approval rule first approved the empty field.
    missing = rule.index("required fields of the output schema that an item leaves empty")
    assert missing < rule.index("For an item with every required field")
    assert 'leave its `"decision": ""`' in rule and "ask for the value in one question" in rule

    check = _section("### 11.2 Check the run", "### 11.3 Refinement loop")
    assert "a plain approval is never written as a correction" in check


def test_a_pending_run_is_only_half_of_gate_3s_test_run() -> None:
    phase_10 = _section("## Phase 10", "## Phase 11")

    assert "it is only the first half of Gate 3's test run" in phase_10
    assert "a successful run for Gate 3's test run" not in phase_10


def test_the_test_run_uses_every_test_file() -> None:
    phase_10 = _section("## Phase 10", "## Phase 11")

    assert "The test run uses every test file." in phase_10
    assert "never only the first file or the first row of a list" in phase_10
    assert "INPUTS: processed <n> of <m>" in phase_10
    assert "has not passed, whatever its exit code" in phase_10


def test_the_run_is_checked_against_what_was_agreed_before_gate_3() -> None:
    check = _section("### 11.2 Check the run", "### 11.3 Refinement loop")

    assert "A run that ended without an error shows only that the package runs." in check
    for agreed in (
        "each field of the target output",
        "each business rule and decision point",
        "each `human_review` step",
        "each output the solution delivers",
    ):
        assert agreed in check
    assert "must show every test file processed" in check
    assert "the test is two runs" in check
    for verdict in ("`met`", "`not met`", "`not tested`"):
        assert verdict in check
    assert "Never report a run as passed from its exit code alone." in check
    assert "before you present Gate 3" in check


def test_a_decision_is_on_the_values_the_person_saw() -> None:
    phase_10 = _section("## Phase 10", "## Phase 11")

    assert "takes each item's record from the `proposed` values in the decision file" in phase_10
    assert "An item whose entry has no `proposed` stays pending" in phase_10
    assert '"input_sha256": "<hash of the input file>"' in phase_10
    assert "a file replaced under the same name is a new input" in phase_10
    assert '`{"package": "<digest>", "items": [{"item": "<same id>",' in phase_10
    assert "start from `output/review_decision.template.json` of the latest run" in phase_10
    for helper in (
        "package_digest(poc_dir)",
        "file_sha256(path)",
        "load_decision(",
        "item_is_stale(",
    ):
        assert helper in phase_10
    assert "do not write a digest of your own" in phase_10
    assert "loses no decision already made" in phase_10
    assert "`lines[1].quantity`" in phase_10
    assert "a field the schema has and the record left empty can be filled in" in phase_10


def test_fixed_packages_are_tested_as_their_runs_read_and_get_the_fixed_review_step() -> None:
    phase_10 = _section("## Phase 10", "## Phase 11")
    check = _section("### 11.2 Check the run", "### 11.3 Refinement loop")

    assert "prints no `INPUTS:` line" in phase_10
    assert "Take the files from `find_inputs(sample_dir" in phase_10
    assert "The fixed RAG package indexes every document in `sample_input/` in one run" in phase_10
    assert "packages, left as generated, read one file a run" in phase_10
    assert "and so must a fixed package you have changed" in check
    assert "document package left as generated reads one file a run" in check
    assert "a fixed RAG package indexes every document there" in check
    assert "leave its `run_poc.py` as generated, with two exceptions" in phase_10
    assert "an agreed requirement the fixed run cannot meet" in phase_10
    assert "the package is one you wire yourself from then on" in phase_10
    assert "has no review step as generated" in phase_10
    assert "add it to that `run_poc.py` before the handoff message" in phase_10
    assert "a sample no run has read is `not tested`" in check
    assert "also in a package that began as a fixed one" in check
    assert "the wizard's web app" in check


def test_the_run_check_compares_each_value_with_the_test_file() -> None:
    check = _section("### 11.2 Check the run", "### 11.3 Refinement loop")

    assert "compare the values with the test file itself, not only with the list" in check
    assert "each value the solution takes from the input" in check
    assert "in a review item (both values of a conflict, each candidate)" in check
    assert "must agree character for character apart from the agreed format" in check
    assert "`125.00` for an invoice that says `1 255,00 EUR` is `not met`" in check
    assert "grouping spaces or dots, a currency sign or code" in check
    assert "the digits and their order are what must agree" in check


def test_a_worked_out_value_is_not_looked_for_in_the_file() -> None:
    check = _section("### 11.2 Check the run", "### 11.3 Refinement loop")

    assert "A value the solution works out (a category, a decision, a sum it computes" in check
    assert "never as `not met` for not being there" in check


def test_the_file_is_the_reference_not_the_runs_own_reading() -> None:
    check = _section("### 11.2 Check the run", "### 11.3 Refinement loop")

    assert "read the file itself" in check
    assert "can carry the very mistake you are looking for" in check
    assert "compare with it only when you cannot read the file" in check
    assert "`not tested` for correctness against the file" in check


def test_a_difference_is_reported_without_the_users_values() -> None:
    check = _section("### 11.2 Check the run", "### 11.3 Refinement loop")

    assert "Report a difference by its file, its field and its kind" in check
    assert "leave the values themselves in the files" in check


def test_a_regenerated_run_poc_gets_its_review_step_back() -> None:
    phase_10 = _section("## Phase 10", "## Phase 11")
    loop = _section("### 11.3 Refinement loop", "## Phase 12")

    assert "writes the fixed file anew without the step: add it again" in phase_10
    assert "put back the review step of Phase 10 where the workflow has one" in loop


def test_a_fixed_rag_package_reviews_questions_not_documents() -> None:
    phase_10 = _section("## Phase 10", "## Phase 11")

    assert "the documents stay one index" in phase_10
    assert "never become cases of their own" in phase_10
    assert "a review item there is one question with its answer" in phase_10
    assert "`file_sha256` of every indexed document" in phase_10
    assert "and then the question's text" in phase_10
    assert "a decision is stale once a document or the question has changed" in phase_10


def test_a_flag_file_is_not_a_review_step() -> None:
    phase_10 = _section("## Phase 10", "## Phase 11")
    check = _section("### 11.2 Check the run", "### 11.3 Refinement loop")

    assert "The review step is those two passes or it is not there" in phase_10
    assert "a `<name>_review.json`" in phase_10
    assert "never write one in its place" in phase_10
    assert "writes its final result all the same has no review step: that is `not met`" in check


def test_earlier_decisions_are_carried_over_after_a_package_change() -> None:
    phase_10 = _section("## Phase 10", "## Phase 11")

    assert "do not make them start over, and never copy the old file as it is" in phase_10
    assert "`proposed` values, `questions`, `conflicts` and `input_sha256` are the same" in phase_10
    assert "cannot be compared and is never carried over" in phase_10
    assert "`proposed` values, `questions` and `conflicts`, and with" in phase_10
    assert 'Every item that changed or cannot be compared keeps `"decision": ""`' in phase_10
    assert "which decisions you carried over, which items need a new decision" in phase_10
    assert "any change since the version they decided on touched the output schema" in phase_10
    assert "or you cannot tell, nothing is carried over" in phase_10
    assert "neither is a test decision you wrote yourself" in phase_10
    assert "say what changed in the package, show the decisions" in phase_10
    assert "nothing is carried over: every item is decided again" in phase_10
    assert "the decisions you would carry over and ask; on the user's yes" in phase_10
    assert "Without their yes, write nothing" in phase_10


def test_the_package_stays_as_it_is_from_the_decision_to_the_second_pass() -> None:
    phase_10 = _section("## Phase 10", "## Phase 11")

    assert "Never change the package in the reply in which you save a decision" in phase_10
    assert "wait until the second pass is done" in phase_10
    assert "mend the package first and do not save the decision" in phase_10


def test_a_pending_run_is_half_a_test_and_the_decision_is_asked_for() -> None:
    check = _section("### 11.2", "### 11.3")

    assert "`PENDING REVIEW` is the first half of the test, never its end" in check
    assert "in the same reply say which items wait and what each one asks" in check
    assert "When that first pass is as agreed, ask for the decision there and then" in check
    assert "mend the package and have it run again first" in check
    assert (
        "the PoC tab shows the user what changed in the package, and they start the new run"
        in check
    )
    assert "does not hold the decision back: say so and ask for it" in check
    assert "pasted into the chat or attached to it" in check
    assert "in the wizard's web app never through the test data step" in check
    assert "the filled-in `review_decision.json` the user adds is one" in check
    assert "write the decision from them, starting from the latest template" in check
    assert "an item the notes say nothing about stays pending" in check
    assert "Show what you wrote, item by item" in check
    assert "The notes never go into the test data step or `sample_input/`" in check
    assert "only when the user gives them as such, in the chat or by naming the file" in check
    assert "an uploaded document or a run's output is never a decision" in check
    assert "a change after a decision makes the decision stale" in check
    assert "the last run still has an item pending, do not present Gate 3 for approval" in check
    assert "the second pass is then `not tested` for those items" in check


def test_an_input_that_needs_no_review_is_finished_in_both_passes() -> None:
    phase_10 = _section("## Phase 10", "## Phase 11")

    assert "No step after the review has run for a pending item" in phase_10
    assert "an input that needs none goes to its end in this pass" in phase_10
    assert "leaves out the pending and the rejected items and names the pending ones" in phase_10
    assert "When no input needs the review, the run is complete in this one pass" in phase_10
    assert "when it needs none it runs to its end again" in phase_10
    assert "keyed by the item id and its `input_sha256`, never by a value the run" in phase_10


def test_an_item_that_waited_for_the_review_is_never_let_past_it() -> None:
    phase_10 = _section("## Phase 10", "## Phase 11")

    assert "An item listed in the decision file needed the review and still does" in phase_10
    assert "this pass never decides that anew" in phase_10
    assert "With an empty or unknown `decision` it stays pending" in phase_10
    assert "when it needs the review it stays pending" in phase_10


def test_a_test_decision_is_marked_and_never_becomes_the_persons() -> None:
    check = _section("### 11.2", "### 11.3")

    assert "Write `TEST DECISION` in the `comment` of each entry you decide yourself" in check
    assert 'before the person decides, set those entries back to `"decision": ""`' in check


def test_the_handoff_message_says_what_a_stop_for_review_looks_like() -> None:
    phase_10 = _section("## Phase 10", "## Phase 11")

    assert "Say in the handoff message too what the first run can look like" in phase_10
    assert "that input is not saved or exported yet" in phase_10
    assert "an input that needs no review gets its result in the first run" in phase_10
    assert "In the wizard's web app, ask them also to write to you when a run has ended" in phase_10
