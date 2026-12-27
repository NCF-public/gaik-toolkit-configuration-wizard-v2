"""A call acts for the user whose own sign-in token it carries (wizard_api.user_token)."""

import json
import time
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from helpers import requires_postgres
from wizard_api import owner_id, session_admin, user_token
from wizard_api.models import CallTicket
from wizard_api.ownership import USER_HEADER
from wizard_api.services import call_tickets

ISSUER = "https://id.example.test/realms/gaik"
JWKS = "http://keycloak.test/certs"
KEY = "key-one"
SERVICE = "service-token"
ANN = "4b8f7a30-0000-4000-8000-000000000001"
BOB = "4b8f7a30-0000-4000-8000-000000000002"
SIGNING = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER = rsa.generate_private_key(public_exponent=65537, key_size=2048)

pytestmark = requires_postgres


def _owner(account: str) -> str:
    return owner_id.account_owner_id(account, KEY)


def _token(account: str = ANN, *, key=SIGNING, kid: str = "k1", drop=(), **claims) -> str:
    body = {
        "iss": ISSUER,
        "azp": "wizard-v2",
        "sub": account,
        "exp": int(time.time()) + 600,
        "email": "Ann@example.test",
        "email_verified": True,
        "groups": ["/wizard-user"],
        **claims,
    }
    for name in drop:
        del body[name]
    return jwt.encode(body, key, algorithm="RS256", headers={"kid": kid})


def _headers(token: str | None = None, user: str | None = None, **more) -> dict[str, str]:
    headers = {"X-Wizard-Service-Token": SERVICE, USER_HEADER: user or _owner(ANN), **more}
    if token:
        headers[user_token.USER_TOKEN_HEADER] = token
    return headers


@pytest.fixture(autouse=True)
def fetched(tmp_path, monkeypatch):
    """The check on, and the sign-in service's keys; counts the fetches."""
    monkeypatch.setenv("WIZARD_SESSION_OUTPUT_ROOT", str(tmp_path))
    monkeypatch.setenv("WIZARD_API_TOKEN", SERVICE)
    monkeypatch.setenv("WIZARD_PSEUDONYM_KEY", KEY)
    monkeypatch.setenv("WIZARD_AUTH_MODE", "proxy")
    monkeypatch.setenv("WIZARD_OIDC_ISSUER", ISSUER)
    monkeypatch.setenv("WIZARD_OIDC_JWKS_URL", JWKS)
    monkeypatch.setenv("WIZARD_OIDC_CLIENT_ID", "wizard-v2")
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(SIGNING.public_key()))
    answer = {"status": 200, "keys": [{**jwk, "kid": "k1", "use": "sig", "alg": "RS256"}]}
    calls = []

    def get(_self, url, **_kw):
        calls.append(url)
        return SimpleNamespace(status_code=answer["status"], json=lambda: {"keys": answer["keys"]})

    monkeypatch.setattr(user_token.requests.Session, "get", get)
    user_token.keys.forget()
    yield SimpleNamespace(calls=calls, answer=answer)
    user_token.keys.forget()


def _list(client, headers, user: str | None = None):
    return client.get("/sessions", params={"user_id": user or _owner(ANN)}, headers=headers)


def _create(client, account: str = ANN) -> str:
    user = _owner(account)
    res = client.post(
        "/sessions", json={"user_id": user, "title": "T"}, headers=_headers(_token(account), user)
    )
    assert res.status_code == 201, res.text
    return res.json()["id"]


def test_a_users_own_token_opens_their_sessions(client, fetched):
    session_id = _create(client)
    res = _list(client, _headers(_token()))
    assert [s["id"] for s in res.json()["sessions"]] == [session_id]
    assert fetched.calls == [JWKS]


