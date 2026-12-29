"""What a wizard session's spans say about how it went.

Everything here is read from numbers and statuses the wizard records
(``wizard_api/telemetry.py``): gate changes, sandbox results, the cost of each
turn, ratings, how many fields of the PoC's answers a reviewer changed, and when
things happened. No prompt or response text is used, and
none is needed: where a span carries the text of a message and its reply, the
job drops it as soon as MLflow has handed the span over (``job._facts_only``).
The one text read is the comment a user gives with a rating, and only from
``gaik.rating.comment``: the wizard API cleans it of contact details, and the
collector keeps it from the wizard API alone and checks it again.
"""

from __future__ import annotations

from dataclasses import dataclass, field

#: Raised when ``scores`` would give a session a different result than before, so
#: that sessions already scored are scored again (the job keeps it in its seen mark).
VERSION = 5

GATE = "wizard.gate"
TURN = "wizard.turn"
SANDBOX_START = "wizard.sandbox.start"
SANDBOX_RESULT = "wizard.sandbox.result"
#: A user's thumbs up or down on a test run, with an optional comment.
RATING = "wizard.rating"
#: A reviewer's decision on a case's answer: on an approval, how many fields the answer
#: had and how many of them the reviewer changed.
REVIEW = "wizard.review"

#: The sandbox phases that say how a run ended; any other is a run not yet known.
SETTLED_PHASES = ("succeeded", "failed", "timeout")

#: The gate that ends a session: with it approved, the user accepted the result.
LAST_GATE = "gate_4"

FINISHED = "Session finished"
POC_PASSED = "PoC run passed"
REJECTIONS = "Gate rejections"
COST_EUR = "Session cost EUR"
COST_USD = "Session cost USD"
DURATION = "Session duration min"
FINISHED_POC_COST_EUR = "Finished PoC cost EUR"
FINISHED_POC_DURATION = "Finished PoC duration min"
POC_FIELDS_RIGHT = "PoC fields right"
POC_APPROVED_UNCHANGED = "PoC approved unchanged"

#: The name a rating has in MLflow, as feedback from the user.
USER_RATING = "User rating"
#: What a rating can be; a span that says anything else is not a rating.
RATING_VALUES = ("up", "down")
#: What a span says when the user took their rating back: the run has none from then on.
RATING_REMOVED = "removed"

#: Every score this module can give, for the ones a session no longer has.
SCORES = (
    FINISHED,
    POC_PASSED,
    REJECTIONS,
    COST_EUR,
    COST_USD,
    DURATION,
    FINISHED_POC_COST_EUR,
    FINISHED_POC_DURATION,
    POC_FIELDS_RIGHT,
    POC_APPROVED_UNCHANGED,
)


@dataclass(frozen=True)
class Span:
    """One span, as far as scoring reads it."""

    name: str
    start_ns: int
    end_ns: int
    ok: bool = True
    attributes: dict = field(default_factory=dict)


def _listed(span: Span, key: str) -> list[str]:
    return [part.strip() for part in str(span.attributes.get(key, "")).split(",") if part.strip()]


def gate_changes(span: Span) -> list[tuple[str, str, str]]:
    """The gate changes a ``wizard.gate`` span made, as (gate, from, to).

    A refused change (``gaik.gate.refused``) and one the API failed (error
    status) changed nothing.
    """
    if span.name != GATE or not span.ok or "gaik.gate.refused" in span.attributes:
        return []
    return list(
        zip(
            _listed(span, "gaik.gate"),
            _listed(span, "gaik.gate.from"),
            _listed(span, "gaik.gate.to"),
        )
    )


def _last_gate_sightings(spans: list[Span]) -> list[tuple[int, str]]:
    """Each time a span says what the last gate's status is, as (when, status).

    A gate span says it when it ends: an approval, a rejection, or an approval
    taken back (the panel's Change, the agent's tool or a changed chat turn,
    which the wizard records as a gate span too). A turn span says where the
    gates stood when the turn began, which covers sessions recorded before
    reopenings had a span.
    """
    seen = []
    for span in spans:
        for gate, _old, new in gate_changes(span):
            if gate == LAST_GATE:
                seen.append((span.end_ns, new))
        if span.name == TURN:
            for pair in _listed(span, "gaik.gate_statuses"):
                gate, _, status = pair.partition("=")
                if gate == LAST_GATE:
                    seen.append((span.start_ns, status))
    return sorted(seen)


