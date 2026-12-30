"""Summaries of the agent's reasoning, recorded for AIOps (services/agent_thinking.py).

Recorded only where the deployment switched it on beside the text and the session's
user answered the notice that names them; never in the reply, the transcript or the
stream the browser gets.
"""

import asyncio
import json
import re
from types import SimpleNamespace

import pytest
from helpers import requires_postgres
from test_telemetry import _all_values, _request_root, _result, spans  # noqa: F401
from wizard_api import config, telemetry
from wizard_api.routers import sessions
from wizard_api.services import agent_service, agent_thinking
from wizard_api.services.agent_thinking import TurnThinking
from wizard_api.services.agent_tool_guard import ToolGuard
from wizard_api.services.session_names import names_of, without_names

sdk = pytest.importorskip("claude_agent_sdk")

SUMMARIZED = {"type": "adaptive", "display": "summarized"}


@pytest.fixture
def recorded(monkeypatch):
    """Both switches that let the reasoning go to AIOps."""
    monkeypatch.setenv("WIZARD_AIOPS_RECORD_TEXT", "1")
    monkeypatch.setenv("WIZARD_AIOPS_RECORD_THINKING", "1")
    monkeypatch.delenv("MAX_THINKING_TOKENS", raising=False)


def _thought(*pieces: str, **marks) -> list[dict]:
    """The stream events of one thinking block, as Claude Code passes them on."""
    return [
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {"type": "thinking", "thinking": "", "signature": "", **marks},
        },
        *(
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "thinking_delta", "thinking": piece},
            }
            for piece in pieces
        ),
        {"type": "content_block_delta", "delta": {"type": "signature_delta", "signature": "x"}},
        {"type": "content_block_stop", "index": 0},
    ]


def _read(*events: dict) -> TurnThinking:
    thinking = TurnThinking()
    for event in events:
        thinking.read(event)
    return thinking


def _texts(thinking: TurnThinking) -> list[str]:
    return [text for text, *_ in thinking.cleaned()]


# --- reading ---------------------------------------------------------------------------


def test_each_thinking_block_is_one_summary_in_order():
    thinking = _read(*_thought("I look ", "at it."), *_thought("Then I answer."))

    assert _texts(thinking) == ["I look at it.", "Then I answer."]
    (_, cut, started, ended), (_, _, later, _) = thinking.cleaned()
    assert not cut and started <= ended <= later


def test_a_block_without_a_summary_is_left_out():
    # What a model sends that was not asked, or that gave no summary.
    assert _texts(_read(*_thought(""), *_thought(), *_thought(" \n"))) == []


