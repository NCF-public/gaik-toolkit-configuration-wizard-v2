"""The audit emitter's request: the token goes with it, to the collector only, and never into a log."""

import http.server
import socket
import threading

import pytest

from gaik_authz.audit import AuditEmitter

HEADERS = "OTEL_EXPORTER_OTLP_HEADERS"
LOGS_HEADERS = "OTEL_EXPORTER_OTLP_LOGS_HEADERS"


@pytest.fixture(autouse=True)
def no_header_variables(monkeypatch):
    monkeypatch.delenv(HEADERS, raising=False)
    monkeypatch.delenv(LOGS_HEADERS, raising=False)


@pytest.fixture
def collector():
    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            seen.append((self.path, self.headers.get("Authorization")))
            if self.path.startswith("/two"):
                seen.append(self.headers.get("X-Scope"))
            if self.path.startswith("/refused"):
                self.send_response(401)
            elif self.path.startswith("/moved"):
                self.send_response(302)
                self.send_header("Location", "/elsewhere")
            else:
                self.send_response(200)
            self.end_headers()

        def do_GET(self):
            seen.append((self.path, self.headers.get("Authorization")))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", seen
    server.shutdown()
    server.server_close()


def test_the_token_from_the_environment_is_sent(collector, monkeypatch):
    url, seen = collector
    monkeypatch.setenv(HEADERS, "Authorization=Bearer%20abc")
    AuditEmitter(url, "svc").emit("authz.denied", "denied")
    assert seen == [("/v1/logs", "Bearer abc")]


def test_the_variable_for_logs_comes_first(collector, monkeypatch):
    url, seen = collector
    monkeypatch.setenv(HEADERS, "Authorization=Bearer%20general")
    monkeypatch.setenv(LOGS_HEADERS, "Authorization=Bearer%20logs")
    AuditEmitter(url, "svc").emit("authz.denied", "denied")
    assert seen == [("/v1/logs", "Bearer logs")]


def test_without_a_variable_no_token_is_sent(collector):
    url, seen = collector
    AuditEmitter(url, "svc").emit("authz.denied", "denied")
    assert seen == [("/v1/logs", None)]


def test_a_redirect_does_not_get_the_token(collector, monkeypatch):
    url, seen = collector
    monkeypatch.setenv(HEADERS, "Authorization=Bearer%20abc")
    AuditEmitter(f"{url}/moved", "svc").emit("authz.denied", "denied")
    assert seen == [("/moved/v1/logs", "Bearer abc"), ("/elsewhere", None)]


@pytest.mark.parametrize("raw", ["Bearer sekret", "Authorization=Bearer%20sekret%0Ax", "sek ret=sekret"])
def test_a_variable_written_wrong_is_left_out_and_never_logged(collector, monkeypatch, caplog, raw):
    url, seen = collector
    monkeypatch.setenv(HEADERS, raw)
    AuditEmitter(url, "svc").emit("authz.denied", "denied")
    assert seen == [("/v1/logs", None)]
    assert "is not sent" in caplog.text
    assert "sekret" not in caplog.text


def test_two_headers_are_sent_and_a_value_keeps_its_equals_signs(collector, monkeypatch):
    url, seen = collector
    monkeypatch.setenv(HEADERS, "Authorization=Bearer%20YWJj==, X-Scope=a=b")
    AuditEmitter(f"{url}/two", "svc").emit("authz.denied", "denied")
    assert seen == [("/two/v1/logs", "Bearer YWJj=="), "a=b"]


def test_a_refused_event_is_a_warning_without_the_token_and_not_an_error(collector, monkeypatch, caplog):
    url, seen = collector
    monkeypatch.setenv(HEADERS, "Authorization=Bearer%20sekret")
    AuditEmitter(f"{url}/refused", "svc").emit("authz.denied", "denied")
    assert seen == [("/refused/v1/logs", "Bearer sekret")]
    assert "audit event authz.denied not sent" in caplog.text
    assert "sekret" not in caplog.text


def test_a_collector_that_does_not_answer_is_a_warning_and_not_an_error(caplog):
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))  # bound and not listening: a connection is refused
        AuditEmitter(f"http://127.0.0.1:{taken.getsockname()[1]}", "svc").emit("authz.denied", "denied")
    assert "audit event authz.denied not sent" in caplog.text
