"""The scoring pass against a stand-in for MLflow (session_scores.job)."""

import math
from unittest.mock import MagicMock

from session_scores import facts, job
from session_scores.facts import Span
from session_scores.job import Header

MIN_MS = 60_000
NOW = 1_800_000_000_000
LABELS = {
    "deployment.environment.name": "s4",
    "service.version": "0.5.2",
    "gaik.agent.model": "model-a",
    "gaik.agent.reasoning": "high",
}


class FakeStore:
    """Traces, tags and assessments in memory, with every span read counted."""

    def __init__(self):
        self.traces: dict[str, dict] = {}
        self.experiment: dict[str, str] = {}
        self.runs: dict[str, dict] = {}
        self.version_runs: dict[str, dict] = {}
        self.span_reads: list[str] = []
        self.writes: list[tuple] = []
        self._ids = 0

    def add(self, trace_id, session, minutes_ago, spans=(), tags=None):
        self.traces[trace_id] = {
            "session": session,
            "started_ms": NOW - minutes_ago * MIN_MS,
            "spans": list(spans),
            "tags": dict(LABELS if tags is None else tags),
            "scores": {},
            "ratings": {},
        }

    def experiment_tag(self, key):
        return self.experiment.get(key)

    def set_experiment_tag(self, key, value):
        self.experiment[key] = value

    def headers(self, filter_string):
        found = []
        for trace_id, t in sorted(self.traces.items(), key=lambda item: item[1]["started_ms"]):
            if "metadata." in filter_string and f"'{t['session']}'" not in filter_string:
                continue
            if job.CARRIER_TAG in filter_string and t["tags"].get(job.CARRIER_TAG) != "true":
                continue
            if "timestamp_ms > " in filter_string:
                if t["started_ms"] <= int(filter_string.rsplit("timestamp_ms > ", 1)[1]):
                    continue
            found.append(
                Header(
                    trace_id,
                    t["started_ms"],
                    1000,
                    t["session"],
                    dict(t["tags"]),
                    dict(t["scores"]),
                    dict(t["ratings"]),
                )
            )
        # One at a time, like the real store: nothing may count on a list.
        return iter(found)

    def spans(self, trace_id):
        self.span_reads.append(trace_id)
        return self.traces[trace_id]["spans"]

    def log_score(self, trace_id, name, value):
        self._ids += 1
        self.traces[trace_id]["scores"][name] = (f"a-{self._ids}", value)
        self.writes.append(("log", name, value))

    def delete_score(self, trace_id, assessment_id):
        scores = self.traces[trace_id]["scores"]
        (name,) = [n for n, (i, _v) in scores.items() if i == assessment_id]
        del scores[name]
        self.writes.append(("delete", name))

    def log_rating(self, trace_id, run, rating):
        self._ids += 1
        self.traces[trace_id]["ratings"][run] = (f"a-{self._ids}", rating)
        self.writes.append(("rate", run, rating))

    def delete_rating(self, trace_id, assessment_id):
        ratings = self.traces[trace_id]["ratings"]
        (run,) = [r for r, (i, _v) in ratings.items() if i == assessment_id]
        del ratings[run]
        self.writes.append(("unrate", run))

    def rated(self, trace_id):
        return {run: rating for run, (_id, rating) in self.traces[trace_id]["ratings"].items()}

    def set_trace_tag(self, trace_id, key, value):
        self.traces[trace_id]["tags"][key] = value

    def delete_trace_tag(self, trace_id, key):
        # Like MLflow: deleting a tag the trace does not have is an error.
        del self.traces[trace_id]["tags"][key]

    def groups(self):
        return list(self.runs)

    def write_version(self, key, name, tags, metrics, ratings, at_ms):
        # Like the real store: found by its key and environment, made once, the rest rewritten.
        made = self.version_runs.get(key)
        if made and made["tags"][job.ENVIRONMENT_TAG] != tags[job.ENVIRONMENT_TAG]:
            key = f"{key}|{tags[job.ENVIRONMENT_TAG]}"
        if key not in self.version_runs:
            self.version_runs[key] = {"name": name, "made": 0}
            self.version_runs[key]["made"] += 1
        self.version_runs[key].update(tags=tags, metrics=metrics, ratings=ratings, at_ms=at_ms)

    def write_group(self, group, name, params, metrics, at_ms):
        # Like the real store: a run that exists keeps its name and params.
        run = self.runs.setdefault(group, {"name": name, "params": params})
        run["metrics"] = metrics

    def scores(self, trace_id):
        return {name: value for name, (_id, value) in self.traces[trace_id]["scores"].items()}


