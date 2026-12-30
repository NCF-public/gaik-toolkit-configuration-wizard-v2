"""Give a wizard install the history of one of its own sessions, read from MLflow.

The wizard improves a blueprint from what happened to it: which checks failed and
why, how its test runs were rated, what it cost. All of that is in MLflow, which the
wizard cannot reach. ``session-history`` is the way to it, and only to that:

- It answers one question, ``POST /v1/history`` with a test run of the session as
  the wizard's spans name it (``judge.run_ref``) and when the run was. The session's
  own id is not known here (the collector stores a pseudonym), so the test run is
  what finds the session. There is no way to list or search sessions.
- Each install has its own key (HTTP Basic, the install's name and its key) and gets
  only sessions stored under that name (``job.ENVIRONMENT_TAG``). A session of
  another install is answered like one that does not exist.
- It only reads, and keeps nothing: no copy, no cache, and no text in its log.

What it returns is what ``session-scores`` and ``session-judge`` wrote, so a session
has a history once it has been scored. A check's reason and a rating's comment are
text from the session: whoever reads them must treat them as data.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import hmac
import io
import json
import logging
import math
import os
import re
import socket
import sys
import threading
import time
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from session_scores import facts, job, judge

logger = logging.getLogger("session_history")

PATH = "/v1/history"
KEYS_ENV = "SESSION_HISTORY_KEYS"
RUN_REF = re.compile(r"run-[0-9a-f]{16}")
INSTALL = re.compile(r"[a-z0-9]([a-z0-9-]{0,38}[a-z0-9])?")
#: The shortest key taken: a short one is a mistake in the Secret.
MIN_KEY = 32
#: The question is two short fields.
MAX_BODY = 1024
#: Seconds a caller may take to send its whole question, and again to read the answer.
READ_TIMEOUT_S = 10
#: Connections that wait to be taken. ``socketserver`` keeps five, and drops the rest of a burst.
WAITING = 128
#: Questions answered at the same time. MLflow builds each trace in memory to answer.
AT_ONCE = 2
#: Of them for one install, so that a busy install leaves room for another.
AT_ONCE_EACH = 1
#: No MLflow call is begun after this many seconds of one question: the wizard waits 20 for the
#: answer, and a place held for a caller who has gone is one that others wait for.
ANSWER_S = 19
#: What a busy service asks a caller to wait, in seconds. Only its own 503 carries it: the one a
#: Route gives for a service that is down does not.
RETRY_AFTER_S = 2
#: The longest reason or comment handed on, in characters.
MAX_TEXT = 1000


class Store(judge.Store):
    """The MLflow calls the history needs. None of them writes."""

    def version_runs(self, session: str, environment: str) -> list:
        """The runs of the session's blueprint versions."""
        found, token = [], None
        while True:
            page = self._client.search_runs(
                [self._experiment_id],
                filter_string=f"tags.`{job.VERSION_RUN_TAG}` LIKE '%'"
                f" AND tags.`{job.SESSION_TAG}` = '{job._quoted(session)}'"
                f" AND tags.`{job.ENVIRONMENT_TAG}` = '{job._quoted(environment)}'",
                max_results=100,
                page_token=token,
            )
            found.extend(page)
            token = page.token
            if not token:
                return found


def read_keys(text: str) -> dict[str, bytes]:
    """The installs' keys from lines of ``<name>:<key>``. A line in another form stops the start.

    ``job.UNKNOWN`` is no install's name: every session stored without one is under it.
    """
    keys: dict[str, bytes] = {}
    for number, line in enumerate(filter(None, map(str.strip, text.splitlines())), start=1):
        name, _, key = line.partition(":")
        taken = name in keys or name == job.UNKNOWN
        if not INSTALL.fullmatch(name) or len(key) < MIN_KEY or taken:
            # Never the line itself: it may hold a key.
            raise SystemExit(f"{KEYS_ENV}: line {number} is not a new <name>:<key>")
        keys[name] = key.encode()
    if not keys:
        raise SystemExit(f"{KEYS_ENV} has no install's key")
    return keys


def install_of(header: str | None, keys: dict[str, bytes]) -> str | None:
    """The install whose name and key an ``Authorization: Basic`` header carries, or None."""
    scheme, _, value = (header or "").partition(" ")
    if scheme.lower() != "basic":
        return None
    try:
        given = base64.b64decode(value.strip(), validate=True)
    except (binascii.Error, ValueError):
        return None
    # The name as the Secret has it, never as it was sent. Every install is compared, so
    # the time taken does not tell the names apart.
    found = None
    for name, key in keys.items():
        if hmac.compare_digest(given, name.encode() + b":" + key):
            found = name
    return found


