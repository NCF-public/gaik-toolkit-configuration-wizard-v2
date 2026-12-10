"""The span relay, run as the pod runs it: ``python -c`` with its settings in the environment.

A fake monitoring stack stands in for the toolkit's way in. No database, no cluster.
"""

from __future__ import annotations

import http.client
import http.server
import os
import socket
import subprocess
import sys
import threading
import time

import pytest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from wizard_api.services.span_relay_script import RELAY_PATH, RELAY_SCRIPT

TOKEN = "relay-test-token"
LABELS = "service.name=wizard-poc-run,gaik.run.id=run-1,deployment.environment.name=s4"


def _request(*resources: dict[str, str]) -> bytes:
    """A trace request as gaik's exporter sends it: one span under each resource."""
    request = ExportTraceServiceRequest()
    for labels in resources or ({},):
        group = request.resource_spans.add()
        for name, value in labels.items():
            group.resource.attributes.add(key=name).value.string_value = value
        group.scope_spans.add().spans.add(name="gaik.llm_call")
    return request.SerializeToString()


def _resources(body: bytes) -> list[dict[str, str]]:
    request = ExportTraceServiceRequest()
    request.ParseFromString(body)
    return [
        {one.key: one.value.string_value for one in group.resource.attributes}
        for group in request.resource_spans
    ]


def _spans(count: int) -> bytes:
    """One trace request with ``count`` spans under one resource."""
    request = ExportTraceServiceRequest()
    scope = request.resource_spans.add().scope_spans.add()
    for _ in range(count):
        scope.spans.add(name="gaik.llm_call")
    return request.SerializeToString()


def _span_count(received: list[dict]) -> int:
    total = 0
    for one in received:
        request = ExportTraceServiceRequest()
        request.ParseFromString(one["body"])
        total += sum(len(s.spans) for g in request.resource_spans for s in g.scope_spans)
    return total


def _varint(number: int) -> bytes:
    out = bytearray()
    while True:
        low, number = number & 0x7F, number >> 7
        out.append(low | (0x80 if number else 0))
        if not number:
            return bytes(out)


def _field(number: int, payload: bytes) -> bytes:
    """One length-delimited field as it is on the wire, known to the classes or not."""
    return _varint(number << 3 | 2) + _varint(len(payload)) + payload


def _passed_on(body: bytes) -> bytes:
    """``body`` as the relay passes it on: with the run's labels on every resource."""
    request = ExportTraceServiceRequest()
    request.ParseFromString(body)
    for group in request.resource_spans:
        for pair in LABELS.split(","):
            name, value = pair.split("=", 1)
            group.resource.attributes.add(key=name).value.string_value = value
    return request.SerializeToString()