def test_only_reasoning_is_read():
    thinking = _read(
        {"type": "message_start"},
        {"type": "content_block_start", "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "The reply."}},
        {"type": "content_block_stop"},
        {"type": "content_block_start", "content_block": {"type": "tool_use", "input": {}}},
        {
            "type": "content_block_delta",
            "delta": {"type": "input_json_delta", "partial_json": "{}"},
        },
        {"type": "content_block_stop"},
        # No block is open: nothing to add it to.
        {"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "x"}},
    )
    assert _texts(thinking) == []


@pytest.mark.parametrize(
    "event",
    [
        None,
        "text",
        {},
        {"type": "content_block_start"},
        {"type": "content_block_start", "content_block": "thinking"},
        {"type": "content_block_delta", "delta": None},
        {"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": 5}},
    ],
)
def test_an_event_of_another_shape_is_passed_over(event):
    assert _texts(_read(event, *_thought("Still here."))) == ["Still here."]


@pytest.mark.parametrize("then", [[], [{"type": "message_start"}], _thought("Again.")])
def test_a_block_cut_short_is_kept_without_its_end(then):
    # The user stopped the reply, or the agent died, in the middle of a number.
    thinking = _read(*_thought("I weigh it. " * 40 + "Call 040 123")[:2], *then)
    text, cut, *_ = thinking.cleaned()[0]
    assert text.startswith("I weigh it.") and "040" not in text
    assert cut and text.endswith(agent_thinking.CUT_MARKER)


def test_keys_and_contact_details_are_removed():
    key = "sk-ant-api03-" + "a1B2_c3D-" * 6
    thinking = _read(
        *_thought(f"The file has {key} and mat", "ti@example.com, 040 123 4567, 131052-308T.")
    )
    (text,) = _texts(thinking)
    for private in (key, "matti", "example.com", "123 4567", "131052"):
        assert private not in text


def test_a_long_summary_is_cut_and_says_so():
    limit = agent_thinking.SUMMARY_MAX_CHARS
    whole, long = _read(*_thought("a" * limit)), _read(*_thought(*["b" * 1000] * 40))

    assert whole.cleaned()[0][:2] == ("a" * limit, False)
    text, cut, *_ = long.cleaned()[0]
    assert cut and text.endswith(agent_thinking.CUT_MARKER)
    # Fits the span's own limit, so the marker is not cut off there.
    assert limit - 1_000 < len(text) <= telemetry.TEXT_MAX_CHARS
    assert not long.dropped


OWNER = "o_" + "3f" * 16
SESSION = "7f1c2a8e-0000-4000-8000-00000000000a"
OLD_OWNER = "o_" + "5e" * 16  # the folder keeps the name of the owner it was made for
FOLDER = f"/data/sessions/{OLD_OWNER}/{SESSION}"


@pytest.mark.parametrize(
    "written, sent",
    [
        (f"I write to {FOLDER}/poc/run.py now.", "I write to [session folder]/poc/run.py now."),
        (f"See {FOLDER}.", "See [session folder]."),
        (FOLDER.replace("/", "\\/"), "[session folder]"),
        # As Claude Code names a folder of its own after it.
        (FOLDER.replace("/", "-").replace("_", "-") + "/x", "-[session folder]/x"),
        (f"cd {OWNER} && ls {SESSION}", "cd [user id] && ls [session id]"),
        # Right after an escape, whose last character is a letter or a digit.
        (f'"id:\\n{SESSION}\\t{OWNER}\\n"', '"id:\\n[session id]\\t[user id]\\n"'),
        (f"\x1b[32m{SESSION}\x1b[0m", "\x1b[32m[session id]\x1b[0m"),
        (f"%2F{OWNER}%2F{SESSION}", "%2F[user id]%2F[session id]"),
        (f"ls /data/sessions/{OLD_OWNER}", "ls /data/sessions/[user id]"),
        # A key that holds one is still taken out whole.
        (f"Authorization: Bearer {SESSION}.c2VjcmV0c2VjcmV0", None),
        (f"api_key={SESSION}-s3cr3tvalue99", None),
        (SESSION.upper(), "[session id]"),
        (SESSION.replace("-", ""), "[session id]"),
        ("Other folders, /data/sessions/shared, stay.",) * 2,
    ],
)
def test_the_sessions_identifiers_are_not_sent(written, sent):
    session = SimpleNamespace(id=SESSION, user_id=OWNER, output_dir=FOLDER)
    thinking = TurnThinking(names=names_of(session))
    middle = len(written) // 2  # streamed in pieces, as a model's text comes
    for event in _thought(written[:middle], written[middle:]):
        thinking.read(event)
    (text,) = _texts(thinking)
    if sent is None:
        assert "c2VjcmV0" not in text and "s3cr3t" not in text and SESSION not in text
    else:
        assert text == sent


@pytest.mark.parametrize(
    "written, sent",
    [
        ("The user ann reads it.", "The user [user id] reads it."),
        ("name:\\nann, planning, Hanna", "name:\\n[user id], planning, Hanna"),
    ],
)
def test_a_short_user_id_is_taken_out_only_as_a_word(written, sent):
    session = SimpleNamespace(id=SESSION, user_id="ann", output_dir="")
    assert without_names(written, names_of(session)) == sent


def test_an_identifier_the_limit_cuts_in_two_is_not_sent():
    session = SimpleNamespace(id=SESSION, user_id=OWNER, output_dir=FOLDER)
    for before in range(agent_thinking.SUMMARY_MAX_CHARS - 80, 17_010, 7):
        thinking = TurnThinking(names=names_of(session))
        for event in _thought("a" * before + " " + FOLDER + " " + "z" * 2000):
            thinking.read(event)
        (text,) = _texts(thinking)
        assert OLD_OWNER[:8] not in text and SESSION[:8] not in text


@pytest.mark.parametrize("before", ["a" * 14_585 + "\\u00e4" * 400, None])
def test_a_contact_detail_cut_in_two_is_not_sent(before):
    if before:  # escapes, which cleaning makes shorter: the cut is not seen in the length
        thinking = _read(*_thought(before + " matti.virtanen@example.com" + "z" * 3000))
    else:  # the turn's limit comes in the middle of a number
        full = [e for _ in range(11) for e in _thought("b" * 17_000)]
        thinking = _read(*full, *_thought("c" * 12_990 + " call 040 123", " 4567 now"))
    text, cut, *_ = thinking.cleaned()[-1]
    assert cut and text.endswith(agent_thinking.CUT_MARKER)
    assert "matti" not in text and "040" not in text


def test_a_turn_has_a_limit_too():
    many = _read(*(e for n in range(350) for e in _thought(f"Thought {n}")))
    assert len(many.cleaned()) == agent_thinking.TURN_MAX_SUMMARIES and many.dropped

    much = _read(*(e for _ in range(40) for e in _thought("c" * 10_000)))
    assert sum(len(t) for t in _texts(much)) <= agent_thinking.TURN_MAX_CHARS + 20_000
    assert much.dropped


# --- asking for summaries --------------------------------------------------------------


def _options(tmp_path, monkeypatch, model: str, fallback: str | None = None, thinking=True):
    monkeypatch.setattr(agent_service, "model_run", lambda *_: model)
    monkeypatch.setattr(agent_service.config, "agent_fallback_model", lambda: fallback)
    return agent_service._build_options(
        tmp_path, tmp_path, guard=ToolGuard(tmp_path, tmp_path), thinking=thinking
    )


@pytest.mark.parametrize(
    "model",
    [
        "claude-sonnet-5-6",
        "claude-sonnet-5-5[1m]",
        "claude-opus-5-5",
        "claude-opus-5",
        "claude-haiku-5-5",
        "claude-fable-5-2",
        "eu.anthropic.claude-sonnet-5-5-v1:0",
    ],
)
def test_a_model_that_thinks_by_itself_is_asked_for_summaries(
    tmp_path, monkeypatch, recorded, model
):
    assert _options(tmp_path, monkeypatch, model).thinking == SUMMARIZED


@pytest.mark.parametrize(
    "model",
    [
        "claude-opus-4-8",
        "claude-sonnet-4-6",
        "claude-haiku-4-5-20251001",
        "claude-opus-4-20250514",
        "claude-3-5-haiku",
        "our-own-deployment",
    ],
)
def test_another_model_is_started_as_before(tmp_path, monkeypatch, recorded, model):
    # It would start to think, or refuse the request; nobody knows a deployment's own name.
    assert _options(tmp_path, monkeypatch, model).thinking is None


def test_the_fallback_model_has_to_take_the_option_too(tmp_path, monkeypatch, recorded):
    old = _options(tmp_path, monkeypatch, "claude-sonnet-5-6", "claude-haiku-4-5")
    new = _options(tmp_path, monkeypatch, "claude-sonnet-5-6", "claude-haiku-5-5")
    assert old.thinking is None
    assert new.thinking == SUMMARIZED


def test_the_operators_own_thinking_limit_stands(tmp_path, monkeypatch, recorded):
    monkeypatch.setenv("MAX_THINKING_TOKENS", "0")
    assert _options(tmp_path, monkeypatch, "claude-sonnet-5-6").thinking is None


@pytest.mark.parametrize("text,thinking", [("1", None), (None, "1"), ("0", "1"), ("1", "yes")])
def test_without_both_switches_no_summary_is_asked_for(tmp_path, monkeypatch, text, thinking):
    for name, value in (
        ("WIZARD_AIOPS_RECORD_TEXT", text),
        ("WIZARD_AIOPS_RECORD_THINKING", thinking),
    ):
        monkeypatch.delenv(name, raising=False)
        if value is not None:
            monkeypatch.setenv(name, value)
    assert _options(tmp_path, monkeypatch, "claude-sonnet-5-6").thinking is None
    assert not telemetry.thinking_recorded("stored", 5)


def test_a_session_that_records_none_is_not_asked_for_any(tmp_path, monkeypatch, recorded):
    # Claude Code would keep them in its conversation file on the volume.
    assert _options(tmp_path, monkeypatch, "claude-sonnet-5-6", thinking=False).thinking is None


def test_the_cli_is_told_to_summarize(tmp_path, monkeypatch, recorded):
    """The installed SDK turns the option into the CLI's own flags."""
    from claude_agent_sdk._internal.transport.subprocess_cli import SubprocessCLITransport

    options = _options(tmp_path, monkeypatch, "claude-sonnet-5-6")
    options.cli_path = "/bin/echo"
    command = SubprocessCLITransport(prompt="x", options=options)._build_command()
    assert "--thinking=adaptive" in command
    assert "--thinking-display=summarized" in command


# --- a turn of the agent ---------------------------------------------------------------


def _event(event: dict):
    return sdk.types.StreamEvent(uuid="u", session_id="s", event=event)


def _text(text: str) -> list:
    delta = {"type": "content_block_delta", "delta": {"type": "text_delta", "text": text}}
    return [
        _event({"type": "message_start"}),
        _event(delta),
        sdk.AssistantMessage(content=[sdk.TextBlock(text=text)], model="m"),
    ]


def _end(**given):
    values = {
        "subtype": "success",
        "duration_ms": 1,
        "duration_api_ms": 1,
        "is_error": False,
        "num_turns": 1,
        "session_id": "s",
        **given,
    }
    return sdk.ResultMessage(**values)


class _Client:
    def __init__(self, *answers):
        self.answers = list(answers)

    async def query(self, text):
        pass

    async def receive_response(self):
        for message in self.answers.pop(0):
            yield message


def _turn(client, thinking: TurnThinking | None) -> tuple[list[str], str]:
    session = {"client": client, "id": "t", "last_active": 0, "turn_thinking": thinking}
    parts: list[str] = []

    async def go():
        return [f async for f in agent_service._stream_turn(session, parts)]

    return parts, "".join(asyncio.run(go()))


def test_a_turn_collects_its_summaries_and_shows_none_of_them():
    thinking = TurnThinking()
    client = _Client(
        # A turn that says nothing is nudged; what it thought is of the same turn.
        [*map(_event, _thought("Pondering first.")), _end()],
        [*map(_event, _thought("Pondering again.")), *_text("The reply."), _end()],
    )

    parts, frames = _turn(client, thinking)

    assert _texts(thinking) == ["Pondering first.", "Pondering again."]
    assert parts == ["The reply."]
    assert "Pondering" not in frames


def test_a_turn_that_records_none_goes_as_before():
    parts, frames = _turn(
        _Client([*map(_event, _thought("Pondering.")), *_text("The reply."), _end()]), None
    )
    assert parts == ["The reply."]
    assert "Pondering" not in frames


def test_a_declined_turn_keeps_no_summary():
    thinking = TurnThinking()
    parts, _ = _turn(
        _Client([*map(_event, _thought("Pondering.")), _end(stop_reason="refusal")]), thinking
    )
    assert parts == []
    assert thinking.cleaned() == []


# --- the spans -------------------------------------------------------------------------


@requires_postgres
def test_a_message_and_a_reply_name_no_session(client, monkeypatch, recorded, spans):  # noqa: F811
    # The fake agent's reply is a fixed text, so its cleaning is seen through a name in it.
    named = sessions.names_of
    reply = ((re.compile("Vastaus"), "[session id]"), (re.compile("Hei"), "[user id]"))
    monkeypatch.setattr(sessions, "names_of", lambda session: (*named(session), *reply))
    _chat(client, monkeypatch)
    (turn,) = spans("wizard.turn")
    assert "[session id]." in turn.attributes["mlflow.spanOutputs"]
    assert "[user id]" in turn.attributes["mlflow.spanInputs"]


def _chat(client, monkeypatch, *, notice=5, recording="stored", headers=None, fail=False, **marks):
    """One chat message to a session whose agent thinks twice; what the browser got."""

    async def fake_get_or_create_session(session_id, output_dir, locale=None, **kwargs):
        ASKED.append(kwargs["thinking"])
        # An agent outlives its turns: a collector left from another one must not be used.
        return {"lock": asyncio.Lock(), "turn_results": [], "turn_thinking": LEFT_OVER}

    async def fake_stream_turn_for(agent, message, parts):
        thinking = agent["turn_thinking"]
        if thinking is not None:
            for event in (*_thought("Pondering first."), *_thought("Pondering again.", **marks)):
                thinking.read(event)
        agent["turn_results"].append(("turn", _result()))
        parts.append("Vastaus.")
        yield agent_service.sse({"delta": "Vastaus."})
        yield agent_service.sse({"done": True})

    monkeypatch.setattr(agent_service, "get_or_create_session", fake_get_or_create_session)
    monkeypatch.setattr(agent_service, "stream_turn_for", fake_stream_turn_for)
    if fail:

        def broken(self):
            raise RuntimeError("Pondering first.")

        monkeypatch.setattr(TurnThinking, "cleaned", broken)
    named = {"X-Wizard-User-Id": "thinker"}
    created = client.post(
        "/sessions",
        json={
            "user_id": "thinker",
            "title": "T",
            "aiops_recording": recording,
            "aiops_notice_version": notice,
        },
        headers=named,
    )
    assert created.status_code == 201, created.text
    sid = created.json()["id"]
    sent = client.post(
        f"/sessions/{sid}/chat",
        json={"message": "Hei"},
        headers=named if headers is None else headers,
    )
    assert sent.status_code == 200
    transcript = client.get(f"/sessions/{sid}", headers=named).text
    return sid, sent.text, transcript


LEFT_OVER = TurnThinking()
#: Whether each agent started by ``_chat`` was to ask for summaries.
ASKED: list[bool] = []


@requires_postgres
@pytest.mark.parametrize("notice,spans_sent", [(5, 1), (7, 1), (8, 2), (9, 2)])
def test_reasoning_that_is_no_summary_needs_the_notice_that_names_it(
    client,
    monkeypatch,
    recorded,
    spans,  # noqa: F811
    notice,
    spans_sent,
):
    _chat(client, monkeypatch, notice=notice, **{agent_thinking.FULL: True})
    sent = [json.loads(s.attributes["mlflow.spanOutputs"]) for s in spans("wizard.thinking")]
    texts = [one["messages"][0]["content"] for one in sent]
    assert texts == ["Pondering first.", "Pondering again."][:spans_sent]


@requires_postgres
def test_a_chats_thinking_names_neither_its_session_nor_its_owner(
    client,
    monkeypatch,
    recorded,
    spans,  # noqa: F811
):
    seen = []
    original = TurnThinking.__init__

    def init(self, *args, **kwargs):
        original(self, *args, **kwargs)
        seen.append(self)

    monkeypatch.setattr(TurnThinking, "__init__", init)
    sid, *_ = _chat(client, monkeypatch, notice=8)
    folder = str(config.build_session_output_dir("thinker", sid))
    for event in _thought(f"I look in {folder}."):
        seen[-1].read(event)
    seen[-1]._cleaned = None
    assert _texts(seen[-1])[-1] == "I look in [session folder]."


@requires_postgres
def test_each_summary_is_a_span_of_its_own_under_the_turn(client, monkeypatch, recorded, spans):  # noqa: F811
    sid, stream, transcript = _chat(client, monkeypatch)

    assert ASKED[-1] is True
    (turn,) = spans("wizard.turn")
    first, second = spans("wizard.thinking")
    for span, text in ((first, "Pondering first."), (second, "Pondering again.")):
        assert span.parent.span_id == turn.context.span_id
        assert span.attributes["gaik.session.id"] == sid
        assert json.loads(span.attributes["mlflow.spanOutputs"]) == {
            "messages": [{"role": "assistant", "content": text}]
        }
        assert "gaik.content.thinking.truncated" not in span.attributes
        assert span.start_time <= span.end_time
    assert turn.attributes["gaik.turn.thinking.count"] == 2
    assert "gaik.turn.thinking.dropped" not in turn.attributes
    # The trace's request and response stay the message and the reply.
    root = _request_root(spans, "POST /sessions/{session_id}/chat")
    for span in (turn, root):
        assert "Vastaus." in span.attributes["mlflow.spanOutputs"]
        assert "Pondering" not in _all_values(span)
    # And nobody is shown it.
    assert "Pondering" not in stream
    assert "Pondering" not in transcript


@requires_postgres
@pytest.mark.parametrize(
    "given",
    [
        {"notice": 3},  # allowed the text, under a notice that did not name the reasoning
        {"notice": 4},
        {"recording": "not_stored"},
        {"headers": {}},  # nobody named: not checked against the session's owner
    ],
)
def test_without_the_users_yes_to_it_no_summary_is_read(
    client,
    monkeypatch,
    recorded,
    spans,  # noqa: F811
    given,
):
    _chat(client, monkeypatch, **given)

    assert ASKED[-1] is False
    assert spans("wizard.thinking") == []
    assert LEFT_OVER.cleaned() == []


@requires_postgres
def test_switched_off_no_summary_is_recorded_after_a_yes(client, monkeypatch, recorded, spans):  # noqa: F811
    monkeypatch.delenv("WIZARD_AIOPS_RECORD_THINKING")
    _chat(client, monkeypatch)

    assert spans("wizard.thinking") == []
    (turn,) = spans("wizard.turn")
    # The notice names the text too, so that is still recorded.
    assert "Vastaus." in turn.attributes["mlflow.spanOutputs"]
    assert "gaik.turn.thinking.count" not in turn.attributes


@requires_postgres
def test_a_summary_that_cannot_be_recorded_costs_nobody_the_reply(
    client,
    monkeypatch,
    recorded,
    spans,  # noqa: F811
    caplog,
):
    _, stream, transcript = _chat(client, monkeypatch, fail=True)

    assert "Vastaus." in stream and "error" not in stream
    assert "Vastaus." in transcript
    (turn,) = spans("wizard.turn")
    assert turn.status.is_ok or turn.status.is_unset
    assert "could not be recorded" in caplog.text
    assert "Pondering" not in caplog.text
