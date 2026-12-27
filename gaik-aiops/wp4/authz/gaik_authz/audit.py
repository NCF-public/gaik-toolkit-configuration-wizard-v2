"""Minimal audit event emitter: OTLP/HTTP JSON to the collection layer.

Best effort: a failed send is reported to the caller's logger and never blocks the request path.
The raw user id is sent as enduser.id; the collector pseudonymises it before storage.

On a cluster every way in to the collector asks for a token. It is read from the standard variables
OTEL_EXPORTER_OTLP_LOGS_HEADERS or OTEL_EXPORTER_OTLP_HEADERS (``Authorization=Bearer%20<token>``).
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
import urllib.parse
import urllib.request

log = logging.getLogger(__name__)


def _attr(key: str, value: str) -> dict:
    return {"key": key, "value": {"stringValue": value}}


def _env_headers() -> dict[str, str]:
    """The headers of the OTLP variables: ``name=value`` pairs, comma-separated, values percent-encoded."""
    raw = os.environ.get("OTEL_EXPORTER_OTLP_LOGS_HEADERS") or os.environ.get("OTEL_EXPORTER_OTLP_HEADERS") or ""
    headers = {}
    for pair in raw.split(","):
        name, _, value = pair.partition("=")
        name, value = name.strip(), urllib.parse.unquote(value).strip()
        if not name and not value:
            continue
        # http.client would refuse such a header with an error that quotes it, and the token with it. The
        # name is not logged either: in a variable written wrong, it can be the token.
        if not value or not (value.isascii() and value.isprintable()) or not re.fullmatch(r"[A-Za-z0-9-]+", name):
            log.warning("a header in the OTLP header variables is not name=value and is not sent")
            continue
        headers[name] = value
    return headers


class AuditEmitter:
    def __init__(self, endpoint: str | None, service_name: str, timeout: float = 2.0) -> None:
        self.url = f"{endpoint.rstrip('/')}/v1/logs" if endpoint else None
        self.service_name = service_name
        self.timeout = timeout
        self.headers = _env_headers() if endpoint else {}

    def emit(self, event_name: str, outcome: str, *, actor: str | None = None,
             client_address: str | None = None, resource_type: str | None = None,
             resource_id: str | None = None, trace_id: str | None = None) -> None:
        if not self.url:
            return
        attrs = [_attr("gaik.event.class", "audit"), _attr("event.name", event_name),
                 _attr("gaik.audit.outcome", outcome)]
        for key, value in (("enduser.id", actor), ("client.address", client_address),
                           ("gaik.audit.resource.type", resource_type), ("gaik.audit.resource.id", resource_id)):
            if value:
                attrs.append(_attr(key, value))
        record = {"timeUnixNano": str(time.time_ns()), "attributes": attrs}
        if trace_id:
            record["traceId"] = trace_id
        body = {"resourceLogs": [{"resource": {"attributes": [_attr("service.name", self.service_name)]},
                                  "scopeLogs": [{"logRecords": [record]}]}]}
        req = urllib.request.Request(self.url, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        for name, value in self.headers.items():
            req.add_unredirected_header(name, value)  # the token goes to the collector, not where it redirects
        try:
            urllib.request.urlopen(req, timeout=self.timeout).close()
        except Exception as exc:  # noqa: BLE001
            log.warning("audit event %s not sent: %s", event_name, exc)
