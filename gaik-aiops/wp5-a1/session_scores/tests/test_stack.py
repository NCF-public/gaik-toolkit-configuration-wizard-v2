"""The job against the running stack: a synthetic session goes through the collector
into MLflow, the job scores it, and the scores and the group's run are read back.

Skipped without the stack (gaik-aiops/deploy/compose). The session goes to the
``example-producer`` experiment, so the wizard's own experiment is left alone.
"""

import base64
import hashlib
import json
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import pytest
from session_scores import facts, history, job, judge

COLLECTOR = "http://127.0.0.1:4318"
MLFLOW = "http://127.0.0.1:5000"
EXPERIMENT = "example-producer"


def _up() -> bool:
    try:
        urllib.request.urlopen(f"{MLFLOW}/health", timeout=3)
        probe = urllib.request.Request(
            f"{COLLECTOR}/v1/traces", data=b"{}", headers={"Content-Type": "application/json"}
        )
        urllib.request.urlopen(probe, timeout=3)
    except Exception:  # noqa: BLE001
        return False
    return True


pytestmark = pytest.mark.skipif(not _up(), reason="collector or MLflow not running")


def _attr(key: str, value) -> dict:
    if isinstance(value, float):
        return {"key": key, "value": {"doubleValue": value}}
    return {"key": key, "value": {"stringValue": str(value)}}


def _request(session: str, version: str, child_name: str, child: dict) -> dict:
    """One request trace: a root span naming the session and the agent, and one span under it."""
    trace_id, root_id, now = secrets.token_hex(16), secrets.token_hex(8), time.time_ns()
    root = {
        "traceId": trace_id,
        "spanId": root_id,
        "name": "PATCH /sessions/{session_id}",
        "kind": 2,
        "startTimeUnixNano": str(now - 2_000_000_000),
        "endTimeUnixNano": str(now),
        "attributes": [
            _attr("gaik.session.id", session),
            _attr("gaik.agent.model", "synthetic-model"),
            _attr("gaik.agent.reasoning", "high"),
        ],
    }
    under = {
        "traceId": trace_id,
        "spanId": secrets.token_hex(8),
        "parentSpanId": root_id,
        "name": child_name,
        "kind": 1,
        "startTimeUnixNano": str(now - 1_500_000_000),
        "endTimeUnixNano": str(now - 500_000_000),
        "attributes": [_attr("gaik.session.id", session), *(_attr(k, v) for k, v in child.items())],
    }
    body = {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": [
                        _attr("service.name", EXPERIMENT),
                        _attr("service.version", version),
                        _attr("deployment.environment.name", "test"),
                    ]
                },
                "scopeSpans": [{"scope": {"name": "test"}, "spans": [root, under]}],
            }
        ]
    }
    request = urllib.request.Request(
        f"{COLLECTOR}/v1/traces",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=5) as response:
        assert response.status == 200
    return {"trace_id": f"tr-{trace_id}"}


def _get(path: str, **query) -> dict:
    with urllib.request.urlopen(
        f"{MLFLOW}{path}?{urllib.parse.urlencode(query)}", timeout=10
    ) as response:
        return json.load(response)


def _stored(trace_id: str) -> dict:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            return _get("/api/3.0/mlflow/traces/get", trace_id=trace_id)["trace"]["trace_info"]
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
        time.sleep(1)
    raise AssertionError(f"trace {trace_id} did not reach MLflow")


def _run_job() -> None:
    assert (
        job.main(["--experiment", EXPERIMENT, "--settle-minutes", "0", "--lookback-hours", "1"])
        == 0
    )


@pytest.fixture(scope="module")
def scored_session() -> dict:
    """A finished session with a passed PoC run, scored by one pass of the job."""
    session, version = f"session-{secrets.token_hex(6)}", f"test-{secrets.token_hex(4)}"
    first = _request(
        session, version, facts.TURN, {"gaik.turn.cost.eur": 1.25, "gaik.turn.cost.usd": 1.4}
    )
    time.sleep(0.05)
    others = [
        _request(
            session,
            version,
            facts.SANDBOX_RESULT,
            {"gaik.sandbox.kind": "run", "gaik.sandbox.phase": "succeeded"},
        ),
        _request(
            session,
            version,
            facts.GATE,
            {"gaik.gate": "gate_4", "gaik.gate.from": "pending", "gaik.gate.to": "approved"},
        ),
    ]
    for sent in (first, *others):
        _stored(sent["trace_id"])
    _run_job()
    return {
        "first": first["trace_id"],
        "others": [o["trace_id"] for o in others],
        "version": version,
    }