def _approve_last_gate(minutes_ago):
    at = (NOW - minutes_ago * MIN_MS) * 1_000_000
    return Span(
        facts.GATE,
        at,
        at + 1,
        True,
        {"gaik.gate": "gate_4", "gaik.gate.from": "pending", "gaik.gate.to": "approved"},
    )


def _passed_run():
    return Span(
        facts.SANDBOX_RESULT,
        1,
        2,
        True,
        {"gaik.sandbox.kind": "run", "gaik.sandbox.phase": "succeeded"},
    )


def _turn(eur):
    return Span(facts.TURN, 1, 2, True, {"gaik.turn.cost.eur": eur, "gaik.turn.cost.usd": eur})


def _pass(store, settle=30, max_traces=1000):
    return job.score_settled(store, NOW, settle * MIN_MS, 72 * 60 * MIN_MS, max_traces)


def test_a_settled_sessions_scores_go_on_its_first_trace():
    store = FakeStore()
    store.add("t1", "s", 90, [_turn(1.5)])
    store.add("t2", "s", 60, [_passed_run(), _approve_last_gate(60)])

    summary = _pass(store)

    assert summary.scored == 1
    assert store.scores("t1")[facts.FINISHED] == 1.0
    assert store.scores("t1")[facts.FINISHED_POC_COST_EUR] == 1.5
    assert store.scores("t2") == {}
    assert store.traces["t1"]["tags"][job.CARRIER_TAG] == "true"


def test_the_same_session_id_from_two_installs_is_two_sessions():
    store = FakeStore()
    store.add("t1", "s", 90, [_turn(1.5)])
    store.add("t2", "s", 95, [_turn(4.0)], tags={**LABELS, "deployment.environment.name": "staging"})

    summary = _pass(store)

    # Each install's trace carries its own numbers, whichever came first.
    assert summary.scored == 2
    assert store.scores("t1")[facts.COST_EUR] == 1.5
    assert store.scores("t2")[facts.COST_EUR] == 4.0
    assert _pass(store).scored == 0


def test_a_blueprint_version_of_the_same_session_id_has_a_run_for_each_install():
    store = FakeStore()
    version = {**LABELS, facts.BLUEPRINT_VERSION: "1"}
    store.add("t1", "s", 90, [_turn(1.5)], tags=version)
    store.add("t2", "s", 95, [_turn(4.0)], tags={**version, "deployment.environment.name": "staging"})

    _pass(store)

    first_traces = {
        run["tags"]["deployment.environment.name"]: run["tags"][job.FIRST_TRACE_TAG]
        for run in store.version_runs.values()
    }
    assert first_traces == {"s4": "t1", "staging": "t2"}


def test_a_session_still_in_use_waits():
    store = FakeStore()
    store.add("t1", "s", 90)
    store.add("t2", "s", 5)

    summary = _pass(store)

    assert (summary.scored, summary.waiting) == (0, 1)
    assert store.span_reads == []


def test_a_trace_without_a_session_is_not_scored():
    store = FakeStore()
    store.add("t1", None, 90)
    assert _pass(store).scored == 0


def test_a_session_scored_before_is_not_read_again():
    store = FakeStore()
    # Recent enough that the next pass's look-back meets it again.
    store.add("t1", "s", 60, [_turn(1.0)])
    _pass(store)
    reads = len(store.span_reads)

    summary = _pass(store)

    assert summary.unchanged == 1
    assert len(store.span_reads) == reads


def test_a_new_scoring_version_scores_a_session_again(monkeypatch):
    store = FakeStore()
    store.add("t1", "s", 60, [_turn(1.0)])
    _pass(store)
    monkeypatch.setattr(facts, "VERSION", facts.VERSION + 1)

    assert _pass(store).scored == 1


