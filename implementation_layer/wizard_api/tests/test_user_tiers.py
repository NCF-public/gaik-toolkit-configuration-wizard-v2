"""Usage tiers, the admin's settings and the users' own choices, through the API."""

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from helpers import requires_postgres
from sqlalchemy import text
from wizard_api import config, data_crypto
from wizard_api.models import OrgSetting, WizardSession
from wizard_api.services import agent_service, ai_marking, org_settings, usage_caps, user_tiers

pytestmark = requires_postgres

ANNA = "o_" + "a" * 32
MATTI = "o_" + "b" * 32
LIISA = "o_" + "c" * 32
ADMIN = {"X-Wizard-User-Id": ANNA, "X-Wizard-User-Admin": "1"}
KEY = "sk-ant-api03-" + "a1B2_c3D-" * 6


def as_user(owner: str) -> dict:
    return {"X-Wizard-User-Id": owner}


@pytest.fixture(autouse=True)
def models(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-sonnet-5-5")
    monkeypatch.setenv(
        "WIZARD_ALLOWED_MODELS", "claude-sonnet-5-5,claude-opus-5-5,claude-haiku-5-5"
    )
    for name in (
        "ANTHROPIC_DEFAULT_SONNET_MODEL",
        "WIZARD_NORMAL_MODELS",
        "WIZARD_EFFORT_MODELS",
        "WIZARD_AGENT_EFFORT",
        "WIZARD_AGENT_FALLBACK_MODEL",
        "WIZARD_LOCKED_SETTINGS",
        "WIZARD_DEFAULT_TIER",
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def data_key(monkeypatch):
    monkeypatch.setenv("WIZARD_DATA_KEYS", f"k1:{data_crypto.new_key()}")
    config.forget_consumed_secret("WIZARD_DATA_KEYS")
    yield
    config.forget_consumed_secret("WIZARD_DATA_KEYS")


@pytest.fixture
def caps(monkeypatch):
    monkeypatch.setenv("WIZARD_SESSION_MAX_COST_USD", "5")
    monkeypatch.setenv("WIZARD_USER_MAX_COST_USD", "10")
    monkeypatch.setenv("WIZARD_DEPLOYMENT_MAX_COST_USD", "100")


def me(client, owner: str, email: str, **headers) -> dict:
    res = client.post("/me", json={"email": email}, headers={**as_user(owner), **headers})
    assert res.status_code == 200, res.text
    return res.json()


def give(client, owner: str, **change) -> dict:
    res = client.patch(f"/admin/users/{owner}", json=change, headers=ADMIN)
    assert res.status_code == 200, res.text
    return res.json()


def put(client, **values):
    return client.put("/admin/settings", json={"values": values}, headers=ADMIN)


def new_session(client, owner: str, **body):
    return client.post("/sessions", json={"user_id": owner, **body}, headers=as_user(owner))


# --- tiers ------------------------------------------------------------------------


def test_a_user_nobody_gave_a_tier_is_normal_with_the_caps_of_before(client, caps) -> None:
    mine = me(client, MATTI, "Matti@Example.com")

    assert (mine["tier"], mine["admin"], mine["approver"]) == ("normal", False, False)
    assert [m["id"] for m in mine["models"]] == ["claude-sonnet-5-5"]
    assert (mine["caps"]["user_usd"], mine["caps"]["session_usd"]) == (10, 5)
    assert mine["own_key"]["allowed"] is True


def test_an_admin_without_a_tier_starts_on_advanced(client, caps) -> None:
    mine = me(client, ANNA, "anna@example.com", **{"X-Wizard-User-Admin": "1"})

    assert (mine["tier"], mine["admin"]) == ("advanced", True)
    assert (mine["caps"]["user_usd"], mine["caps"]["session_usd"]) == (54, 21.6)
    assert {m["id"]: m["effort"] for m in mine["models"]} == {
        "claude-sonnet-5-5": True,
        "claude-opus-5-5": True,
        "claude-haiku-5-5": False,
    }


@pytest.mark.parametrize(
    ("tier", "model", "effort", "status"),
    [
        ("advanced", "claude-opus-5-5", "high", 201),
        ("advanced", "claude-haiku-5-5", "high", 403),  # has no reasoning level
        ("advanced", "another-model", None, 403),
        ("normal", "claude-haiku-5-5", None, 201),
        ("normal", "claude-opus-5-5", None, 403),
        ("normal", "claude-haiku-5-5", "high", 403),
        ("lite", "claude-sonnet-5-5", None, 201),  # the default model itself
        ("lite", "claude-haiku-5-5", None, 403),
    ],
)
def test_the_server_decides_what_a_tier_may_start_a_session_on(
    client, tier, model, effort, status
) -> None:
    me(client, MATTI, "matti@example.com")
    give(client, MATTI, tier=tier)
    assert put(client, normal_models=["claude-haiku-5-5"]).status_code == 200

    res = new_session(client, MATTI, agent_model=model, agent_effort=effort)

    assert res.status_code == status, res.text
    if status == 201:
        assert res.json()["agent"] == {"model": model, "effort": effort}
    else:
        assert res.json()["detail"]["error"] == "choice_not_allowed"


def test_the_sessions_choice_cannot_be_patched(client) -> None:
    sid = new_session(client, MATTI).json()["id"]

    res = client.patch(
        f"/sessions/{sid}",
        json={"metadata": {"agent_model": "claude-opus-5-5"}},
        headers=as_user(MATTI),
    )

    assert res.status_code == 422


def test_a_model_the_tier_no_longer_has_falls_back_to_the_default(client) -> None:
    me(client, MATTI, "matti@example.com")
    give(client, MATTI, tier="advanced")
    sid = new_session(client, MATTI, agent_model="claude-opus-5-5", agent_effort="max").json()["id"]

    give(client, MATTI, tier="normal")

    detail = client.get(f"/sessions/{sid}", headers=as_user(MATTI)).json()
    assert detail["agent"] == {"model": "claude-sonnet-5-5", "effort": None}


def test_the_deployments_reasoning_level_goes_with_its_model_as_before(client, monkeypatch) -> None:
    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-haiku-5-5")
    monkeypatch.setenv("WIZARD_AGENT_EFFORT", "high")

    assert new_session(client, MATTI).json()["agent"] == {
        "model": "claude-haiku-5-5",
        "effort": "high",
    }


# --- caps -------------------------------------------------------------------------


def test_the_cap_is_the_tiers_then_the_admins_then_the_users_own(client, db_session, caps) -> None:
    me(client, MATTI, "matti@example.com")
    assert user_tiers.caps(db_session, MATTI) == (10, 5)

    give(client, MATTI, tier="advanced")
    assert user_tiers.caps(db_session, MATTI) == (54, 21.6)

    give(client, MATTI, cap_usd=20)
    res = client.put("/me/preferences", json={"own_cap_usd": 12}, headers=as_user(MATTI))
    assert res.json()["caps"]["user_usd"] == 12
    res = client.put("/me/preferences", json={"own_cap_usd": 21}, headers=as_user(MATTI))
    assert res.status_code == 422
    assert user_tiers.caps(db_session, MATTI)[0] == 12

    # The admin lowers it under the user's own: the lower one holds.
    give(client, MATTI, cap_usd=3)
    assert user_tiers.caps(db_session, MATTI)[0] == 3
    give(client, MATTI, cap_usd=None)
    client.put("/me/preferences", json={"own_cap_usd": None}, headers=as_user(MATTI))
    assert user_tiers.caps(db_session, MATTI)[0] == 54


def test_an_admin_cannot_give_a_cap_above_the_deployments_highest(client, caps) -> None:
    me(client, MATTI, "matti@example.com")
    res = client.patch(f"/admin/users/{MATTI}", json={"cap_usd": 55}, headers=ADMIN)
    assert res.status_code == 422
    assert res.json()["detail"]["cap_usd"] == 54


def test_a_message_is_refused_at_the_users_own_tiers_cap(client, db_session, caps) -> None:
    session = db_session.get(WizardSession, uuid.UUID(new_session(client, MATTI).json()["id"]))
    usage_caps.record_cost(db_session, MATTI, 6.0, session=session)
    with pytest.raises(usage_caps.UsageCapError) as refused:
        usage_caps.caps_left(db_session, session)
    assert refused.value.scope == "session"

    give_row = user_tiers.ensure_row(db_session, MATTI)
    give_row.tier = "advanced"
    db_session.commit()
    assert {c.scope: c.cap for c in usage_caps.caps_left(db_session, session)} == {
        "session": 21.6,
        "user": 54,
        "deployment": 100,
    }


def test_usage_gauges_count_each_user_against_their_own_cap(client, db_session, caps) -> None:
    for owner in (MATTI, LIISA):
        me(client, owner, f"{owner[-1]}@example.com")
        usage_caps.record_cost(db_session, owner, 9.0)
    give(client, LIISA, tier="advanced")

    stats = usage_caps.usage_stats(db_session)

    assert (stats["users_near"], stats["users_reached"]) == (1, 0)


# --- the admin's routes --------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "/admin/users", None),
        ("POST", "/admin/users", {"owner_id": LIISA, "email": "l@example.com", "tier": "lite"}),
        ("PATCH", f"/admin/users/{MATTI}", {"tier": "advanced"}),
        ("DELETE", f"/admin/users/{MATTI}", None),
        ("GET", "/admin/settings", None),
        ("PUT", "/admin/settings", {"values": {"gate_approval": "second"}}),
        ("PUT", "/admin/settings/provider-key", {"provider": "anthropic", "key": "k" * 40}),
        ("DELETE", "/admin/settings/provider-key", None),
        ("GET", "/admin/usage", None),
    ],
)
@pytest.mark.parametrize(
    "headers",
    [as_user(MATTI), {"X-Wizard-User-Admin": "1"}, {**as_user(MATTI), "X-Wizard-User-Admin": "0"}],
)
def test_only_a_signed_in_admin_reaches_the_admins_routes(
    client, method, path, body, headers
) -> None:
    me(client, MATTI, "matti@example.com")

    assert client.request(method, path, json=body, headers=headers).status_code == 403
    assert me(client, MATTI, "matti@example.com")["tier"] == "normal"


