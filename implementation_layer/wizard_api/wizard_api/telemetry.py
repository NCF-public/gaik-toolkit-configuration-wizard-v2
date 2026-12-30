"""OpenTelemetry spans for the WP5 AIOps stack.

The API sends its spans over OTLP/HTTP to the collector named by the standard
``OTEL_EXPORTER_OTLP_ENDPOINT`` or ``OTEL_EXPORTER_OTLP_TRACES_ENDPOINT``
(locally ``http://127.0.0.1:4318``) and nowhere else. Spans carry numbers,
statuses and the session id, and never who the user is (no e-mail address, no
``enduser.id``). What the user wrote in a chat message and what the wizard
answered is on a turn's spans only where the deployment switched it on and the
session's user allowed storing under the notice that names the text
(``text_recorded``); nothing else anyone wrote is recorded. A request's span also
carries a fixed name of what the request did (``REQUEST_NAME``), chosen by its route.

Without an endpoint ``setup()`` installs nothing and every span is a no-op, so
tests and deployments that have not been pointed at a collector behave as before.

The ``gaik.*`` attribute names are a draft until the WP5 event schema v1.
"""

import asyncio
import contextlib
import contextvars
import functools
import hashlib
import json
import logging
import os
import re
import threading
import time
import uuid
from collections.abc import AsyncIterator, Callable, Iterable
from typing import Any
from urllib.parse import parse_qsl, urlencode

from fastapi import HTTPException
from opentelemetry import trace
from opentelemetry.trace import Span, Status, StatusCode

from wizard_api.session_state import text_may_be_stored

SERVICE_NAME = "wizard-v2-api"

tracer = trace.get_tracer("wizard_api")
logger = logging.getLogger(__name__)

_provider: Any = None

#: Seconds an export may take, so a collector that does not answer cannot hold
#: up the API's shutdown for the exporter's default 10 s. The standard
#: ``OTEL_EXPORTER_OTLP_(TRACES_)TIMEOUT`` overrides it.
EXPORT_TIMEOUT_S = 2


def enabled() -> bool:
    """Whether an OTLP endpoint for traces is configured."""
    return bool(
        os.getenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT") or os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT")
    )


#: What ``APP_VERSION`` reads when a build was given no version.
NO_VERSION = ("dev", "unknown")


def resource_attributes() -> dict[str, str]:
    """What every span, metric and log record says about this deployment.

    The service name picks the MLflow experiment (MLFLOW_EXPERIMENTS in gaik-aiops).
    MLflow makes each resource attribute a tag of the trace, so the build's
    ``APP_VERSION`` as ``service.version`` is the wizard version sessions are
    compared by. An unset ``APP_VERSION``, the image's default ``dev`` (a build
    given no version) or the deploy script's ``unknown`` (no git to ask) adds
    nothing: a ``service.version`` given in ``OTEL_RESOURCE_ATTRIBUTES`` then
    stands. A ``-dirty`` version is sent as it is: it says the build was not a commit.
    """
    attributes = {"service.name": os.getenv("OTEL_SERVICE_NAME") or SERVICE_NAME}
    version = os.getenv("APP_VERSION", "").strip()
    if version and version not in NO_VERSION:
        attributes["service.version"] = version
    return attributes


#: The OTLP header variables. A header is how the collector knows the sender (a bearer
#: token), so their values are the API's own, like the secrets ``config`` consumes.
HEADER_ENV = (
    "OTEL_EXPORTER_OTLP_HEADERS",
    "OTEL_EXPORTER_OTLP_TRACES_HEADERS",
    "OTEL_EXPORTER_OTLP_METRICS_HEADERS",
    "OTEL_EXPORTER_OTLP_LOGS_HEADERS",
)


def setup() -> None:
    """Export spans to the collector when an OTLP endpoint is set. Idempotent.

    The exporters read their headers from the environment when they are built.
    After that the header variables are taken out of ``os.environ``, set up or
    not: the agent's subprocess inherits this process's environment where it has
    no container of its own, and must not get the token the collector knows the
    API by.
    """
    if _provider is not None:
        return
    try:
        _setup()
    finally:
        for name in HEADER_ENV:
            os.environ.pop(name, None)


def _setup() -> None:
    global _provider
    if not enabled():
        return
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    resource = Resource.create(resource_attributes())
    provider = TracerProvider(resource=resource)
    timeout_set = os.getenv("OTEL_EXPORTER_OTLP_TRACES_TIMEOUT") or os.getenv(
        "OTEL_EXPORTER_OTLP_TIMEOUT"
    )
    exporter = OTLPSpanExporter() if timeout_set else OTLPSpanExporter(timeout=EXPORT_TIMEOUT_S)
    # Only spans of sessions whose user allowed storing leave the pod.
    provider.add_span_processor(recording.guard(BatchSpanProcessor(exporter)))
    trace.set_tracer_provider(provider)
    _provider = provider
    # Metrics go to the same collector when its base or metrics endpoint is set
    # (a traces-only endpoint says nothing about where metrics belong).
    if os.getenv("OTEL_EXPORTER_OTLP_METRICS_ENDPOINT") or os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT"):
        from wizard_api import ops_metrics

        ops_metrics.setup(resource)
    if os.getenv("OTEL_EXPORTER_OTLP_LOGS_ENDPOINT") or os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT"):
        _setup_logs(resource)


_SESSION_PATH = re.compile(
    r"/sessions/([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
)


def _local_root(span: Any) -> bool:
    """Whether ``span`` is the first span this process made in its trace."""
    return span.parent is None or span.parent.is_remote


def _sessions_named(span: Any) -> set[str]:
    """The sessions a finished span names: by attribute, or in the request's path."""
    attributes = span.attributes or {}
    named = set()
    if attributes.get("gaik.session.id"):
        named.add(str(attributes["gaik.session.id"]).lower())
    match = _SESSION_PATH.search(str(attributes.get("url.path") or ""))
    if match:
        named.add(match.group(1).lower())
    return named


_SESSION_SEGMENT = re.compile(r"/sessions/([^/]+)")
#: What stands in a request span's ``url.path`` where the session id was.
SESSION_ID_IN_PATH = "{session_id}"


def session_in_path(path: str) -> tuple[str, str] | None:
    """The session a request path names, and the path without its id.

    Every form of id the API takes (hyphenless, upper case, braced, ``urn:``),
    as one canonical id. None for a path that names no session."""
    match = _SESSION_SEGMENT.search(path)
    if not match:
        return None
    try:
        session_id = str(uuid.UUID(match.group(1)))
    except ValueError:
        return None
    return session_id, path[: match.start(1)] + SESSION_ID_IN_PATH + path[match.end(1) :]


UNMATCHED_PATH = "{unmatched}"


