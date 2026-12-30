"""Summaries of the agent's reasoning, for AIOps.

Most providers keep a model's own reasoning and return a readable summary of it when
asked. Others (DeepSeek, Mistral, an open model) send the reasoning itself, which
``opencode_agent`` marks as ``FULL``: it is read only for a session whose user answered
a notice that names it (``session_state.full_thinking_may_be_stored``).

For a session that records them (``telemetry.thinking_recorded``) the agent is
started so that its model returns them (``agent_service._build_options``,
``opencode_agent.opencode_config``), ``_stream_turn`` gives a turn's stream events to a
``TurnThinking``, and ``telemetry.traced_turn`` sends each summary as a
``wizard.thinking`` span, for a session whose user allowed it.

They are never part of the reply: the chat, the transcript and the agent do not get them.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from wizard_api.services.aiops_files import cleaned_text
from wizard_api.services.session_names import Names, without_names

#: The longest summary sent, and the most one turn sends, in characters (at most
#: 4 bytes each in UTF-8): well under the collector's 4 MiB a request.
SUMMARY_MAX_CHARS = 16_000
TURN_MAX_CHARS = 200_000
#: The most summaries one turn sends: a long turn makes one per model call.
TURN_MAX_SUMMARIES = 300
#: The key a thinking block has when its text is, or may be, the reasoning itself.
FULL = "wizard_full_reasoning"
#: Put after a summary that was cut.
CUT_MARKER = "\n[cut: the rest was not sent]"
#: How much of a summary is kept past its limit, for the cleaning to see whole
#: what straddles the cut (``aiops_files.cleaned_text``).
_MARGIN = 1_000
#: How much is taken off the end of a summary that was cut before it was cleaned:
#: it can hold the first half of a key or a phone number, which the filter keeps.
_CUT_TAIL = 256


@dataclass
class Summary:
    """One summary as it streamed, with the times it began and ended (ns)."""

    started: int
    ended: int = 0
    parts: list[str] = field(default_factory=list)
    size: int = 0
    #: Some of its text was left out as it streamed, or never came.
    cut: bool = False


class TurnThinking:
    """The summaries of one chat turn, read off the agent's stream events.

    The events are the Messages API's, which Claude Code passes on as they are and
    ``opencode_agent`` makes for the other models. Bounded, whatever is streamed.
    """

    def __init__(self, full: bool = False, names: Names = ()) -> None:
        #: Whether reasoning that is not a summary is read too.
        self._full = full
        #: The session's own identifiers, which are taken out of the text.
        self._names = names
        self._summaries: list[Summary] = []
        self._open: Summary | None = None
        self._size = 0
        #: Something was left out at the turn's limits.
        self.dropped = False
        self._cleaned: list[tuple[str, bool, int, int]] | None = None

    def read(self, event: dict | None) -> None:
        """Take what one stream event says of the reasoning, if anything."""
        if not isinstance(event, dict):
            return
        kind = event.get("type")
        if kind == "content_block_start":
            self.close()
            block = event.get("content_block")
            if (
                isinstance(block, dict)
                and block.get("type") == "thinking"
                and (self._full or not block.get(FULL))
            ):
                self._open = Summary(started=time.time_ns())
                self._add(block.get("thinking"))
        elif kind == "content_block_delta":
            delta = event.get("delta")
            if isinstance(delta, dict) and delta.get("type") == "thinking_delta":
                self._add(delta.get("thinking"))
        elif kind == "content_block_stop":
            self.close(whole=True)
        elif kind in ("message_start", "message_stop"):
            self.close()

    def _add(self, text: object) -> None:
        summary = self._open
        if summary is None or not isinstance(text, str) or not text:
            return
        if self._size >= TURN_MAX_CHARS or len(self._summaries) >= TURN_MAX_SUMMARIES:
            self.dropped = summary.cut = True
            return
        # One character past what is kept is enough to know that it was cut.
        room = SUMMARY_MAX_CHARS + _MARGIN + 1 - summary.size
        kept = text[: max(room, 0)]
        summary.cut = summary.cut or len(kept) < len(text)
        if kept:
            summary.parts.append(kept)
            summary.size += len(kept)
            self._size += len(kept)

    def close(self, whole: bool = False) -> None:
        """End the summary being streamed; one with no text is not kept. Unless its
        own end came (``whole``) it was cut short: the user stopped the reply, or the
        agent died, perhaps in the middle of a number."""
        summary, self._open = self._open, None
        if summary is None or not "".join(summary.parts).strip():
            return
        summary.cut = summary.cut or not whole
        summary.ended = time.time_ns()
        self._summaries.append(summary)

    def discard(self) -> None:
        """Forget what was read: the turn's reply is not kept either."""
        self._summaries.clear()
        self._open = None
        self._cleaned = None
        self.dropped = False

    def cleaned(self) -> list[tuple[str, bool, int, int]]:
        """Each summary as it may be sent: its text without keys, contact details
        and the session's identifiers and cut at the limit, whether it was cut, and when
        it began and ended.

        Worked out once, when the turn is over: a long turn's text takes a while,
        so ``telemetry.traced_turn`` asks for it first off the event loop."""
        self.close()
        if self._cleaned is None:
            self._cleaned = [
                (*_cleaned(text, summary.cut), summary.started, summary.ended)
                for summary in self._summaries
                if (text := without_names("".join(summary.parts).strip(), self._names))
            ]
        return self._cleaned


def _cleaned(text: str, cut: bool) -> tuple[str, bool]:
    """``text`` as it may be sent and whether it was cut, here or (``cut``) before."""
    if not cut:
        return cleaned_text(text, SUMMARY_MAX_CHARS, CUT_MARKER)
    whole, _ = cleaned_text(text, SUMMARY_MAX_CHARS + _MARGIN + 1, "")
    return whole[: min(SUMMARY_MAX_CHARS, max(0, len(whole) - _CUT_TAIL))] + CUT_MARKER, True