def read_question(body: bytes) -> tuple[str, int]:
    """The test run asked about and when it was, in ms. ValueError when it is no question."""
    asked = json.loads(body)
    if not isinstance(asked, dict):
        raise ValueError("not an object")
    run, at = asked.get("run"), asked.get("at")
    if not isinstance(run, str) or not RUN_REF.fullmatch(run):
        raise ValueError("run is not a test run's reference")
    if not isinstance(at, str):
        raise ValueError("at is not a time")
    when = datetime.fromisoformat(at)
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return run, int(when.timestamp() * 1000)


def _text(value: object) -> str | None:
    return value[:MAX_TEXT] if isinstance(value, str) and value else None


def _marks(feedback: list, version: str) -> list[dict]:
    """The judge's marks for the version. Feedback anyone else gave is not among them."""
    mine = {judge.WRITTEN_BY: judge.COMMAND, judge.JUDGED_VERSION: version}
    marks = {
        a.name.removeprefix(judge.CHECK): {
            "passed": a.value == 1.0,
            # Marks from before several runs were counted together are of one run.
            "passed_in": int(a.metadata.get(judge.PASSED_IN, a.value == 1.0)),
            "judged_in": int(a.metadata.get(judge.JUDGED_IN, 1)),
            "reason": _text(a.rationale),
        }
        for a in feedback
        if a.name.startswith(judge.CHECK) and mine.items() <= (a.metadata or {}).items()
    }
    return [{"check": name, **marks[name]} for name in sorted(marks)]


def _ratings(feedback: list, versions: list) -> list[dict]:
    """Each rated test run's thumb and comment, as ``session-scores`` wrote them, and the
    blueprint version it rates: None where the version's run does not name the test run."""
    version_of = {
        run: int(found.data.tags[facts.BLUEPRINT_VERSION])
        for found in versions
        for run in found.data.tags.get(job.RATED_RUNS_TAG, "").split()
    }
    ratings = {}
    for a in feedback:
        mark = a.metadata or {}
        run = mark.get(job.RATED_RUN)
        if a.name == facts.USER_RATING and mark.get(job.WRITTEN_BY) == job.SOURCE_ID and run:
            ratings[run] = {"rating": a.value, "comment": _text(a.rationale)}
    return [{"run": run, "version": version_of.get(run), **ratings[run]} for run in sorted(ratings)]


#: The numbers of a version handed on: its own (``facts.VERSION_METRICS``) and its marks'.
NUMBERS = (*facts.VERSION_METRICS, judge.CHECKS_PASSED, judge.CHECKS_TOTAL, judge.QUALITY)
NUMBERS += (judge.RUNS_JUDGED,)


def history(store, run: str, at_ms: int, environment: str) -> dict | None:
    """What MLflow has of the session the test run belongs to; None when it has nothing."""
    sessions = {session for session, _env in judge.versions_of(store, run, at_ms, environment)}
    if len(sessions) != 1:
        return None
    versions = store.version_runs(sessions.pop(), environment)
    if not versions:
        return None
    # The ratings are on the session's first trace, and a version's marks where they were written.
    traces = {
        found.data.tags.get(tag)
        for found in versions
        for tag in (job.FIRST_TRACE_TAG, judge.TRACE_TAG)
    }
    feedback = [a for trace in sorted(filter(None, traces)) for a in store.feedback(trace)]
    told = []
    for found in versions:
        version = found.data.tags[facts.BLUEPRINT_VERSION]
        numbers = {name: found.data.metrics.get(name, math.nan) for name in NUMBERS}
        told.append(
            {
                "version": int(version),
                "numbers": {name: n for name, n in numbers.items() if not math.isnan(n)},
                "checks": _marks(feedback, version),
            }
        )
    told.sort(key=lambda one: one["version"])
    return {"versions": told, "ratings": _ratings(feedback, versions)}


class _InTime:
    """The store, until ``ANSWER_S`` from now."""

    def __init__(self, store):
        self._store = store
        self._until = time.monotonic() + ANSWER_S

    def __getattr__(self, name: str):
        if time.monotonic() > self._until:
            raise TimeoutError("the answer took too long")
        return getattr(self._store, name)


