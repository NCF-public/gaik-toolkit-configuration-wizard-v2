"""A session's scores from its spans (session_scores.facts)."""

from session_scores import facts
from session_scores.facts import Span

MIN = 60_000_000_000


def _gate(at: int, gate: str, old: str, new: str, **more) -> Span:
    attributes = {"gaik.gate": gate, "gaik.gate.from": old, "gaik.gate.to": new, **more}
    return Span(facts.GATE, at, at + 1, True, attributes)


def _turn(at: int, statuses: str = "", **costs) -> Span:
    return Span(facts.TURN, at, at + MIN, True, {"gaik.gate_statuses": statuses, **costs})


def _run(at: int, phase: str, kind: str = "run") -> Span:
    return Span(
        facts.SANDBOX_RESULT,
        at,
        at + 1,
        phase == "succeeded",
        {"gaik.sandbox.kind": kind, "gaik.sandbox.phase": phase},
    )


def _scores(*spans: Span, minutes: int = 30) -> dict:
    return facts.scores(list(spans), 0, minutes * MIN)


def test_a_session_whose_last_gate_is_approved_is_finished():
    assert _scores(_gate(5, "gate_4", "pending", "approved"))[facts.FINISHED] == 1.0


def test_a_session_that_stopped_before_the_last_gate_is_not_finished():
    assert _scores(_gate(5, "gate_3", "pending", "approved"))[facts.FINISHED] == 0.0


def test_a_session_with_no_gate_change_is_not_finished():
    assert _scores(_turn(1))[facts.FINISHED] == 0.0


def test_a_refused_approval_of_the_last_gate_does_not_finish_the_session():
    refused = _gate(5, "gate_4", "pending", "approved", **{"gaik.gate.refused": "gate_not_ready"})
    assert _scores(refused)[facts.FINISHED] == 0.0


def test_an_approval_the_api_failed_does_not_finish_the_session():
    failed = Span(
        facts.GATE,
        5,
        6,
        False,
        {"gaik.gate": "gate_4", "gaik.gate.from": "pending", "gaik.gate.to": "approved"},
    )
    assert _scores(failed)[facts.FINISHED] == 0.0


def test_a_last_gate_reopened_without_a_gate_span_is_seen_on_the_next_turn():
    approved = _gate(5, "gate_4", "pending", "approved")
    later = _turn(10, "gate_1=approved,gate_4=pending")
    assert _scores(approved, later)[facts.FINISHED] == 0.0


def test_a_reopening_recorded_as_a_gate_span_unfinishes_and_counts():
    # The wizard's span for the panel's Change on the last gate: no later turn is needed.
    got = _scores(
        _gate(5, "gate_4", "pending", "approved"),
        _gate(9, "gate_4", "approved", "pending", **{"gaik.gate.reopened_by": "user"}),
    )
    assert got[facts.FINISHED] == 0.0
    assert got[facts.REJECTIONS] == 1.0


def test_one_request_that_changes_two_gates_counts_each():
    both = _gate(5, "gate_3, gate_4", "pending, pending", "approved, approved")
    assert facts.gate_changes(both) == [
        ("gate_3", "pending", "approved"),
        ("gate_4", "pending", "approved"),
    ]
    assert _scores(both)[facts.FINISHED] == 1.0


def test_rejections_count_rejected_gates_and_approvals_taken_back():
    got = _scores(
        _gate(1, "gate_1", "pending", "rejected"),
        _gate(2, "gate_1", "rejected", "approved"),
        _gate(3, "gate_1", "approved", "pending"),
        _gate(4, "gate_1", "pending", "approved"),
        _gate(5, "gate_2", "pending", "rejected", **{"gaik.gate.refused": "gate_not_ready"}),
    )
    assert got[facts.REJECTIONS] == 2.0


def test_the_latest_run_of_the_package_decides_whether_the_poc_passed():
    assert _scores(_run(1, "failed"), _run(2, "succeeded"))[facts.POC_PASSED] == 1.0
    assert _scores(_run(1, "succeeded"), _run(2, "timeout"))[facts.POC_PASSED] == 0.0


def test_a_run_whose_result_is_not_known_says_nothing():
    assert facts.POC_PASSED not in _scores(_run(1, "running"))
    assert _scores(_run(1, "succeeded"), _run(2, "unknown"))[facts.POC_PASSED] == 1.0


def test_a_session_that_never_ran_its_package_has_no_poc_score():
    assert facts.POC_PASSED not in _scores(_run(1, "succeeded", kind="check"), _turn(2))