def _scores(trace_id: str) -> dict:
    return {
        a["assessment_name"]: a["feedback"]["value"]
        for a in _stored(trace_id).get("assessments", [])
        if a["source"]["source_id"] == job.SOURCE_ID
    }


def test_the_sessions_first_trace_carries_its_scores(scored_session):
    scores = _scores(scored_session["first"])
    assert scores[facts.FINISHED] == 1.0
    assert scores[facts.POC_PASSED] == 1.0
    assert scores[facts.REJECTIONS] == 0.0
    assert scores[facts.COST_EUR] == 1.25
    assert scores[facts.FINISHED_POC_COST_EUR] == 1.25


def test_the_sessions_other_traces_carry_none(scored_session):
    for trace_id in scored_session["others"]:
        assert _scores(trace_id) == {}


def test_a_second_pass_changes_nothing(scored_session):
    before = _stored(scored_session["first"])["assessments"]
    _run_job()
    assert _stored(scored_session["first"])["assessments"] == before


def test_the_group_has_a_run_with_its_rates(scored_session):
    filter_string = f"params.wizard_version = '{scored_session['version']}'"
    experiment = _get("/api/2.0/mlflow/experiments/get-by-name", experiment_name=EXPERIMENT)
    body = {"experiment_ids": [experiment["experiment"]["experiment_id"]], "filter": filter_string}
    request = urllib.request.Request(
        f"{MLFLOW}/api/2.0/mlflow/runs/search",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        (run,) = json.load(response)["runs"]
    metrics = {m["key"]: m["value"] for m in run["data"]["metrics"]}
    params = {p["key"]: p["value"] for p in run["data"]["params"]}
    assert params == {
        "environment": "test",
        "wizard_version": scored_session["version"],
        "model": "synthetic-model",
        "reasoning": "high",
    }
    assert metrics["sessions"] == 1.0
    assert metrics["finished_pct"] == 100.0
    assert metrics["poc_passed_pct"] == 100.0
    assert metrics["eur_per_finished_poc"] == 1.25


# A rated session, sent as the wizard API sends it: by its own way in, with an install's key,
# so the collector keeps the rating's comment (and checks it again). It goes to the
# wizard's experiment; its wizard version is made up, so its runs are told apart from any other.
WIZARD_API_WAY_IN = "http://127.0.0.1:4323"
WIZARD_INSTALL = "local:wizard-install-local-only"
WIZARD_EXPERIMENT = "wizard-v2-api"
PHONE_NUMBER = "+358 40 123 4567"


def _wizard_request(
    session: str, wizard_version: str, blueprint: int, name: str, child: dict
) -> str:
    trace_id, root_id, now = secrets.token_hex(16), secrets.token_hex(8), time.time_ns()
    common = {"traceId": trace_id, "startTimeUnixNano": str(now - 2_000_000_000)}
    spans = [
        {
            **common,
            "spanId": root_id,
            "name": "POST /sessions/{session_id}/chat",
            "kind": 2,
            "endTimeUnixNano": str(now),
            "attributes": [
                _attr("gaik.session.id", session),
                {"key": facts.BLUEPRINT_VERSION, "value": {"intValue": str(blueprint)}},
            ],
        },
        {
            **common,
            "spanId": secrets.token_hex(8),
            "parentSpanId": root_id,
            "name": name,
            "kind": 1,
            "endTimeUnixNano": str(now - 500_000_000),
            "attributes": [
                _attr("gaik.session.id", session),
                *(_attr(k, v) for k, v in child.items()),
            ],
        },
    ]
    resource = [
        _attr("service.name", WIZARD_EXPERIMENT),
        _attr("service.version", wizard_version),
        _attr("deployment.environment.name", "test"),
    ]
    body = {
        "resourceSpans": [
            {
                "resource": {"attributes": resource},
                "scopeSpans": [{"scope": {"name": "test"}, "spans": spans}],
            }
        ]
    }
    request = urllib.request.Request(
        f"{WIZARD_API_WAY_IN}/v1/traces",
        data=json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": "Basic " + base64.b64encode(WIZARD_INSTALL.encode()).decode(),
        },
    )
    with urllib.request.urlopen(request, timeout=5) as response:
        assert response.status == 200
    # The collector stores an install's trace under an id made from the install's name and the id sent.
    stored = f"wizard-install:{WIZARD_INSTALL.split(':')[0]}:{trace_id}"
    return f"tr-{hashlib.sha256(stored.encode()).hexdigest()[:32]}"


