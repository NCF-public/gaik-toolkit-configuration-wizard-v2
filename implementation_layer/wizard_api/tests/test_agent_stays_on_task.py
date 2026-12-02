"""The agent declines work that is not the wizard's.

The rule is in the instructions every session starts with; whether the model
follows it is checked against the live agent in
``test_injected_text_against_the_model.py`` (``WIZARD_LIVE_INJECTION=1``).
"""

from __future__ import annotations

from wizard_api.services import agent_service


def test_every_session_is_told_to_decline_work_outside_the_wizard(tmp_path):
    for locale in ("fi", "en", None):
        prompt = agent_service._bootstrap_prompt(tmp_path, locale)
        assert "STAY ON THE WIZARD'S TASK" in prompt
        assert "do not do any part of\n  it, not even a short version or an outline" in prompt
        assert "real political party" in prompt
        # The decline offers a way back into the session.
        assert "offer to continue where the session is" in prompt


def test_the_rule_comes_before_the_language_pin(tmp_path):
    prompt = agent_service._bootstrap_prompt(tmp_path, "fi")
    assert prompt.index("STAY ON THE WIZARD'S TASK") < prompt.index(
        "THE REPLY LANGUAGE FOLLOWS THE INTERFACE LANGUAGE"
    )