def test_every_admin_route_asks_for_an_admin() -> None:
    from wizard_api.routers import admin

    for route in admin.router.routes:
        names = {d.call for d in route.dependant.dependencies}
        assert user_tiers.require_admin in names, route.path


def test_an_invited_user_has_their_tier_at_the_first_sign_in(client) -> None:
    body = {"owner_id": LIISA, "email": " Liisa@Example.com ", "tier": "lite"}
    res = client.post("/admin/users", json=body, headers=ADMIN)
    assert res.status_code == 201
    assert (res.json()["email"], res.json()["signed_in"]) == ("liisa@example.com", False)
    assert client.post("/admin/users", json=body, headers=ADMIN).status_code == 409

    assert me(client, LIISA, "liisa@example.com")["tier"] == "lite"
    listed = client.get("/admin/users", headers=ADMIN).json()["users"]
    assert [(u["email"], u["signed_in"]) for u in listed] == [("liisa@example.com", True)]


def test_the_usage_view_has_amounts_and_names_but_no_messages(client, db_session, caps) -> None:
    me(client, MATTI, "matti@example.com")
    sid = new_session(client, MATTI, title="Tilaukset").json()["id"]
    stored = client.post(
        f"/sessions/{sid}/messages",
        json={"user_content": "SALAINEN", "assistant_content": "ok"},
        headers=as_user(MATTI),
    )
    assert stored.status_code == 200
    session = db_session.get(WizardSession, uuid.UUID(sid))
    usage_caps.record_cost(db_session, MATTI, 2.0, session=session)

    res = client.get("/admin/usage", headers=ADMIN)

    usage = res.json()
    assert usage["deployment_used_usd"] == 2
    assert usage["users"][0] == {
        "owner_id": MATTI,
        "email": "matti@example.com",
        "tier": "normal",
        "used_usd": 2.0,
        "cap_usd": 10,
    }
    assert [(s["title"], s["used_usd"], s["cap_usd"]) for s in usage["sessions"]] == [
        ("Tilaukset", 2.0, 5)
    ]
    assert "SALAINEN" not in res.text


