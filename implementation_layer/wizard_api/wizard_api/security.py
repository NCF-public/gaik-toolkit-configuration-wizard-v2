"""Service-to-service auth between wizard_v2_web and wizard_api (#132).

The web app's server-side proxy is the only legitimate caller of this API, so
a single shared secret is the right shape here. This is NOT user auth: which
user the call acts for is checked from the user's own token
(``wizard_api.user_token``), where the installation has that on.

Implemented as middleware rather than a router dependency on purpose — a
dependency has to be remembered on every new router, and the one that gets
forgotten is the one that leaks. Middleware fails closed for anything mounted
on the app.
"""

from __future__ import annotations

import hmac
import logging

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from wizard_api import config

logger = logging.getLogger(__name__)

SERVICE_TOKEN_HEADER = "x-wizard-service-token"

# Probes must stay reachable without the secret: OpenShift liveness/readiness
# checks hit /health directly on the pod and have no way to hold a token.
EXEMPT_PATHS = frozenset({"/health"})
# An OpenCode agent's guard and tool calls (routers/agent_callbacks.py): the
# agent holds no service token, and each of these routes takes only a live
# agent's own token instead.
# A test run's recording on its way to the organisation's own transcription server
# (routers/transcription.py): the run holds no service token, and the route takes
# only a run's ticket instead.
EXEMPT_PREFIXES = ("/agent/", "/transcription/")


def is_exempt(request: Request) -> bool:
    """Served without the service token: a probe, an agent's or a run's own route,
    and a CORS preflight, which never carries custom headers."""
    path = request.url.path
    return path in EXEMPT_PATHS or path.startswith(EXEMPT_PREFIXES) or request.method == "OPTIONS"


class ServiceTokenMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        expected = config.get_service_token()

        # Not configured -> auth off. Startup already warned about this.
        if expected is None:
            return await call_next(request)

        if is_exempt(request):
            return await call_next(request)

        presented = request.headers.get(SERVICE_TOKEN_HEADER, "")

        # compare_digest to keep the check constant-time.
        if not presented or not hmac.compare_digest(presented, expected):
            logger.warning(
                "rejected unauthenticated request path=%s method=%s reason=%s",
                request.url.path,
                request.method,
                "missing_token" if not presented else "bad_token",
            )
            from wizard_api import audit

            # No user and no session: a caller without the token names anyone it likes.
            audit.write_account(
                audit.TOKEN_REJECTED,
                None,
                audit.Caller("unknown"),
                outcome="denied",
                code="missing_token" if not presented else "bad_token",
                **{"gaik.http.method": request.method},
            )
            return JSONResponse({"detail": "Missing or invalid service token."}, status_code=401)

        return await call_next(request)