def test_the_cost_is_the_sum_of_the_turns():
    got = _scores(
        _turn(1, **{"gaik.turn.cost.usd": 0.5, "gaik.turn.cost.eur": 0.445}),
        _turn(2, **{"gaik.turn.cost.usd": "0.25", "gaik.turn.cost.eur": 0.2225}),
        _turn(3),
    )
    assert got[facts.COST_USD] == 0.75
    assert got[facts.COST_EUR] == 0.6675


def test_without_a_euro_rate_only_dollars_are_given():
    got = _scores(_turn(1, **{"gaik.turn.cost.usd": 0.5}))
    assert got[facts.COST_USD] == 0.5
    assert facts.COST_EUR not in got


def test_a_session_with_no_reported_cost_has_no_cost_score():
    got = _scores(_turn(1))
    assert facts.COST_USD not in got and facts.COST_EUR not in got


def test_the_duration_is_from_the_first_moment_to_the_last():
    assert _scores(_turn(1), minutes=42)[facts.DURATION] == 42.0


def test_a_finished_session_with_a_passed_poc_gives_the_price_and_time_of_one_poc():
    got = _scores(
        _turn(1, **{"gaik.turn.cost.usd": 2.0, "gaik.turn.cost.eur": 1.8}),
        _run(2, "succeeded"),
        _gate(3, "gate_4", "pending", "approved"),
        minutes=25,
    )
    assert got[facts.FINISHED_POC_COST_EUR] == 1.8
    assert got[facts.FINISHED_POC_DURATION] == 25.0


def test_an_unfinished_session_or_a_failed_poc_gives_no_price_of_a_poc():
    cost = _turn(1, **{"gaik.turn.cost.eur": 1.8})
    unfinished = _scores(cost, _run(2, "succeeded"))
    failed = _scores(cost, _run(2, "failed"), _gate(3, "gate_4", "pending", "approved"))
    for got in (unfinished, failed):
        assert facts.FINISHED_POC_COST_EUR not in got
        assert facts.FINISHED_POC_DURATION not in got


def test_every_score_given_is_a_listed_one():
    got = _scores(
        _turn(1, **{"gaik.turn.cost.usd": 2.0, "gaik.turn.cost.eur": 1.8}),
        _run(2, "succeeded"),
        _gate(3, "gate_4", "pending", "approved"),
        _review(4, 5, 1),
    )
    assert set(got) == set(facts.SCORES)


def _rating(at: int, value: str, run: str = "run-1", ok: bool = True, **more) -> Span:
    attributes = {"gaik.rating.value": value, "gaik.rating.run_id": run, **more}
    return Span(facts.RATING, at, at + 1, ok, attributes)


def test_a_rated_runs_rating_comes_with_its_comment():
    rated = facts.ratings([_rating(5, "down", **{"gaik.rating.comment": "  Wrong total  "})])
    assert rated == {"run-1": facts.Rating("down", "Wrong total")}


def test_a_run_rated_again_keeps_its_latest_rating_and_each_run_has_its_own():
    rated = facts.ratings(
        [
            _rating(9, "up", **{"gaik.rating.comment": "Fine now"}),
            _rating(5, "down", **{"gaik.rating.comment": "Wrong total"}),
            _rating(7, "down", run="run-2"),
        ]
    )
    assert rated == {"run-1": facts.Rating("up", "Fine now"), "run-2": facts.Rating("down")}


def test_a_rating_taken_back_leaves_its_run_unrated_until_it_is_rated_again():
    taken_back = [
        _rating(5, "down", **{"gaik.rating.comment": "Wrong total"}),
        _rating(7, "removed"),
    ]
    assert facts.ratings(taken_back) == {}
    assert facts.ratings([*taken_back, _rating(9, "up")]) == {"run-1": facts.Rating("up")}
    # A removal names its run alone: another run keeps its rating.
    assert facts.ratings([_rating(5, "up", run="run-2"), _rating(7, "removed")]) == {
        "run-2": facts.Rating("up")
    }


def test_what_is_no_rating_is_left_out():
    assert (
        facts.ratings(
            [
                _rating(5, "up", ok=False),  # the API failed it
                _rating(5, "sideways"),
                _rating(5, "up", run=""),
                Span(
                    facts.TURN,
                    5,
                    6,
                    True,
                    {"gaik.rating.value": "up", "gaik.rating.run_id": "run-1"},
                ),
            ]
        )
        == {}
    )


def test_a_ratings_comment_is_read_from_its_own_attribute_alone():
    rated = facts.ratings(
        [
            _rating(
                5,
                "down",
                **{
                    "gaik.rating.comment": "   ",
                    "mlflow.spanInputs": "what the user wrote in the chat",
                    "gaik.file.content": "a file's text",
                },
            )
        ]
    )
    assert rated == {"run-1": facts.Rating("down", None)}


