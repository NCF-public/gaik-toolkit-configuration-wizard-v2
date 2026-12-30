"""The history service (session_scores.history): who may ask, for what, and what is answered.

The stand-in for MLflow holds one judged and rated session of the install ``s4``.
"""

import base64
import json
import logging
import math
import socket
import threading
import time
import urllib.error
import urllib.request
from types import SimpleNamespace

import pytest
from session_scores import facts, history, job, judge
from session_scores.facts import Span
from session_scores.job import Header

RUN, AT = judge.run_ref("20270104103000-4e5f6a7b"), "2027-01-04T10:30:00+00:00"
KEYS = {"s4": b"a" * 64, "staging": b"b" * 64}
SECRET_TEXT = "the output names nobody"


def _feedback(name, value, rationale, **metadata):
    return SimpleNamespace(name=name, value=value, rationale=rationale, metadata=metadata or None)


def _version(number, **metrics):
    # An earlier trace arrived after version 2 was judged: its marks stayed on t1.
    tags = {facts.BLUEPRINT_VERSION: str(number), job.FIRST_TRACE_TAG: "t0"}
    tags[job.RATED_RUNS_TAG] = f"run-other {RUN}" if number == 2 else ""
    if number == 2:
        tags[judge.TRACE_TAG] = "t1"
    return SimpleNamespace(data=SimpleNamespace(tags=tags, metrics=metrics))


class FakeStore:
    """No method here writes, and the service asks for no other."""

    def __init__(self):
        self.read = []

    def traces_naming(self, ref, around_ms):
        tags = {job.ENVIRONMENT_TAG: "s4", facts.BLUEPRINT_VERSION: "2"}
        return [Header("t2", around_ms, 1, "s", tags)] if ref == RUN else []

    def spans(self, trace_id):
        self.read.append(trace_id)
        return [
            Span(
                facts.SANDBOX_RESULT,
                1,
                2,
                True,
                {
                    "gaik.sandbox.run_id": RUN,
                    "gaik.sandbox.kind": "run",
                    "gaik.sandbox.phase": "failed",
                },
            )
        ]

    def version_runs(self, session, environment):
        assert (session, environment) == ("s", "s4")
        return [
            _version(10, cost_eur=0.5),
            _version(2, cost_eur=1.25, cost_usd=math.nan, checks_total=2.0, **{"check.total": 1.0}),
        ]

    def feedback(self, trace_id):
        two = {judge.WRITTEN_BY: judge.COMMAND, judge.JUDGED_VERSION: "2"}
        rated = {job.WRITTEN_BY: job.SOURCE_ID, job.RATED_RUN: RUN}
        if trace_id == "t0":
            return [
                _feedback(facts.USER_RATING, "down", "x" * 5000, **rated),
                _feedback(facts.USER_RATING, "up", "added by a person"),
                _feedback(facts.FINISHED, 1.0, None),
            ]
        assert trace_id == "t1"
        return [
            _feedback("check.total", 1.0, "EUR 160", **two),
            _feedback(
                "check.sender",
                0.333,
                SECRET_TEXT,
                **two,
                **{judge.PASSED_IN: "1", judge.JUDGED_IN: "3"},
            ),
            _feedback("check.total", 0.0, "added by a person"),
        ]


@pytest.fixture
def asked(monkeypatch):
    """Ask the running service: ``asked(install, key, body)`` gives (status, answer)."""
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    store = FakeStore()
    http = history.server(store, KEYS, "127.0.0.1", 0)
    threading.Thread(target=http.serve_forever, daemon=True).start()

    def ask(install="s4", key=None, body=None, path=history.PATH):
        key = KEYS[install].decode() if key is None else key
        data = json.dumps({"run": RUN, "at": AT} if body is None else body).encode()
        basic = base64.b64encode(f"{install}:{key}".encode()).decode()
        request = urllib.request.Request(
            f"http://127.0.0.1:{http.server_port}{path}",
            data=data,
            headers={"Authorization": f"Basic {basic}"},
        )
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as error:
            return error.code, json.load(error)

    ask.store, ask.http = store, http
    yield ask
    http.shutdown()
    http.server_close()