def test_a_session_that_went_on_is_scored_again_and_only_what_changed_is_rewritten():
    store = FakeStore()
    store.add("t1", "s", 300, [_turn(1.0)])
    _pass(store)
    assert store.scores("t1")[facts.FINISHED] == 0.0
    store.writes.clear()
    store.add("t2", "s", 60, [_approve_last_gate(60)])

    _pass(store)

    assert store.scores("t1")[facts.FINISHED] == 1.0
    rewritten = {write[1] for write in store.writes}
    assert facts.FINISHED in rewritten
    assert facts.COST_EUR not in rewritten  # the cost did not change


def test_a_score_the_session_no_longer_has_is_removed():
    store = FakeStore()
    store.add("t1", "s", 300, [_passed_run()])
    _pass(store)
    assert facts.POC_PASSED in store.scores("t1")
    # A new trace, and the stored run is gone (the trace was deleted).
    store.traces["t1"]["spans"] = []
    store.add("t2", "s", 60)

    _pass(store)

    assert facts.POC_PASSED not in store.scores("t1")


def test_a_header_lists_only_this_jobs_assessments():
    # The pass removes and rewrites only what a header lists, so an assessment from
    # another source (the UC checks, a person) is never touched.
    info = _Info(
        assessments=[
            _Assessment("EQ1 requirement recall", 0.9, "uc-comparison-workbook"),
            _Assessment(facts.FINISHED, 1.0, job.SOURCE_ID),
        ]
    )
    assert job._header(info).scores == {facts.FINISHED: ("a-x", 1.0)}


def test_the_watermark_moves_to_the_settle_cutoff():
    store = FakeStore()
    store.add("t1", "s", 90)
    _pass(store, settle=30)
    assert store.experiment[job.WATERMARK_TAG] == str(NOW - 30 * MIN_MS)


def test_a_pass_out_of_budget_leaves_the_rest_for_the_next_one():
    store = FakeStore()
    store.add("a1", "a", 300)
    store.add("a2", "a", 290)
    store.add("b1", "b", 200)

    first = _pass(store, max_traces=2)

    assert (first.scored, first.waiting) == (1, 1)
    assert int(store.experiment[job.WATERMARK_TAG]) < store.traces["b1"]["started_ms"]
    second = _pass(store, max_traces=2)
    assert second.scored == 1
    assert store.traces["b1"]["tags"][job.CARRIER_TAG] == "true"


def test_two_traces_that_began_together_have_one_carrier_whatever_their_order():
    store = FakeStore()
    store.add("t-b", "s", 90, [_turn(1.0)])
    store.add("t-a", "s", 90)

    _pass(store)

    assert store.traces["t-a"]["tags"][job.CARRIER_TAG] == "true"
    assert job.CARRIER_TAG not in store.traces["t-b"]["tags"]
    assert store.scores("t-b") == {}


def test_scores_move_when_an_earlier_trace_of_the_session_turns_up():
    store = FakeStore()
    store.add("late", "s", 40, [_turn(1.0)])
    _pass(store)
    assert store.scores("late")[facts.COST_EUR] == 1.0
    # Stored after the first pass, though it began before the trace scored then
    # (a long request is stored when it ends).
    store.add("early", "s", 50, [_turn(0.5)])

    _pass(store)

    assert store.scores("early")[facts.COST_EUR] == 1.5
    assert store.scores("late") == {}
    assert job.CARRIER_TAG not in store.traces["late"]["tags"]
    assert job.SEEN_TAG not in store.traces["late"]["tags"]
    job.write_groups(store, NOW, 30 * 24 * 60 * MIN_MS)
    assert store.runs["s4|0.5.2|model-a|high"]["metrics"]["sessions"] == 1.0


def test_a_session_that_keeps_failing_is_given_up_once_older_than_the_look_back():
    store = FakeStore()
    store.add("a1", "a", 73 * 60 + 30)  # just inside the first scan, older than 72 hours
    store.add("b1", "b", 100)

    def spans(trace_id):
        raise RuntimeError("MLflow could not give the trace")

    store.experiment[job.WATERMARK_TAG] = str(NOW - 74 * 60 * MIN_MS)
    store.spans = spans

    summary = _pass(store)

    assert summary.failed == 2
    # b is recent and is tried again; a no longer holds the watermark back.
    held = int(store.experiment[job.WATERMARK_TAG])
    assert store.traces["a1"]["started_ms"] < held < store.traces["b1"]["started_ms"]