def route_template(scope: Any) -> str:
    """The template of the route a request's path matches, never the path itself.

    The route the router chose; for a request answered before routing, the app's
    route that matches it; for a path no route matches, a fixed placeholder after
    the session's part, as the path's own segments can be a file's name."""
    route = getattr(scope.get("route"), "path_format", None)
    if route:
        return str(route)
    from starlette.routing import Match

    for candidate in getattr(scope.get("app"), "routes", None) or ():
        try:
            match, _ = candidate.matches(scope)
        except Exception:  # noqa: BLE001 - a route that cannot say is not this one
            continue
        if match == Match.FULL and getattr(candidate, "path_format", None):
            return str(candidate.path_format)
    found = session_in_path(str(scope.get("path") or ""))
    if found:
        _, without_id = found
        head = without_id[: without_id.index(SESSION_ID_IN_PATH) + len(SESSION_ID_IN_PATH)]
        return f"{head}/{UNMATCHED_PATH}"
    return f"/{UNMATCHED_PATH}"


def query_names_only(query_string: bytes | str) -> str:
    """A query string with its values taken out: ``path=&user_id=``.

    A value can be a file's path or name (``/poc/file?path=``) or the owner's
    pseudonym (``GET /sessions?user_id=``), and the privacy notice promises
    neither."""
    if isinstance(query_string, bytes):
        query_string = query_string.decode("latin-1")
    return urlencode([(name, "") for name, _ in parse_qsl(query_string, keep_blank_values=True)])


class SessionPathMiddleware:
    """Keep the session id, file names and query values out of the request span.

    FastAPI puts the raw path and query on the request's span. A session's id
    leads to its owner's row in the wizard's database, and the collector
    pseudonymises ``gaik.session.id`` only, so the id must not leave the pod
    anywhere else. Paths and queries also carry file names (``/poc/input/{filename}``,
    ``?path=``), which the privacy notice does not promise to send.

    So ``url.path`` becomes the matched route's template (``http.route``), also
    for a request another middleware answered before it was routed. A path that
    matches no route becomes ``/sessions/{session_id}/{unmatched}`` when it names
    a session and ``/{unmatched}`` otherwise: its own segments can be a file's
    name. ``url.query`` keeps its parameter names only. The recording guard is
    told which session the request names, so it still keeps a session that is
    not stored in the pod (``Recording.name_in_path``).

    Outermost, so it also covers a request another middleware refuses.
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        span = trace.get_current_span()
        if span.is_recording():
            found = session_in_path(str(scope.get("path") or ""))
            if found:
                session_id, without_id = found
                recording.name_in_path(span, session_id)
                span.set_attribute("url.path", without_id)
            if scope.get("query_string"):
                span.set_attribute("url.query", query_names_only(scope["query_string"]))

            # The route is known once the request has been routed, and FastAPI
            # ends the span when the response's last body is sent: set the path
            # when the response starts.
            def name_route() -> None:
                if span.is_recording():
                    span.set_attribute("url.path", route_template(scope))

            async def send_with_route(message: Any) -> None:
                if message.get("type") == "http.response.start":
                    name_route()
                await send(message)

            try:
                await self.app(scope, receive, send_with_route)
            except BaseException:
                name_route()  # no response went out; the error middleware answers
                raise
            return
        await self.app(scope, receive, send)


class Recording:
    """Which sessions' spans may leave the pod (WP5 M2: the user's choice).

    A user chooses when a session starts whether its data is stored for AIOps.
    Only a session known here as stored is exported: a session that said no, was
    never asked, or that this process has not seen is kept in the pod, so a
    mistake drops a span and never sends one.

    The choice is known only after the request's own span has started, and spans
    end in any order: FastAPI's child spans before their root, a ``wizard.turn``
    long after it. So the decision is kept per trace. ``guard`` holds a trace's
    spans until the request's span ends; a trace of a session that is not stored
    is ``withhold``-ed, and its spans are dropped then and for ``keep_seconds``
    after its last one (longer than a turn may run).
    """

    #: Sessions and held traces remembered at most; the oldest go first, which
    #: drops their spans.
    MAX_ENTRIES = 50_000

    def __init__(
        self, keep_seconds: float | None = None, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._keep_seconds = keep_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._stored: dict[str, None] = {}
        self._withheld: dict[int, float] = {}
        #: span id -> the session its request path named (SessionPathMiddleware)
        self._in_path: dict[int, str] = {}

    def keep_seconds(self) -> float:
        if self._keep_seconds is not None:
            return self._keep_seconds
        from wizard_api import config

        return config.turn_timeout_seconds() + 15 * 60

    def allow(self, session_id: Any) -> None:
        """The user of ``session_id`` allowed storing: its spans may be exported."""
        key = str(session_id).lower()
        with self._lock:
            self._stored.pop(key, None)
            self._stored[key] = None
            while len(self._stored) > self.MAX_ENTRIES:
                self._stored.pop(next(iter(self._stored)))

    def forget(self, session_id: Any) -> None:
        """Stop exporting ``session_id``'s spans (it is not stored after all)."""
        with self._lock:
            self._stored.pop(str(session_id).lower(), None)

    def allowed(self, session_id: Any) -> bool:
        with self._lock:
            return str(session_id).lower() in self._stored

    def name_in_path(self, span: Span, session_id: str) -> None:
        """``span`` is the request span of a path that named ``session_id``.

        The id itself was taken out of the span, so this is how the guard
        knows whose request it is when the span ends."""
        context = span.get_span_context()
        if not context.is_valid:
            return
        with self._lock:
            self._in_path[context.span_id] = session_id.lower()
            while len(self._in_path) > self.MAX_ENTRIES:
                self._in_path.pop(next(iter(self._in_path)))

    def withhold(self, span: Span) -> None:
        """Keep the whole trace ``span`` is in inside the pod."""
        context = span.get_span_context()
        if context.is_valid:
            self._withhold(context.trace_id)

    def _withhold(self, trace_id: int) -> None:
        now = self._clock()
        with self._lock:
            self._withheld.pop(trace_id, None)
            self._withheld[trace_id] = now
            # Oldest first: every write moves its trace to the end, so only the
            # front is ever looked at, however many traces are remembered.
            limit = now - self.keep_seconds()
            while self._withheld:
                oldest = next(iter(self._withheld))
                if self._withheld[oldest] >= limit and len(self._withheld) <= self.MAX_ENTRIES:
                    break
                del self._withheld[oldest]

    def withheld(self, span: Any) -> bool:
        """Whether ``span``'s trace stays in the pod; decided from the span too.

        A span that names a session which is not known as stored withholds its
        trace, whoever made the span and whether or not a request named it."""
        trace_id = span.context.trace_id
        named = _sessions_named(span)
        with self._lock:
            in_path = self._in_path.pop(span.context.span_id, None)
        if in_path:
            named.add(in_path)
        if not all(self.allowed(session) for session in named):
            self._withhold(trace_id)
            return True
        with self._lock:
            known = trace_id in self._withheld
        if known:
            self._withhold(trace_id)  # still in use: keep it from expiring
        return known

    def guard(self, export: Any) -> Any:
        """A span processor that passes on to ``export`` only what may leave."""
        from opentelemetry.sdk.trace import SpanProcessor

        recording = self

        class Guard(SpanProcessor):
            def __init__(self) -> None:
                self._lock = threading.Lock()
                #: trace id -> [request spans still open, spans that ended]
                self._held: dict[int, list] = {}

            def on_start(self, span: Any, parent_context: Any = None) -> None:
                if _local_root(span):
                    with self._lock:
                        held = self._held.setdefault(span.context.trace_id, [0, []])
                        held[0] += 1
                        while len(self._held) > recording.MAX_ENTRIES:
                            self._held.pop(next(iter(self._held)))
                export.on_start(span, parent_context)

            def on_end(self, span: Any) -> None:
                trace_id = span.context.trace_id
                withheld = recording.withheld(span)
                with self._lock:
                    held = self._held.get(trace_id)
                    if held is None:
                        # The request's span has ended: a turn's spans come later.
                        release = [] if withheld else [span]
                    else:
                        held[1].append(span)
                        if _local_root(span):
                            held[0] -= 1
                        if withheld:
                            held[1].clear()
                        if held[0] > 0:
                            release = []
                        else:
                            release = held[1]
                            del self._held[trace_id]
                for ended in release:
                    export.on_end(ended)

            def shutdown(self) -> None:
                export.shutdown()

            def force_flush(self, timeout_millis: int = 30000) -> bool:
                return export.force_flush(timeout_millis)

        return Guard()