# --- the settings ---------------------------------------------------------------------


def test_a_setting_lowers_its_variable_and_never_raises_it(client, caps) -> None:
    res = put(client, user_cap_usd=11)
    assert res.status_code == 422
    assert res.json()["detail"]["error"] == "above_bound"
    assert res.json()["detail"]["bound"] == 10

    assert put(client, user_cap_usd=4, sessions_per_user=2).status_code == 200
    assert config.user_max_cost_usd() == 4
    assert me(client, MATTI, "matti@example.com")["caps"]["user_usd"] == 4

    assert put(client, user_cap_usd=None).status_code == 200
    assert config.user_max_cost_usd() == 10


def test_a_variable_lowered_later_still_bounds_the_stored_setting(
    client, db_session, caps, monkeypatch
) -> None:
    put(client, user_cap_usd=8)
    monkeypatch.setenv("WIZARD_USER_MAX_COST_USD", "6")
    assert config.user_max_cost_usd() == 6
    assert org_settings.value_of("user_cap_usd") == 6


@pytest.mark.parametrize("value", [0, -1, True, "5", None.__class__])
def test_a_limit_takes_only_a_number_above_zero(client, caps, value) -> None:
    value = {} if value is type(None) else value
    assert put(client, user_cap_usd=value).status_code == 422
    assert config.user_max_cost_usd() == 10