def test_the_history_has_each_versions_numbers_marks_and_the_ratings(asked):
    status, answer = asked()
    assert status == 200
    second, tenth = answer["versions"]
    assert second == {
        "version": 2,
        # Neither a number that was not recorded nor one that is a mark's own metric.
        "numbers": {"cost_eur": 1.25, "checks_total": 2.0},
        "checks": [
            {
                "check": "sender",
                "passed": False,
                "passed_in": 1,
                "judged_in": 3,
                "reason": SECRET_TEXT,
            },
            # Written before several runs were counted together.
            {
                "check": "total",
                "passed": True,
                "passed_in": 1,
                "judged_in": 1,
                "reason": "EUR 160",
            },
        ],
    }
    assert (tenth["version"], tenth["checks"]) == (10, [])
    assert answer["ratings"] == [
        {"run": RUN, "version": 2, "rating": "down", "comment": "x" * 1000}
    ]


def test_a_rating_of_a_run_no_version_names_has_no_version():
    rated = {job.WRITTEN_BY: job.SOURCE_ID, job.RATED_RUN: "run-old"}
    [rating] = history._ratings([_feedback(facts.USER_RATING, "up", None, **rated)], [_version(2)])
    assert (rating["run"], rating["version"]) == ("run-old", None)


def test_an_install_gets_no_other_installs_session(asked):
    unknown = asked("s4", body={"run": "run-" + "0" * 16, "at": AT})
    assert asked("staging") == unknown == (404, {"detail": "No history."})
    assert asked.store.read == []  # not even looked at


@pytest.mark.parametrize("install, key", [("s4", "b" * 64), ("s4", ""), ("other", "-" * 64)])
def test_a_wrong_key_is_refused(asked, install, key):
    assert asked(install, key) == (401, {"detail": "Unknown key."})
    assert asked.store.read == []


@pytest.mark.parametrize("header", [None, "", "Basic", "Basic %%%", "Bearer " + "a" * 64])
def test_a_header_without_a_name_and_a_key_names_nobody(header):
    assert history.install_of(header, KEYS) is None


@pytest.mark.parametrize(
    "body",
    [
        [],
        {},
        {"run": RUN},
        {"run": RUN, "at": "yesterday"},
        {"run": RUN, "at": 5},
        {"run": f"{RUN}' OR 1=1", "at": AT},
        {"run": RUN.upper(), "at": AT},
    ],
)
def test_anything_but_a_run_and_a_time_is_refused(asked, body):
    assert asked(body=body)[0] == 400
    assert asked.store.read == []


def test_a_long_question_is_not_read(asked):
    assert asked(body={"run": "x" * 2000})[0] == 413


def test_there_is_no_other_way_in(asked):
    assert asked(path="/v1/sessions")[0] == 404


def test_mlflows_trouble_is_told_without_its_text(asked, caplog):
    def fail(*_args):
        raise RuntimeError(SECRET_TEXT)

    asked.store.version_runs = fail
    assert asked() == (502, {"detail": "The history could not be read."})
    assert "RuntimeError" in caplog.text
    assert SECRET_TEXT not in caplog.text


def test_the_log_names_the_install_and_nothing_of_the_session(asked, caplog):
    caplog.set_level(logging.INFO, "session_history")
    asked()
    assert "s4: 200" in caplog.text
    assert RUN not in caplog.text and SECRET_TEXT not in caplog.text