#: The process's one record of which sessions are stored.
recording = Recording()


_log_provider: Any = None


_UUID = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_ADDRESS = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
#: A sandbox run id: its start time and a tail (``sandbox_runner.new_run_id``).
#: Runs started before the tail was random end in the last characters of their
#: session's id, and they stay in the sessions that have them.
_RUN_ID = re.compile(r"\b\d{14}-[a-z0-9]{1,8}(?:-chk)?\b")


def run_ref(run_id: str) -> str:
    """What a span says of a sandbox run: a digest of its id.

    The same run gives the same value on every span, so a run's start and its
    result still match up, and no run id leaves the pod, also not one of a run
    whose id still carries part of its session's id.
    """
    return "run-" + hashlib.sha256(run_id.encode()).hexdigest()[:16]


def case_ref(case_id: str) -> str:
    """What a span says of a case (``case_service``): a digest of its id, as
    ``run_ref`` gives for a run, so a case's input, answer and review match up."""
    return "case-" + hashlib.sha256(case_id.encode()).hexdigest()[:16]


def exportable_record(record: logging.LogRecord) -> logging.LogRecord:
    """A copy of ``record`` fit to leave the pod.

    The collector pseudonymises session ids in attributes, not inside a message,
    so ids (session and case UUIDs, and sandbox run ids) and any e-mail address in
    the text are replaced. The record keeps its trace id, which leads to the
    pseudonymised session. A traceback stays in the pod's own log: it can hold
    paths and values; the exported record names only the exception type.
    """
    copy = logging.makeLogRecord(record.__dict__)
    text = _UUID.sub("<id>", record.getMessage())
    text = _ADDRESS.sub("<address>", _RUN_ID.sub("<run>", text))
    if record.exc_info and record.exc_info[0] is not None:
        text = f"{text} ({record.exc_info[0].__name__})"
    copy.msg, copy.args = text, None
    copy.exc_info = copy.exc_text = copy.stack_info = None
    return copy


#: The API's own loggers: ``wizard_api`` and everything under it.
API_LOGGER = "wizard_api"
_LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def log_level() -> int:
    """``WIZARD_LOG_LEVEL`` as a level (DEBUG, INFO, WARNING, ERROR); INFO unless set."""
    level = logging.getLevelName(os.getenv("WIZARD_LOG_LEVEL", "").strip().upper() or "INFO")
    return level if isinstance(level, int) else logging.INFO


def _let_through(level: int) -> None:
    """Let the API's loggers pass records at ``level`` on to their handlers."""
    tree = logging.getLogger(API_LOGGER)
    if tree.getEffectiveLevel() > level:
        tree.setLevel(level)


def configure_logging(stream: Any = None) -> None:
    """Print the API's own log lines in the pod, from ``WIZARD_LOG_LEVEL``. Idempotent.

    Uvicorn configures its own loggers only, so the API's were left at the root's
    WARNING: an INFO line, such as each tool call the agent's guard decides, was
    dropped before any handler saw it. The ``wizard_api`` loggers get their level
    here and a handler that prints to stderr (``stream`` in tests), unless one
    that writes to a stream is already on them or on the root, which would print
    each line twice.

    Records still go on to the root, where the collector's handler keeps its own
    level (``WIZARD_OTEL_LOG_LEVEL``, WARNING unless set): an INFO line reaches the
    collector only when that asks for it, and once.
    """
    level = log_level()
    tree = logging.getLogger(API_LOGGER)
    tree.setLevel(level)
    if any(
        isinstance(h, logging.StreamHandler) for h in tree.handlers + logging.getLogger().handlers
    ):
        return
    handler = logging.StreamHandler(stream)
    handler.setLevel(level)
    handler.setFormatter(logging.Formatter(_LOG_FORMAT))
    tree.addHandler(handler)


#: The audit records' logger (``wizard_api.audit``), exported at INFO whatever the level.
AUDIT_LOGGER = f"{API_LOGGER}.audit"


class _NotAudit(logging.Filter):
    """Leave the audit records to their own export handler, so each goes once."""

    def filter(self, record: logging.LogRecord) -> bool:
        return record.name != AUDIT_LOGGER


class _NotOwnExporter(logging.Filter):
    """Keep the exporter's own complaints out of the records it exports."""

    def filter(self, record: logging.LogRecord) -> bool:
        return not record.name.startswith(("opentelemetry", "urllib3"))


def _setup_logs(resource: Any) -> None:
    """Send log records at ``WIZARD_OTEL_LOG_LEVEL`` (WARNING unless set) and above,
    and every audit record (``AUDIT_LOGGER``, INFO).

    The pod's own output is not collected in a shared project, so the API sends
    its records to the collector itself; the collector's privacy step runs on
    them before they are stored.
    """
    global _log_provider
    if _log_provider is not None:
        return
    from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
    from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler
    from opentelemetry.sdk._logs.export import BatchLogRecordProcessor

    level = getattr(logging, os.getenv("WIZARD_OTEL_LOG_LEVEL", "WARNING").upper(), logging.WARNING)
    provider = LoggerProvider(resource=resource)
    timeout_set = os.getenv("OTEL_EXPORTER_OTLP_LOGS_TIMEOUT") or os.getenv(
        "OTEL_EXPORTER_OTLP_TIMEOUT"
    )
    exporter = OTLPLogExporter() if timeout_set else OTLPLogExporter(timeout=EXPORT_TIMEOUT_S)
    provider.add_log_record_processor(BatchLogRecordProcessor(exporter))

    class _ExportHandler(LoggingHandler):
        def emit(self, record: logging.LogRecord) -> None:
            super().emit(exportable_record(record))

    handler = _ExportHandler(level=level, logger_provider=provider)
    handler.addFilter(_NotOwnExporter())
    handler.addFilter(_NotAudit())
    logging.getLogger().addHandler(handler)
    # The audit records (``wizard_api.audit``) are INFO and go to the collector
    # whatever WIZARD_OTEL_LOG_LEVEL is: the pod's own output is not collected.
    audit_handler = _ExportHandler(level=logging.INFO, logger_provider=provider)
    audit_logger = logging.getLogger(AUDIT_LOGGER)
    audit_logger.setLevel(logging.INFO)
    audit_logger.addHandler(audit_handler)
    # WIZARD_OTEL_LOG_LEVEL=INFO must reach the API's INFO lines even where the
    # pod prints only warnings; the pod's handler keeps WIZARD_LOG_LEVEL.
    _let_through(level)
    _log_provider = provider