def test_an_old_carrier_that_was_never_marked_seen_still_hands_over():
    store = FakeStore()
    # A pass that stopped between the two tags left the carrier tag alone.
    store.add("late", "s", 40, tags={**LABELS, job.CARRIER_TAG: "true"})
    store.add("early", "s", 50)

    assert _pass(store, settle=30).failed == 0
    assert job.CARRIER_TAG not in store.traces["late"]["tags"]
    assert store.traces["early"]["tags"][job.CARRIER_TAG] == "true"


def test_a_session_that_cannot_be_read_does_not_stop_the_others():
    store = FakeStore()
    store.add("a1", "a", 300)
    store.add("b1", "b", 200)
    store.add("c1", "c", 100)
    read = store.spans

    def spans(trace_id):
        if trace_id == "b1":
            raise RuntimeError("MLflow could not give the trace")
        return read(trace_id)

    store.spans = spans

    summary = _pass(store)

    assert (summary.scored, summary.failed) == (2, 1)
    assert store.traces["c1"]["tags"][job.CARRIER_TAG] == "true"
    assert job.CARRIER_TAG not in store.traces["b1"]["tags"]
    # The failed session is read again next time: the watermark stays before it.
    assert int(store.experiment[job.WATERMARK_TAG]) < store.traces["b1"]["started_ms"]
    store.spans = read
    assert _pass(store).scored == 1
    assert store.traces["b1"]["tags"][job.CARRIER_TAG] == "true"


def test_groups_are_compared_by_environment_version_model_and_reasoning():
    store = FakeStore()
    store.add("a1", "a", 90, [_turn(2.0), _passed_run(), _approve_last_gate(90)])
    store.add("b1", "b", 80, [_turn(1.0)])
    store.add("c1", "c", 70, [_turn(4.0)], tags={**LABELS, "gaik.agent.model": "model-b"})
    _pass(store)

    assert job.write_groups(store, NOW, 30 * 24 * 60 * MIN_MS) == 2

    group = store.runs["s4|0.5.2|model-a|high"]
    assert group["params"] == {
        "environment": "s4",
        "wizard_version": "0.5.2",
        "model": "model-a",
        "reasoning": "high",
    }
    assert group["metrics"]["sessions"] == 2.0
    assert group["metrics"]["finished_pct"] == 50.0
    assert group["metrics"]["poc_run_pct"] == 50.0
    assert group["metrics"]["poc_passed_pct"] == 100.0
    assert group["metrics"]["eur_per_finished_poc"] == 2.0
    assert group["metrics"]["eur_per_session"] == 1.5
    assert store.runs["s4|0.5.2|model-b|high"]["metrics"]["sessions"] == 1.0


def test_a_group_whose_sessions_left_the_window_shows_no_sessions_and_no_rates():
    store = FakeStore()
    store.add("a1", "a", 90, [_turn(1.0)])
    _pass(store)
    job.write_groups(store, NOW, 30 * 24 * 60 * MIN_MS)
    month_later = NOW + 31 * 24 * 60 * MIN_MS

    assert job.write_groups(store, month_later, 30 * 24 * 60 * MIN_MS) == 0

    run = store.runs["s4|0.5.2|model-a|high"]
    assert run["metrics"]["sessions"] == 0.0
    assert math.isnan(run["metrics"]["eur_per_session"])
    assert math.isnan(run["metrics"]["finished_pct"])
    assert run["params"]["wizard_version"] == "0.5.2"


def test_a_session_without_labels_is_grouped_as_unknown():
    store = FakeStore()
    store.add("a1", "a", 90, tags={})
    _pass(store)
    job.write_groups(store, NOW, 30 * 24 * 60 * MIN_MS)
    assert list(store.runs) == ["unknown|unknown|unknown|unknown"]


