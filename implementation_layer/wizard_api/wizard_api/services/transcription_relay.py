"""How a test run reaches the organisation's own transcription server.

A run never gets the server's address or key: its code is written by the agent.
It gets an address of this api and a ticket for one run and one server, and the
api passes the recording on (``routers/transcription``). So the network policy
of the runs stays as it is, and only the api needs a way to an internal server.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import re
import secrets
import threading
import time
from collections import OrderedDict

import yaml

from wizard_api import data_crypto
from wizard_api.services.transcription import TranscriptionError

#: Longer than a run may take (sandbox-job.yaml, 600 s) with its start.
TICKET_SECONDS = 1200
#: A run transcribes a few recordings; past this its ticket is of no more use.
MAX_CALLS_PER_RUN = 50
#: Recordings one run may have on their way at once: each is on this api's disk.
MAX_AT_ONCE_PER_RUN = 2


# --- a run's ticket ----------------------------------------------------------------

#: Signs tickets where the api has no data key; no server can be stored there.
_LOCAL_SECRET = secrets.token_bytes(32)
_calls: OrderedDict[str, int] = OrderedDict()
_sending: dict[str, int] = {}
_calls_lock = threading.Lock()


#: What the log of a run says beside its own lines: the ``service``, and why a recording
#: ``failed``. ``reason`` is that of the last recording, empty when it was transcribed.
_notes: OrderedDict[str, dict[str, str]] = OrderedDict()


def note(run_id: str, **said: str) -> None:
    with _calls_lock:
        _notes[run_id] = {**_notes.pop(run_id, {}), **said}
        while len(_notes) > 1000:
            _notes.popitem(last=False)


def notes(run_id: str) -> dict[str, str]:
    with _calls_lock:
        return dict(_notes.get(run_id, {}))


def _sign(body: str) -> str:
    # The data key, which every server's own key needs too: never a value that
    # someone typed, as the service token may be.
    keys = data_crypto.data_keys()
    secret = keys.keys[keys.current] if keys else _LOCAL_SECRET
    return hmac.new(secret, b"transcription-ticket:" + body.encode(), hashlib.sha256).hexdigest()


def ticket(run_id: str, server_ref: str, now: float | None = None) -> str:
    """What a run shows this api: it opens one server, for one run, for a while."""
    until = int((time.time() if now is None else now) + TICKET_SECONDS)
    body = base64.urlsafe_b64encode(json.dumps([run_id, server_ref, until]).encode()).decode()
    return f"{body}.{_sign(body)}"


def read_ticket(value: str) -> tuple[str, str] | None:
    """(run id, ``Server.ref``), or None for a ticket that is not ours or too old."""
    body, _, signature = value.partition(".")
    if not signature.isascii() or not body.isascii():
        return None
    if not hmac.compare_digest(signature, _sign(body)):
        return None
    try:
        run_id, server_ref, until = json.loads(base64.urlsafe_b64decode(body))
    except (binascii.Error, ValueError, TypeError):
        return None
    return (run_id, server_ref) if time.time() < until else None


def start_call(run_id: str) -> bool:
    """Count one recording of a run; False when it has sent its share.

    After True the caller says when the recording is done (``end_call``).
    """
    with _calls_lock:
        count = _calls.pop(run_id, 0)
        _calls[run_id] = count + 1
        while len(_calls) > 1000:
            _calls.popitem(last=False)
        if count >= MAX_CALLS_PER_RUN or _sending.get(run_id, 0) >= MAX_AT_ONCE_PER_RUN:
            return False
        _sending[run_id] = _sending.get(run_id, 0) + 1
        return True


def end_call(run_id: str) -> None:
    with _calls_lock:
        left = _sending.pop(run_id, 1) - 1
        if left > 0:
            _sending[run_id] = left


#: As in the package's provider_config.py.
_AUDIO_MODEL = re.compile(r"transcribe|whisper", re.IGNORECASE)


def config_for_own_server(text: str, host: str) -> str:
    """The package's config.yaml for a run that transcribes on an own server.

    ``host`` is this api's, which the run sends the recording to. It is listed
    as a local endpoint, which a package that allows no external model asks for.
    """
    settings = yaml.safe_load(text)
    if not isinstance(settings, dict):
        raise TranscriptionError("transcription_package", "the package's settings are not readable")
    stages = settings.get("stages")
    if isinstance(stages, dict) and isinstance(stages.get("transcription"), dict):
        stage = stages["transcription"]
        # An audio model named in `model` is not the chat model that corrects the
        # text: the package moves it only while it names no transcription model.
        model = stage.get("model")
        if (
            not stage.get("transcription_model")
            and isinstance(model, str)
            and _AUDIO_MODEL.search(model)
        ):
            del stage["model"]
        stage["transcription_model"] = "whisper_local"
    # Beside the stage too: a package can read the model from here.
    models = settings.get("models")
    models = models if isinstance(models, dict) else {}
    settings["models"] = {**models, "transcription": "whisper_local"}
    governance = settings.get("governance")
    governance = governance if isinstance(governance, dict) else {}
    listed = governance.get("local_endpoints")
    # Names only: the agent wrote the file, and anything else in it is not one.
    local = [h for h in (listed if isinstance(listed, list) else [])[:50] if isinstance(h, str)]
    settings["governance"] = {**governance, "local_endpoints": [*local, host]}
    return yaml.safe_dump(settings, sort_keys=False, allow_unicode=True)