def test_nothing_is_changed_when_one_of_the_values_is_refused(client, caps) -> None:
    assert put(client, gate_approval="second", user_cap_usd=99).status_code == 422
    assert config.gate_approval() == "self"


def test_a_locked_setting_stays_at_its_variable(client, db_session, monkeypatch) -> None:
    put(client, gate_approval="second")
    monkeypatch.setenv("WIZARD_LOCKED_SETTINGS", "gate_approval,provider")
    org_settings.refresh(db_session, force=True)

    assert config.gate_approval() == "self"
    res = put(client, gate_approval="second")
    assert (res.status_code, res.json()["detail"]["error"]) == (409, "locked")
    res = client.put(
        "/admin/settings/provider-key",
        json={"provider": "anthropic", "key": "k" * 40},
        headers=ADMIN,
    )
    assert res.status_code == 409


def test_message_text_is_the_deployments_alone(client, monkeypatch) -> None:
    """Set once by whoever installs the wizard; an admin can neither allow nor stop it."""
    for switch in ("1", ""):
        monkeypatch.setenv("WIZARD_AIOPS_RECORD_TEXT", switch)
        for value in (True, False):
            res = put(client, record_text=value)
            assert (res.status_code, res.json()["detail"]["error"]) == (422, "unknown")
        assert config.trace_text_enabled() is (switch == "1")
    assert "record_text" not in client.get("/admin/settings", headers=ADMIN).text


def test_the_models_stay_within_the_deployments_list_and_fit_each_other(client) -> None:
    assert put(client, allowed_models=["claude-sonnet-5-5", "other"]).status_code == 422
    assert put(client, normal_models=["other"]).status_code == 422
    # The default cannot be taken away from under the users.
    res = put(client, allowed_models=["claude-opus-5-5"])
    assert res.json()["detail"]["error"] == "model_in_use"
    res = put(client, allowed_models=["claude-opus-5-5"], default_model="claude-opus-5-5")
    assert res.status_code == 200
    assert me(client, MATTI, "matti@example.com")["default_model"] == "claude-opus-5-5"


def test_an_unknown_gate_approval_value_asks_for_a_second_person(monkeypatch) -> None:
    monkeypatch.setenv("WIZARD_GATE_APPROVAL", "secnod")
    assert config.gate_approval() == "second"


# --- keys -----------------------------------------------------------------------------


def test_the_advanced_and_normal_tiers_may_use_an_own_key_and_lite_may_not(
    client, db_session, monkeypatch
) -> None:
    """The web app keeps the key and sends it with each message: the tier says
    whether it may, and the database never holds it."""
    monkeypatch.delenv("WIZARD_OWN_KEYS", raising=False)
    me(client, MATTI, "matti@example.com")
    # No tier given: the default one, Normal.
    assert me(client, MATTI, "matti@example.com")["own_key"] == {"allowed": True}
    assert user_tiers.own_key_allowed(db_session, MATTI)
    for tier, allowed in (("lite", False), ("advanced", True), ("normal", True)):
        give(client, MATTI, tier=tier)
        assert me(client, MATTI, "matti@example.com")["own_key"] == {"allowed": allowed}
        assert user_tiers.own_key_allowed(db_session, MATTI) is allowed
    # The admin can switch own keys off, never on where the environment has them off.
    monkeypatch.setenv("WIZARD_OWN_KEYS", "0")
    assert me(client, MATTI, "matti@example.com")["own_key"] == {"allowed": False}
    assert not user_tiers.own_key_allowed(db_session, MATTI)
    assert client.put("/me/key", json={"key": KEY}, headers=as_user(MATTI)).status_code in (
        404,
        405,
    )
    columns = db_session.execute(
        text("SELECT column_name FROM information_schema.columns WHERE table_name='wizard_users'")
    ).scalars()
    assert not [c for c in columns if "key" in c]


