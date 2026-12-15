"""The sandbox gate: the one container of the api pod that holds the cluster token.

The api needs the cluster for one thing, its sandbox runs. RBAC can say "may create
Jobs" but not which Job, so the right to start a run is wider than a run. The token
is therefore mounted in this sidecar alone, and the api asks it for runs over the
pod's loopback address.

What it takes is a run, not a Job: a session, a kind, a case, a user. It renders the
Job itself from the reviewed manifest with ``SandboxRunner``, so a caller cannot
choose the image, the mounts or the environment of what runs. The ids it is given
are checked before they reach the manifest's text, and it reads and removes only
this stack's own runs. It answers only a caller with the service token, which the
agent container of the same pod does not have.

``SandboxRunner`` goes through here when ``WIZARD_SANDBOX_GATE_URL`` is set, and
talks to the cluster itself when it is not, as in local development.

Run as ``uvicorn wizard_api.sandbox_gate:app --host 127.0.0.1 --port 8101``.
"""

from __future__ import annotations

import hmac
import uuid
from collections.abc import Iterator
from dataclasses import asdict
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from wizard_api.config import get_service_token
from wizard_api.services import sandbox_runner

#: ``sandbox_runner.new_run_id``, with the preflight's ending, and the shorter tails
#: of runs started before it was random (``telemetry._RUN_ID``).
RunId = Annotated[str, Field(pattern=r"^\d{14}-[a-z0-9]{1,8}(-chk)?$")]


class _OwnRunner(sandbox_runner.SandboxRunner):
    """The runner with the cluster token: this stack's runs only."""

    def __init__(self) -> None:
        super().__init__(gate_url="")  # the end of the line: never ask a gate again

    def _read_job(self, run_id: str) -> Any:
        job = super()._read_job(run_id)
        labels = getattr(getattr(job, "metadata", None), "labels", None) or {}
        if labels.get(sandbox_runner.INSTANCE_LABEL) != sandbox_runner.instance_name():
            raise sandbox_runner.RunNotFoundError(run_id)
        return job

    def log_relay_notes(self, run_id: str) -> None:
        """Left to the api, which asks for the notes and has them in its own log."""


def _require_token(
    presented: Annotated[str | None, Header(alias=sandbox_runner.GATE_TOKEN_HEADER)] = None,
) -> None:
    """Refuse everything unless the service token is set here and presented.

    Unlike the api, there is no "auth off" mode: the pod's other containers share
    this loopback address.
    """
    expected = get_service_token()
    if (
        not expected
        or not presented
        or not hmac.compare_digest(presented.encode(), expected.encode())
    ):
        raise HTTPException(status_code=401, detail="not authorised")


app = FastAPI(
    title="wizard-api sandbox gate",
    dependencies=[Depends(_require_token)],
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


def _answer(status: int):
    async def handler(_: Request, exc: Exception) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=status)

    return handler


for _error, _status in sandbox_runner.GATE_STATUS.items():
    app.add_exception_handler(_error, _answer(_status))


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateRun(_Body):
    session_id: uuid.UUID
    run_id: RunId | None = None
    kind: Literal["check"] | None = None
    case_id: uuid.UUID | None = None
    user_id: str | None = None
    version: str | None = None
    monitored: bool = False
    blueprint_version: str | None = None


class StartCheck(_Body):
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
    fields = body.model_dump(exclude={"session_id", "case_id"})
    return {
        "result": _OwnRunner().create_run(
            str(body.session_id), case_id=_text(body.case_id), **fields
        )
    }


@app.post("/start_check")
def start_check(body: StartCheck) -> Any:
    return {
        "result": _OwnRunner().start_check(str(body.session_id), body.version, user_id=body.user_id)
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
    runner.status(body.run_id)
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
        if first is not None:
            yield f"{first}\n".encode()
        for line in lines:
            yield f"{line}\n".encode()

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
