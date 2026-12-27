"""Sessions belong to the sign-in account; what its address held before moves to it once."""

import uuid

import pytest
from helpers import requires_postgres
from wizard_api import owner_id, session_admin
from wizard_api.models import BlueprintVersion, UsageTotal, WizardSession, WizardUser
from wizard_api.ownership import USER_HEADER
from wizard_api.services import gate_approval, owner_accounts, usage_caps

KEY = "key-one"
EMAIL = "alice@example.test"
ADDRESS = owner_id.owner_id(EMAIL, KEY)
FIRST = "o_" + "1" * 32
SECOND = "o_" + "2" * 32
ADMIN = {USER_HEADER: "o_" + "a" * 32, "X-Wizard-User-Admin": "1"}

pytestmark = requires_postgres


@pytest.fixture(autouse=True)
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("WIZARD_SESSION_OUTPUT_ROOT", str(tmp_path))
    monkeypatch.setenv("WIZARD_PSEUDONYM_KEY", KEY)


def _create(client, user: str) -> str:
    res = client.post(
        "/sessions", json={"user_id": user, "title": "T"}, headers={USER_HEADER: user}
    )
    assert res.status_code == 201, res.text
    return res.json()["id"]


def _claim(client, account: str, address: str = ADDRESS):
    return client.post(
        "/owners/claim-account", json={"address_owner_id": address}, headers={USER_HEADER: account}
    )


def _ids(client, user: str) -> list[str]:
    res = client.get("/sessions", params={"user_id": user}, headers={USER_HEADER: user})
    return [s["id"] for s in res.json()["sessions"]]


def test_the_first_account_gets_what_the_address_held_and_a_later_one_nothing(client, db_session):
    session_id = _create(client, ADDRESS)
    version = db_session.query(BlueprintVersion).first()
    version.author_id = ADDRESS
    db_session.commit()

    assert _claim(client, FIRST).json() == {"moved": 1}
    assert _ids(client, FIRST) == [session_id]
    db_session.expire_all()
    assert db_session.query(BlueprintVersion).first().author_id == FIRST

    # The address is given to someone else, whose account is new.
    assert _claim(client, SECOND).json() == {"moved": 0}
    assert _ids(client, SECOND) == []
    assert client.get(f"/sessions/{session_id}", headers={USER_HEADER: SECOND}).status_code == 404
    assert client.get(f"/sessions/{session_id}", headers={USER_HEADER: FIRST}).status_code == 200
    # And the first account keeps its own when it comes again.
    assert _claim(client, FIRST).json() == {"moved": 0}
    assert _ids(client, FIRST) == [session_id]


def test_the_spend_and_the_rights_given_to_the_address_go_with_it(client, db_session):
    res = client.post(
        "/admin/users", json={"owner_id": ADDRESS, "email": EMAIL, "tier": "lite"}, headers=ADMIN
    )
    assert res.status_code == 201, res.text
    client.patch(f"/admin/users/{ADDRESS}", json={"approver": True}, headers=ADMIN)
    db_session.add(
        UsageTotal(
            scope=usage_caps.USER,
            key=ADDRESS,
            cost_usd=1.5,
            period_start=usage_caps.period_start(),
        )
    )
    db_session.commit()
    # A page opened a moment earlier made the account a row of its own.
    client.post("/me", json={"email": EMAIL}, headers={USER_HEADER: FIRST})

    _claim(client, FIRST)
    db_session.expire_all()
    row = db_session.get(WizardUser, FIRST)
    assert (row.tier, row.approver, row.email) == ("lite", True, EMAIL)
    assert db_session.get(WizardUser, ADDRESS) is None
    assert usage_caps.user_spent(db_session, FIRST) == 1.5

    # Another account with the address gets none of it.
    _claim(client, SECOND)
    client.post("/me", json={"email": EMAIL}, headers={USER_HEADER: SECOND})
    db_session.expire_all()
    other = db_session.get(WizardUser, SECOND)
    assert (other.tier, other.approver) == (None, False)


def test_the_accounts_own_limits_and_rights_stay_when_the_address_has_a_row(client, db_session):
    _claim(client, FIRST)
    client.post("/me", json={"email": EMAIL}, headers={USER_HEADER: FIRST})
    given = {"tier": "advanced", "approver": True, "cap_usd": 3}
    res = client.patch(f"/admin/users/{FIRST}", json=given, headers=ADMIN)
    assert res.status_code == 200, res.text

    def values():
        db_session.expire_all()
        row = db_session.get(WizardUser, FIRST)
        return row.tier, row.approver, row.cap_usd

    # An earlier version of the web app made the address an empty row.
    client.post("/me", json={"email": EMAIL}, headers={USER_HEADER: ADDRESS})
    _claim(client, FIRST)
    assert values() == ("advanced", True, 3)
    assert db_session.get(WizardUser, ADDRESS) is None

    # A row with something in it fills only what the account lacks.
    client.patch(f"/admin/users/{FIRST}", json={"cap_usd": None}, headers=ADMIN)
    db_session.add(WizardUser(owner_id=ADDRESS, tier="lite", cap_usd=2))
    db_session.commit()
    _claim(client, FIRST)
    assert values() == ("advanced", True, 2)


def test_a_new_accounts_own_limits_stay_when_the_earlier_one_is_released(client, db_session):
    _claim(client, FIRST)
    db_session.add(WizardUser(owner_id=FIRST, tier="lite", approver=True, cap_usd=2))
    db_session.commit()
    _claim(client, SECOND)
    db_session.add(WizardUser(owner_id=SECOND, tier="advanced", cap_usd=3))
    db_session.commit()

    session_admin.main(["release-account", FIRST, "--apply"])
    _claim(client, SECOND)
    db_session.expire_all()
    row = db_session.get(WizardUser, SECOND)
    assert (row.tier, row.approver, row.cap_usd) == ("advanced", True, 3)


