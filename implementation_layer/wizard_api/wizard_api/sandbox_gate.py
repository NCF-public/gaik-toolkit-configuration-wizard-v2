"""The sandbox gate: the one container of the api pod that holds the cluster token.

The api needs the cluster for one thing, its sandbox runs. RBAC can say "may create
Jobs" but not which Job, so the right to start a run is wider than a run. The token
is therefore mounted in this sidecar alone, and the api asks it for runs over a
Unix socket in a volume that only these two containers mount. A port would not keep
the agent container apart, which shares the pod's network.

What it takes is a run, not a Job: a session, a kind, a case, a user. It renders the
Job itself from the reviewed manifest with ``SandboxRunner``, so a caller cannot
choose the image, the mounts or the environment of what runs. The ids it is given
are checked before they reach the manifest's text, and it reads and removes only
this stack's own runs. It answers only a caller with the service token, which the
agent container of the same pod does not have.

``SandboxRunner`` goes through here when ``WIZARD_SANDBOX_GATE_SOCKET`` is set, and
talks to the cluster itself when it is not, as in local development.

Run as ``uvicorn wizard_api.sandbox_gate:app --uds /run/sandbox-gate/gate.sock``.
"""

from __future__ import annotations

import hmac
import logging
import uuid
from collections.abc import Iterator
from dataclasses import asdict
from typing import Annotated, Any, Literal

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.datastructures import Headers

from wizard_api import telemetry
from wizard_api.config import get_service_token
from wizard_api.services import sandbox_runner

logger = logging.getLogger(__name__)

#: ``sandbox_runner.new_run_id``, with the preflight's ending, and the shorter tails
#: of runs started before it was random (``telemetry._RUN_ID``).
RunId = Annotated[str, Field(pattern=r"^[0-9]{14}-[a-z0-9]{1,8}(-chk)?$")]


class _OwnRunner(sandbox_runner.SandboxRunner):
    """The runner with the cluster token: this stack's runs only."""

    def __init__(self, give_up_at: float | None = None) -> None:
        # The end of the line: never ask a gate again.
        super().__init__(gate_socket="", give_up_at=give_up_at)

    def _read_job(self, run_id: str, **options: Any) -> Any:
        job = super()._read_job(run_id, **options)
        labels = getattr(getattr(job, "metadata", None), "labels", None) or {}
        if labels.get(sandbox_runner.INSTANCE_LABEL) != sandbox_runner.instance_name():
            raise sandbox_runner.RunNotFoundError(run_id)
        return job

    def log_relay_notes(self, run_id: str) -> None:
        """Left to the api, which asks for the notes and has them in its own log."""


class _RequireToken:
    """Refuse everything unless the service token is set here and presented.

    Unlike the api, there is no "auth off" mode. In front of the routes, so that a
    request without the token is refused before its body is read.
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        expected = get_service_token()
        presented = Headers(scope=scope).get(sandbox_runner.GATE_TOKEN_HEADER)
        if expected and presented and hmac.compare_digest(presented.encode(), expected.encode()):
            await self.app(scope, receive, send)
            return
        logger.warning("rejected a request without the service token path=%s", scope["path"])
        await JSONResponse({"detail": "not authorised"}, status_code=401)(scope, receive, send)


telemetry.configure_logging()
app = FastAPI(title="wizard-api sandbox gate", docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(_RequireToken)


def _answer(status: int):
    async def handler(_: Request, exc: Exception) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=status)

    return handler


for _error, _status in sandbox_runner.GATE_STATUS.items():
    app.add_exception_handler(_error, _answer(_status))


@app.exception_handler(Exception)
async def _cluster_error(_: Request, exc: Exception) -> JSONResponse:
    """Say which error it was, not its text: that may hold the cluster's own answer."""
    status = getattr(exc, "status", None)
    name = type(exc).__name__
    return JSONResponse({"detail": f"{name} {status}" if status else name}, status_code=500)


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _MakesARun(_Body):
    """With what the api believes a run gets (``SandboxRunner._asked_by``)."""

    expects_image: str | None = None
    expects_secret: str
    give_up_at: float

    def runner(self) -> _OwnRunner:
        runner = _OwnRunner(self.give_up_at)
        for name, theirs, ours in (
            ("WIZARD_POC_RUNNER_IMAGE", self.expects_image, runner.image),
            ("WIZARD_POC_RUNNER_SECRET", self.expects_secret, sandbox_runner.runner_secret()),
        ):
            if theirs != ours:
                raise sandbox_runner.SandboxNotConfiguredError(
                    f"{name} differs between the api and the sandbox gate; set it in both"
                )
        return runner