def test_only_so_many_questions_at_once_and_one_for_each_install(asked, monkeypatch):
    going, go = threading.Semaphore(0), threading.Event()

    def slow(*_args):
        going.release()
        go.wait(5)

    monkeypatch.setattr(history, "history", slow)
    first = [threading.Thread(target=asked, args=(install,)) for install in KEYS]
    first[0].start()
    assert going.acquire(timeout=5)
    # The install's own second question is refused; another install's is answered beside the first.
    assert asked("s4")[0] == 503
    first[1].start()
    assert going.acquire(timeout=5)
    assert len(first) == history.AT_ONCE
    assert asked("staging")[0] == 503
    go.set()
    for thread in first:
        thread.join()
    assert [asked(install)[0] for install in KEYS] == [404, 404]


def test_the_places_are_shared_by_all_installs(monkeypatch):
    going, go = threading.Semaphore(0), threading.Event()

    def slow(*_args):
        going.release()
        go.wait(5)

    monkeypatch.setattr(history, "history", slow)
    monkeypatch.setattr(history, "AT_ONCE", 1)
    http = history.server(None, KEYS, "127.0.0.1", 0)
    threading.Thread(target=http.serve_forever, daemon=True).start()

    def ask(install):
        basic = base64.b64encode(install.encode() + b":" + KEYS[install]).decode()
        with socket.create_connection(http.server_address, timeout=5) as caller:
            body = json.dumps({"run": RUN, "at": AT})
            head = f"POST {history.PATH} HTTP/1.0\r\nAuthorization: Basic {basic}\r\n"
            caller.sendall(f"{head}Content-Length: {len(body)}\r\n\r\n{body}".encode())
            answer = caller.makefile("rb").read()
            # Only a busy service says when to come back, not a Route whose service is down.
            assert (b"\r\nRetry-After: 2\r\n" in answer) == (answer.split()[1] == b"503")
            return answer.split()[1]

    first = threading.Thread(target=ask, args=("s4",))
    first.start()
    assert going.acquire(timeout=5)
    assert ask("staging") == b"503"
    go.set()
    first.join()
    assert ask("staging") == b"404"
    http.shutdown()
    http.server_close()


def test_a_question_that_takes_too_long_gives_its_place_back(asked, monkeypatch):
    monkeypatch.setattr(history, "ANSWER_S", 0.2)
    real = asked.store.version_runs

    def slow(*args):
        time.sleep(0.3)
        return real(*args)

    asked.store.version_runs = slow
    assert asked() == (502, {"detail": "The history could not be read."})
    asked.store.version_runs = real
    assert asked()[0] == 200


def test_a_burst_of_callers_is_answered(asked):
    """All connect before the first is taken, as when the service is busy for a moment."""
    assert asked.http.request_queue_size == history.WAITING >= 50


@pytest.mark.parametrize("sent", [b"POST /v1/his", b"POST /v1/history HTTP/1.0\r\nX-A: "])
def test_a_question_sent_a_little_at_a_time_is_ended(monkeypatch, sent):
    monkeypatch.setattr(history, "READ_TIMEOUT_S", 0.5)
    http = history.server(FakeStore(), KEYS, "127.0.0.1", 0)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    began = time.monotonic()
    with socket.create_connection(http.server_address, timeout=5) as caller:
        caller.sendall(sent)
        with pytest.raises(OSError):  # The service has closed the connection.
            while time.monotonic() - began < 4:
                caller.sendall(b"x")
                time.sleep(0.1)
    assert time.monotonic() - began < 3
    http.shutdown()
    http.server_close()


def test_keys_are_read_a_line_each():
    assert history.read_keys(f"s4:{'a' * 64}\n\nstaging:{'b' * 64}\n") == KEYS


@pytest.mark.parametrize(
    "text",
    [
        "",
        "s4",
        "s4:short",
        "S4:" + "a" * 64,
        f"s4:{'a' * 64}\ns4:{'b' * 64}",
        "a" * 64,
        f"{job.UNKNOWN}:{'a' * 64}",
    ],
)
def test_keys_in_another_form_stop_the_start_without_being_shown(text):
    with pytest.raises(SystemExit) as error:
        history.read_keys(text)
    assert "aaaa" not in str(error.value) and "short" not in str(error.value)
