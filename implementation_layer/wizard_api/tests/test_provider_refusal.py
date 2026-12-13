"""A model call the provider's safeguard declines (``stop_reason`` "refusal").

The user is told what happened in words of its own, not "try again"; nothing of
the turn is kept, and the agent is ended and its CLI conversation forgotten, so
the next message starts from the stored transcript without the declined one
instead of being declined again.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from helpers import requires_postgres
from test_agent_budget_and_fallback import SID, _result, _text, _turn, needs_sdk
from wizard_api import ops_metrics
from wizard_api.services import agent_service

CLI_WORDS = "API Error: the request appears to violate the Usage Policy."


def _declined(text: str = CLI_WORDS):
    from claude_agent_sdk import AssistantMessage, TextBlock

    return AssistantMessage(content=[TextBlock(text=text)], model="m", stop_reason="refusal")


def _declined_result():
    result = _result("success", is_error=True)
    result.stop_reason = "refusal"
    return result


@pytest.fixture()
def errors(monkeypatch):
    kinds: list[str] = []

    class _Counter:
        def add(self, amount, attributes=None):
            kinds.append((attributes or {}).get("kind"))

    monkeypatch.setattr(ops_metrics, "agent_errors", _Counter())
    return kinds


@needs_sdk
def test_a_declined_turn_ends_with_its_own_frame_and_keeps_nothing(monkeypatch, errors) -> None:
    messages = [_text("Here is the start of "), _declined(), _declined_result()]

    client, agent, payloads, parts = _turn(monkeypatch, messages)

    assert payloads[-1] == agent_service.PROVIDER_REFUSED_FRAME
    assert payloads[-1]["code"] == "provider_refused"
    assert "try again" not in payloads[-1]["message"].lower()
    # What streamed before the refusal is taken back, and the CLI's words never show.
    assert {"narration_end": True} in payloads
    assert not any(CLI_WORDS in json.dumps(p) for p in payloads)
    assert parts == []
    assert client.queries == ["Q1"]  # no "Please continue." nudge
    assert errors == ["provider_refused"]


@needs_sdk
def test_the_declined_agent_is_ended_so_the_next_message_starts_without_it(
    monkeypatch, errors
) -> None:
    client, agent, _, _ = _turn(monkeypatch, [_declined(), _declined_result()])

    assert agent["provider_refused"] is True
    assert client.disconnected
    assert "sid" not in agent_service.AGENT_SESSIONS


@needs_sdk
def test_a_refusal_named_only_on_the_result_is_one_too(monkeypatch, errors) -> None:
    _, _, payloads, parts = _turn(monkeypatch, [_declined_result()])

    assert payloads == [agent_service.PROVIDER_REFUSED_FRAME]
    assert parts == []


@needs_sdk
def test_any_other_failure_is_answered_as_before(monkeypatch, errors) -> None:
    client, agent, payloads, _ = _turn(monkeypatch, [_result("error_during_execution", True)])

    assert payloads[-1]["error"] is True
    assert "code" not in payloads[-1]
    assert not agent.get("provider_refused")
    assert not client.disconnected


def test_the_refusals_start_at_zero_for_alerting() -> None:
    assert {"kind": "provider_refused"} in ops_metrics._PRIMED["agent_errors"]


@requires_postgres
def test_a_refusal_after_a_resume_is_not_sent_again(client, monkeypatch) -> None:
    """A resumed agent whose first message is declined: the decline is not taken
    for a missing CLI session, so the message goes to the provider once."""
    streams: list[int] = []

    async def fake_get_or_create_session(session_id, output_dir, locale=None, **kwargs):
        return {"lock": asyncio.Lock(), "resumed": "sdk", "sdk_session_id": SID}

    async def fake_stream_turn_for(agent, message, parts):
        streams.append(1)
        agent["provider_refused"] = True
        yield agent_service.sse(agent_service.PROVIDER_REFUSED_FRAME)

    monkeypatch.setattr(agent_service, "get_or_create_session", fake_get_or_create_session)
    monkeypatch.setattr(agent_service, "stream_turn_for", fake_stream_turn_for)
    sid = client.post("/sessions", json={"user_id": "refused", "title": "R"}).json()["id"]

    res = client.post(f"/sessions/{sid}/chat", json={"message": "write an essay", "locale": "en"})

    assert res.status_code == 200
    assert '"provider_refused"' in res.text
    assert len(streams) == 1


@requires_postgres
def test_after_a_refusal_the_conversation_is_forgotten_and_the_message_not_stored(
    client, db_session, monkeypatch
) -> None:
    import uuid

    from wizard_api.models import WizardSession

    async def fake_get_or_create_session(session_id, output_dir, locale=None, **kwargs):
        return {"lock": asyncio.Lock(), "sdk_session_id": SID}

    async def fake_stream_turn_for(agent, message, parts):
        agent["provider_refused"] = True
        yield agent_service.sse(agent_service.PROVIDER_REFUSED_FRAME)

    monkeypatch.setattr(agent_service, "get_or_create_session", fake_get_or_create_session)
    monkeypatch.setattr(agent_service, "stream_turn_for", fake_stream_turn_for)
    sid = client.post("/sessions", json={"user_id": "refused", "title": "R"}).json()["id"]
    row = db_session.get(WizardSession, uuid.UUID(sid))
    row.session_metadata = {**row.session_metadata, "agent_sdk_session_id": SID}
    db_session.commit()

    res = client.post(f"/sessions/{sid}/chat", json={"message": "write an essay", "locale": "en"})

    assert res.status_code == 200
    assert '"provider_refused"' in res.text
    metadata = client.get(f"/sessions/{sid}").json()["metadata"]
    assert metadata.get("agent_sdk_session_id") is None
    assert not any(m.get("content") == "write an essay" for m in metadata.get("messages") or [])
