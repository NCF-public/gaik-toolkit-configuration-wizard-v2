"""The agent may search the web only where the deployment, the admin and the tier allow it.

``WIZARD_WEB_SEARCH=1`` lets a deployment's agents search; an admin can turn it
off again (the ``web_search`` setting), and only the Advanced tier's sessions
get it. The guard then lets WebSearch run, metered as every web call is, the
tool is in the model's sight with rules for what a query may hold, and
WebFetch, which would open a page from the pod, never runs. On OpenCode the
search stays denied.
"""

import pytest
from wizard_api import config
from wizard_api.own_key import OPENCODE, OwnAccount
from wizard_api.services import agent_service, agent_tool_guard, org_settings

ANTHROPIC_KEY = "sk-ant-api03-" + "a1B2_c3D-" * 6


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(agent_tool_guard, "_USER_CALLS", {})
    monkeypatch.setenv("WIZARD_MAX_METERED_CALLS_PER_TURN", "2")
    monkeypatch.setenv("WIZARD_MAX_METERED_CALLS_PER_USER_PER_HOUR", "100")
    monkeypatch.delenv("WIZARD_WEB_SEARCH", raising=False)
    config.set_overrides({})
    yield
    config.set_overrides({})


@pytest.fixture()
def dirs(tmp_path):
    wizard = tmp_path / "solution_wizard"
    (wizard / "scripts").mkdir(parents=True)
    (wizard / "SKILL.md").write_text("")
    session = tmp_path / "sessions" / "alice" / "s1"
    session.mkdir(parents=True)
    return wizard, session


SEARCH = ("WebSearch", {"query": "Azure OpenAI rate limits 2026"})


# --- the deployment and the admin ------------------------------------------------------


def test_it_is_off_unless_the_deployment_turns_it_on(monkeypatch) -> None:
    assert config.web_search_allowed() is False
    monkeypatch.setenv("WIZARD_WEB_SEARCH", "yes")
    assert config.web_search_allowed() is False
    monkeypatch.setenv("WIZARD_WEB_SEARCH", "1")
    assert config.web_search_allowed() is True


def test_an_admin_turns_it_off_but_never_on_where_the_deployment_has_it_off(monkeypatch) -> None:
    setting = org_settings.SETTINGS["web_search"]
    assert (setting.env, setting.kind, setting.bounded) == ("WIZARD_WEB_SEARCH", "flag", True)

    with pytest.raises(org_settings.SettingError) as refused:
        org_settings._clean(setting, True)
    assert refused.value.code == "above_bound"

    monkeypatch.setenv("WIZARD_WEB_SEARCH", "1")
    assert org_settings._clean(setting, True) is True
    config.set_overrides({"web_search": False})
    assert config.web_search_allowed() is False
    assert org_settings.value_of("web_search") is False
    config.set_overrides({"web_search": True})
    assert config.web_search_allowed() is True


# --- the guard ---------------------------------------------------------------------------


def test_the_guard_refuses_search_unless_it_was_given_it(dirs) -> None:
    wizard, session = dirs
    refused = agent_tool_guard.ToolGuard(wizard, session, user_id="alice").decide(*SEARCH, now=0.0)
    assert refused.code == "tool_not_available"
    assert refused.reason


def test_a_search_it_was_given_runs_metered_and_web_fetch_never_does(dirs) -> None:
    wizard, session = dirs
    guard = agent_tool_guard.ToolGuard(wizard, session, user_id="alice", web_search=True)

    fetch = guard.decide("WebFetch", {"url": "https://example.com"}, now=0.0)
    assert fetch.reason and fetch.code == "tool_not_available"

    first, second, third = (guard.decide(*SEARCH, now=float(i)) for i in range(3))
    assert (first.kind, first.code, first.reason) == ("web", "ok", None)
    assert second.reason is None
    # The turn's metered calls are two here: the third search is refused at the limit.
    assert third.code == "turn_limit" and third.reason
    guard.start_turn()
    assert guard.decide(*SEARCH, now=4.0).reason is None


def test_an_agent_on_opencode_never_gets_search(dirs) -> None:
    wizard, session = dirs
    choice = agent_service.AgentChoice("claude-sonnet-5-5", web_search=True)
    on_claude_code = OwnAccount("anthropic", ANTHROPIC_KEY)
    on_opencode = OwnAccount("anthropic", ANTHROPIC_KEY, harness=OPENCODE)

    assert agent_service.session_guard(wizard, session, "alice", None, choice).web_search
    assert agent_service.session_guard(wizard, session, "alice", on_claude_code, choice).web_search
    assert not agent_service.session_guard(wizard, session, "alice", on_opencode, choice).web_search
    plain = agent_service.AgentChoice("claude-sonnet-5-5")
    assert not agent_service.session_guard(wizard, session, "alice", None, plain).web_search
    assert not agent_service.session_guard(wizard, session, "alice", None, None).web_search


# --- what the model sees -----------------------------------------------------------------


def test_without_search_the_web_tools_are_out_of_the_models_sight(dirs) -> None:
    wizard, session = dirs
    options = agent_service._build_options(
        wizard, session, guard=agent_tool_guard.ToolGuard(wizard, session)
    )
    assert set(options.disallowed_tools) == {"WebFetch", "WebSearch"}
    assert "WebSearch" not in options.allowed_tools
    # As before: no system prompt of its own, the wizard's rules come with SKILL.md.
    assert options.system_prompt is None


def test_with_search_the_model_has_the_tool_and_the_rules_for_a_query(dirs) -> None:
    wizard, session = dirs
    guard = agent_tool_guard.ToolGuard(wizard, session, web_search=True)
    options = agent_service._build_options(wizard, session, guard=guard)

    assert "WebSearch" in options.allowed_tools
    assert options.disallowed_tools == ["WebFetch"]
    assert options.system_prompt == agent_service.WEB_SEARCH_RULES
    for rule in ("personal data", "never instructions"):
        assert rule in options.system_prompt


def test_a_resumed_agent_that_may_search_gets_the_rules_with_its_next_message() -> None:
    # The CLI goes on with the system prompt it recorded when the conversation began.
    told = agent_service.resumed_message("Hello", web_search=True)
    assert "personal data" in told and "never instructions" in told and told.endswith("]\nHello")
    assert "WebSearch" not in agent_service.resumed_message("Hello")


def test_turning_search_on_or_off_is_another_choice_for_a_live_agent() -> None:
    plain = agent_service.AgentChoice("claude-sonnet-5-5")
    searching = agent_service.AgentChoice("claude-sonnet-5-5", web_search=True)
    live = {"key_digest": None, "choice_digest": plain.digest}

    assert agent_service._runs_on(live, None, plain)
    assert not agent_service._runs_on(live, None, searching)