class _AuditPrinter(logging.StreamHandler):
    """Prints the audit records where the handler of ``configure_logging`` does not."""


def setup_for_command(stream: Any = None) -> None:
    """Give an operator command the audit trail the API process has. Idempotent.

    A command is its own process (``python -m wizard_api.session_admin``): without
    this its audit records have no handler and are dropped. They are printed to
    stderr (``stream`` in tests) whatever ``WIZARD_LOG_LEVEL`` is, and sent to the
    collector when an OTLP endpoint for logs is set, as the API's are. Only the
    log export is set up: a command serves no requests, and a second sender of
    the API's metrics would count them twice. An export that cannot be set up is
    a warning in the command's own output; the command goes on. Call
    ``shutdown()`` before the command exits, so the record is sent before it does.
    """
    configure_logging(stream)
    audit_logger = logging.getLogger(AUDIT_LOGGER)
    audit_logger.setLevel(logging.INFO)
    tree, root = logging.getLogger(API_LOGGER), logging.getLogger()
    printed = any(
        isinstance(h, logging.StreamHandler) and h.level <= logging.INFO
        for h in audit_logger.handlers + tree.handlers + root.handlers
    )
    if not printed:
        printer = _AuditPrinter(stream)
        printer.setLevel(logging.INFO)
        printer.setFormatter(logging.Formatter(_LOG_FORMAT))
        audit_logger.addHandler(printer)
    if os.getenv("OTEL_EXPORTER_OTLP_LOGS_ENDPOINT") or os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT"):
        try:
            from opentelemetry.sdk.resources import Resource

            _setup_logs(Resource.create(resource_attributes()))
        except Exception:  # noqa: BLE001 - the command's own work must not fail for this
            logger.warning("the log export could not be set up", exc_info=True)


def shutdown() -> None:
    """Flush the spans and metrics still queued; called when the app stops."""
    from wizard_api import ops_metrics

    ops_metrics.shutdown()
    if _log_provider is not None:
        _log_provider.shutdown()
    if _provider is not None:
        _provider.shutdown()


def refusal(exc: Any) -> str:
    """The short reason an HTTPException gives (``gate_not_ready``, ``agent_busy`` …)."""
    detail = getattr(exc, "detail", None)
    if isinstance(detail, dict) and detail.get("error"):
        return str(detail["error"])
    return str(getattr(exc, "status_code", "error"))


def record_failure(span: Span, exc: BaseException) -> None:
    """Mark ``span`` failed by an exception the API did not expect (not a refusal).

    Only the exception's type goes on the span: its message can quote data.
    """
    span.set_attribute("error.type", type(exc).__qualname__)
    span.set_status(Status(StatusCode.ERROR, type(exc).__qualname__))


def record_refusal(span: Span, attribute: str, exc: HTTPException) -> None:
    """Put the reason an HTTPException gives on ``span``.

    A 4xx is an answer (the request may not be done now), so the span keeps its
    status. A 5xx is the API failing to do it, so the span is an error too.
    """
    reason = refusal(exc)
    span.set_attribute(attribute, reason)
    if getattr(exc, "status_code", 500) >= 500:
        span.set_attribute("error.type", reason)
        span.set_status(Status(StatusCode.ERROR, reason))


#: The request's own span (FastAPI's root span, named by route template), set
#: by ``RequestSpanMiddleware`` for the request's whole handling.
_request_span: contextvars.ContextVar[Span | None] = contextvars.ContextVar(
    "wizard_request_span", default=None
)