def test_only_the_advanced_tier_searches_the_web_and_only_where_it_is_allowed(
    client, db_session, monkeypatch
) -> None:
    """Off unless the deployment sets WIZARD_WEB_SEARCH=1; then for the Advanced
    tier's sessions, never on OpenCode, and an admin can turn it off again."""
    from wizard_api.own_key import OPENCODE, OwnAccount
    from wizard_api.routers import sessions as sessions_router

    monkeypatch.delenv("WIZARD_WEB_SEARCH", raising=False)
    me(client, MATTI, "matti@example.com")
    give(client, MATTI, tier="advanced")
    created = new_session(client, MATTI, title="Haku")
    assert created.status_code == 201, created.text
    row = db_session.get(WizardSession, uuid.UUID(created.json()["id"]))
    choice = lambda account=None: sessions_router._runs_on(db_session, row, account)[1]  # noqa: E731

    # Off in the deployment: nobody searches, and an admin cannot turn it on.
    assert not user_tiers.web_search_allowed(db_session, MATTI)
    assert not choice().web_search
    refused = put(client, web_search=True)
    assert refused.status_code == 422
    assert refused.json()["detail"]["error"] == "above_bound"

    monkeypatch.setenv("WIZARD_WEB_SEARCH", "1")
    assert user_tiers.web_search_allowed(db_session, MATTI)
    assert choice().web_search
    # Not on OpenCode, whose agent keeps its own search denied: the setting is no
    # change for it either.
    on_opencode = OwnAccount("anthropic", KEY, harness=OPENCODE)
    assert not choice(on_opencode).web_search
    assert choice(OwnAccount("anthropic", KEY)).web_search

    # The Normal and Lite tiers never search.
    for tier in ("normal", "lite"):
        give(client, MATTI, tier=tier)
        assert not user_tiers.web_search_allowed(db_session, MATTI)
        assert not choice().web_search
    give(client, MATTI, tier="advanced")

    # The admin turns it off, and on again within the deployment's bound.
    assert put(client, web_search=False).status_code == 200
    assert not user_tiers.web_search_allowed(db_session, MATTI)
    assert not choice().web_search
    assert put(client, web_search=True).status_code == 200
    assert user_tiers.web_search_allowed(db_session, MATTI)


def test_without_a_data_key_no_credential_is_stored(client, db_session, monkeypatch) -> None:
    monkeypatch.delenv("WIZARD_DATA_KEYS", raising=False)
    config.forget_consumed_secret("WIZARD_DATA_KEYS")
    res = client.put(
        "/admin/settings/provider-key",
        json={"provider": "anthropic", "key": "k" * 40},
        headers=ADMIN,
    )
    assert (res.status_code, res.json()["detail"]["error"]) == (409, "no_data_key")