def test_the_service_token_alone_names_nobody(client):
    session_id = _create(client)
    assert _list(client, _headers()).status_code == 401
    assert client.get(f"/sessions/{session_id}", headers=_headers()).status_code == 401
    # Also a call that names no user at all, and one to a route without a session.
    bare = {"X-Wizard-Service-Token": SERVICE}
    assert client.get(f"/sessions/{session_id}", headers=bare).status_code == 401
    assert client.get("/admin/users", headers=_headers()).status_code == 401


def test_a_token_opens_no_other_users_sessions(client):
    _create(client)
    bob = _token(BOB, email="bob@example.test")
    assert _list(client, _headers(bob, _owner(ANN))).status_code == 401
    assert _list(client, _headers(bob, _owner(BOB)), _owner(BOB)).json()["sessions"] == []


@pytest.mark.parametrize(
    "token",
    [
        "not-a-token",
        _token(key=OTHER),
        _token(kid="unknown"),
        _token(exp=1),
        _token(nbf=int(time.time()) + 600),
        _token(iss="https://id.example.test/realms/other"),
        _token(azp="another-client"),
        _token(email_verified=False),
        _token(groups=["pending"]),
        _token(groups="wizard-user"),
        _token(sub=" "),
        *(_token(drop=(name,)) for name in ("exp", "iss", "sub", "azp", "email", "groups")),
        jwt.encode({"sub": ANN}, "x" * 32, algorithm="HS256", headers={"kid": "k1"}),
    ],
)
def test_a_token_that_is_not_good_here_is_refused(client, token):
    assert _list(client, _headers(token)).status_code == 401


def test_only_an_admins_token_makes_an_admins_call(client):
    as_admin = {"X-Wizard-User-Admin": "1"}
    assert client.get("/admin/users", headers=_headers(_token(), **as_admin)).status_code == 401
    admin = _token(groups=["wizard-user", "wizard-admin"])
    assert client.get("/admin/users", headers=_headers(admin, **as_admin)).status_code == 200


def test_the_admin_claim_can_be_another(client, monkeypatch):
    monkeypatch.setenv("WIZARD_OIDC_ADMIN_CLAIM", "realm_access.roles")
    monkeypatch.setenv("WIZARD_OIDC_ADMIN", "boss")
    token = _token(realm_access={"roles": ["boss"]})
    res = client.get("/admin/users", headers=_headers(token, **{"X-Wizard-User-Admin": "1"}))
    assert res.status_code == 200


def test_the_address_a_call_brings_is_the_tokens(client):
    good = owner_id.owner_id("ann@example.test", KEY)
    for address, status in ((good, 200), (owner_id.owner_id("bob@example.test", KEY), 403)):
        res = client.post(
            "/owners/claim-account",
            json={"address_owner_id": address},
            headers=_headers(_token()),
        )
        assert res.status_code == status, res.text
    for path, field in (("/me", "email"), ("/owners/claim", "legacy_user_id")):
        res = client.post(path, json={field: "bob@example.test"}, headers=_headers(_token()))
        assert res.status_code == 403, (path, res.text)
        res = client.post(path, json={field: "Ann@example.test"}, headers=_headers(_token()))
        assert res.status_code == 200, (path, res.text)


def test_known_keys_outlast_a_sign_in_service_that_is_down(client, fetched, monkeypatch):
    assert _list(client, _headers(_token())).status_code == 200
    fetched.answer["status"] = 503
    monkeypatch.setattr(user_token, "KEYS_TTL_S", -1)
    monkeypatch.setattr(user_token, "KEYS_RETRY_S", -1)
    assert _list(client, _headers(_token())).status_code == 200
    assert len(fetched.calls) == 2


def test_without_any_keys_nobody_gets_in(client, fetched):
    fetched.answer["status"] = 503
    assert _list(client, _headers(_token())).status_code == 401
    assert _list(client, _headers(_token())).status_code == 401
    assert len(fetched.calls) == 1  # the second one does not wait for another try


