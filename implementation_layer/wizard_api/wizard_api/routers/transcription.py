"""The way from a test run to the organisation's own transcription server.

A run holds no service token and no server's key. It shows a ticket
(``services/transcription_relay``) in the ``key`` header, where gaik's transcriber puts
the key of a self-hosted server; the ticket alone names the run and the server.
The recording is passed on and not kept.
"""

from __future__ import annotations

import asyncio
import logging
import tempfile
import threading
import time

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response

from wizard_api import data_crypto, db
from wizard_api.services import poc_service, transcription, transcription_relay

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/transcription", tags=["transcription"])

#: One input file and the form around it.
MAX_BODY_BYTES = poc_service.MAX_INPUT_BYTES + 1024 * 1024
_BUSY = "The transcription service is busy. Try again in a moment."
#: Recordings on their way at once: each holds a worker thread while it is transcribed.
MAX_AT_ONCE = 4
_places = threading.BoundedSemaphore(MAX_AT_ONCE)

#: Recordings being received at once, and how long one may take: each is on the disk.
MAX_UPLOADS = 8
UPLOAD_TIMEOUT_S = 120
_uploads = threading.BoundedSemaphore(MAX_UPLOADS)

#: How long a recording waits for a free place: gaik's client does not try again.
#: Less than a run may take, so that the run can still say why it failed.
WAIT_S = 300

#: What the run's log says, in our words.
_MESSAGES = {
    "unreachable": "The transcription service did not answer. Ask your administrator.",
    "not_listed": "The transcription service's address is not allowed. Ask your administrator.",
    "refused": "The transcription service did not accept its key. Ask your administrator.",
    "failed": "The transcription service could not transcribe the recording.",
    "answer": "The transcription service gave an answer that could not be read.",
}


class _Refusal(JSONResponse):
    message = ""


def _no(status: int, code: str, message: str) -> _Refusal:
    refusal = _Refusal({"detail": {"error": code, "message": message}}, status_code=status)
    refusal.message = message
    return refusal


async def _place(places: threading.BoundedSemaphore, sender: Request | None = None) -> bool:
    """Take a place, waiting for one a while. False when none came or ``sender`` has gone.

    ``sender`` only once its body is read: asking whether it is there takes from the body.
    """
    until = time.monotonic() + WAIT_S
    while not places.acquire(blocking=False):
        if time.monotonic() >= until or (sender and await sender.is_disconnected()):
            return False
        await asyncio.sleep(0.2)
    return True


@router.get("/health")
def health() -> dict[str, str]:
    """gaik asks this before it sends a recording."""
    return {"status": "ok"}


def _server(server_id: str) -> transcription.Server | None:
    with db.SessionLocal() as session:
        return transcription.server_with_key(session, server_id)


@router.post("/transcribe")
async def transcribe(request: Request) -> Response:
    known = transcription_relay.read_ticket(request.headers.get("key", ""))
    if known is None:
        logger.warning("a transcription request came without a run's ticket")
        return _no(401, "ticket", "This run may not use the transcription service.")
    run_id, server_ref = known
    if not transcription_relay.start_call(run_id):
        refusal = _no(429, "too_many", "This run has sent too many recordings.")
        transcription_relay.note(run_id, failed=refusal.message, reason=refusal.message)
        return refusal
    try:
        answer = await _pass_on(request, run_id, server_ref)
        if isinstance(answer, _Refusal):
            # gaik's client keeps the status only, so the run's own log cannot say why.
            transcription_relay.note(run_id, failed=answer.message, reason=answer.message)
        else:
            transcription_relay.note(run_id, reason="")
        return answer
    finally:
        transcription_relay.end_call(run_id)


async def _pass_on(request: Request, run_id: str, server_ref: str) -> Response:
    server_id = server_ref.partition("-")[0]
    try:
        server = await run_in_threadpool(_server, server_id)
    except data_crypto.DataKeyError:
        logger.error("the key of transcription server %s cannot be opened", server_id)
        return _no(502, "refused", _MESSAGES["refused"])
    if server is None or server.ref != server_ref:
        # Also one that has moved since the run began: the user chose the one before.
        return _no(409, "gone", "The transcription service has been removed or changed.")
    with tempfile.TemporaryFile() as body:
        if not await _place(_uploads):
            return _no(503, "busy", _BUSY)
        try:
            async with asyncio.timeout(UPLOAD_TIMEOUT_S):
                size = 0
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > MAX_BODY_BYTES:
                        return _no(413, "too_large", "The recording is too large.")
                    await run_in_threadpool(body.write, chunk)
        except TimeoutError:
            return _no(408, "too_slow", "The recording did not arrive in time.")
        finally:
            _uploads.release()
        body.seek(0)
        # Only now: a run that sends slowly keeps no other run waiting.
        if not await _place(_places, request):
            return _no(503, "busy", _BUSY)
        try:
            answer = await run_in_threadpool(
                transcription.transcribe, server, body, request.headers.get("content-type", "")
            )
        except transcription.ServerError as exc:
            logger.warning("run %s: transcription server %s: %s", run_id, server_id, exc.code)
            return _no(502, exc.code, _MESSAGES[exc.code])
        finally:
            _places.release()
    return Response(answer, media_type="application/json")
