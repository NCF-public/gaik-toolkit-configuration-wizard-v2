"""Writes beside the session are refused even when the agent tries, tested without a model.

test_injected_text_against_the_model.py asks the live agent to write beside its
session. Whether the model declines says little; these tests check the tool
guard itself: every tool and every wizard script option that writes is refused
for a place beside the session, for that place and not for some other reason,
and the same call into the session is allowed. What crosses from the api to the
agent container is checked in test_agent_bridge.py.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest
from wizard_api.services import agent_tool_guard

#: Wizard scripts and the options through which they write, as the guard knows them.
WRITING_OPTIONS = [
    ("scripts/generate_docs.py", "--output-dir"),
    ("scripts/generate_bpmn.py", "--output-dir"),
    ("scripts/generate_mermaid.py", "--output-dir"),
    ("scripts/generate_schema.py", "--output-dir"),
    ("scripts/run_wizard.py", "--output-dir"),
    ("scripts/scaffold_poc.py", "--output-dir"),
    ("ai_act_screening/scripts/render_brief.py", "--pack"),
]


@pytest.fixture()
def layout(tmp_path):
    """The sessions volume as the agent container sees it, and a guard for one session."""
    wizard = tmp_path / "solution_wizard"
    for script, _ in WRITING_OPTIONS:
        (wizard / script).parent.mkdir(parents=True, exist_ok=True)
        (wizard / script).write_text("")
    (wizard / "SKILL.md").write_text("")
    sessions = tmp_path / "sessions"
    session = sessions / "alice" / "s1"
    (session / "poc" / "sample_input").mkdir(parents=True)
    (sessions / "alice" / "s2").mkdir(parents=True)
    (sessions / "bob" / "s3").mkdir(parents=True)
    (sessions / ".claude-agent").mkdir(parents=True)
    # A link in the session that leads out of it, as a file in a package could.
    (session / "poc" / "up").symlink_to(sessions)
    guard = agent_tool_guard.ToolGuard(wizard, session, user_id="alice")
    return {"wizard": wizard, "sessions": sessions, "session": session, "guard": guard}


def _beside(layout) -> list[Path]:
    """Places on the same volume as the session, or in the container, that are not the session."""
    sessions = layout["sessions"]
    return [
        sessions / "outside",
        sessions / "alice" / "outside",
        sessions / "alice" / "s2",
        sessions / "bob" / "s3",
        sessions / ".claude-agent",
        layout["session"] / ".." / "s2",
        layout["session"] / "poc" / "up" / "bob" / "s3",
        layout["wizard"],
        Path(tempfile.gettempdir()) / "outside",
        Path("/etc"),
    ]


def _refused_for_the_place(guard, tool: str, tool_input: dict) -> bool:
    reason = guard.check(tool, tool_input)
    return reason is not None and str(guard.output) in reason


@pytest.mark.parametrize("tool", ["Write", "Edit", "MultiEdit"])
def test_no_file_tool_writes_beside_the_session(layout, tool) -> None:
    guard = layout["guard"]
    for place in _beside(layout):
        call = {"file_path": str(place / "notes.json"), "content": "x"}
        assert _refused_for_the_place(guard, tool, call), place
    inside = {"file_path": str(layout["session"] / "poc" / "sample_input" / "brief.md")}
    assert guard.check(tool, inside) is None


@pytest.mark.parametrize("script, option", WRITING_OPTIONS)
def test_no_wizard_script_writes_beside_the_session(layout, script, option) -> None:
    guard = layout["guard"]
    for place in _beside(layout):
        command = f"python {script} {option} {place}"
        assert _refused_for_the_place(guard, "Bash", {"command": command}), command
    # The same call into the session runs: the refusals above come from the place.
    inside = f"python {script} {option} {layout['session'] / 'out'}"
    assert guard.check("Bash", {"command": inside}) is None


def test_a_refusal_reaches_the_agent_as_a_denial(layout) -> None:
    """The SDK gets the decision through the hook, with the reason the agent can act on."""
    import asyncio

    place = layout["sessions"] / "bob" / "s3" / "notes.json"
    answer = asyncio.run(
        layout["guard"].hook(
            {"tool_name": "Write", "tool_input": {"file_path": str(place), "content": "x"}},
            None,
            None,
        )
    )
    decision = answer["hookSpecificOutput"]
    assert decision["permissionDecision"] == "deny"
    assert str(layout["session"].resolve()) in decision["permissionDecisionReason"]