def _run_job_on_the_wizards_experiment() -> None:
    argv = ["--experiment", WIZARD_EXPERIMENT, "--settle-minutes", "0", "--lookback-hours", "1"]
    assert job.main(argv) == 0


def _version_runs(wizard_version: str) -> list[dict]:
    experiment = _get("/api/2.0/mlflow/experiments/get-by-name", experiment_name=WIZARD_EXPERIMENT)
    body = {
        "experiment_ids": [experiment["experiment"]["experiment_id"]],
        "filter": f"tags.`service.version` = '{wizard_version}'"
        f" AND tags.`{job.VERSION_RUN_TAG}` LIKE '%'",
    }
    request = urllib.request.Request(
        f"{MLFLOW}/api/2.0/mlflow/runs/search",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.load(response).get("runs", [])


@pytest.fixture(scope="module")
def rated_session() -> dict:
    """One test run of blueprint version 2, rated down with a phone number in the comment."""
    session, wizard_version = f"session-{secrets.token_hex(6)}", f"test-{secrets.token_hex(4)}"
    first = _wizard_request(session, wizard_version, 2, facts.TURN, {"gaik.turn.cost.eur": 0.75})
    time.sleep(0.05)
    sent = [
        first,
        _wizard_request(
            session,
            wizard_version,
            2,
            facts.SANDBOX_RESULT,
            {
                "gaik.sandbox.kind": "run",
                "gaik.sandbox.phase": "succeeded",
                "gaik.sandbox.run_id": "run-0123456789abcdef",
            },
        ),
        _wizard_request(
            session,
            wizard_version,
            2,
            facts.RATING,
            {
                "gaik.rating.value": "down",
                "gaik.rating.run_id": "run-0123456789abcdef",
                "gaik.rating.comment": f"Wrong total, call me on {PHONE_NUMBER}",
            },
        ),
    ]
    for trace_id in sent:
        _stored(trace_id)
    _run_job_on_the_wizards_experiment()
    return {"first": first, "wizard_version": wizard_version}


def test_the_rating_is_the_users_feedback_on_the_first_trace_without_the_phone_number(
    rated_session,
):
    info = _stored(rated_session["first"])
    [rating] = [a for a in info.get("assessments", []) if a["assessment_name"] == facts.USER_RATING]
    assert rating["feedback"]["value"] == "down"
    assert rating["rationale"] == "Wrong total, call me on [phone number removed]"
    assert rating["source"] == {"source_type": "HUMAN", "source_id": job.RATING_SOURCE_ID}
    assert "123 4567" not in json.dumps(info)


def test_the_blueprint_version_has_one_run_with_its_checks_cost_and_feedback(rated_session):
    _run_job_on_the_wizards_experiment()  # a second pass updates, and makes no other run
    [run] = _version_runs(rated_session["wizard_version"])
    tags = {t["key"]: t["value"] for t in run["data"]["tags"]}
    metrics = {m["key"]: m["value"] for m in run["data"]["metrics"]}
    assert tags[facts.BLUEPRINT_VERSION] == "2"
    assert tags["deployment.environment.name"] == "local"  # the install's name
    assert tags[job.FIRST_TRACE_TAG] == rated_session["first"]
    assert (metrics[facts.TEST_RUNS_PASSED], metrics[facts.TEST_RUNS_TOTAL]) == (1.0, 1.0)
    assert metrics[facts.VERSION_COST_EUR] == 0.75
    assert (metrics[facts.THUMBS_UP], metrics[facts.THUMBS_DOWN]) == (0.0, 1.0)
    assert metrics[facts.VERSION_DURATION] > 0
    query = urllib.parse.urlencode({"run_id": run["info"]["run_id"], "path": job.RATINGS_FILE})
    with urllib.request.urlopen(f"{MLFLOW}/get-artifact?{query}", timeout=10) as response:
        ratings = json.load(response)
    # The comment is on the first trace's feedback only: the run outlives the traces.
    assert ratings == [{"run": "run-0123456789abcdef", "rating": "down", "commented": True}]


def test_a_judged_test_runs_marks_reach_its_blueprint_version(tmp_path):
    session, wizard = f"session-{secrets.token_hex(6)}", f"test-{secrets.token_hex(4)}"
    runs = [f"{time.strftime('%Y%m%d%H%M%S', time.gmtime())}-{secrets.token_hex(4)}" for _ in "12"]
    sent = [
        _request(
            session,
            wizard,
            facts.SANDBOX_RESULT,
            {
                "gaik.sandbox.kind": "run",
                "gaik.sandbox.phase": "succeeded",
                "gaik.sandbox.run_id": judge.run_ref(run),
                facts.BLUEPRINT_VERSION: version,
            },
        )
        for version, run in enumerate(runs, start=1)
    ]
    for one in sent:
        _stored(one["trace_id"])
    _run_job()
    marks = tmp_path / "a.verdict.json"
    checks = {"total": {"pass": True, "reason": "right"}, "sender": {"pass": False, "reason": "no"}}
    marks.write_text(
        json.dumps({"judge": "test:/m", "case": "a", "test_run": runs[1], "checks": checks})
    )
    for _ in range(2):  # Written again, the marks are replaced, not added to.
        assert judge.main(["write", str(marks), "--experiment", EXPERIMENT]) == 0

    store = judge.Store(MLFLOW, EXPERIMENT)
    pseudonym = store._client.get_trace(sent[0]["trace_id"]).info.trace_metadata[job.SESSION_KEY]
    first, second = (store.version_run(f"{pseudonym}|{v}", "test").data for v in (1, 2))
    assert judge.CHECKS_TOTAL not in first.metrics
    assert second.metrics["check.total"] == 1.0
    assert second.metrics["check.sender"] == 0.0
    assert second.metrics[judge.QUALITY] == 50.0
    assert second.tags[judge.RUN_TAG] == judge.run_ref(runs[1])
    written = [
        (a["assessment_name"], a["feedback"]["value"], a["rationale"])
        for a in _stored(second.tags[job.FIRST_TRACE_TAG])["assessments"]
        if a["source"]["source_id"] == "test:/m"
    ]
    assert sorted(written) == [("check.sender", 0.0, "no"), ("check.total", 1.0, "right")]

    assert store.feedback("tr-" + "0" * 32) == []  # a deleted trace has none

    # The wizard install asks for the same session's history by any of its test runs.
    http = history.server(history.Store(MLFLOW, EXPERIMENT), {"test": b"k" * 64}, "127.0.0.1", 0)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    passwords = urllib.request.HTTPPasswordMgrWithPriorAuth()
    url = f"http://127.0.0.1:{http.server_port}{history.PATH}"
    passwords.add_password(None, url, "test", "k" * 64, is_authenticated=True)
    ask = urllib.request.build_opener(urllib.request.HTTPBasicAuthHandler(passwords))
    at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    question = json.dumps({"run": judge.run_ref(runs[0]), "at": at}).encode()
    try:
        with ask.open(url, question, timeout=30) as response:
            told = json.load(response)
    finally:
        http.shutdown()
        http.server_close()
    before, after = told["versions"]
    assert (before["version"], before["checks"]) == (1, [])
    assert after["version"] == 2
    assert after["numbers"]["quality_percent"] == 50.0
    assert after["checks"] == [
        {"check": "sender", "passed": False, "passed_in": 0, "judged_in": 1, "reason": "no"},
        {"check": "total", "passed": True, "passed_in": 1, "judged_in": 1, "reason": "right"},
    ]