def test_a_listed_user_is_not_invited_again_under_the_address(client):
    _claim(client, FIRST)
    client.post("/me", json={"email": EMAIL}, headers={USER_HEADER: FIRST})
    res = client.post(
        "/admin/users", json={"owner_id": ADDRESS, "email": EMAIL, "tier": "lite"}, headers=ADMIN
    )
    assert res.status_code == 409


def test_an_earlier_approvals_name_follows_the_account_not_the_address(client, db_session):
    session_id = _create(client, SECOND)
    session = db_session.get(WizardSession, uuid.UUID(session_id))
    session.session_metadata = {
        **session.session_metadata,
        gate_approval.HISTORY_KEY: [gate_approval.history_entry("gate_1", "approve", ADDRESS)],
    }
    db_session.commit()

    def name():
        db_session.expire_all()
        view = gate_approval.view(db_session, db_session.get(WizardSession, uuid.UUID(session_id)))
        return view["history"][0]["by_name"]

    _claim(client, FIRST)
    client.post("/me", json={"email": EMAIL}, headers={USER_HEADER: FIRST})
    assert name() == EMAIL
    # The person's address changes, and the old one goes to someone else.
    _claim(client, FIRST, owner_id.owner_id("alice.new@example.test", KEY))
    client.post("/me", json={"email": "alice.new@example.test"}, headers={USER_HEADER: FIRST})
    _claim(client, "o_" + "3" * 32)
    client.post("/me", json={"email": EMAIL}, headers={USER_HEADER: "o_" + "3" * 32})
    assert name() == "alice.new@example.test"


@pytest.mark.parametrize(
    ("account", "address", "status"),
    [
        (None, ADDRESS, 400),
        (EMAIL, ADDRESS, 400),
        (ADDRESS, ADDRESS, 400),
        (FIRST, EMAIL, 422),
    ],
)
def test_a_claim_needs_two_different_owner_ids(client, account, address, status):
    headers = {USER_HEADER: account} if account else {}
    res = client.post("/owners/claim-account", json={"address_owner_id": address}, headers=headers)
    assert res.status_code == status, res.text


def test_an_operator_finds_an_accounts_sessions_by_address(client, capsys):
    session_id = _create(client, ADDRESS)
    _claim(client, FIRST)
    session_admin.main(["list", EMAIL])
    assert session_id in capsys.readouterr().out


def test_two_peoples_sessions_are_listed_apart_and_not_exported_together(client, capsys, tmp_path):
    first = _create(client, ADDRESS)
    _claim(client, FIRST)
    _claim(client, SECOND)
    second = _create(client, SECOND)

    session_admin.main(["list", EMAIL])
    lines = capsys.readouterr().out.splitlines()
    starts = [line.split()[0] for line in lines]
    assert starts[:4] == [FIRST, first, SECOND, second]
    assert lines[-1] == "2 session(s)"

    out = tmp_path / "export"
    with pytest.raises(SystemExit, match="several owners"):
        session_admin.main(["export", EMAIL, "--out", str(out)])
    assert not out.exists()
    session_admin.main(["export", FIRST, "--out", str(out)])
    assert [path.name for path in out.iterdir()] == [f"session-{first}.zip"]


def test_sessions_waiting_under_the_address_are_not_exported_with_an_accounts(
    client, capsys, tmp_path
):
    _claim(client, FIRST)
    _create(client, FIRST)
    _create(client, ADDRESS)
    with pytest.raises(SystemExit, match="several owners"):
        session_admin.main(["export", EMAIL, "--out", str(tmp_path / "export")])
    assert f"{ADDRESS}  waiting under the address  1 session(s)" in capsys.readouterr().out


def test_a_released_accounts_sessions_go_to_the_next_account(client, db_session, capsys):
    session_id = _create(client, ADDRESS)
    _claim(client, FIRST)
    session_admin.main(["release-account", EMAIL])
    assert "nothing changed" in capsys.readouterr().out
    assert _ids(client, FIRST) == [session_id]

    session_admin.main(["release-account", EMAIL, "--apply"])
    assert _ids(client, FIRST) == [] and _ids(client, ADDRESS) == [session_id]
    assert owner_accounts.accounts_of(db_session, ADDRESS) == []
    assert _claim(client, SECOND).json() == {"moved": 1}
    assert _ids(client, SECOND) == [session_id]
    db_session.expire_all()
    assert owner_accounts.current_id(db_session, FIRST) == SECOND


def test_release_does_not_guess_between_two_accounts_of_one_address(client, capsys, monkeypatch):
    session_id = _create(client, ADDRESS)
    _claim(client, FIRST)
    _claim(client, SECOND)
    alone = "o_" + "4" * 32
    _claim(client, alone, owner_id.owner_id("bob@example.test", KEY))
    with pytest.raises(SystemExit, match="several accounts"):
        session_admin.main(["release-account", EMAIL, "--apply"])
    with monkeypatch.context() as stopped:  # the web app, which has the key, is stopped
        stopped.setattr(owner_id, "owner_key", lambda: None)
        session_admin.main(["release-account", "--all", "--apply"])
    out = capsys.readouterr().out
    assert f"{FIRST}  left out" in out and f"{SECOND}  left out" in out
    assert f"{alone}  0 session(s) released" in out
    assert _ids(client, FIRST) == [session_id]
    # Named by its id, it is released.
    session_admin.main(["release-account", FIRST, "--apply"])
    assert _ids(client, ADDRESS) == [session_id]