def test_the_admins_provider_replaces_the_deployments(client, db_session, data_key, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_FOUNDRY_API_KEY", "deployment-secret")
    monkeypatch.setenv("CLAUDE_CODE_USE_FOUNDRY", "1")
    monkeypatch.setenv("ANTHROPIC_FOUNDRY_RESOURCE", "gaik-resource")
    assert org_settings.provider(db_session) is None

    assert put(client, provider="anthropic").status_code == 200
    with pytest.raises(org_settings.ProviderKeyError):
        org_settings.provider(db_session)  # no key yet: never a quiet return to the old account

    res = client.put(
        "/admin/settings/provider-key", json={"provider": "anthropic", "key": KEY}, headers=ADMIN
    )
    assert res.status_code == 204
    assert KEY not in client.get("/admin/settings", headers=ADMIN).text
    env = agent_service._agent_env(None, org_settings.provider(db_session))
    assert env[agent_service.OWN_KEY_ENV] == KEY
    assert env["CLAUDE_CODE_USE_FOUNDRY"] == env["ANTHROPIC_FOUNDRY_API_KEY"] == ""

    assert put(client, provider="foundry", provider_resource="other-resource").status_code == 200
    body = {"provider": "foundry", "key": KEY}
    client.put("/admin/settings/provider-key", json=body, headers=ADMIN)
    env = agent_service._agent_env(None, org_settings.provider(db_session))
    assert env["ANTHROPIC_FOUNDRY_RESOURCE"] == "other-resource"
    assert env["ANTHROPIC_FOUNDRY_API_KEY"] == KEY
    assert agent_service.OWN_KEY_ENV not in env


@pytest.mark.parametrize("resource", ["evil.example/x", "a.b", "a#", "-a", "a\n"])
def test_a_foundry_resource_cannot_name_another_host(client, resource) -> None:
    assert put(client, provider_resource=resource + "x" * 0).status_code == (
        200 if resource.strip() == "a" else 422
    )


def test_a_secret_no_listed_key_opens_does_not_stop_the_start(
    client, db_session, data_key, monkeypatch
) -> None:
    me(client, MATTI, "matti@example.com")
    row = user_tiers.ensure_row(db_session, MATTI)
    row.email = None
    db_session.commit()
    org_settings.set_provider_key(db_session, KEY, ANNA, "anthropic")

    monkeypatch.setenv("WIZARD_DATA_KEYS", f"k2:{data_crypto.new_key()}")
    config.forget_consumed_secret("WIZARD_DATA_KEYS")
    assert data_crypto.start(db_session) == 0
    monkeypatch.delenv("WIZARD_DATA_KEYS", raising=False)
    config.forget_consumed_secret("WIZARD_DATA_KEYS")
    assert data_crypto.start(db_session) == 0


def test_rotating_the_data_key_rewrites_addresses_and_secrets(
    client, db_session, monkeypatch, data_key
) -> None:
    me(client, MATTI, "matti@example.com")
    res = client.put(
        "/admin/settings/provider-key", json={"provider": "anthropic", "key": KEY}, headers=ADMIN
    )
    assert res.status_code == 204
    old = config.get_data_keys_raw()
    monkeypatch.setenv("WIZARD_DATA_KEYS", f"k2:{data_crypto.new_key()},{old}")
    config.forget_consumed_secret("WIZARD_DATA_KEYS")

    assert data_crypto.start(db_session) == 0

    state = data_crypto.column_state(db_session)
    assert state["wizard_users.email"] == state["wizard_settings.secret"] == {"k2": 1}
    db_session.expire_all()
    assert db_session.query(OrgSetting.secret).scalar() == KEY


def test_an_address_stored_plain_does_not_break_the_start_report(client, db_session, data_key):
    db_session.execute(
        text(
            "INSERT INTO wizard_users (owner_id, email, tier, approver, seen_as_admin, preferences)"
            " VALUES (:o, '\"a@b.fi\"', 'normal', false, false, '{}')"
        ),
        {"o": MATTI},
    )
    db_session.commit()
    assert data_crypto.start(db_session) == 0
    assert data_crypto.column_state(db_session)["wizard_users.email"] == {"k1": 1}


def test_an_agent_on_another_choice_is_not_used_for_the_message() -> None:
    sonnet = agent_service.AgentChoice("claude-sonnet-5-5")
    live = {"key_digest": None, "choice_digest": sonnet.digest}
    assert agent_service._runs_on(live, None, sonnet)
    for other in (
        agent_service.AgentChoice("claude-opus-5-5"),
        agent_service.AgentChoice("claude-sonnet-5-5", "high"),
        agent_service.AgentChoice(
            "claude-sonnet-5-5", None, org_settings.Provider("anthropic", "k")
        ),
    ):
        assert not agent_service._runs_on(live, None, other)


def test_changes_leave_audit_records_without_the_keys(client, data_key, caplog) -> None:
    caplog.set_level("INFO", logger="wizard_api.audit")
    me(client, MATTI, "matti@example.com")
    give(client, MATTI, tier="advanced", approver=True)
    put(client, gate_approval="second")
    client.put(
        "/admin/settings/provider-key", json={"provider": "anthropic", "key": KEY}, headers=ADMIN
    )

    records = [r for r in caplog.records if r.name == "wizard_api.audit"]
    assert [r.__dict__["event.name"] for r in records] == [
        "user.change",
        "settings.change",
        "settings.change",
    ]
    assert records[0].__dict__["enduser.id"] == ANNA
    assert records[0].__dict__["gaik.target.id"] == MATTI
    assert records[1].__dict__["gaik.setting.value"] == "second"
    assert KEY not in str([r.__dict__ for r in records])
    assert "matti@" not in str([r.__dict__ for r in records])


# --- what was stored before the deployment changed ---------------------------------------


def test_stored_values_stay_within_bounds_tightened_later(
    client, db_session, caps, monkeypatch
) -> None:
    me(client, MATTI, "matti@example.com")
    give(client, MATTI, cap_usd=50)
    put(client, default_model="claude-opus-5-5")

    monkeypatch.setenv("WIZARD_ADVANCED_USER_MAX_COST_USD", "20")
    monkeypatch.setenv("WIZARD_ALLOWED_MODELS", "claude-haiku-5-5")

    assert user_tiers.caps(db_session, MATTI)[0] == 20
    assert org_settings.allowed_models() == ["claude-sonnet-5-5", "claude-haiku-5-5"]
    assert user_tiers.resolve_choice("lite", None, None)[0] == "claude-sonnet-5-5"
    # Another setting can still be changed meanwhile.
    assert put(client, user_cap_usd=5).status_code == 200


def test_a_tier_nobody_gave_follows_the_deployments_default(client, monkeypatch) -> None:
    assert me(client, MATTI, "matti@example.com")["tier"] == "normal"
    give(client, MATTI, approver=True)
    monkeypatch.setenv("WIZARD_DEFAULT_TIER", "lite")
    assert me(client, MATTI, "matti@example.com")["tier"] == "lite"
    give(client, MATTI, tier="normal")
    assert me(client, MATTI, "matti@example.com")["tier"] == "normal"


def test_a_tier_the_admin_names_is_kept_when_it_equals_the_default(client, monkeypatch) -> None:
    """Naming today's default stores it, so a later default does not move the user."""
    me(client, MATTI, "matti@example.com")
    give(client, MATTI, tier="normal")
    monkeypatch.setenv("WIZARD_DEFAULT_TIER", "lite")
    assert me(client, MATTI, "matti@example.com")["tier"] == "normal"


def test_an_admin_who_is_one_no_more_has_the_default_tier(client) -> None:
    assert me(client, ANNA, "a@example.com", **{"X-Wizard-User-Admin": "1"})["tier"] == "advanced"
    assert me(client, ANNA, "a@example.com")["tier"] == "normal"


def test_locked_user_caps_cannot_be_given(client, caps, monkeypatch) -> None:
    me(client, MATTI, "matti@example.com")
    monkeypatch.setenv("WIZARD_LOCKED_SETTINGS", "all")
    res = client.patch(f"/admin/users/{MATTI}", json={"cap_usd": 5}, headers=ADMIN)
    assert (res.status_code, res.json()["detail"]["error"]) == (409, "locked")


def test_a_providers_key_goes_to_that_provider_only(client, db_session, data_key) -> None:
    def save(provider: str) -> None:
        body = {"provider": provider, "key": KEY}
        res = client.put("/admin/settings/provider-key", json=body, headers=ADMIN)
        assert res.status_code == 204

    save("anthropic")
    put(client, provider="foundry", provider_resource="first")
    with pytest.raises(org_settings.ProviderKeyError):
        org_settings.provider(db_session)
    save("foundry")
    assert org_settings.provider(db_session).resource == "first"
    # Another resource is another account: it gets its own key.
    put(client, provider_resource="second")
    with pytest.raises(org_settings.ProviderKeyError):
        org_settings.provider(db_session)
    assert KEY not in repr(org_settings.Provider("foundry", KEY, "first"))


def test_the_ai_marker_names_the_model_the_session_runs_on(client, db_session, monkeypatch) -> None:
    me(client, MATTI, "matti@example.com")
    give(client, MATTI, tier="advanced")
    sid = new_session(client, MATTI, agent_model="claude-opus-5-5").json()["id"]
    session = db_session.get(WizardSession, uuid.UUID(sid))
    assert ai_marking.marker(session, "x")["model"] == "claude-opus-5-5"
    give(client, MATTI, tier="normal")
    assert ai_marking.marker(session, "x")["model"] == "claude-sonnet-5-5"


def test_only_a_new_cap_lets_the_warning_be_given_again(client, db_session, caps) -> None:
    me(client, MATTI, "matti@example.com")
    usage_caps.record_cost(db_session, MATTI, 9.0)
    give(client, MATTI, approver=True)
    assert usage_caps.record_cost(db_session, MATTI, 0.1) == []
    give(client, MATTI, cap_usd=11)
    assert usage_caps.record_cost(db_session, MATTI, 0.1) == ["user"]


def test_an_admin_sets_how_often_caps_reset_and_on_which_day(
    client, db_session, caps, monkeypatch
) -> None:
    for name in ("WIZARD_CAP_RESET", "WIZARD_CAP_RESET_WEEKDAY", "WIZARD_CAP_RESET_DAY"):
        monkeypatch.delenv(name, raising=False)
    long_ago = datetime.now(UTC) - timedelta(days=40)
    me(client, MATTI, "matti@example.com")
    usage_caps.record_cost(db_session, MATTI, 4.0, now=long_ago)

    mine = me(client, MATTI, "matti@example.com")
    assert mine["used_usd"] == 0  # monthly unless the admin says otherwise
    assert mine["cap_resets_on"] == usage_caps.next_reset().isoformat()

    assert put(client, cap_reset="never").status_code == 200
    mine = me(client, MATTI, "matti@example.com")
    assert (mine["used_usd"], mine["cap_resets_on"]) == (pytest.approx(4.0), None)
    usage = client.get("/admin/usage", headers=ADMIN).json()
    assert usage["cap_resets_on"] is None
    assert {u["owner_id"]: u["used_usd"] for u in usage["users"]}[MATTI] == pytest.approx(4.0)

    assert put(client, cap_reset="weekly", cap_reset_weekday="3").status_code == 200
    resets_on = date.fromisoformat(me(client, MATTI, "matti@example.com")["cap_resets_on"])
    assert resets_on.isoweekday() == 3
    assert 0 < (resets_on - datetime.now(UTC).date()).days <= 7
    usage = client.get("/admin/usage", headers=ADMIN).json()
    assert {u["owner_id"]: u["used_usd"] for u in usage["users"]}[MATTI] == 0

    for wrong in ({"cap_reset": "daily"}, {"cap_reset_day": "29"}, {"cap_reset_weekday": "0"}):
        assert put(client, **wrong).status_code == 422, wrong


def test_a_locked_reset_stays_the_deployments(client, monkeypatch) -> None:
    monkeypatch.setenv("WIZARD_LOCKED_SETTINGS", "cap_reset")
    for change in ({"cap_reset": "never"}, {"cap_reset_weekday": "3"}, {"cap_reset_day": "15"}):
        assert put(client, **change).status_code == 409, change
    assert (config.cap_reset(), config.cap_reset_weekday(), config.cap_reset_day()) == (
        "monthly",
        "1",
        "1",
    )
    shown = client.get("/admin/settings", headers=ADMIN).json()["settings"]
    assert {s["name"] for s in shown if s["locked"]} == {
        "cap_reset",
        "cap_reset_weekday",
        "cap_reset_day",
    }


def test_a_locked_reset_day_leaves_the_interval_open(client, monkeypatch) -> None:
    monkeypatch.setenv("WIZARD_LOCKED_SETTINGS", "cap_reset_day")
    assert put(client, cap_reset_day="15").status_code == 409
    assert put(client, cap_reset="weekly", cap_reset_weekday="3").status_code == 200


# --- the installation's protections, shown to the admin ----------------------------


def protections(client) -> dict:
    return client.get("/admin/settings", headers=ADMIN).json()["security"]


def test_the_admin_sees_what_the_installation_protects(client, monkeypatch, data_key):
    for name in ("WIZARD_POC_RUNNER_IMAGE", "WIZARD_AUTH_MODE", "WIZARD_CONTENT_SAFETY_ENDPOINT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", raising=False)
    monkeypatch.setenv("WIZARD_AGENT_IMAGE", "api")
    monkeypatch.setenv("WIZARD_AGENT_PROXY", "http://proxy:3128")
    monkeypatch.setenv("WIZARD_MALWARE_SCAN", "required")
    assert protections(client) == {
        "agent": "pod",
        "agent_network": "listed",
        "malware_scan": True,
        "content_check": False,
        "data_encrypted": True,
        "user_token": False,
        "test_runs": "off",
        "monitoring": False,
        "monitoring_text": False,
    }
    monkeypatch.delenv("WIZARD_AGENT_PROXY")
    assert protections(client)["agent_network"] == "public"


def test_the_admin_sees_whose_model_key_the_test_runs_use(client, monkeypatch):
    monkeypatch.setattr("wizard_api.services.sandbox_runner._K8S_AVAILABLE", True)
    monkeypatch.setenv("WIZARD_SANDBOX_NAMESPACE", "wizard")
    monkeypatch.setenv("WIZARD_POC_RUNNER_IMAGE", "runner@sha256:" + "0" * 64)
    monkeypatch.delenv("WIZARD_POC_RUNNER_SECRET", raising=False)
    assert protections(client)["test_runs"] == "shared_key"
    monkeypatch.setenv("WIZARD_POC_RUNNER_SECRET", "runner-key")
    assert protections(client)["test_runs"] == "own_key"


def test_the_admin_sees_whether_monitoring_stores_text(client, monkeypatch):
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", raising=False)
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    monkeypatch.setenv("WIZARD_AIOPS_RECORD_TEXT", "1")
    seen = protections(client)
    assert (seen["monitoring"], seen["monitoring_text"]) == (False, False)
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://collector:4318")
    seen = protections(client)
    assert (seen["monitoring"], seen["monitoring_text"]) == (True, True)


def test_a_proxy_without_the_agents_own_pod_protects_nothing(client, monkeypatch):
    monkeypatch.delenv("WIZARD_AGENT_IMAGE", raising=False)
    monkeypatch.setenv("WIZARD_AGENT_PROXY", "http://proxy:3128")
    monkeypatch.setenv("WIZARD_AGENT_BRIDGE_SOCKET", "/run/bridge.sock")
    seen = protections(client)
    assert (seen["agent"], seen["agent_network"]) == ("container", "shared")


@pytest.mark.parametrize("name", ["agent", "agent_network", "malware_scan", "security"])
def test_the_admin_cannot_change_a_protection(client, name):
    res = put(client, **{name: False})
    assert res.status_code >= 400
