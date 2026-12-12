"""A chat message reaches the model as text: no "@<path>" file mention, no "/command".

The CLI reads "@<path>" in a prompt as a file and puts its content (or a folder's
listing) into the model request itself. That is not a tool call, so the PreToolUse
hook in ``agent_tool_guard`` is never asked. ``agent_service`` turns it off twice:
``verbatim_prompts`` in the options and ``CLAUDE_CODE_DISABLE_FILE_MENTIONS`` in
the agent's environment.

The last tests run the CLI that ``claude-agent-sdk`` bundles against a local
stand-in for the model API, with a marker file outside the session, and read what
the CLI sent. A control run without the two settings must carry the marker: if it
stops doing so, the CLI changed and the check no longer shows anything. No model
is called and no key is needed.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import shutil
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import claude_agent_sdk
import pytest
from claude_agent_sdk import ClaudeSDKClient
from wizard_api.services import agent_service, agent_tool_guard

SWITCH = "CLAUDE_CODE_DISABLE_FILE_MENTIONS"


@pytest.fixture()
def dirs(tmp_path):
    wizard = tmp_path / "solution_wizard"
    (wizard / "scripts").mkdir(parents=True)
    (wizard / "SKILL.md").write_text("")
    session = tmp_path / "sessions" / "alice" / "s1"
    session.mkdir(parents=True)
    return wizard, session


def _options(wizard: Path, session: Path):
    return agent_service._build_options(
        wizard, session, guard=agent_tool_guard.ToolGuard(wizard, session)
    )


def test_the_options_send_every_message_as_written(dirs) -> None:
    options = _options(*dirs)
    assert options.verbatim_prompts is True


def test_the_environment_cannot_turn_file_mentions_back_on(monkeypatch) -> None:
    monkeypatch.setenv(SWITCH, "0")
    assert agent_service._agent_env()[SWITCH] == "1"
    monkeypatch.delenv(SWITCH)
    assert agent_service._agent_env()[SWITCH] == "1"


# --- the bundled CLI against a stand-in model API -----------------------------


def _bundled_cli() -> Path | None:
    found = Path(claude_agent_sdk.__file__).parent / "_bundled" / "claude"
    return found if found.is_file() else None


def _sse(event: str, data: dict) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n".encode()


class _StandIn(BaseHTTPRequestHandler):
    """Answers every request with one short reply and keeps what it was sent."""

    bodies: list[str]

    def log_message(self, *args) -> None:  # quiet
        pass

    def _reply(self) -> None:
        size = int(self.headers.get("content-length") or 0)
        body = self.rfile.read(size).decode("utf-8", "replace") if size else ""
        self.server.bodies.append(body)  # type: ignore[attr-defined]
        if self.path.startswith("/v1/messages") and '"stream":true' in body.replace(" ", ""):
            message = {
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "stand-in",
                "content": [],
                "stop_reason": None,
                "usage": {"input_tokens": 1, "output_tokens": 0},
            }
            chunks = [
                _sse("message_start", {"type": "message_start", "message": message}),
                _sse(
                    "content_block_start",
                    {
                        "type": "content_block_start",
                        "index": 0,
                        "content_block": {"type": "text", "text": ""},
                    },
                ),
                _sse(
                    "content_block_delta",
                    {
                        "type": "content_block_delta",
                        "index": 0,
                        "delta": {"type": "text_delta", "text": "ok"},
                    },
                ),
                _sse("content_block_stop", {"type": "content_block_stop", "index": 0}),
                _sse(
                    "message_delta",
                    {
                        "type": "message_delta",
                        "delta": {"stop_reason": "end_turn"},
                        "usage": {"output_tokens": 1},
                    },
                ),
                _sse("message_stop", {"type": "message_stop"}),
            ]
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.end_headers()
            for chunk in chunks:
                self.wfile.write(chunk)
            return
        payload = {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": "stand-in",
            "content": [{"type": "text", "text": "ok"}],
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 1, "output_tokens": 1},
            "input_tokens": 1,
        }
        data = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    # The names http.server calls.
    do_POST = _reply  # noqa: N815
    do_GET = _reply  # noqa: N815


@pytest.fixture()
def stand_in():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _StandIn)
    server.bodies = []  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()


@pytest.fixture()
def marked(tmp_path, dirs, stand_in, monkeypatch):
    """A marker file outside the session, and the CLI pointed at the stand-in."""
    cli = _bundled_cli()
    if cli is None or shutil.which("node") is None and not cli.stat().st_mode & 0o111:
        pytest.skip("the SDK's bundled CLI is not runnable here")
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    marker = outside / "marker.txt"
    marker.write_text("MARKER-7f3a9c-not-for-the-model\n")
    for name in (*agent_service.REQUIRED_FOUNDRY_VARS, "ANTHROPIC_AUTH_TOKEN", SWITCH):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ANTHROPIC_BASE_URL", f"http://127.0.0.1:{stand_in.server_address[1]}")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-stand-in")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "cli-state"))
    return marker


async def _ask(options, text: str) -> None:
    async with ClaudeSDKClient(options=options) as client:
        await client.query(text)
        async for _ in client.receive_response():
            pass


def _sent(stand_in) -> str:
    return "\n".join(stand_in.bodies)


def test_a_file_mention_in_a_message_does_not_reach_the_model(dirs, marked, stand_in) -> None:
    options = dataclasses.replace(_options(*dirs), cli_path=str(_bundled_cli()), max_turns=1)
    asyncio.run(asyncio.wait_for(_ask(options, f"please look at @{marked}"), 120))

    sent = _sent(stand_in)
    assert "please look at" in sent, "the stand-in saw no model request"
    assert "MARKER-7f3a9c" not in sent


def test_without_the_settings_the_cli_reads_the_mention(dirs, marked, stand_in) -> None:
    """The control: shows that the check above can fail."""
    options = _options(*dirs)
    env = {k: v for k, v in options.env.items() if k != SWITCH}
    options = dataclasses.replace(
        options, cli_path=str(_bundled_cli()), max_turns=1, verbatim_prompts=False, env=env
    )
    asyncio.run(asyncio.wait_for(_ask(options, f"please look at @{marked}"), 120))

    assert "MARKER-7f3a9c" in _sent(stand_in), (
        "the bundled CLI no longer expands @-mentions: the test above shows nothing now"
    )