def test_a_number_a_group_no_longer_has_is_written_as_not_a_number():
    store = FakeStore()
    store.add("a1", "a", 90, [_turn(1.0)])
    _pass(store)

    job.write_groups(store, NOW, 30 * 24 * 60 * MIN_MS)

    metrics = store.runs["s4|0.5.2|model-a|high"]["metrics"]
    assert set(metrics) == set(job.GROUP_METRICS)
    assert math.isnan(metrics["eur_per_finished_poc"])
    assert math.isnan(metrics["poc_passed_pct"])
    assert metrics["eur_per_session"] == 1.0


def test_every_number_a_group_can_have_is_a_listed_metric():
    full = {name: 1.0 for name in facts.SCORES}
    assert set(job.group_metrics([full])) == set(job.GROUP_METRICS)


def test_a_number_no_session_gives_is_left_out_of_the_group():
    metrics = job.group_metrics([{facts.FINISHED: 0.0, facts.REJECTIONS: 0.0}])
    assert "eur_per_finished_poc" not in metrics and "poc_passed_pct" not in metrics
    assert metrics["poc_run_pct"] == 0.0


class _Source:
    def __init__(self, source_id):
        self.source_id = source_id


class _Assessment:
    def __init__(self, name, value, source_id):
        self.name, self.value, self.assessment_id, self.source = (
            name,
            value,
            "a-x",
            _Source(source_id),
        )


class _Info:
    def __init__(self, assessments):
        self.trace_id, self.request_time, self.execution_duration = "t", 1, 1
        self.trace_metadata, self.tags, self.assessments = {}, {}, assessments


def test_only_the_wizards_own_attributes_of_a_span_are_read():
    read = job._facts_only(
        {
            "gaik.turn.cost.eur": 0.12,
            "gaik.gate_statuses": "gate_1=approved",
            "mlflow.spanInputs": '{"messages": [{"role": "user", "content": "what the user wrote"}]}',
            "mlflow.spanOutputs": '{"messages": [{"role": "assistant", "content": "the reply"}]}',
            "http.route": "/sessions/{session_id}/chat",
        }
    )
    assert read == {"gaik.turn.cost.eur": 0.12, "gaik.gate_statuses": "gate_1=approved"}


def test_every_attribute_the_scores_read_is_one_of_the_wizards_own():
    # facts.py reads span attributes by name; a name outside gaik.* would be read as missing.
    import re
    from pathlib import Path

    source = Path(facts.__file__).read_text()
    read = set(re.findall(r'attributes\.get\("([^"]+)"', source))
    read |= set(re.findall(r'_listed\(span, "([^"]+)"', source))
    read |= set(re.findall(r'_total\(spans, "([^"]+)"', source))
    read |= set(re.findall(r'"([^"]+)" in span\.attributes', source))
    assert len(read) >= 7
    assert not [name for name in read if not name.startswith("gaik.")]


def test_a_sessions_scores_are_the_same_without_what_is_not_the_wizards_own():
    # The behaviour the filter must keep: nothing outside gaik.* changes a score.
    extra = {
        "mlflow.spanInputs": '{"messages": [{"role": "user", "content": "what the user wrote"}]}',
        "mlflow.spanOutputs": '{"messages": [{"role": "assistant", "content": "the reply"}]}',
        "http.route": "/sessions/{session_id}/chat",
        "session.id": "a-pseudonym",
    }
    whole = [_approve_last_gate(90), _passed_run(), _turn(0.5), _turn(0.25)]
    for span in whole:
        span.attributes.update(extra)
    read = [Span(s.name, s.start_ns, s.end_ns, s.ok, job._facts_only(s.attributes)) for s in whole]
    started, ended = min(s.start_ns for s in whole), max(s.end_ns for s in whole)

    scored = facts.scores(read, started, ended)

    assert scored == facts.scores(whole, started, ended)
    assert scored[facts.FINISHED] == 1.0 and scored[facts.POC_PASSED] == 1.0
    assert scored[facts.COST_EUR] == 0.75
    assert not [key for span in read for key in span.attributes if not key.startswith("gaik.")]


def _rating(value, run="run-1", comment=None, at=1):
    attributes = {"gaik.rating.value": value, "gaik.rating.run_id": run}
    if comment is not None:
        attributes["gaik.rating.comment"] = comment
    return Span(facts.RATING, at, at + 1, True, attributes)


