"""The script the span relay runs beside a monitored test run.

A run is code the agent wrote from a user's description. The monitoring stack's
toolkit way in asks for a token, and a token in the run's own environment could
be read by that code. So the token never goes there: a second container of the
run's pod holds it, listens on the pod's loopback address, and passes gaik's
spans on with the token added. Containers of a pod share its network and
nothing else, so the run reaches the relay and not the relay's environment.

The relay answers the run with 200 whatever became of the spans. Monitoring that
is refused, unreachable or has no token then never shows in the user's run log
and never holds the run longer than the relay's own timeout; what went wrong is
in the relay's own log, which the operator reads.

One run passes on a limited number of requests and bytes; past them the relay
drops the rest and says so once. The run's code can post to the relay as often
as it likes, and the stack's way in limits only the size of one request.

The relay stops the moment it is told to (SIGTERM), so the pod ends with the
run and not a grace period later.

It lives here as text because the pod runs it with ``python -c`` in the runner
image, like the preflight: nothing is baked into that image for it.
"""

#: The port the relay listens on, on 127.0.0.1 inside the run's pod.
RELAY_PORT = 4318
#: The only path it takes: where gaik's OTLP/HTTP exporter posts traces.
RELAY_PATH = "/v1/traces"

RELAY_SCRIPT = r"""
import http.server
import os
import signal
import threading
import urllib.error
import urllib.request

TARGET = os.environ["SPAN_RELAY_TARGET"]
TOKEN = os.environ.get("GAIK_OTLP_TOKEN", "").strip()
PORT = int(os.environ.get("SPAN_RELAY_PORT", "4318"))
LIMIT = 4 * 1024 * 1024
TIMEOUT = 5
# What one run may pass on in all. gaik sends a batch every few seconds at most,
# a few hundred small spans in a run; a run's code that posts here in a loop is
# cut off at these, so it cannot fill the monitoring stack.
MAX_REQUESTS = int(os.environ.get("SPAN_RELAY_MAX_REQUESTS", "300"))
MAX_BYTES = int(os.environ.get("SPAN_RELAY_MAX_BYTES", str(16 * 1024 * 1024)))
PASSED = {"requests": 0, "bytes": 0, "full": False}
LOCK = threading.Lock()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    # The token goes to the address it was given for and nowhere a reply points.
    def redirect_request(self, *args, **kwargs):
        return None


OPENER = urllib.request.build_opener(NoRedirect)


def say(message):
    print("span relay: " + message, flush=True)


def room(size):
    # Counted before the delivery, so requests sent side by side cannot pass the limit together.
    with LOCK:
        if PASSED["requests"] >= MAX_REQUESTS or PASSED["bytes"] + size > MAX_BYTES:
            if not PASSED["full"]:
                PASSED["full"] = True
                say("this run's limit is reached, the rest of its spans are dropped")
            return False
        PASSED["requests"] += 1
        PASSED["bytes"] += size
        return True


class Relay(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        try:
            size = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            size = -1
        if self.path != "/v1/traces":
            return self.answer(404)
        if size < 0 or size > LIMIT:
            return self.answer(413)
        body = self.rfile.read(size)
        if TOKEN and room(len(body)):
            headers = {
                "Content-Type": self.headers.get("Content-Type") or "application/x-protobuf",
                "Authorization": "Bearer " + TOKEN,
            }
            if self.headers.get("Content-Encoding"):
                headers["Content-Encoding"] = self.headers["Content-Encoding"]
            request = urllib.request.Request(TARGET, data=body, method="POST", headers=headers)
            try:
                OPENER.open(request, timeout=TIMEOUT).close()
            except urllib.error.HTTPError as exc:
                say("not delivered: the stack answered %s" % exc.code)
            except Exception as exc:
                say("not delivered: %s" % type(exc).__name__)
        self.answer(200)

    def answer(self, status):
        self.send_response(status)
        self.send_header("Content-Type", "application/x-protobuf")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


def stop(*_):
    # The first process of a container ignores a stop signal it has no handler
    # for, and the pod would then wait out its whole grace period (30 s) after
    # the run ended: longer than the api waits for a finished run to settle.
    os._exit(0)


signal.signal(signal.SIGTERM, stop)
if not TOKEN:
    say("no token, spans are dropped")
http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Relay).serve_forever()
"""