def _versioned(span: Span, version) -> Span:
    return Span(
        span.name,
        span.start_ns,
        span.end_ns,
        span.ok,
        {**span.attributes, facts.BLUEPRINT_VERSION: version},
    )


def _result(at: int, phase: str, run: str) -> Span:
    span = _run(at, phase)
    return Span(
        span.name,
        span.start_ns,
        span.end_ns,
        span.ok,
        {**span.attributes, "gaik.sandbox.run_id": run},
    )


def test_each_blueprint_version_has_its_test_runs_cost_duration_and_ratings():
    found = facts.by_version(
        [
            ("1", [_turn(0, **{"gaik.turn.cost.eur": 0.5}), _result(2 * MIN, "failed", "run-a")]),
            ("2", [_turn(10 * MIN, **{"gaik.turn.cost.eur": 0.25, "gaik.turn.cost.usd": 0.3})]),
            ("2", [_result(15 * MIN, "succeeded", "run-b"), _result(16 * MIN, "timeout", "run-c")]),
            # A rating names the version of the run it is about, whatever the trace's version.
            (
                "2",
                [
                    _versioned(
                        _rating(20 * MIN, "down", run="run-a", **{"gaik.rating.comment": "No"}), 1
                    ),
                    _rating(21 * MIN, "up", run="run-b"),
                ],
            ),
        ]
    )
    assert set(found) == {"1", "2"}
    assert found["1"].metrics == {
        facts.TEST_RUNS_PASSED: 0.0,
        facts.TEST_RUNS_TOTAL: 1.0,
        facts.VERSION_COST_EUR: 0.5,
        facts.VERSION_DURATION: 20.0,
        facts.THUMBS_UP: 0.0,
        facts.THUMBS_DOWN: 1.0,
        facts.CASES_APPROVED: 0.0,
        facts.CASES_APPROVED_UNCHANGED: 0.0,
        facts.FIELDS_REVIEWED: 0.0,
        facts.FIELDS_CHANGED: 0.0,
    }
    assert found["1"].ratings == {"run-a": facts.Rating("down", "No")}
    assert found["2"].metrics == {
        facts.TEST_RUNS_PASSED: 1.0,
        facts.TEST_RUNS_TOTAL: 2.0,
        facts.VERSION_COST_EUR: 0.25,
        facts.VERSION_COST_USD: 0.3,
        facts.VERSION_DURATION: 11.0,
        facts.THUMBS_UP: 1.0,
        facts.THUMBS_DOWN: 0.0,
        facts.CASES_APPROVED: 0.0,
        facts.CASES_APPROVED_UNCHANGED: 0.0,
        facts.FIELDS_REVIEWED: 0.0,
        facts.FIELDS_CHANGED: 0.0,
    }
    assert found["2"].ratings == {"run-b": facts.Rating("up")}


def test_a_test_run_whose_result_was_recorded_twice_counts_once_by_its_latest_result():
    found = facts.by_version(
        [
            (
                "3",
                [
                    _result(1, "failed", "run-a"),
                    _result(5, "succeeded", "run-a"),
                    _run(6, "running"),
                ],
            )
        ]
    )
    assert found["3"].metrics[facts.TEST_RUNS_TOTAL] == 1.0
    assert found["3"].metrics[facts.TEST_RUNS_PASSED] == 1.0


def test_spans_of_no_blueprint_version_are_in_no_versions_numbers():
    assert facts.by_version([(None, [_turn(0, **{"gaik.turn.cost.eur": 1.0})])]) == {}
    found = facts.by_version([("not-a-version", [_versioned(_turn(0), 4.0)])])
    assert list(found) == ["4"]


def test_a_blueprint_version_is_a_whole_number_however_it_came():
    assert [facts.blueprint_version(v) for v in (3, 3.0, "3", " 3 ")] == ["3"] * 4
    assert [facts.blueprint_version(v) for v in (None, True, "v3", "3.5", -1, "")] == [None] * 6


def test_a_rating_given_after_the_plan_moved_on_counts_on_the_version_its_run_ran_on():
    found = facts.by_version(
        [
            ("1", [_result(1 * MIN, "succeeded", "run-a")]),
            # Rated once the plan was at version 2: the rating names 2, its run ran on 1.
            ("2", [_versioned(_rating(5 * MIN, "down", run="run-a"), 2), _turn(6 * MIN)]),
        ]
    )
    assert found["1"].metrics[facts.THUMBS_DOWN] == 1.0
    assert found["1"].ratings == {"run-a": facts.Rating("down")}
    assert found["2"].metrics[facts.THUMBS_DOWN] == 0.0
    assert found["2"].ratings == {}