def test_each_runs_rating_is_written_as_feedback_on_the_sessions_first_trace():
    store = FakeStore()
    store.add("t1", "s", 90, [_turn(1.0)])
    store.add("t2", "s", 60, [_rating("down", comment="Wrong total"), _rating("up", run="run-2")])

    _pass(store)

    assert store.rated("t1") == {
        "run-1": facts.Rating("down", "Wrong total"),
        "run-2": facts.Rating("up"),
    }
    assert store.rated("t2") == {}


def test_a_rating_changed_later_replaces_the_feedback_and_an_unchanged_one_is_left():
    store = FakeStore()
    store.add("t1", "s", 300, [_rating("down", comment="Wrong total"), _rating("up", run="run-2")])
    _pass(store)
    store.writes.clear()
    store.add("t2", "s", 60, [_rating("up", comment="Right after the fix", at=2)])

    _pass(store)

    assert store.rated("t1") == {
        "run-1": facts.Rating("up", "Right after the fix"),
        "run-2": facts.Rating("up"),
    }
    assert [w for w in store.writes if w[0] in ("rate", "unrate")] == [
        ("unrate", "run-1"),
        ("rate", "run-1", facts.Rating("up", "Right after the fix")),
    ]


def test_a_rating_taken_back_later_removes_its_feedback():
    store = FakeStore()
    store.add("t1", "s", 300, [_rating("down", comment="Wrong total"), _rating("up", run="run-2")])
    _pass(store)
    store.writes.clear()
    store.add("t2", "s", 60, [_rating("removed", at=2)])

    _pass(store)

    assert store.rated("t1") == {"run-2": facts.Rating("up")}
    assert [w for w in store.writes if w[0] in ("rate", "unrate")] == [("unrate", "run-1")]


def test_ratings_move_with_the_scores_when_an_earlier_trace_turns_up():
    store = FakeStore()
    store.add("late", "s", 40, [_rating("down")])
    _pass(store)
    store.add("early", "s", 50)

    _pass(store)

    assert store.rated("early") == {"run-1": facts.Rating("down")}
    assert store.rated("late") == {}


def test_a_rating_is_feedback_from_the_user_that_the_job_marks_as_written_by_itself():
    written = []

    class _MLflow:
        @staticmethod
        def log_feedback(**kwargs):
            written.append(kwargs)

    store = job.Store.__new__(job.Store)
    store._mlflow = _MLflow()

    store.log_rating("tr-1", "run-1", facts.Rating("down", "Wrong total"))

    [feedback] = written
    assert feedback["name"] == facts.USER_RATING == "User rating"
    assert (feedback["value"], feedback["rationale"]) == ("down", "Wrong total")
    assert feedback["source"].source_type == "HUMAN"
    assert feedback["source"].source_id == job.RATING_SOURCE_ID != job.SOURCE_ID
    assert feedback["metadata"] == {job.WRITTEN_BY: job.SOURCE_ID, job.RATED_RUN: "run-1"}


def test_a_header_lists_only_the_ratings_this_job_wrote():
    # A person's feedback of the same name in MLflow has no mark, and is never changed.
    mine = _Assessment(facts.USER_RATING, "down", job.RATING_SOURCE_ID)
    mine.metadata, mine.rationale = {job.WRITTEN_BY: job.SOURCE_ID, job.RATED_RUN: "run-1"}, "Wrong"
    persons = _Assessment(facts.USER_RATING, "up", "someone")
    persons.metadata, persons.rationale = {}, None
    header = job._header(_Info(assessments=[mine, persons]))
    assert header.ratings == {"run-1": ("a-x", facts.Rating("down", "Wrong"))}
    assert header.scores == {}


def _versioned_tags(version):
    return {**LABELS, facts.BLUEPRINT_VERSION: version}


def _result(phase, run):
    return Span(
        facts.SANDBOX_RESULT,
        1,
        2,
        phase == "succeeded",
        {"gaik.sandbox.kind": "run", "gaik.sandbox.phase": phase, "gaik.sandbox.run_id": run},
    )