class RequestSpanMiddleware:
    """Keep the request's own span for the code that handles the request.

    FastAPI makes the request's span outside every middleware, so here it is the
    current one. Further in, a dependency (the ownership check) or the endpoint
    runs in FastAPI's child spans (``fastapi.dependencies``, ``fastapi.endpoint``),
    while MLflow reads a trace's tags only on its root span. Plain ASGI, so the
    variable is set in the task that runs the route and its streaming body.
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        token = _request_span.set(trace.get_current_span())
        try:
            await self.app(scope, receive, send)
        finally:
            _request_span.reset(token)


def current_span() -> Span:
    """The span code runs in now, such as a ``wizard.sandbox.start`` span."""
    return trace.get_current_span()


def request_span() -> Span:
    """The request's own span; the current span outside a request.

    A request span that has ended (a turn outlived its request) is still
    returned, so naming it does nothing rather than reaching a span inside the
    turn."""
    span = _request_span.get()
    if span is not None and span.get_span_context().is_valid:
        return span
    return trace.get_current_span()


def name_session(session_id: Any, stored: bool) -> bool:
    """Put the session's id on the request's span, so the collector files the
    request under that session (MLflow groups traces by it). The id is
    pseudonymised in the collector like every ``gaik.session.id``. Without a
    recording span this does nothing.

    Only for a session whose user allowed storing (``stored``). The request of
    any other session is not named and its whole trace stays in the pod
    (``Recording``). Returns ``stored``."""
    if not stored:
        recording.forget(session_id)
        recording.withhold(request_span())
        return False
    recording.allow(session_id)
    request_span().set_attribute("gaik.session.id", str(session_id))
    return True


#: The session's active blueprint version when a span was recorded (WP5 M2).
BLUEPRINT_VERSION = "gaik.config.blueprint_version"


def name_blueprint_version(version: Any, span: Span | None = None) -> None:
    """Put the session's active blueprint version on ``span`` (by default the
    request's own span, ``request_span``), so its traces can be compared version
    by version. A missing version adds nothing, and neither does a span that has
    already ended (a turn outlives its request)."""
    span = span or request_span()
    if version is None or not span.is_recording():
        return
    span.set_attribute(BLUEPRINT_VERSION, int(version))


#: The model the session's agent runs on and how hard it reasons (WP5: sessions
#: are compared by them). Every request of a session names its choice
#: (``name_agent``); a chat message names the model its agent was started with
#: (``name_agent_model``), which on the user's own account is that account's. The
#: model that answered each query, a fallback model included, is
#: ``gen_ai.response.model`` on its ``chat`` span.
AGENT_MODEL = "gaik.agent.model"
AGENT_REASONING = "gaik.agent.reasoning"
#: The reasoning level of an agent that was given none: the model's own default.
DEFAULT_REASONING = "default"


def name_agent(model: str, effort: str | None, span: Span | None = None) -> None:
    """Put the agent's model and reasoning level on ``span`` (by default the
    request's own span), where the stack reads a trace's tags. A span that has
    already ended is left as it was."""
    span = span or request_span()
    if not span.is_recording():
        return
    span.set_attributes({AGENT_MODEL: model, AGENT_REASONING: effort or DEFAULT_REASONING})


def name_agent_model(model: str, span: Span | None = None) -> None:
    """Put the model a chat message's agent runs on on ``span`` (by default the
    request's own span), over the session's choice ``name_agent`` put there: on
    the user's own account the agent runs on that account's model
    (``agent_service.model_run``), and runs are compared by it."""
    span = span or request_span()
    if not span.is_recording():
        return
    span.set_attribute(AGENT_MODEL, model)


def name_agent_reasoning(level: str | None, span: Span | None = None) -> None:
    """Put the level an agent on OpenCode runs at on ``span`` (by default the
    request's own span), over the session's choice ``name_agent`` put there: it
    can differ (``opencode_agent.reasoning_level``), and runs are compared by it."""
    span = span or request_span()
    if not span.is_recording():
        return
    span.set_attribute(AGENT_REASONING, level or DEFAULT_REASONING)


#: What the user wrote and what the wizard answered in a chat turn, under MLflow's
#: own names for a span's input and output: MLflow shows them as they are, and the
#: root span's as the trace's request and response. The collector lets these two
#: through from this service only; every ``gen_ai.*`` content attribute is still
#: dropped there, the wizard's too.
MESSAGE_TEXT = "mlflow.spanInputs"
REPLY_TEXT = "mlflow.spanOutputs"
#: The longest text recorded, in characters: the default limit of one chat message
#: (``WIZARD_MAX_CHAT_MESSAGE_CHARS``), so a message is normally whole.
TEXT_MAX_CHARS = 20_000
#: Set when the recorded message, or the recorded reply, was cut at ``TEXT_MAX_CHARS``.
MESSAGE_TRUNCATED = "gaik.content.message.truncated"
REPLY_TRUNCATED = "gaik.content.reply.truncated"


def text_recorded(aiops_recording: str, notice_version: int) -> bool:
    """Whether a session's message and reply text go on its spans.

    Only when the deployment switched it on (``config.trace_text_enabled``) and
    the session's user allowed storing under a notice that names the text
    (``session_state.text_may_be_stored``). A session that answered the earlier
    notice was told its text is not stored, and stays without it.
    """
    from wizard_api import config

    return config.trace_text_enabled() and text_may_be_stored(aiops_recording, notice_version)


def _text_attributes(name: str, role: str, text: str, truncated: str) -> dict:
    """``text`` as one chat message under ``name``, in the shape MLflow reads as
    a conversation. Cut before it is encoded, so the JSON stays whole; a cut text
    sets ``truncated``."""
    kept = text[:TEXT_MAX_CHARS]
    attributes: dict = {
        name: json.dumps({"messages": [{"role": role, "content": kept}]}, ensure_ascii=False)
    }
    if len(kept) < len(text):
        attributes[truncated] = True
    return attributes


def message_attributes(text: str) -> dict:
    """The span attributes for what the user wrote in a turn."""
    return _text_attributes(MESSAGE_TEXT, "user", text, MESSAGE_TRUNCATED)


def reply_attributes(text: str) -> dict:
    """The span attributes for what the wizard answered in a turn."""
    return _text_attributes(REPLY_TEXT, "assistant", text, REPLY_TRUNCATED)


#: One summary of the agent's reasoning, one span each under the turn's
#: (``services/agent_thinking``). The collector keeps its text from the wizard
#: API's own way in, on this span as on the turn's.
THINKING_SPAN = "wizard.thinking"
THINKING_TRUNCATED = "gaik.content.thinking.truncated"
#: On the turn's span: how many summaries it has, and whether some were left out.
THINKING_COUNT = "gaik.turn.thinking.count"
THINKING_DROPPED = "gaik.turn.thinking.dropped"


def thinking_recorded(aiops_recording: str, notice_version: int) -> bool:
    """Whether the agent's reasoning is recorded for a session: the deployment
    switched it on, beside the text, and the session's user allowed storing under a
    notice that names it. Reasoning that is not a summary needs a newer notice too
    (``session_state.full_thinking_may_be_stored``)."""
    from wizard_api import config
    from wizard_api.session_state import thinking_may_be_stored

    return (
        config.trace_thinking_enabled()
        and text_recorded(aiops_recording, notice_version)
        and thinking_may_be_stored(aiops_recording, notice_version)
    )


def record_thinking(turn: Span, thinking: Any) -> None:
    """Add one ``wizard.thinking`` span under ``turn`` for each thought that
    ``thinking`` (``agent_thinking.TurnThinking``) read, at the time it was written.

    Nothing without the turn's session: the recording guard goes by it."""
    session = (getattr(turn, "attributes", None) or {}).get("gaik.session.id")
    if thinking is None or not session:
        return
    count = 0
    for text, truncated, started, ended in thinking.cleaned():
        span = tracer.start_span(
            THINKING_SPAN, context=trace.set_span_in_context(turn), start_time=started
        )
        span.set_attributes(
            {
                "gaik.session.id": session,
                **_text_attributes(REPLY_TEXT, "assistant", text, THINKING_TRUNCATED),
            }
        )
        if truncated:
            span.set_attribute(THINKING_TRUNCATED, True)
        span.end(end_time=ended)
        count += 1
    turn.set_attribute(THINKING_COUNT, count)
    if thinking.dropped:
        turn.set_attribute(THINKING_DROPPED, True)


def record_on_request(attributes: dict) -> None:
    """Set ``attributes`` on the request's own span, which is where MLflow reads
    a trace's request and response. A request that has already ended (a turn
    outlives its request) is left as it was.

    The request's own span or none: unlike ``request_span`` this does not fall
    back to the span that is current, so text never lands on some other span
    when it is called outside a request."""
    span = _request_span.get()
    if span is not None and span.is_recording():
        span.set_attributes(attributes)


#: One of a session's files, one span each (``services/aiops_files``): the
#: approved blueprint, a test file, a test run's log or output file, or a file
#: of the package. Its kind, size and hash always; its name and text only where
#: ``aiops_files`` allows them. The collector keeps the text from the wizard API's
#: own way in, on this span alone.
FILE_SPAN = "wizard.file"
FILE_KIND = "gaik.file.kind"
FILE_NAME = "gaik.file.name"
FILE_SIZE = "gaik.file.size"
FILE_SHA256 = "gaik.file.sha256"
FILE_IS_TEXT = "gaik.file.is_text"
FILE_CONTENT = "gaik.file.content"
FILE_CONTENT_TRUNCATED = "gaik.file.content.truncated"

#: A user's thumbs up or down on a test run's result, one span per rating
#: (``services/run_rating``), only for a session whose user allowed storing. Its
#: value and its run (``run_ref``) always, with the session and the blueprint
#: version it was given on; its comment, cleaned of contact details, only where the
#: session's text may be recorded (``text_recorded``).
RATING_SPAN = "wizard.rating"
RATING_VALUE = "gaik.rating.value"
RATING_RUN_ID = "gaik.rating.run_id"
RATING_COMMENT = "gaik.rating.comment"
#: The value of a ``wizard.rating`` span whose user took their rating back: the run
#: has no rating from then on.
RATING_REMOVED = "removed"

#: The case a file or a review belongs to (``case_ref``): a run started from
#: "try the solution on your own cases" rather than from the PoC tab.
CASE_ID = "gaik.case.id"

#: A reviewer's decision on a case's result, one span per decision
#: (``services/aiops_files.record_review``), only for a session whose user allowed
#: storing. Numbers only: the action, and on an approval how many of the record's
#: fields the AI filled and how many of them the reviewer changed. Which fields and
#: what to go with the reviewed record, on a ``wizard.file`` span of kind ``review``,
#: whose text goes only where a file's text may.
REVIEW_SPAN = "wizard.review"
REVIEW_ACTION = "gaik.review.action"
REVIEW_FIELDS_TOTAL = "gaik.review.fields_total"
REVIEW_FIELDS_CHANGED = "gaik.review.fields_changed"


#: A short fixed name for what a request did ("Test file uploaded"), on the
#: request's own span. Only a chat turn has text, so MLflow's list of a session's
#: requests shows every other one blank; the collector shows this name there
#: instead. Never anything a person wrote: a value is one of ``REQUEST_NAMES`` or of
#: the constants below, chosen by the request's method and route, or by which
#: gate status it set.
REQUEST_NAME = "gaik.request.name"
#: The shape the collector accepts as a request's name, so the shape of every name
#: here: letters, spaces and commas, at most 60 characters.
REQUEST_NAME_SHAPE = re.compile(r"[A-Za-z][A-Za-z ,]{1,59}")
#: A request that approves a gate is named for the approval it asks for, and
#: renamed ``STEP_APPROVED`` once the approval has gone through: a refused one
#: (Gate 3 without a successful run, 409) keeps the first name.
STEP_APPROVAL_REQUESTED = "Step approval requested"
STEP_APPROVED = "Step approved"
STEP_STATUS_CHANGED = "Step status changed"
#: A chat turn whose text is not recorded (``text_recorded``), so its row says why
#: it has none.
CHAT_WITHOUT_TEXT = "Chat message, text not stored"

_SESSION = "/sessions/{session_id}"
_CASE = _SESSION + "/cases/{case_id}"
_RUN = _SESSION + "/runs/{run_id}"
#: The name of each request that is made for one session, by method and route.
#: ``tests/test_telemetry.py`` fails when a route under ``/sessions/{session_id}``
#: has none.
REQUEST_NAMES: dict[tuple[str, str], str] = {
    ("GET", _SESSION): "Session opened",
    ("PATCH", _SESSION): "Session details saved",
    ("DELETE", _SESSION): "Session deleted",
    ("POST", _SESSION + "/recording"): "Storing choice answered",
    ("GET", _SESSION + "/transcription"): "Transcription services read",
    ("PUT", _SESSION + "/transcription"): "Transcription service chosen",
    ("GET", _SESSION + "/export"): "Session export downloaded",
    ("POST", _SESSION + "/gates/{gate}/reopen"): "Approved step reopened",
    ("POST", _SESSION + "/gates/{gate}/request-approval"): "Step sent for approval",
    ("POST", _SESSION + "/messages"): "Messages added to the transcript",
    ("POST", _SESSION + "/chat"): "Chat message",
    ("POST", _SESSION + "/chat/stop"): "Reply stopped",
    ("GET", _SESSION + "/chat/stream"): "Reply in progress joined",
    ("POST", _SESSION + "/agent/end"): "Agent released",
    ("POST", _SESSION + "/versions"): "Blueprint version saved",
    ("PATCH", _SESSION + "/blueprint"): "Blueprint edited in the form",
    ("POST", _SESSION + "/blueprint/operations"): "Blueprint edited",
    ("POST", _SESSION + "/blueprint/undo"): "Blueprint edit undone",
    ("GET", _SESSION + "/blueprint/full"): "Full blueprint opened",
    ("PUT", _SESSION + "/blueprint/full"): "Full blueprint replaced",
    ("GET", _SESSION + "/bpmn"): "Process diagram opened",
    ("GET", _SESSION + "/bpmn/mapping"): "Process diagram mapping read",
    ("POST", _SESSION + "/bpmn/sync"): "Process diagram saved",
    ("PUT", _SESSION + "/bpmn/layout"): "Process diagram layout saved",
    ("POST", _SESSION + "/poc/generate"): "Package generated",
    ("GET", _SESSION + "/poc"): "Package downloaded",
    ("GET", _SESSION + "/poc/deployable"): "Deployable package downloaded",
    ("GET", _SESSION + "/poc/files"): "Package files listed",
    ("GET", _SESSION + "/poc/changes"): "Package changes read",
    ("GET", _SESSION + "/poc/file"): "Package file opened",
    ("PUT", _SESSION + "/poc/file"): "Package file edited",
    ("GET", _SESSION + "/solution/file"): "Solution file opened",
    ("POST", _SESSION + "/poc/input"): "Test file uploaded",
    ("GET", _SESSION + "/poc/input"): "Test files listed",
    ("POST", _SESSION + "/poc/input/sample"): "Sample test file created",
    ("DELETE", _SESSION + "/poc/input/{filename}"): "Test file removed",
    ("POST", _SESSION + "/attachments"): "File attached to the chat",
    ("GET", _SESSION + "/attachments"): "Chat attachments listed",
    ("DELETE", _SESSION + "/attachments"): "Chat attachment removed",
    (
        "POST",
        _SESSION + "/upload-refusals/{reference}/appeal",
    ): "Review of a refused file requested",
    ("GET", _SESSION + "/upload-refusals"): "Reviews of refused files listed",
    ("POST", _SESSION + "/poc/check"): "Package check started",
    ("POST", _SESSION + "/runs"): "Test run started",
    ("GET", _RUN): "Test run status read",
    ("GET", _RUN + "/stream"): "Test run followed live",
    ("GET", _RUN + "/output"): "Test run output read",
    ("GET", _RUN + "/files/{name}"): "Test run file downloaded",
    ("POST", _RUN + "/feedback"): "Feedback on a test run given",
    ("GET", _SESSION + "/refinements"): "Refinements listed",
    ("POST", _RUN + "/rating"): "Test run rated",
    ("DELETE", _RUN + "/rating"): "Test run rating removed",
    ("GET", _SESSION + "/ratings"): "Test run ratings listed",
    ("GET", _SESSION + "/cases/model"): "Case form read",
    ("GET", _SESSION + "/cases"): "Cases listed",
    ("POST", _SESSION + "/cases"): "Case created",
    ("GET", _CASE): "Case opened",
    ("DELETE", _CASE): "Case removed",
    ("POST", _CASE + "/inputs"): "Case file uploaded",
    ("POST", _CASE + "/inputs/from-poc"): "Test file copied into a case",
    ("GET", _CASE + "/inputs/{filename}"): "Case file opened",
    ("DELETE", _CASE + "/inputs/{filename}"): "Case file removed",
    ("POST", _CASE + "/submit"): "Case sent for processing",
    ("POST", _CASE + "/step"): "Case input step completed",
    ("POST", _CASE + "/review"): "Case reviewed",
}


def name_request(method: str, route: str | None) -> None:
    """Put the name of what this request does on its own span, by its method and
    route template. A request with no name in ``REQUEST_NAMES`` gets none."""
    label = REQUEST_NAMES.get((method.upper(), route or ""))
    if label is not None:
        record_on_request({REQUEST_NAME: label})


def gate_request_name(changes: dict[str, tuple[str, str]]) -> str:
    """The name of a request that sets gate statuses (gate -> (before, after)),
    before it is known whether an approval among them goes through."""
    approves = any(after == "approved" for _, after in changes.values())
    return STEP_APPROVAL_REQUESTED if approves else STEP_STATUS_CHANGED


def gate_attributes(session_id: Any, changes: dict[str, tuple[str, str]]) -> dict:
    """What a ``wizard.gate`` span says of ``changes`` (gate -> (status before, after))."""
    return {
        "gaik.session.id": str(session_id),
        "gaik.gate": ", ".join(changes),
        "gaik.gate.from": ", ".join(old for old, _ in changes.values()),
        "gaik.gate.to": ", ".join(new for _, new in changes.values()),
    }


def record_gates_reopened(
    session_id: Any, changes: dict[str, tuple[str, str]], by: str, version: Any = None
) -> None:
    """A ``wizard.gate`` span for approvals taken back outside a gate request.

    The panel's "Change", the agent's tool and a chat turn that changed what was
    approved all reopen gates without the request that approves them, so
    without this span a trace would never show the approval was taken back.
    ``by`` says which of the three it was (``user``, ``agent``, ``change``); the
    reason the user or the agent gave is text and is not recorded.
    """
    if not changes:
        return
    with tracer.start_as_current_span("wizard.gate") as span:
        span.set_attributes({**gate_attributes(session_id, changes), "gaik.gate.reopened_by": by})
        name_blueprint_version(version, span)


def sandbox_start_span(kind: str):
    """Wrap a run-starting endpoint in a ``wizard.sandbox.start`` span.

    The run itself is a Job that goes on after the request returns; its
    outcome is the ``wizard.sandbox.result`` span, matched by ``run_id``.
    """

    def wrap(endpoint):
        @functools.wraps(endpoint)
        def traced(*args, **kwargs):
            # A refused start is an answer, not a failure of the API: no error status.
            with tracer.start_as_current_span(
                "wizard.sandbox.start", record_exception=False, set_status_on_exception=False
            ) as span:
                span.set_attributes(
                    {"gaik.session.id": str(kwargs.get("session_id")), "gaik.sandbox.kind": kind}
                )
                try:
                    started = endpoint(*args, **kwargs)
                except HTTPException as exc:
                    record_refusal(span, "gaik.sandbox.refused", exc)
                    raise
                except Exception as exc:
                    record_failure(span, exc)
                    raise
                if isinstance(started, dict) and started.get("run_id"):
                    span.set_attribute("gaik.sandbox.run_id", run_ref(started["run_id"]))
                return started

        return traced

    return wrap


def query_cost(agent: dict, result: Any) -> float | None:
    """What this one query cost, in USD.

    The SDK's ``total_cost_usd`` is a running total, not the price of the last
    query: each query's cost is the difference from the previous total, which is
    kept on the agent. A new conversation starts from zero. A resumed one goes on
    from what it had cost before (``resumed_cost_usd``), which was charged then, so
    it is taken off: ``cost_total_usd`` is what this agent has spent since it was
    started, as its budget is counted too.
    """
    total = getattr(result, "total_cost_usd", None)
    if total is None:
        return None
    if total < agent.get("resumed_cost_usd", 0.0):
        agent["resumed_cost_usd"] = 0.0  # it did not go on from there after all
    total -= agent.get("resumed_cost_usd", 0.0)
    before = agent.get("cost_total_usd", 0.0)
    agent["cost_total_usd"] = total
    return total - before if total >= before else total


#: What a query that ended with no result (a timeout, a crashed or killed
#: agent) is charged for the usage caps, in USD, when its agent's own budget
#: does not leave less: its real cost never arrives. About one long reply.
UNREPORTED_QUERY_COST_USD = 1.0


def unreported_query_cost(agent: dict) -> float:
    """The estimate charged for ``agent``'s query that ended with no result."""
    from wizard_api import ops_metrics

    estimate = UNREPORTED_QUERY_COST_USD
    budget = agent.get("budget_usd")
    if budget is not None:
        estimate = max(0.0, min(estimate, budget - agent.get("cost_total_usd", 0.0)))
    logger.warning("a query ended with no result; %.2f USD is counted for it", estimate)
    ops_metrics.usage_unreported.add(1)
    return estimate


def _response_model(result: Any) -> str | None:
    """The model that did most of the query's work, from the SDK's per-model usage."""
    per_model = getattr(result, "model_usage", None) or {}
    if not per_model:
        return None
    return max(per_model, key=lambda name: (per_model[name] or {}).get("outputTokens") or 0)


def cost_attributes(cost_usd: float | None, prefix: str = "gaik.cost") -> dict:
    """``<prefix>.usd`` and, with ``WIZARD_USD_EUR_RATE`` set, ``<prefix>.eur`` and the rate.

    Empty when there is no cost. The euros are the USD estimate at the deployment's
    fixed rate (``config.usd_eur_rate``), kept beside it (``gaik.cost.usd_eur_rate``) so a
    trace says which rate it used. ``gaik.cost.*`` is a model call's own cost; a total of
    several has its own prefix, so adding up a trace's ``gaik.cost.eur`` counts each once.
    """
    from wizard_api import config

    if cost_usd is None:
        return {}
    attributes = {f"{prefix}.usd": cost_usd}
    rate = config.usd_eur_rate()
    if rate is not None:
        attributes[f"{prefix}.eur"] = round(cost_usd * rate, 6)
        attributes["gaik.cost.usd_eur_rate"] = rate
    return attributes


def record_turn_usage(
    turn: Span,
    result: Any,
    model: str,
    purpose: str = "turn",
    cost: float | None = None,
    *,
    replaced: bool = False,
) -> None:
    """Add one ``chat <model>`` span under ``turn`` from the agent SDK's ResultMessage.

    The SDK runs several model calls inside one query and reports only their
    totals, so this span stands for all of them; ``gaik.agent.num_turns`` says
    how many there were. ``model`` is the model the API asked for; the model
    that answered, from the SDK's per-model usage, is ``gen_ai.response.model``.
    ``cost`` is the query's own price in USD (see ``query_cost``), also in euros when
    the deployment sets a rate (``cost_attributes``). ``purpose``
    tells the user's message (``turn``) from the agent's bootstrap (``setup``)
    and a reply-language change (``language``), which cost tokens too.

    ``gen_ai.usage.input_tokens`` counts every input token, as the OTel GenAI
    convention asks: Anthropic's ``input_tokens`` leaves out the tokens read
    from or written to the prompt cache, which are added here and also kept
    on their own attributes.

    ``replaced`` marks a failed query whose message was answered by a retry on a
    new agent: it is recorded, with ``gaik.agent.replaced``, but not as an error.
    """
    end = time.time_ns()
    start = end - int((getattr(result, "duration_ms", 0) or 0) * 1_000_000)
    span = tracer.start_span(
        f"chat {model}", context=trace.set_span_in_context(turn), start_time=start
    )
    # The turn's session, so that a chat span says by itself whose it is: the
    # recording guard then keeps it in the pod without having to know its trace.
    session = (getattr(turn, "attributes", None) or {}).get("gaik.session.id")
    if session:
        span.set_attribute("gaik.session.id", session)
    usage = getattr(result, "usage", None) or {}
    uncached = usage.get("input_tokens")
    cache_read = usage.get("cache_read_input_tokens")
    cache_creation = usage.get("cache_creation_input_tokens")
    parts = [n for n in (uncached, cache_read, cache_creation) if n is not None]
    attributes = {
        "gaik.event.class": "llm_call",
        "gen_ai.operation.name": "chat",
        # An agent on OpenCode names its model "<provider>/<model>".
        "gen_ai.system": model.split("/", 1)[0] if "/" in model else "anthropic",
        "gen_ai.request.model": model,
        "gen_ai.response.model": _response_model(result),
        "gen_ai.usage.input_tokens": sum(parts) if parts else None,
        "gen_ai.usage.output_tokens": usage.get("output_tokens"),
        "gen_ai.usage.cache_read.input_tokens": cache_read,
        "gen_ai.usage.cache_creation.input_tokens": cache_creation,
        **cost_attributes(cost),
        "gaik.agent.num_turns": getattr(result, "num_turns", None),
        "gaik.agent.purpose": purpose,
    }
    span.set_attributes({k: v for k, v in attributes.items() if v is not None})
    if getattr(result, "terminal_reason", None) in ("aborted_streaming", "aborted_tools"):
        # The user stopped the reply: the query ended early, as asked.
        span.set_attribute("gaik.agent.stopped", True)
    elif getattr(result, "is_error", False):
        if replaced:
            span.set_attribute("gaik.agent.replaced", True)
        else:
            span.set_status(Status(StatusCode.ERROR, getattr(result, "subtype", None)))
    span.end(end_time=end)


async def traced_turn(
    frames: AsyncIterator[str],
    attributes: dict,
    agents: Callable[[], Iterable[tuple[dict, bool]]],
    model: str,
    is_error: Callable[[str], bool],
    is_stopped: Callable[[str], bool] | None = None,
    on_cost: Callable[[float], None] | None = None,
    thinking: Any = None,
) -> AsyncIterator[str]:
    """Pass a chat turn's SSE ``frames`` through, inside one ``wizard.turn`` span.

    When the stream ends, each query the agents ran for it (``turn_results`` on
    the agent: the message itself, and a setup or language change before it)
    becomes a ``chat`` span under the turn. ``agents()`` gives the agents to read,
    at the end of the stream, each with whether a retry replaced it. The turn
    is an error when a frame the user saw was an error. A turn the client left
    before it ended (closed tab, dropped connection) is ``gaik.turn.aborted``;
    the query it cut short has no ``chat`` span, as its usage never arrived. A
    turn the user stopped (a frame ``is_stopped`` knows) is ``gaik.turn.stopped``
    and counted with the outcome ``stopped``, not as a failure. The turn span has
    the sum of its chat spans' cost as ``gaik.turn.cost.usd`` and ``.eur``
    (``cost_attributes``). ``on_cost`` is
    given the turn's whole cost in USD, when the queries reported one, for the
    usage caps (services/usage_caps.py). ``attributes`` is set when the turn
    starts and again when it ends, so the caller can update a value meanwhile.
    ``thinking`` holds the summaries of the agent's reasoning, for a session whose
    turn records them (``record_thinking``).
    """
    from wizard_api import ops_metrics

    turn = tracer.start_span("wizard.turn")
    turn.set_attributes(attributes)
    failed = False
    stopped = False
    outcome = "completed"
    started = time.monotonic()
    first = True
    try:
        async for frame in frames:
            if first:
                ops_metrics.turn_first_frame.record(time.monotonic() - started)
                first = False
            failed = failed or is_error(frame)
            stopped = stopped or (is_stopped is not None and is_stopped(frame))
            yield frame
        if thinking is not None:
            with contextlib.suppress(Exception):  # tried again, and logged, below
                await asyncio.to_thread(thinking.cleaned)
    except (asyncio.CancelledError, GeneratorExit):
        turn.set_attribute("gaik.turn.aborted", True)
        outcome = "aborted"
        raise
    except Exception as exc:
        record_failure(turn, exc)
        outcome = "failed"
        raise
    finally:
        if outcome == "completed" and failed:
            outcome = "failed"
        elif outcome == "completed" and stopped:
            outcome = "stopped"
            turn.set_attribute("gaik.turn.stopped", True)
        ops_metrics.turns.add(1, {"outcome": outcome})
        if outcome != "aborted":
            ops_metrics.turn_duration.record(time.monotonic() - started, {"outcome": outcome})
        # Each client keeps its own running cost, so each is priced against its own.
        spent = 0.0
        reported: float | None = None
        for agent, replaced in agents():
            for purpose, result in agent.pop("turn_results", None) or []:
                cost = query_cost(agent, result)
                record_turn_usage(turn, result, model, purpose, cost=cost, replaced=replaced)
                spent += cost or 0.0
                if cost is not None:
                    reported = (reported or 0.0) + cost
            if agent.pop("query_unfinished", False):
                spent += unreported_query_cost(agent)
        # The turn's cost is what its chat spans reported; the estimate for a query whose
        # cost never arrived counts for the usage caps only.
        turn.set_attributes(cost_attributes(reported, prefix="gaik.turn.cost"))
        if on_cost is not None and spent > 0:
            on_cost(spent)
        if failed:
            turn.set_status(Status(StatusCode.ERROR))
        # Read again: a value the turn itself changed (the blueprint version the
        # agent's draft became) is recorded as the turn left it.
        turn.set_attributes(attributes)
        try:
            record_thinking(turn, thinking)
        except Exception:  # noqa: BLE001 - never break the reply; no text in the log
            logger.warning("the reasoning summaries of a turn could not be recorded")
        turn.end()