def _number(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _total(spans: list[Span], key: str) -> float | None:
    """The sum of ``key`` over the turns; None when no turn has it."""
    costs = [_number(s.attributes.get(key)) for s in spans if s.name == TURN]
    costs = [c for c in costs if c is not None]
    return round(sum(costs), 6) if costs else None


def approvals(spans: list[Span]) -> list[tuple[int, int]]:
    """Each approved case's answer as (fields, fields the reviewer changed), once a case.

    From the ``wizard.review`` spans of an approval that say both numbers; a case
    approved again (a span sent twice) counts its latest. A span the API failed,
    or one whose numbers are not whole and in range, says nothing.
    """
    found: dict[str, tuple[int, int, int]] = {}
    for index, span in enumerate(spans):
        if span.name != REVIEW or not span.ok:
            continue
        if span.attributes.get("gaik.review.action") != "approve":
            continue
        total = _number(span.attributes.get("gaik.review.fields_total"))
        changed = _number(span.attributes.get("gaik.review.fields_changed"))
        if total is None or changed is None or not (0 <= changed <= total):
            continue
        if not (total.is_integer() and changed.is_integer()):
            continue
        case = str(span.attributes.get("gaik.case.id") or f"#{index}")
        if case not in found or found[case][0] <= span.end_ns:
            found[case] = (span.end_ns, int(total), int(changed))
    return [(total, changed) for _at, total, changed in found.values()]


def _approval_scores(spans: list[Span]) -> dict[str, float]:
    """``PoC fields right`` and ``PoC approved unchanged`` from the approvals."""
    approved = approvals(spans)
    if not approved:
        return {}
    result = {
        POC_APPROVED_UNCHANGED: round(
            sum(1 for _total, changed in approved if changed == 0) / len(approved), 4
        )
    }
    total = sum(total for total, _changed in approved)
    if total:
        result[POC_FIELDS_RIGHT] = round(1 - sum(c for _t, c in approved) / total, 4)
    return result


def scores(spans: list[Span], started_ns: int, ended_ns: int) -> dict[str, float]:
    """The session's scores, from all its spans and its first and last moment.

    - ``Session finished``: 1 when the last gate stands approved, else 0.
    - ``PoC run passed``: 1 when the latest settled run of the package succeeded,
      0 when it failed or timed out; absent when no run settled. A run whose
      result was not known (still running, unknown) says nothing, and a
      preflight check or a single case's run is not a run of the package.
    - ``Gate rejections``: how many times a gate was rejected or an approval
      was taken back, by the user, the agent or a chat change.
    - ``Session cost EUR`` / ``USD``: the turns' cost; euros only when the
      deployment has a rate.
    - ``Session duration min``: from the first span to the last, idle time included.
    - ``Finished PoC cost EUR`` / ``duration min``: the same two numbers, given
      only for a finished session whose PoC run passed, so their average is the
      price and time of one working PoC.
    - ``PoC fields right``: of all the fields in the answers a reviewer approved,
      the share the reviewer left as the AI gave them; absent with no approval.
    - ``PoC approved unchanged``: the share of approved answers the reviewer did
      not change at all; absent with no approval.
    """
    sightings = _last_gate_sightings(spans)
    finished = bool(sightings) and sightings[-1][1] == "approved"

    runs = sorted(
        (
            s
            for s in spans
            if s.name == SANDBOX_RESULT
            and s.attributes.get("gaik.sandbox.kind") == "run"
            and s.attributes.get("gaik.sandbox.phase") in SETTLED_PHASES
        ),
        key=lambda s: s.end_ns,
    )
    rejections = sum(
        1
        for span in spans
        for _gate, old, new in gate_changes(span)
        if new == "rejected" or (old == "approved" and new == "pending")
    )
    duration = round(max(0, ended_ns - started_ns) / 60e9, 2)
    result: dict[str, float] = {
        FINISHED: 1.0 if finished else 0.0,
        REJECTIONS: float(rejections),
        DURATION: duration,
    }
    if runs:
        result[POC_PASSED] = (
            1.0 if runs[-1].attributes.get("gaik.sandbox.phase") == "succeeded" else 0.0
        )
    eur, usd = _total(spans, "gaik.turn.cost.eur"), _total(spans, "gaik.turn.cost.usd")
    if eur is not None:
        result[COST_EUR] = eur
    if usd is not None:
        result[COST_USD] = usd
    if finished and result.get(POC_PASSED) == 1.0:
        result[FINISHED_POC_DURATION] = duration
        if eur is not None:
            result[FINISHED_POC_COST_EUR] = eur
    result.update(_approval_scores(spans))
    return result


@dataclass(frozen=True)
class Rating:
    """A user's rating of one test run: ``up`` or ``down``, and the comment if any."""

    value: str
    comment: str | None = None


def ratings(spans: list[Span]) -> dict[str, Rating]:
    """Each rated test run's rating, by the run (``gaik.rating.run_id``).

    A run rated again keeps its latest rating, and one whose latest span says
    ``removed`` has none. A span the API failed (error status), or that names no
    run or another value, is no rating. The comment is read from
    ``gaik.rating.comment`` and nowhere else; an empty one is none.
    """
    found: dict[str, tuple[int, Rating | None]] = {}
    for span in spans:
        if span.name != RATING or not span.ok:
            continue
        value = span.attributes.get("gaik.rating.value")
        run = str(span.attributes.get("gaik.rating.run_id") or "").strip()
        if (value not in RATING_VALUES and value != RATING_REMOVED) or not run:
            continue
        comment = span.attributes.get("gaik.rating.comment")
        comment = comment.strip() if isinstance(comment, str) and comment.strip() else None
        if run not in found or found[run][0] <= span.end_ns:
            found[run] = (span.end_ns, None if value == RATING_REMOVED else Rating(value, comment))
    return {run: rating for run, (_at, rating) in found.items() if rating is not None}


#: The blueprint version a span belongs to (the wizard API's ``telemetry.name_blueprint_version``).
#: A request's own span names it; a span inside the request belongs to the request's version, which
#: MLflow keeps as the trace's tag of the same name.
BLUEPRINT_VERSION = "gaik.config.blueprint_version"

#: The numbers of one blueprint version of a session, each a metric of its run.
TEST_RUNS_PASSED = "test_runs_passed"
TEST_RUNS_TOTAL = "test_runs_total"
VERSION_COST_EUR = "cost_eur"
VERSION_COST_USD = "cost_usd"
VERSION_DURATION = "duration_min"
THUMBS_UP = "thumbs_up"
THUMBS_DOWN = "thumbs_down"
CASES_APPROVED = "cases_approved"
CASES_APPROVED_UNCHANGED = "cases_approved_unchanged"
FIELDS_REVIEWED = "fields_reviewed"
FIELDS_CHANGED = "fields_changed"
VERSION_METRICS = (
    TEST_RUNS_PASSED,
    TEST_RUNS_TOTAL,
    VERSION_COST_EUR,
    VERSION_COST_USD,
    VERSION_DURATION,
    THUMBS_UP,
    THUMBS_DOWN,
    CASES_APPROVED,
    CASES_APPROVED_UNCHANGED,
    FIELDS_REVIEWED,
    FIELDS_CHANGED,
)


@dataclass(frozen=True)
class Version:
    """What one blueprint version of a session came to: its numbers and its runs' ratings."""

    metrics: dict
    ratings: dict
    #: The test runs known to be this version's, by their start or their result.
    runs: frozenset = frozenset()


def blueprint_version(value) -> str | None:
    """A blueprint version, a whole number, as ``3`` whether it came as 3, 3.0 or "3".

    None for none and for anything that is not a whole number.
    """
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    number = _number(text)
    if number is not None and number.is_integer() and number >= 0:
        return str(int(number))
    return None


def _is_settled_run(span: Span) -> bool:
    """Whether ``span`` is the result of a test run of the package that settled."""
    return (
        span.name == SANDBOX_RESULT
        and span.attributes.get("gaik.sandbox.kind") == "run"
        and span.attributes.get("gaik.sandbox.phase") in SETTLED_PHASES
    )


def _settled_runs(spans: list[Span]) -> list[Span]:
    """Each test run of the package that settled, once: a run's latest result, by its run id."""
    latest: dict[str, Span] = {}
    for index, span in enumerate(spans):
        if _is_settled_run(span):
            run = str(span.attributes.get("gaik.sandbox.run_id") or f"#{index}")
            if run not in latest or latest[run].end_ns <= span.end_ns:
                latest[run] = span
    return list(latest.values())


def run_versions(placed: list[tuple[str | None, Span]]) -> dict[str, str]:
    """The blueprint version each test run of the package was of, by its run id.

    ``placed`` holds spans with the version each names. The version the run was started
    on counts. Without its start it is the one of its earliest result: a result is
    recorded when somebody follows the run, and again each time the finished run is
    opened, under the version the session has by that time.
    """
    first: dict[str, tuple[bool, int, str]] = {}
    for version, span in placed:
        run = str(span.attributes.get("gaik.sandbox.run_id") or "")
        started = span.name == SANDBOX_START and span.attributes.get("gaik.sandbox.kind") == "run"
        if version is not None and run and (started or _is_settled_run(span)):
            told = (not started, span.end_ns, version)
            first[run] = min(first.get(run, told), told)
    return {run: version for run, (_result, _ended, version) in first.items()}


def by_version(traces: list[tuple[object, list[Span]]]) -> dict[str, Version]:
    """A session's numbers for each blueprint version it had, from its traces.

    ``traces`` holds each trace's blueprint version tag and its spans. A span
    belongs to the version it names itself, else to its trace's; a span of no
    version is in none. A test run's result and rating belong to the version the
    run was of (``run_versions``), where that is known: the plan may have moved
    on between the run and either. For each version:

    - ``test_runs_passed`` / ``test_runs_total``: the package's test runs that
      settled, each run counted once by its latest result;
    - ``cost_eur`` / ``cost_usd``: its turns' cost, left out when no turn has it;
    - ``duration_min``: from its first span to its last, results recorded on another
      version left out;
    - ``thumbs_up`` / ``thumbs_down``: its runs' latest ratings, which also come
      with their comments in ``ratings``;
    - ``cases_approved`` / ``cases_approved_unchanged``: the cases a reviewer
      approved on it, and those approved as the AI answered them;
    - ``fields_reviewed`` / ``fields_changed``: the fields of those answers, and
      how many of them the reviewer changed.
    """
    placed: list[tuple[str | None, Span]] = []
    for trace_version, spans in traces:
        for span in spans:
            version = blueprint_version(span.attributes.get(BLUEPRINT_VERSION))
            placed.append((version or blueprint_version(trace_version), span))
    run_version = run_versions(placed)
    spans_of: dict[str, list[Span]] = {}
    # Results recorded once the plan had moved on, by the version their run was of.
    late: dict[str, list[Span]] = {}
    for version, span in placed:
        if span.name == RATING:
            run = str(span.attributes.get("gaik.rating.run_id") or "").strip()
            version = run_version.get(run, version)
        elif _is_settled_run(span):
            run = str(span.attributes.get("gaik.sandbox.run_id") or "")
            if run_version.get(run, version) != version:
                late.setdefault(run_version[run], []).append(span)
                continue
        if version is not None:
            spans_of.setdefault(version, []).append(span)
    found = {}
    for version, spans in spans_of.items():
        runs = _settled_runs([*spans, *late.get(version, [])])
        rated = ratings(spans)
        metrics = {
            TEST_RUNS_PASSED: float(
                sum(1 for s in runs if s.attributes.get("gaik.sandbox.phase") == "succeeded")
            ),
            TEST_RUNS_TOTAL: float(len(runs)),
            VERSION_DURATION: round(
                max(0, max(s.end_ns for s in spans) - min(s.start_ns for s in spans)) / 60e9, 2
            ),
            THUMBS_UP: float(sum(1 for r in rated.values() if r.value == "up")),
            THUMBS_DOWN: float(sum(1 for r in rated.values() if r.value == "down")),
        }
        approved = approvals(spans)
        metrics[CASES_APPROVED] = float(len(approved))
        metrics[CASES_APPROVED_UNCHANGED] = float(sum(1 for _t, c in approved if c == 0))
        metrics[FIELDS_REVIEWED] = float(sum(t for t, _c in approved))
        metrics[FIELDS_CHANGED] = float(sum(c for _t, c in approved))
        eur, usd = _total(spans, "gaik.turn.cost.eur"), _total(spans, "gaik.turn.cost.usd")
        if eur is not None:
            metrics[VERSION_COST_EUR] = eur
        if usd is not None:
            metrics[VERSION_COST_USD] = usd
        known = frozenset(run for run, ran_on in run_version.items() if ran_on == version)
        found[version] = Version(metrics, rated, known)
    return found
