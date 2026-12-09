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

The run's id, its blueprint version, its environment and the sender's name are
set by the relay, from what the api gave it: the relay reads each request (the
runner image has OpenTelemetry's own message classes, with ``gaik[otel]``) and
replaces what the run's code put under those names. A request it cannot read,
or a compressed one, is dropped.

The relay does not read what a span holds. That gaik's spans hold no text is
gaik's doing, and what holds any other sender to it is the stack's way in, which
keeps gaik's own names and values of a fixed shape.

One run passes on a limited number of requests, bytes and spans; from the first
request that does not fit, the relay drops everything more and says so once.
The run's code can post to the relay as often as it likes, and the stack's way
in limits only the size of one request.

One request is read only up to a size at which the worst request still fits the
relay's memory: a request of very many empty parts takes far more memory to
read than it is long. A larger one is dropped unread, and so is one of more
resources than gaik ever sends, since the relay adds its labels to each.

The count is one run's, not one process's. A request is counted before it is
read, by its length as sent, and again once it is read, by its length as it is
passed on (the relay's labels are in it) and by its spans. The count is kept in
a small directory of the relay's own (``SPAN_RELAY_STATE``, a volume no other
container mounts): a relay that ended while it read a request, and was started
again by the pod, goes on from the count it had. A count that cannot be kept or
read back passes nothing on. The relay's own lines are kept there too, and a
relay started again says them once more: the pod keeps only its newest log.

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
import re
import signal
import socket
import threading
import time
import urllib.error
import urllib.request

try:
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
except Exception:
    ExportTraceServiceRequest = None

TARGET = os.environ["SPAN_RELAY_TARGET"]
TOKEN = os.environ.get("GAIK_OTLP_TOKEN", "").strip()
PORT = int(os.environ.get("SPAN_RELAY_PORT", "4318"))
# The most one request may be for the relay to read it. A request of very many
# empty parts takes far more memory to read than it is long (some ninety times,
# as measured); at this size the worst of them fits the relay's memory. gaik's
# own requests are a few KiB, its largest possible batch about this size.
LIMIT = 256 * 1024
# A larger request, up to this, is read and forgotten a piece at a time and
# answered like any other; beyond it the sender is refused unread.
REFUSED = 4 * 1024 * 1024
# The resources one request may hold. gaik sends one; the relay adds its labels
# to every one of them, so a request of very many would grow in its hands.
MAX_RESOURCES = 16
TIMEOUT = 5
# What one run may pass on in all. gaik sends a batch every few seconds at most,
# a few hundred small spans in a run; a run's code that posts here in a loop is
# cut off at these, so it cannot fill the monitoring stack. Spans are counted
# as well as requests and bytes: the stack keeps a record for each span, and
# one request of a few bytes a span can hold very many.
MAX_REQUESTS = int(os.environ.get("SPAN_RELAY_MAX_REQUESTS", "300"))
MAX_BYTES = int(os.environ.get("SPAN_RELAY_MAX_BYTES", str(16 * 1024 * 1024)))
MAX_SPANS = int(os.environ.get("SPAN_RELAY_MAX_SPANS", "2000"))
PASSED = {"requests": 0, "bytes": 0, "spans": 0, "full": False, "lost": False}
LOCK = threading.Lock()
# Where the count is kept, so that it is the run's and outlives this process.
# Unset (outside a pod), the count is this process's own.
STATE = os.environ.get("SPAN_RELAY_STATE", "").strip()
# The labels a run's spans are filed under, as "name=value,name=value". The api
# gives them to the relay; what the run's own code put under these names is
# replaced, so a run cannot file its spans as another run, version or sender.
OWN = (
    "service.name",
    "gaik.run.id",
    "gaik.config.blueprint_version",
    "deployment.environment.name",
)
LABELS = dict(
    item.split("=", 1) for item in os.environ.get("SPAN_RELAY_LABELS", "").split(",") if "=" in item
)
# One request at a time, from reading its body to its delivery: the relay then
# holds one request in memory, not as many as the run's code sends side by side.
ONE = threading.Lock()
# The connections served at once. gaik sends one request after another; more
# than these at once are closed unread, so they cost the relay no thread each.
SLOTS = threading.BoundedSemaphore(8)
# How long a sender may take over its request's headers, and again over its
# body, before its connection is closed. For all of each, not for one read: a
# sender that sends a byte now and then would otherwise never run out of time.
PATIENCE = float(os.environ.get("SPAN_RELAY_PATIENCE", "15"))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    # The token goes to the address it was given for and nowhere a reply points.
    def redirect_request(self, *args, **kwargs):
        return None


OPENER = urllib.request.build_opener(NoRedirect)


# The lines said in this run so far, by this relay and by those before it.
KEPT = []
# A line of the relay's own: fixed words, a status code or an exception's name.
OWN_WORDS = re.compile(r"^[A-Za-z0-9 ,:.'-]{1,108}$")


def say(message, kept=True):
    print("span relay: " + message, flush=True)
    if kept:
        remember(message)


def remember(message):
    # Kept beside the count. The pod keeps the log of its newest relay only, so
    # a relay that is started again says the lines of those before it once more.
    if not STATE or message in KEPT or len(KEPT) >= 20:
        return
    KEPT.append(message)
    try:
        path = os.path.join(STATE, "said")
        with open(path + ".new", "w") as out:
            out.write("\n".join(KEPT))
        os.replace(path + ".new", path)
    except Exception:
        pass


def say_again():
    try:
        with open(os.path.join(STATE, "said")) as kept:
            lines = kept.read().split("\n")[:20]
    except Exception:
        return
    for line in lines:
        if OWN_WORDS.match(line) and line not in KEPT:
            KEPT.append(line)
            print("span relay: " + line, flush=True)


SAID = set()


def say_once(message):
    # For what the run's own code can cause as often as it likes.
    if message not in SAID:
        SAID.add(message)
        say(message)


def keep():
    # Written beside the old count and moved over it: never half a count.
    if not STATE:
        return True
    try:
        path = os.path.join(STATE, "passed")
        with open(path + ".new", "w") as out:
            out.write(
                "%d %d %d %d"
                % (PASSED["requests"], PASSED["bytes"], PASSED["spans"], PASSED["full"])
            )
        os.replace(path + ".new", path)
        return True
    except Exception:
        return False


def lost():
    # Without a count that is kept, a relay started again would start from nothing.
    if not PASSED["lost"]:
        PASSED["lost"] = True
        say("this run's count cannot be kept, spans are dropped")
    return False


def full():
    # Once reached, the limit stays reached: nothing more of this run is passed
    # on, also by a relay started again, so the line below says what happens.
    if not PASSED["full"]:
        PASSED["full"] = True
        say("this run's limit is reached, the rest of its spans are dropped")
        keep() or lost()
    return False


def recall():
    # The count a relay before this one kept for the same run, if there was one.
    if not STATE:
        return
    path = os.path.join(STATE, "passed")
    try:
        if not os.path.exists(path):
            return keep() or lost()
        with open(path) as kept:
            requests, size, spans, reached = (int(one) for one in kept.read().split())
        if min(requests, size, spans) < 0 or reached not in (0, 1):
            raise ValueError(path)
        PASSED.update(requests=requests, bytes=size, spans=spans, full=bool(reached))
        say_again()
        # Not kept: every relay that is started again says it for itself.
        say("started again, this run's count goes on", False)
    except Exception:
        lost()


def take(size):
    # Counted and kept before the request is read: a request that ends the relay
    # is then in the count of the relay started after it. Under the lock, so
    # requests sent side by side cannot pass the limit together.
    with LOCK:
        if PASSED["lost"] or PASSED["full"]:
            return False
        if (
            PASSED["requests"] >= MAX_REQUESTS
            or PASSED["bytes"] + size > MAX_BYTES
            or PASSED["spans"] >= MAX_SPANS
        ):
            return full()
        PASSED["requests"] += 1
        PASSED["bytes"] += size
        return keep() or lost()


def give_back(size):
    # A request that was read and could not be passed on did not use the limit.
    with LOCK:
        PASSED["requests"] -= 1
        PASSED["bytes"] -= size
        return keep() or lost()


def settle(sent, passed, spans):
    # Once the request is read: its bytes are counted as they are passed on, with
    # the relay's labels in them, not as the run sent them, and its spans too.
    with LOCK:
        PASSED["bytes"] += passed - sent
        PASSED["spans"] += spans
        if PASSED["bytes"] > MAX_BYTES or PASSED["spans"] > MAX_SPANS:
            return full()
        return keep() or lost()


def labelled(body):
    # The request with the relay's labels on every resource, and how many spans
    # it holds; the reason in words when it is not passed on.
    try:
        request = ExportTraceServiceRequest()
        request.ParseFromString(body)
        if len(request.resource_spans) > MAX_RESOURCES:
            return "a request of too many resources"
        # Only what the relay can read is passed on. A field it does not know
        # would otherwise go through as it came, uncounted: the stack may know
        # a field, and the spans in it, that this image's classes do not.
        request.DiscardUnknownFields()
        spans = sum(
            len(scope.spans) for group in request.resource_spans for scope in group.scope_spans
        )
        if not spans:
            # Nothing for the stack to keep, and not what gaik sends.
            return "a request without spans"
        for group in request.resource_spans:
            kept = [one for one in group.resource.attributes if one.key not in OWN]
            del group.resource.attributes[:]
            group.resource.attributes.extend(kept)
            for name in OWN:
                if name in LABELS:
                    group.resource.attributes.add(key=name).value.string_value = LABELS[name]
        return request.SerializeToString(), spans
    except Exception:
        return "not a trace request"


def deliver(body):
    request = urllib.request.Request(
        TARGET,
        data=body,
        method="POST",
        headers={"Content-Type": "application/x-protobuf", "Authorization": "Bearer " + TOKEN},
    )
    try:
        OPENER.open(request, timeout=TIMEOUT).close()
    except urllib.error.HTTPError as exc:
        say("not delivered: the stack answered %s" % exc.code)
    except Exception as exc:
        say("not delivered: %s" % type(exc).__name__)


class Relay(http.server.BaseHTTPRequestHandler):
    timeout = PATIENCE

    def setup(self):
        super().setup()
        # Closes the connection of a sender whose headers are not all here in time.
        self.gone = False
        self.late = threading.Timer(PATIENCE, self.give_up)
        self.late.daemon = True
        self.late.start()

    def give_up(self):
        # What was read of its headers until now would read as a whole request.
        self.gone = True
        try:
            self.connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def finish(self):
        self.late.cancel()
        super().finish()

    def do_POST(self):
        self.late.cancel()
        if self.gone:
            return
        try:
            size = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            size = -1
        if self.path != "/v1/traces":
            return self.answer(404)
        if size < 0 or size > REFUSED:
            return self.answer(413)
        with ONE:
            # From here, not from the connection's start: waiting for the
            # requests before this one is not the sender's slowness.
            by = time.monotonic() + PATIENCE
            if size > LIMIT:
                say_once("not delivered: a request too large to read")
                self.body(size, by, False)
            elif (
                TOKEN
                and ExportTraceServiceRequest is not None
                and self.readable()
                and take(size)
            ):
                self.pass_on(self.body(size, by, True), size)
            else:
                self.body(size, by, False)
        self.answer(200)

    def readable(self):
        encoding = (self.headers.get("Content-Encoding") or "identity").strip().lower()
        if encoding != "identity":
            say_once("not delivered: a compressed request is not read")
            return False
        return True

    def body(self, size, by, wanted):
        # The request's body, all of it by the time `by`, however its sender
        # spreads it. Not wanted, it is read and forgotten a piece at a time,
        # so that its sender can be answered.
        pieces = []
        while size > 0:
            left = by - time.monotonic()
            if left <= 0:
                raise TimeoutError("the request's body took too long")
            self.connection.settimeout(left)
            piece = self.rfile.read1(min(size, 65536))
            if not piece:
                break
            size -= len(piece)
            if wanted:
                pieces.append(piece)
        return b"".join(pieces)

    def pass_on(self, body, size):
        read = labelled(body)
        if isinstance(read, str):
            give_back(size)
            return say_once("not delivered: " + read)
        body, spans = read
        if settle(size, len(body), spans):
            deliver(body)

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
# Before anything is said: what the relays before this one said is read first.
recall()
if not TOKEN:
    say("no token, spans are dropped")
if ExportTraceServiceRequest is None:
    say("this image cannot read a trace request, spans are dropped")


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def process_request(self, request, client_address):
        if not SLOTS.acquire(blocking=False):
            return self.shutdown_request(request)
        try:
            super().process_request(request, client_address)
        except Exception:
            SLOTS.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            SLOTS.release()


Server(("127.0.0.1", PORT), Relay).serve_forever()
"""
