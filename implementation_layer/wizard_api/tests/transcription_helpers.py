"""What the tests of transcription share: a server, a package and a session."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
import yaml
from wizard_api import config, data_crypto
from wizard_api.models import WizardSession
from wizard_api.services import sandbox_runner, transcription

OWNER = "o_" + "a" * 32
OTHER = "o_" + "b" * 32
ADMIN = {"X-Wizard-User-Id": OWNER, "X-Wizard-User-Admin": "1"}
USER = {"X-Wizard-User-Id": OWNER}
KEY = "whisper-key-1"

RUN_POC = """
from gaik.software_components.transcriber import Transcriber
from provider_config import get_stage_config, local_transcriber_options
audio = get_stage_config(config, "transcription")
Transcriber(audio, **local_transcriber_options(config, audio))
"""


@pytest.fixture
def data_key(monkeypatch):
    monkeypatch.setenv("WIZARD_DATA_KEYS", f"k1:{data_crypto.new_key()}")
    config.forget_consumed_secret("WIZARD_DATA_KEYS")
    yield
    config.forget_consumed_secret("WIZARD_DATA_KEYS")


@pytest.fixture
def whisper(monkeypatch):
    """A self-hosted Whisper server that keeps what it was sent."""
    seen = []

    class Handler(BaseHTTPRequestHandler):
        status = 200
        answer = {"text": "hei", "segments": []}

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            seen.append((self.path, self.headers["key"], self.headers["Content-Type"], body))
            status = Handler.status if self.headers["key"] == KEY else 401
            data = json.dumps(Handler.answer).encode()
            self.send_response(status)
            if status == 302:
                self.send_header("Location", "/elsewhere")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv(transcription.HOSTS_ENV, "127.0.0.1")
    server.seen, server.handler = seen, Handler
    server.address = f"http://127.0.0.1:{server.server_port}"
    yield server
    server.shutdown()
    server.server_close()


def package(tmp_path, *, code=RUN_POC, model="gpt-4o-transcribe", governance=None):
    poc = tmp_path / "poc"
    poc.mkdir(parents=True, exist_ok=True)
    (poc / "run_poc.py").write_text(code, encoding="utf-8")
    settings = {
        "language": "fi",
        "stages": {"transcription": {"provider": "azure", "transcription_model": model}},
        "governance": governance or {},
    }
    (poc / "config.yaml").write_text(yaml.safe_dump(settings), encoding="utf-8")
    return poc


def new_session(db_session, tmp_path, **kwargs):
    package(tmp_path, **kwargs)
    session = WizardSession(user_id=OWNER, output_dir=str(tmp_path), session_metadata={})
    db_session.add(session)
    db_session.commit()
    return session.id


def add(client, address="https://whisper.example.org", **change):
    body = {"name": "Own Whisper", "address": address, "languages": ["fi"], "processed": "own"}
    return client.post(
        "/admin/transcription/servers", json={**body, "key": KEY, **change}, headers=ADMIN
    )


@pytest.fixture
def runs(monkeypatch):
    """Runs that are asked for, without a cluster."""
    asked = []

    class Runner:
        def create_run(self, session_id, *, run_id=None, transcription_server=None, **_):
            asked.append(transcription_server)
            return run_id or f"run-{len(asked)}"

    monkeypatch.setattr(sandbox_runner, "SandboxRunner", Runner)
    return asked


def ready(db_session, tmp_path, recording="call.wav"):
    poc = package(tmp_path)
    (poc / "requirements.txt").write_text("gaik\n")
    (poc / "README.md").write_text("# PoC\n")
    (poc / "sample_input").mkdir()
    (poc / "sample_input" / recording).write_bytes(b"x")
    gates = {"gate_1": "approved", "gate_2": "approved"}
    session = WizardSession(
        user_id=OWNER, output_dir=str(tmp_path), session_metadata={}, gate_statuses=gates
    )
    db_session.add(session)
    db_session.commit()
    return session.id