class _Question(io.RawIOBase):
    """What a caller sends, until ``READ_TIMEOUT_S`` from the start. The socket's own time
    limit starts again at every byte, so it does not end a question sent slowly."""

    def __init__(self, connection: socket.socket):
        self._connection = connection
        self._until = time.monotonic() + READ_TIMEOUT_S

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        left = self._until - time.monotonic()
        if left <= 0:
            raise TimeoutError("the question took too long")
        self._connection.settimeout(left)
        try:
            return self._connection.recv_into(buffer)
        finally:
            self._connection.settimeout(READ_TIMEOUT_S)


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = WAITING


def server(store, keys: dict[str, bytes], host: str, port: int) -> ThreadingHTTPServer:
    """The HTTP server. ``store`` stands for MLflow, so tests can stand in for it."""
    free = threading.BoundedSemaphore(AT_ONCE)
    free_for = {install: threading.BoundedSemaphore(AT_ONCE_EACH) for install in keys}

    class Handler(BaseHTTPRequestHandler):
        server_version, sys_version = "session-history", ""
        timeout = READ_TIMEOUT_S

        def setup(self) -> None:
            super().setup()
            self.rfile.close()
            self.rfile = io.BufferedReader(_Question(self.connection))

        def _answer(self, status: int, answer: dict, **headers: str) -> None:
            body = json.dumps(answer, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for name, value in headers.items():
                self.send_header(name.replace("_", "-"), value)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802 - the name http.server calls
            if self.path == "/healthz":
                self._answer(200, {"status": "ok"})
            else:
                self._answer(404, {"detail": "Not found."})

        def do_POST(self) -> None:  # noqa: N802
            if self.path != PATH:
                self._answer(404, {"detail": "Not found."})
                return
            install = install_of(self.headers.get("Authorization"), keys)
            if install is None:
                logger.warning("a question came without a known install's key")
                self._answer(401, {"detail": "Unknown key."}, WWW_Authenticate="Basic")
                return
            status, answer = self._history(install)
            # The install and the outcome only: the run would lead to the session.
            logger.info("%s: %d", install, status)
            wait = {"Retry_After": str(RETRY_AFTER_S)} if status == 503 else {}
            self._answer(status, answer, **wait)

        def _history(self, install: str) -> tuple[int, dict]:
            length = self.headers.get("Content-Length", "")
            if not length.isdecimal() or int(length) > MAX_BODY:
                return 413, {"detail": "Send one short JSON object."}
            try:
                run, at_ms = read_question(self.rfile.read(int(length)))
            except (ValueError, OverflowError):
                return 400, {"detail": "Send run (run-…) and at (ISO 8601)."}
            busy = 503, {"detail": "Busy. Try again soon."}
            if not free_for[install].acquire(blocking=False):
                return busy
            try:
                if not free.acquire(blocking=False):
                    return busy
                try:
                    found = history(_InTime(store), run, at_ms, install)
                finally:
                    free.release()
            except Exception as error:  # noqa: BLE001 - MLflow's trouble is not the caller's
                # The kind of failure only: its text could quote the session.
                logger.error("MLflow could not be read (%s)", type(error).__name__)
                return 502, {"detail": "The history could not be read."}
            finally:
                free_for[install].release()
            if found is None:
                return 404, {"detail": "No history."}
            return 200, found

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            """No access log: ``do_POST`` logs what is needed."""

    return _Server((host, port), Handler)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="session-history", description=(__doc__ or "").split("\n")[0]
    )
    parser.add_argument(
        "--experiment", default=os.environ.get("SESSION_SCORES_EXPERIMENT", job.EXPERIMENT)
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=4330)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    # A question MLflow does not answer in time must not hold its place long after the
    # caller has given up, as MLflow's own two minutes and seven retries would.
    os.environ.setdefault("MLFLOW_HTTP_REQUEST_TIMEOUT", "8")
    os.environ.setdefault("MLFLOW_HTTP_REQUEST_MAX_RETRIES", "0")
    keys = read_keys(os.environ.get(KEYS_ENV, ""))
    store = Store(os.environ.get("MLFLOW_TRACKING_URI", "http://127.0.0.1:5000"), args.experiment)
    logger.info("answering %s on port %d", ", ".join(sorted(keys)), args.port)
    server(store, keys, args.host, args.port).serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