def test_each_blueprint_version_of_a_session_gets_one_run_with_its_checks_cost_and_ratings():
    import json

    store = FakeStore()
    store.add("t1", "s", 300, [_turn(1.0)], tags=_versioned_tags("1"))
    store.add("t2", "s", 290, [_result("failed", "run-a")], tags=_versioned_tags("1"))
    store.add(
        "t3", "s", 280, [_turn(0.5), _result("succeeded", "run-b")], tags=_versioned_tags("2")
    )
    store.add(
        "t4",
        "s",
        270,
        [_rating("up", run="run-b", comment="Right totals")],
        tags=_versioned_tags("2"),
    )

    summary = _pass(store)

    assert summary.versions == 2
    assert set(store.version_runs) == {"s|1", "s|2"}
    run = store.version_runs["s|2"]
    assert run["made"] == 1
    assert run["name"] == "blueprint v2 · s4 · session s"
    assert run["tags"] == {
        facts.BLUEPRINT_VERSION: "2",
        job.SESSION_TAG: "s",
        job.FIRST_TRACE_TAG: "t1",
        job.RATED_RUNS_TAG: "run-b",
        **LABELS,
    }
    assert run["metrics"][facts.TEST_RUNS_PASSED] == 1.0
    assert run["metrics"][facts.TEST_RUNS_TOTAL] == 1.0
    assert run["metrics"][facts.VERSION_COST_EUR] == 0.5
    assert run["metrics"][facts.THUMBS_UP] == 1.0 and run["metrics"][facts.THUMBS_DOWN] == 0.0
    assert set(run["metrics"]) == set(facts.VERSION_METRICS)
    assert json.loads(run["ratings"]) == [{"run": "run-b", "rating": "up", "commented": True}]
    first = store.version_runs["s|1"]["metrics"]
    assert (first[facts.TEST_RUNS_PASSED], first[facts.TEST_RUNS_TOTAL]) == (0.0, 1.0)


def test_a_second_pass_updates_a_versions_run_and_makes_no_other():
    import json

    store = FakeStore()
    store.add("t1", "s", 300, [_result("failed", "run-a")], tags=_versioned_tags("1"))
    _pass(store)
    assert store.version_runs["s|1"]["metrics"][facts.THUMBS_DOWN] == 0.0
    store.add(
        "t2",
        "s",
        60,
        [_rating("down", run="run-a", comment="Missed the dates")],
        tags=_versioned_tags("1"),
    )

    _pass(store)

    assert list(store.version_runs) == ["s|1"]
    run = store.version_runs["s|1"]
    assert run["made"] == 1
    assert run["metrics"][facts.THUMBS_DOWN] == 1.0
    assert json.loads(run["ratings"]) == [{"run": "run-a", "rating": "down", "commented": True}]
    assert "Missed the dates" not in run["ratings"]
    # A pass with nothing new reads and writes nothing.
    before = dict(run)
    assert _pass(store).unchanged == 1
    assert store.version_runs["s|1"] == before


def test_a_number_a_version_has_none_of_is_written_as_not_a_number():
    store = FakeStore()
    store.add("t1", "s", 90, [_result("succeeded", "run-a")], tags=_versioned_tags("1"))

    _pass(store)

    metrics = store.version_runs["s|1"]["metrics"]
    assert math.isnan(metrics[facts.VERSION_COST_EUR]) and math.isnan(
        metrics[facts.VERSION_COST_USD]
    )


def test_a_session_without_blueprint_versions_gets_no_version_run():
    store = FakeStore()
    store.add("t1", "s", 90, [_turn(1.0)])
    assert _pass(store).versions == 0
    assert store.version_runs == {}


def test_a_new_version_run_has_every_tag_from_the_start():
    """A pass that stops right after making the run leaves one the next pass still finds."""
    store = job.Store.__new__(job.Store)
    store._client, store._experiment_id = MagicMock(), "1"
    store._client.search_runs.return_value = []
    store._client.set_terminated.side_effect = RuntimeError("stopped here")
    tags = {job.ENVIRONMENT_TAG: "staging", job.SESSION_TAG: "abc"}
    try:
        store.write_version("abc|1", "v1", tags, {}, "", 0)
    except RuntimeError:
        pass
    made = store._client.create_run.call_args.kwargs["tags"]
    assert made == {job.VERSION_RUN_TAG: "abc|1", **tags}