def test_a_result_recorded_again_after_the_plan_moved_on_stays_with_the_runs_version():
    found = facts.by_version(
        [
            ("1", [_result(1 * MIN, "failed", "run-a")]),
            ("2", [_turn(8 * MIN), _result(9 * MIN, "succeeded", "run-a")]),
            ("2", [_rating(10 * MIN, "up", run="run-a")]),
        ]
    )
    first, second = found["1"], found["2"]
    assert (first.metrics[facts.TEST_RUNS_PASSED], first.metrics[facts.TEST_RUNS_TOTAL]) == (1, 1)
    assert (first.metrics[facts.THUMBS_UP], first.runs) == (1, {"run-a"})
    assert (second.metrics[facts.TEST_RUNS_TOTAL], second.metrics[facts.THUMBS_UP]) == (0, 0)
    assert second.runs == frozenset()


def test_a_run_is_of_the_version_it_was_started_on_also_when_its_result_came_later():
    started = {"gaik.sandbox.kind": "run", "gaik.sandbox.run_id": "run-a"}
    found = facts.by_version(
        [
            ("1", [Span(facts.SANDBOX_START, MIN, MIN + 1, True, started)]),
            ("2", [_turn(8 * MIN), _result(9 * MIN, "succeeded", "run-a")]),
        ]
    )
    assert found["1"].metrics[facts.TEST_RUNS_PASSED] == 1.0
    # The late result makes the version no longer than it was.
    assert found["1"].metrics[facts.VERSION_DURATION] == 0.0
    assert found["2"].metrics[facts.TEST_RUNS_TOTAL] == 0.0


def test_a_rating_of_a_run_whose_result_is_not_among_the_spans_counts_on_its_own_version():
    found = facts.by_version([("2", [_versioned(_rating(5 * MIN, "up", run="run-gone"), 2)])])
    assert found["2"].ratings == {"run-gone": facts.Rating("up")}
    assert found["2"].runs == frozenset()  # so the history gives the rating no version


def _review(
    at: int, total, changed, case: str = "case-a", action: str = "approve", ok=True
) -> Span:
    attributes = {"gaik.review.action": action, "gaik.case.id": case}
    if total is not None:
        attributes["gaik.review.fields_total"] = total
    if changed is not None:
        attributes["gaik.review.fields_changed"] = changed
    return Span(facts.REVIEW, at, at + 1, ok, attributes)


def test_no_approved_case_gives_no_poc_scores():
    found = _scores(_review(1, None, None, action="reject"))
    assert facts.POC_FIELDS_RIGHT not in found
    assert facts.POC_APPROVED_UNCHANGED not in found


def test_the_poc_scores_count_the_fields_the_reviewers_left_as_they_were():
    found = _scores(
        _review(1, 4, 4, "case-a"),
        _review(2, 6, 0, "case-b"),
        _review(3, 10, 1, "case-c"),
    )
    assert found[facts.POC_FIELDS_RIGHT] == round(1 - 5 / 20, 4)
    assert found[facts.POC_APPROVED_UNCHANGED] == round(1 / 3, 4)


def test_a_case_approved_twice_counts_once_by_its_latest_review():
    found = _scores(_review(1, 4, 4, "case-a"), _review(9, 4, 0, "case-a"))
    assert found[facts.POC_FIELDS_RIGHT] == 1.0
    assert found[facts.POC_APPROVED_UNCHANGED] == 1.0


def test_a_failed_or_nonsense_review_span_says_nothing():
    found = _scores(
        _review(1, 4, 4, "case-a", ok=False),
        _review(2, 4, 5, "case-b"),
        _review(3, "x", 1, "case-c"),
        _review(4, 2.5, 1, "case-d"),
    )
    assert facts.POC_FIELDS_RIGHT not in found


def test_an_approval_of_no_fields_counts_as_unchanged_but_gives_no_field_share():
    found = _scores(_review(1, 0, 0))
    assert found[facts.POC_APPROVED_UNCHANGED] == 1.0
    assert facts.POC_FIELDS_RIGHT not in found


def test_a_versions_numbers_count_its_approved_cases_and_fields():
    found = facts.by_version(
        [
            (
                "2",
                [
                    _versioned(_review(1, 5, 2, "case-a"), 2),
                    _versioned(_review(2, 5, 0, "case-b"), 2),
                ],
            )
        ]
    )
    metrics = found["2"].metrics
    assert metrics[facts.CASES_APPROVED] == 2.0
    assert metrics[facts.CASES_APPROVED_UNCHANGED] == 1.0
    assert metrics[facts.FIELDS_REVIEWED] == 10.0
    assert metrics[facts.FIELDS_CHANGED] == 2.0