def test_a_ticket_is_good_for_its_own_call_only(client, db_session):
    session_id, other = _create(client), _create(client)
    path = f"/sessions/{session_id}"
    ticket = {user_token.TICKET_HEADER: call_tickets.issue(_owner(ANN), "GET", path, 5)}
    assert client.get(path, headers=_headers(**ticket)).status_code == 200
    assert client.get(f"/sessions/{other}", headers=_headers(**ticket)).status_code == 401
    assert client.get(f"{path}/export", headers=_headers(**ticket)).status_code == 401
    assert client.delete(path, headers=_headers(**ticket)).status_code == 401
    assert client.get(path, headers=_headers(user=_owner(BOB), **ticket)).status_code == 401
    as_admin = _headers(**ticket, **{"X-Wizard-User-Admin": "1"})
    assert client.get(path, headers=as_admin).status_code == 401
    # The service token is asked for as well.
    alone = {USER_HEADER: _owner(ANN), **ticket}
    assert client.get(path, headers=alone).status_code == 401

    db_session.query(CallTicket).update({"expires_at": datetime.now(UTC) - timedelta(seconds=1)})
    db_session.commit()
    assert client.get(path, headers=_headers(**ticket)).status_code == 401
    call_tickets.issue(_owner(ANN), "GET", path, 5)
    assert db_session.query(CallTicket).count() == 1  # the old one is gone


def test_the_operators_delete_passes_with_its_ticket(client, monkeypatch):
    session_id = _create(client)

    def through_the_app(request, timeout):
        res = client.request(
            request.get_method(),
            request.full_url.split("8100", 1)[1],
            headers=dict(request.header_items()),
        )
        assert res.status_code == 204, res.text
        return SimpleNamespace(close=lambda: None)

    monkeypatch.setattr(
        session_admin.urllib.request,
        "build_opener",
        lambda *_a: SimpleNamespace(open=through_the_app),
    )
    session_admin.delete(session_id, "other")
    assert _list(client, _headers(_token())).json()["sessions"] == []


def test_a_runs_package_fetch_gets_a_ticket(client, monkeypatch):
    from test_sandbox_runner import FakeBatch, _runner

    session_id = str(uuid.uuid4())
    batch = FakeBatch()
    _runner(batch=batch).create_run(session_id, user_id=_owner(ANN))
    spec = batch.created[0]["body"]["spec"]["template"]["spec"]
    fetch = next(c for c in spec["initContainers"] if c["name"] == "fetch-poc")
    env = {e["name"]: e.get("value") for e in fetch["env"]}
    ticket = env["WIZARD_CALL_TICKET"]
    assert call_tickets.valid(ticket, _owner(ANN), "GET", f"/sessions/{session_id}/poc")
    assert "X-Wizard-Call-Ticket: ${WIZARD_CALL_TICKET:-}" in " ".join(fetch["command"])
    # The run's own code never sees it.
    assert all(ticket not in json.dumps(c) for c in spec["containers"])

    monkeypatch.delenv("WIZARD_AUTH_MODE")
    _runner(batch=batch).create_run(session_id, user_id=_owner(ANN))
    assert 'WIZARD_CALL_TICKET"' not in json.dumps(batch.created[1]["body"])


@pytest.mark.parametrize("name", ["WIZARD_OIDC_ISSUER", "WIZARD_OIDC_CLIENT_ID"])
def test_the_api_does_not_start_without_the_checks_settings(monkeypatch, name):
    monkeypatch.delenv(name)
    with pytest.raises(user_token.SettingsError, match=name):
        user_token.start()


def test_without_the_mode_calls_are_served_as_before(client, monkeypatch):
    monkeypatch.delenv("WIZARD_AUTH_MODE")
    assert _list(client, _headers()).status_code == 200


def test_the_account_id_is_the_web_apps():
    # The same vector as in solution_wizard_v2/lib/owner-id.test.ts.
    assert (
        owner_id.account_owner_id("0f8e-account", "vector-key")
        == "o_e20d39aa287b62b4de4fe0bdee573f19"
    )