class CreateRun(_MakesARun):
    session_id: uuid.UUID
    run_id: RunId | None = None
    kind: Literal["check"] | None = None
    case_id: uuid.UUID | None = None
    user_id: str | None = None
    version: str | None = None
    monitored: bool = False
    blueprint_version: str | None = None


class StartCheck(_MakesARun):
    session_id: uuid.UUID
    version: str
    user_id: str | None = None


class OneRun(_Body):
    run_id: RunId


class RunStatusOf(OneRun):
    session_id: uuid.UUID | None = None


class OneSession(_Body):
    session_id: uuid.UUID


def _text(value: uuid.UUID | None) -> str | None:
    return None if value is None else str(value)


@app.post("/create_run")
def create_run(body: CreateRun) -> Any:
    if body.kind and body.case_id:
        raise ValueError("a preflight is not of a case")
    fields = body.model_dump(
        include={"run_id", "kind", "user_id", "version", "monitored", "blueprint_version"}
    )
    run_id = body.runner().create_run(str(body.session_id), case_id=_text(body.case_id), **fields)
    return {"result": run_id}


@app.post("/start_check")
def start_check(body: StartCheck) -> Any:
    return {
        "result": body.runner().start_check(
            str(body.session_id), body.version, user_id=body.user_id
        )
    }


@app.post("/active_jobs")
def active_jobs(_: _Body) -> Any:
    return {"result": _OwnRunner().active_jobs()}


@app.post("/status")
def status(body: RunStatusOf) -> Any:
    found = _OwnRunner().status(body.run_id, session_id=_text(body.session_id))
    return {"result": asdict(found)}


@app.post("/run_kind")
def run_kind(body: OneRun) -> Any:
    return {"result": _OwnRunner().run_kind(body.run_id)}


@app.post("/check_version")
def check_version(body: OneRun) -> Any:
    return {"result": _OwnRunner().check_version(body.run_id)}


@app.post("/relay_notes")
def relay_notes(body: OneRun) -> Any:
    runner = _OwnRunner()
    runner._load_clients()
    # The ownership check, bounded as the reads after it: settling a case waits on this.
    runner._read_job(body.run_id, _request_timeout=sandbox_runner.RELAY_NOTES_TIMEOUT_S)
    return {"result": runner.relay_notes(body.run_id)}


@app.post("/read_log")
def read_log(body: OneRun) -> Any:
    runner = _OwnRunner()
    runner.status(body.run_id)
    return {"result": runner.read_log(body.run_id)}


@app.post("/stream_logs")
def stream_logs(body: OneRun) -> StreamingResponse:
    runner = _OwnRunner()
    runner.status(body.run_id)
    lines = runner.stream_logs(body.run_id)
    # The first line is read here, so that a run that never started answers with
    # its error and not with a 200 whose body breaks off.
    first = next(lines, None)

    def text() -> Iterator[bytes]:
        try:
            if first is not None:
                yield f"{first}\n".encode()
            for line in lines:
                yield f"{line}\n".encode()
        finally:
            lines.close()  # the cluster's stream, when the reader left

    return StreamingResponse(text(), media_type="text/plain; charset=utf-8")


@app.post("/session_run_ids")
def session_run_ids(body: OneSession) -> Any:
    return {"result": _OwnRunner().session_run_ids(str(body.session_id))}


@app.post("/delete_session_runs")
def delete_session_runs(body: OneSession) -> Any:
    return {"result": _OwnRunner().delete_session_runs(str(body.session_id))}


@app.post("/delete_run")
def delete_run(body: OneRun) -> Any:
    runner = _OwnRunner()
    runner.status(body.run_id)
    return {"result": runner.delete_run(body.run_id)}