SPANS = _request()


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class _Stack:
    """A stand-in for the monitoring stack: keeps what it was sent, answers ``status``."""

    def __init__(self, status: int = 200, location: str | None = None):
        self.received: list[dict] = []
        stack = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                stack.received.append(
                    {"path": self.path, "headers": dict(self.headers.items()), "body": body}
                )
                self.send_response(status)
                if location:
                    self.send_header("Location", location)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self):
                # A redirect that is followed arrives as a GET: it is kept like a POST.
                self.do_POST()

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class _Relay:
    def __init__(self, target: str, token: str | None, settings: dict[str, str] | None = None):
        self.port = _free_port()
        env = {
            "PATH": os.environ["PATH"],
            "SPAN_RELAY_TARGET": target,
            "SPAN_RELAY_PORT": str(self.port),
            "SPAN_RELAY_LABELS": LABELS,
            **(settings or {}),
        }
        if token is not None:
            env["GAIK_OTLP_TOKEN"] = token
        self.process = subprocess.Popen(
            [sys.executable, "-c", RELAY_SCRIPT],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                socket.create_connection(("127.0.0.1", self.port), timeout=0.2).close()
                return
            except OSError:
                time.sleep(0.05)
        self.close()
        raise AssertionError("the relay did not start")

    def post(self, path: str = RELAY_PATH, body: bytes = SPANS, headers: dict | None = None) -> int:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        try:
            connection.request(
                "POST",
                path,
                body=body,
                headers={"Content-Type": "application/x-protobuf", **(headers or {})},
            )
            return connection.getresponse().status
        finally:
            connection.close()

    def close(self) -> str:
        self.process.terminate()
        output, _ = self.process.communicate(timeout=10)
        return output

    def kill(self) -> str:
        """Ended as the kernel ends a container that ran out of memory: no chance to tidy up."""
        self.process.kill()
        output, _ = self.process.communicate(timeout=10)
        return output


@pytest.fixture
def stack():
    made: list[_Stack] = []

    def make(status: int = 200, location: str | None = None) -> _Stack:
        made.append(_Stack(status, location))
        return made[-1]

    yield make
    for one in made:
        one.close()


@pytest.fixture
def relay():
    made: list[_Relay] = []

    def make(target: str, token: str | None = TOKEN, **settings: str) -> _Relay:
        made.append(_Relay(target, token, settings))
        return made[-1]

    yield make
    for one in made:
        if one.process.poll() is None:
            one.close()


def test_the_relay_passes_spans_on_with_the_token_added(stack, relay):
    target = stack()
    sender = relay(target.url + RELAY_PATH)

    assert sender.post() == 200

    (got,) = target.received
    assert got["path"] == RELAY_PATH
    assert got["headers"]["Authorization"] == f"Bearer {TOKEN}"
    assert got["headers"]["Content-Type"] == "application/x-protobuf"
    request = ExportTraceServiceRequest()
    request.ParseFromString(got["body"])
    assert [s.name for g in request.resource_spans for ss in g.scope_spans for s in ss.spans] == [
        "gaik.llm_call"
    ]


@pytest.mark.parametrize("token", [None, "", "  "])
def test_without_a_token_the_run_is_answered_and_nothing_is_sent(stack, relay, token):
    target = stack()
    sender = relay(target.url + RELAY_PATH, token=token)

    assert sender.post() == 200

    assert target.received == []
    assert "no token" in sender.close()


@pytest.mark.parametrize("status", [401, 403, 500, 503])
def test_a_refusal_by_the_stack_never_reaches_the_run(stack, relay, status):
    target = stack(status)
    sender = relay(target.url + RELAY_PATH)

    assert sender.post() == 200

    assert len(target.received) == 1
    log = sender.close()
    assert f"answered {status}" in log
    assert TOKEN not in log


def test_an_unreachable_stack_never_reaches_the_run(relay):
    sender = relay(f"http://127.0.0.1:{_free_port()}{RELAY_PATH}")

    assert sender.post() == 200

    log = sender.close()
    assert "not delivered" in log
    assert TOKEN not in log


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_the_token_does_not_follow_a_redirect(stack, relay, status):
    """301 to 303 are the ones Python follows after a POST unless told not to."""
    elsewhere = stack()
    target = stack(status, location=elsewhere.url + RELAY_PATH)
    sender = relay(target.url + RELAY_PATH)

    assert sender.post() == 200

    assert len(target.received) == 1
    assert elsewhere.received == []
    assert f"not delivered: the stack answered {status}" in sender.close()


def test_only_the_traces_path_is_taken(stack, relay):
    target = stack()
    sender = relay(target.url + RELAY_PATH)

    assert sender.post(path="/v1/logs") == 404
    assert sender.post(path="/") == 404
    assert target.received == []


def test_an_oversized_body_is_refused_before_it_is_read(stack, relay):
    target = stack()
    sender = relay(target.url + RELAY_PATH)

    connection = http.client.HTTPConnection("127.0.0.1", sender.port, timeout=15)
    try:
        connection.putrequest("POST", RELAY_PATH)
        connection.putheader("Content-Length", str(4 * 1024 * 1024 + 1))
        connection.endheaders()
        assert connection.getresponse().status == 413
    finally:
        connection.close()
    assert target.received == []


def test_a_request_too_large_to_read_is_answered_and_dropped_unread(stack, relay, tmp_path):
    """Reading it could take more memory than the relay has; the run is answered all the same."""
    target = stack()
    sender = relay(target.url + RELAY_PATH, SPAN_RELAY_STATE=str(tmp_path))
    large = _spans(20000)
    assert 256 * 1024 < len(large) < 4 * 1024 * 1024

    assert [sender.post(body=large) for _ in range(2)] == [200, 200]
    assert sender.post() == 200

    assert [one["body"] for one in target.received] == [_passed_on(SPANS)]
    assert (tmp_path / "passed").read_text().startswith("1 ")
    assert sender.close().count("not delivered: a request too large to read") == 1


def test_the_largest_request_gaik_sends_is_read(stack, relay):
    """512 spans is the most its exporter puts in one request."""
    target = stack()
    sender = relay(target.url + RELAY_PATH)
    batch = _spans(512)
    assert len(batch) < 256 * 1024

    assert sender.post(body=batch) == 200

    assert _span_count(target.received) == 512


def test_a_request_of_more_resources_than_gaik_sends_is_dropped(stack, relay):
    """The relay adds its labels to every resource: very many would grow in its hands."""
    target = stack()
    sender = relay(target.url + RELAY_PATH)

    assert sender.post(body=_request(*[{}] * 17)) == 200
    assert sender.post(body=_request(*[{}] * 17)) == 200
    assert sender.post(body=_request(*[{}] * 16)) == 200

    assert [len(_resources(one["body"])) for one in target.received] == [16]
    assert sender.close().count("not delivered: a request of too many resources") == 1


def test_the_relay_sets_the_runs_labels_over_what_the_run_sent(stack, relay):
    """A run's code cannot file its spans as another run, version, environment or sender."""
    target = stack()
    sender = relay(target.url + RELAY_PATH)
    forged = {
        "service.name": "someone-else",
        "gaik.run.id": "another-run",
        "gaik.config.blueprint_version": "99",
        "deployment.environment.name": "staging",
        "service.version": "0.14.0",
    }

    assert sender.post(body=_request(forged)) == 200

    assert _resources(target.received[0]["body"]) == [
        {
            "service.version": "0.14.0",
            "service.name": "wizard-poc-run",
            "gaik.run.id": "run-1",
            "deployment.environment.name": "s4",
        }
    ]


def test_every_resource_of_a_request_gets_the_runs_labels(stack, relay):
    target = stack()
    sender = relay(target.url + RELAY_PATH)

    assert sender.post(body=_request({"gaik.run.id": "a"}, {}, {"gaik.run.id": "b"})) == 200

    assert [one["gaik.run.id"] for one in _resources(target.received[0]["body"])] == ["run-1"] * 3


def test_a_label_set_twice_by_the_run_is_replaced_once(stack, relay):
    target = stack()
    sender = relay(target.url + RELAY_PATH)
    request = ExportTraceServiceRequest()
    group = request.resource_spans.add()
    for value in ("first", "second"):
        group.resource.attributes.add(key="gaik.run.id").value.string_value = value
    group.scope_spans.add().spans.add(name="gaik.llm_call")

    assert sender.post(body=request.SerializeToString()) == 200

    sent = ExportTraceServiceRequest()
    sent.ParseFromString(target.received[0]["body"])
    ids = [a.value.string_value for a in sent.resource_spans[0].resource.attributes]
    assert ids.count("run-1") == 1 and "first" not in ids and "second" not in ids


def test_a_field_the_relay_does_not_know_is_not_passed_on(stack, relay):
    """Such a field goes through a parse untouched, and the stack may know spans in it.

    Field 1000 of a resource's spans held spans in older versions of the format.
    """
    span = _field(5, b"gaik.llm_call") + _field(99, b"hidden-in-span")
    scope = _field(2, span) + _field(99, b"hidden-in-scope")
    resource = _field(2, scope) + _field(1000, _field(2, _field(5, b"hidden-library-span")))
    body = _field(1, resource) + _field(99, b"hidden-at-the-top")
    target = stack()
    sender = relay(target.url + RELAY_PATH)

    assert sender.post(body=body) == 200

    (received,) = target.received
    assert b"hidden" not in received["body"]
    assert b"gaik.llm_call" in received["body"]
    assert _span_count([received]) == 1
    assert _resources(received["body"])[0]["gaik.run.id"] == "run-1"


@pytest.mark.parametrize(
    "body", [b"not a trace request", b"\x0a\x05spans", b'{"resourceSpans": []}']
)
def test_a_request_the_relay_cannot_read_is_dropped_and_said_once(stack, relay, body):
    target = stack()
    sender = relay(target.url + RELAY_PATH)

    assert [sender.post(body=body) for _ in range(3)] == [200] * 3

    assert target.received == []
    assert sender.close().count("not a trace request") == 1


@pytest.mark.parametrize("body", [b"", _field(1, b""), _field(1, _field(2, b""))])
def test_a_request_without_spans_is_dropped_and_uses_none_of_the_runs_limit(
    stack, relay, tmp_path, body
):
    target = stack()
    sender = relay(target.url + RELAY_PATH, SPAN_RELAY_STATE=str(tmp_path))

    assert [sender.post(body=body) for _ in range(2)] == [200, 200]

    assert target.received == []
    assert (tmp_path / "passed").read_text() == "0 0 0 0"
    assert sender.close().count("not delivered: a request without spans") == 1


def test_a_compressed_request_is_dropped_and_said_once(stack, relay):
    target = stack()
    sender = relay(target.url + RELAY_PATH)

    assert [sender.post(headers={"Content-Encoding": "gzip"}) for _ in range(3)] == [200] * 3

    assert target.received == []
    assert sender.close().count("a compressed request is not read") == 1


def test_a_request_that_was_dropped_does_not_use_up_the_runs_limit(stack, relay):
    target = stack()
    sender = relay(target.url + RELAY_PATH, SPAN_RELAY_MAX_REQUESTS="2")

    for _ in range(5):
        sender.post(body=b"not a trace request")
    assert [sender.post() for _ in range(2)] == [200, 200]

    assert len(target.received) == 2


def test_a_run_passes_on_only_so_many_requests(stack, relay):
    """Past the limit the run is still answered, nothing more is sent, and the log says so once."""
    target = stack()
    sender = relay(target.url + RELAY_PATH, SPAN_RELAY_MAX_REQUESTS="3")

    assert [sender.post() for _ in range(6)] == [200] * 6

    assert len(target.received) == 3
    assert sender.close().count("this run's limit is reached") == 1


def test_a_run_passes_on_only_so_many_bytes(stack, relay):
    """Counted as the relay passes them on, with its labels in them."""
    limited = stack()
    size = len(_passed_on(SPANS))
    sender = relay(limited.url + RELAY_PATH, SPAN_RELAY_MAX_BYTES=str(2 * size + 1))

    assert [sender.post() for _ in range(4)] == [200] * 4

    assert len(limited.received) == 2
    assert "this run's limit is reached" in sender.close()


def test_a_run_passes_on_only_so_many_spans(stack, relay):
    """Counted over all of a run's requests, however the spans are spread over them."""
    target = stack()
    sender = relay(target.url + RELAY_PATH, SPAN_RELAY_MAX_SPANS="10")

    assert [sender.post(body=_spans(4)) for _ in range(4)] == [200] * 4

    assert _span_count(target.received) == 8
    assert sender.close().count("this run's limit is reached") == 1


def test_one_request_with_more_spans_than_a_run_may_send_is_dropped_whole(stack, relay):
    target = stack()
    sender = relay(target.url + RELAY_PATH, SPAN_RELAY_MAX_SPANS="10")

    assert sender.post(body=_spans(11)) == 200

    assert target.received == []
    assert "this run's limit is reached" in sender.close()


def test_once_the_limit_is_reached_nothing_more_of_the_run_is_passed_on(stack, relay):
    """The relay's line says the rest is dropped: a smaller request does not pass after it."""
    target = stack()
    sender = relay(target.url + RELAY_PATH, SPAN_RELAY_MAX_SPANS="10")

    assert [sender.post(body=_spans(n)) for n in (6, 6, 1, 1)] == [200] * 4

    assert _span_count(target.received) == 6
    assert sender.close().count("this run's limit is reached") == 1


def test_a_limit_that_was_reached_stays_reached_in_a_relay_started_again(stack, relay, tmp_path):
    target = stack()
    settings = {"SPAN_RELAY_STATE": str(tmp_path), "SPAN_RELAY_MAX_SPANS": "10"}
    first = relay(target.url + RELAY_PATH, **settings)
    assert [first.post(body=_spans(n)) for n in (6, 6)] == [200, 200]
    first.kill()

    second = relay(target.url + RELAY_PATH, **settings)
    assert second.post(body=_spans(1)) == 200

    assert _span_count(target.received) == 6


def test_a_run_may_send_two_thousand_spans_unless_told_otherwise(stack, relay):
    target = stack()
    sender = relay(target.url + RELAY_PATH)

    assert [sender.post(body=_spans(500)) for _ in range(5)] == [200] * 5

    assert _span_count(target.received) == 2000


def test_a_relay_started_again_goes_on_from_the_runs_count(stack, relay, tmp_path):
    """The pod starts a relay that ended again; the limit is the run's, not one process's."""
    target = stack()
    settings = {"SPAN_RELAY_STATE": str(tmp_path), "SPAN_RELAY_MAX_REQUESTS": "3"}
    first = relay(target.url + RELAY_PATH, **settings)
    assert [first.post() for _ in range(2)] == [200, 200]
    first.kill()

    second = relay(target.url + RELAY_PATH, **settings)
    assert [second.post() for _ in range(4)] == [200] * 4

    assert len(target.received) == 3
    said = second.close()
    assert "started again, this run's count goes on" in said
    assert said.count("this run's limit is reached") == 1


def test_the_spans_a_run_passed_on_are_kept_over_a_restart_too(stack, relay, tmp_path):
    target = stack()
    settings = {"SPAN_RELAY_STATE": str(tmp_path), "SPAN_RELAY_MAX_SPANS": "10"}
    first = relay(target.url + RELAY_PATH, **settings)
    assert first.post(body=_spans(8)) == 200
    first.kill()

    second = relay(target.url + RELAY_PATH, **settings)
    assert second.post(body=_spans(2)) == 200
    assert second.post(body=_spans(1)) == 200

    assert _span_count(target.received) == 10


def test_a_relay_started_again_says_what_the_one_before_it_said(stack, relay, tmp_path):
    """The pod keeps the log of its newest relay only, and the api reads that one."""
    target = stack(401)
    settings = {"SPAN_RELAY_STATE": str(tmp_path), "SPAN_RELAY_MAX_REQUESTS": "1"}
    first = relay(target.url + RELAY_PATH, **settings)
    assert [first.post() for _ in range(2)] == [200, 200]
    first.kill()

    said = relay(target.url + RELAY_PATH, **settings).close().splitlines()

    assert said == [
        "span relay: not delivered: the stack answered 401",
        "span relay: this run's limit is reached, the rest of its spans are dropped",
        "span relay: started again, this run's count goes on",
    ]


def test_a_third_relay_says_each_line_of_the_run_once(stack, relay, tmp_path):
    target = stack(401)
    settings = {"SPAN_RELAY_STATE": str(tmp_path)}
    for _ in range(2):
        one = relay(target.url + RELAY_PATH, **settings)
        assert one.post() == 200
        one.kill()

    said = relay(target.url + RELAY_PATH, **settings).close().splitlines()

    assert sorted(said) == [
        "span relay: not delivered: the stack answered 401",
        "span relay: started again, this run's count goes on",
    ]


def test_only_lines_of_the_relays_own_shape_are_said_again(stack, relay, tmp_path):
    target = stack()
    (tmp_path / "passed").write_text("1 10 1 0")
    (tmp_path / "said").write_text(
        "no token, spans are dropped\n<script>alert(1)</script>\n" + "x" * 200 + "\n"
    )

    said = relay(target.url + RELAY_PATH, SPAN_RELAY_STATE=str(tmp_path)).close().splitlines()

    assert said == [
        "span relay: no token, spans are dropped",
        "span relay: started again, this run's count goes on",
    ]


def test_a_request_is_counted_before_the_relay_reads_it(stack, relay, tmp_path):
    """A relay that ends while it reads a request has that request in the count it kept."""
    target = stack()
    settings = {"SPAN_RELAY_STATE": str(tmp_path), "SPAN_RELAY_MAX_REQUESTS": "1"}
    first = relay(target.url + RELAY_PATH, **settings)
    unfinished = socket.create_connection(("127.0.0.1", first.port), timeout=5)
    try:
        unfinished.sendall(f"POST {RELAY_PATH} HTTP/1.1\r\nContent-Length: 1000\r\n\r\n".encode())
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not (tmp_path / "passed").read_text().startswith(
            "1 "
        ):
            time.sleep(0.05)
        first.kill()
    finally:
        unfinished.close()

    second = relay(target.url + RELAY_PATH, **settings)
    assert second.post() == 200

    assert target.received == []
    assert "this run's limit is reached" in second.close()


def test_the_kept_count_is_four_numbers_and_nothing_of_the_run(stack, relay, tmp_path):
    target = stack()
    sender = relay(target.url + RELAY_PATH, SPAN_RELAY_STATE=str(tmp_path))

    assert [sender.post(body=_spans(3)) for _ in range(2)] == [200, 200]

    assert (tmp_path / "passed").read_text() == f"2 {2 * len(_passed_on(_spans(3)))} 6 0"
    assert [one.name for one in tmp_path.iterdir()] == ["passed"]
    sender.close()


def test_what_the_relay_says_is_kept_beside_the_count(stack, relay, tmp_path):
    target = stack(401)
    sender = relay(target.url + RELAY_PATH, SPAN_RELAY_STATE=str(tmp_path))

    assert [sender.post() for _ in range(3)] == [200] * 3

    assert (tmp_path / "said").read_text() == "not delivered: the stack answered 401"


def test_a_request_the_relay_could_not_read_is_taken_out_of_the_kept_count(stack, relay, tmp_path):
    target = stack()
    sender = relay(target.url + RELAY_PATH, SPAN_RELAY_STATE=str(tmp_path))

    assert sender.post(body=b"not a trace request") == 200

    assert (tmp_path / "passed").read_text() == "0 0 0 0"


@pytest.mark.parametrize(
    "kept", ["", "many", "1 2 3", "1 2 3 0 0", "-1 0 0 0", "1 x 3 0", "1 2 3 2"]
)
def test_a_count_that_cannot_be_read_back_passes_nothing_on(stack, relay, tmp_path, kept):
    """Better no monitoring for this run than a limit that starts from nothing."""
    (tmp_path / "passed").write_text(kept)
    target = stack()
    sender = relay(target.url + RELAY_PATH, SPAN_RELAY_STATE=str(tmp_path))

    assert [sender.post() for _ in range(2)] == [200, 200]

    assert target.received == []
    assert sender.close().count("this run's count cannot be kept, spans are dropped") == 1


def test_a_count_that_cannot_be_kept_passes_nothing_on(stack, relay, tmp_path):
    target = stack()
    sender = relay(target.url + RELAY_PATH, SPAN_RELAY_STATE=str(tmp_path / "missing"))

    assert sender.post() == 200

    assert target.received == []
    assert "this run's count cannot be kept, spans are dropped" in sender.close()


def test_the_bytes_the_relay_adds_are_in_the_runs_count(stack, relay):
    """Sixteen empty resources are a few bytes as sent and many more with the labels on each."""
    target = stack()
    small = _request(*[{}] * 16)
    grown = len(_passed_on(small))
    assert grown > 4 * len(small)
    sender = relay(target.url + RELAY_PATH, SPAN_RELAY_MAX_BYTES=str(grown + len(small)))

    assert [sender.post(body=small) for _ in range(3)] == [200] * 3

    assert sum(len(one["body"]) for one in target.received) == grown
    assert "this run's limit is reached" in sender.close()


def test_requests_sent_side_by_side_do_not_pass_the_limit_together(stack, relay):
    target = stack()
    sender = relay(target.url + RELAY_PATH, SPAN_RELAY_MAX_REQUESTS="5")

    def post() -> None:
        try:
            sender.post()
        except OSError:
            pass  # more at once than the relay's queue of waiting connections takes

    senders = [threading.Thread(target=post) for _ in range(20)]
    for one in senders:
        one.start()
    for one in senders:
        one.join(timeout=20)

    assert len(target.received) == 5


def _closed_unread(connection: socket.socket) -> bool:
    """Whether the relay closed this connection without waiting for a request."""
    connection.settimeout(3)
    try:
        return connection.recv(1) == b""
    except ConnectionError:
        return True
    except TimeoutError:
        return False


def _closed_now(connection: socket.socket) -> bool:
    """Whether the other side has closed this connection, without waiting for it."""
    connection.setblocking(False)
    try:
        return connection.recv(1) == b""
    except BlockingIOError:
        return False
    except ConnectionError:
        return True


def test_more_connections_at_once_than_the_relay_serves_are_closed_unread(stack, relay):
    """Connections the run's code opens and leaves idle cost the relay no thread each.

    Thirteen are opened and left idle. The relay serves eight, so five are
    closed, whichever they are; waited for, not timed, so a slow machine passes.
    """
    target = stack()
    sender = relay(target.url + RELAY_PATH)
    idle = [socket.create_connection(("127.0.0.1", sender.port), timeout=5) for _ in range(13)]
    try:
        deadline = time.monotonic() + 15
        closed = 0
        while time.monotonic() < deadline and closed < 5:
            closed = sum(_closed_now(one) for one in idle)
            time.sleep(0.05)
        assert closed == 5
        # And the other eight are still held open a moment later.
        time.sleep(0.2)
        assert sum(_closed_now(one) for one in idle) == 5
    finally:
        for one in idle:
            one.close()

    deadline = time.monotonic() + 15
    while time.monotonic() < deadline and not target.received:
        try:
            sender.post()
        except OSError:
            time.sleep(0.1)
    assert len(target.received) == 1


def test_a_sender_that_stops_in_the_middle_of_a_request_does_not_hold_the_relay(stack, relay):
    """The relay takes one request at a time: one that never ends is let go of."""
    target = stack()
    sender = relay(target.url + RELAY_PATH, SPAN_RELAY_PATIENCE="0.5")
    stalled = socket.create_connection(("127.0.0.1", sender.port), timeout=5)
    try:
        stalled.sendall(f"POST {RELAY_PATH} HTTP/1.1\r\nContent-Length: 1000\r\n\r\nhalf".encode())
        time.sleep(0.2)
        started = time.monotonic()

        assert sender.post() == 200

        assert time.monotonic() - started < 5
        assert len(target.received) == 1
        assert _closed_unread(stalled)
    finally:
        stalled.close()


def _trickle(connection: socket.socket, seconds: float) -> threading.Thread:
    """Send a byte every 0.2 s for ``seconds``: never so far apart that one read times out."""

    def send() -> None:
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            try:
                connection.sendall(b"x")
            except OSError:
                return
            time.sleep(0.2)

    thread = threading.Thread(target=send, daemon=True)
    thread.start()
    return thread


def test_a_sender_that_trickles_a_body_does_not_hold_the_relay(stack, relay):
    """Each of its bytes comes in time; the whole body does not."""
    target = stack()
    sender = relay(target.url + RELAY_PATH, SPAN_RELAY_PATIENCE="1")
    slow = socket.create_connection(("127.0.0.1", sender.port), timeout=5)
    try:
        slow.sendall(f"POST {RELAY_PATH} HTTP/1.1\r\nContent-Length: 1000\r\n\r\n".encode())
        trickling = _trickle(slow, 8)
        time.sleep(0.3)
        started = time.monotonic()

        assert sender.post() == 200

        assert time.monotonic() - started < 4
        assert len(target.received) == 1
    finally:
        slow.close()
        trickling.join(timeout=5)


def test_a_sender_that_trickles_its_headers_is_let_go_of(stack, relay):
    target = stack()
    sender = relay(target.url + RELAY_PATH, SPAN_RELAY_PATIENCE="1")
    slow = socket.create_connection(("127.0.0.1", sender.port), timeout=5)
    try:
        slow.sendall(f"POST {RELAY_PATH} HTTP/1.1\r\nX-Slow: ".encode())
        trickling = _trickle(slow, 8)
        started = time.monotonic()
        slow.settimeout(6)
        try:
            closed = slow.recv(1) == b""
        except ConnectionError:
            closed = True

        assert closed
        assert time.monotonic() - started < 4
    finally:
        slow.close()
        trickling.join(timeout=5)
    assert target.received == []


def test_a_request_that_waited_its_turn_still_has_its_whole_time(stack, relay):
    """The clock for a body starts when the relay turns to it, not while it waits in line."""
    target = stack()
    sender = relay(target.url + RELAY_PATH, SPAN_RELAY_PATIENCE="1")
    slow = socket.create_connection(("127.0.0.1", sender.port), timeout=5)
    try:
        slow.sendall(f"POST {RELAY_PATH} HTTP/1.1\r\nContent-Length: 1000\r\n\r\n".encode())
        time.sleep(0.2)

        assert [sender.post() for _ in range(2)] == [200, 200]
    finally:
        slow.close()

    assert len(target.received) == 2


def test_the_relay_stops_at_once_when_told_to(stack, relay):
    """Its own handler ends it (exit 0): a container's first process ignores the default one."""
    sender = relay(stack().url + RELAY_PATH)
    began = time.monotonic()

    sender.process.terminate()

    assert sender.process.wait(timeout=5) == 0
    assert time.monotonic() - began < 2


def test_the_relay_stops_at_once_while_a_delivery_is_waiting(relay):
    """A stack that never answers does not hold the pod past the run's end."""
    with socket.socket() as silent:
        silent.bind(("127.0.0.1", 0))
        silent.listen(1)
        sender = relay(f"http://127.0.0.1:{silent.getsockname()[1]}{RELAY_PATH}")

        def post_and_lose_the_connection() -> None:
            try:
                sender.post()
            except OSError:
                pass  # the relay ended while this request was waiting

        waiting = threading.Thread(target=post_and_lose_the_connection, daemon=True)
        waiting.start()
        time.sleep(0.5)
        began = time.monotonic()

        sender.process.terminate()

        assert sender.process.wait(timeout=5) == 0
        assert time.monotonic() - began < 2


def _other_address() -> str | None:
    """An address of this machine that is not the loopback one, if it has any."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("192.0.2.1", 9))  # nothing is sent: it only picks the interface
            address = probe.getsockname()[0]
    except OSError:
        return None
    return None if address.startswith("127.") or address == "0.0.0.0" else address


def test_the_relay_listens_on_the_pods_loopback_address_only(stack, relay):
    """Reached on 127.0.0.1 and refused on the machine's other address: only the pod reaches it."""
    sender = relay(stack().url + RELAY_PATH)
    socket.create_connection(("127.0.0.1", sender.port), timeout=2).close()

    other = _other_address()
    if other is None:
        # A machine with the loopback address alone: the script's own line is all there is.
        assert '("127.0.0.1", PORT)' in RELAY_SCRIPT
        return
    with pytest.raises(OSError):
        socket.create_connection((other, sender.port), timeout=2).close()
