"""A second person's approval of a gate: who may, what they see, and what is recorded."""

import os
import uuid

import pytest
from helpers import requires_postgres
from wizard_api.models import WizardSession
from wizard_api.services import agent_service, gate_approval, session_service, user_tiers

pytestmark = requires_postgres

MAKER = "o_" + "b" * 32
APPROVER = "o_" + "c" * 32
ADMIN = "o_" + "a" * 32
OTHER = "o_" + "d" * 32


def h(owner: str, admin: bool = False) -> dict:
    return {"X-Wizard-User-Id": owner} | ({"X-Wizard-User-Admin": "1"} if admin else {})


@pytest.fixture(autouse=True)
def second_person(monkeypatch):
    monkeypatch.setenv("WIZARD_GATE_APPROVAL", "second")
    monkeypatch.setenv("WIZARD_GATE_READINESS", "off")


@pytest.fixture
def approver(db_session):
    row = user_tiers.ensure_row(db_session, APPROVER)
    row.approver = True
    row.email = "liisa@example.com"
    db_session.commit()


def at_gate(client, step: int = 4, owner: str = MAKER) -> str:
    sid = client.post(
        "/sessions",
        json={
            "user_id": owner,
            "title": "Tilaukset",
            "aiops_recording": "not_stored",
            "aiops_notice_version": 3,
        },
        headers=h(owner),
    ).json()["id"]
    assert (
        client.patch(f"/sessions/{sid}", json={"step": step}, headers=h(owner)).status_code == 200
    )
    return sid


def ask(client, sid: str, gate: int = 1, owner: str = MAKER) -> str:
    res = client.post(f"/sessions/{sid}/gates/{gate}/request-approval", headers=h(owner))
    assert res.status_code == 200, res.text
    return res.json()["approval"]["request"]["fingerprint"]


def approve(client, sid: str, fingerprint: str, who: dict, gate: int = 1, **more):
    body = {"session_id": sid, "gate": gate, "fingerprint": fingerprint, **more}
    return client.post("/approvals", json=body, headers=who)


def test_by_default_the_maker_approves_as_before(client, approver, monkeypatch) -> None:
    monkeypatch.delenv("WIZARD_GATE_APPROVAL")
    sid = at_gate(client)

    res = client.post(f"/sessions/{sid}/gates/1/request-approval", headers=h(MAKER))
    assert res.json()["detail"]["error"] == "no_second_approver"
    body = {"gate_statuses": {"gate_1": "approved"}}
    assert client.patch(f"/sessions/{sid}", json=body, headers=h(MAKER)).status_code == 200


@pytest.mark.parametrize("headers", [h(MAKER), h(MAKER, admin=True), {}])
def test_the_maker_cannot_approve_where_a_second_person_is_needed(client, approver, headers):
    sid = at_gate(client)
    body = {"gate_statuses": {"gate_1": "approved"}}

    res = client.patch(f"/sessions/{sid}", json=body, headers=headers)

    assert (res.status_code, res.json()["detail"]["error"]) == (403, "second_approver_required")
    # Nor by walking past it.
    assert client.patch(f"/sessions/{sid}", json={"step": 5}, headers=headers).status_code == 409
    # Nor through the approvers' route, approver or not.
    fingerprint = ask(client, sid)
    assert approve(client, sid, fingerprint, h(MAKER)).status_code == 404


def test_an_approver_reads_the_waiting_session_and_approves_it(
    client, db_session, approver, caplog
) -> None:
    caplog.set_level("INFO", logger="wizard_api.audit")
    sid = at_gate(client)
    assert client.get(f"/sessions/{sid}", headers=h(APPROVER)).status_code == 404
    fingerprint = ask(client, sid)

    waiting = client.get("/approvals", headers=h(APPROVER)).json()["waiting"]
    assert [(w["id"], w["gate"], w["role"], w["title"]) for w in waiting] == [
        (sid, 1, "approver", "Tilaukset")
    ]
    assert client.get(f"/sessions/{sid}", headers=h(APPROVER)).status_code == 200
    assert approve(client, sid, fingerprint, h(APPROVER)).status_code == 200

    # Approved: it leaves the approver, and the maker sees who did it.
    assert client.get("/approvals", headers=h(APPROVER)).json() == {"waiting": []}
    assert client.get(f"/sessions/{sid}", headers=h(APPROVER)).status_code == 404
    detail = client.get(f"/sessions/{sid}", headers=h(MAKER)).json()
    assert detail["gate_statuses"]["gate_1"] == "approved"
    assert detail["approval"]["wake"] == 1
    assert [(e["action"], e["by_name"]) for e in detail["approval"]["history"]] == [
        ("requested", None),
        ("approved", "liisa@example.com"),
    ]
    events = {
        r.__dict__["event.name"]: r.__dict__.get("enduser.id")
        for r in caplog.records
        if r.name == "wizard_api.audit"
    }
    # The approver's reads before and after the wait were refused, and recorded so.
    assert events == {
        "session.create": MAKER,
        "authz.denied": APPROVER,
        "gate.request": MAKER,
        "approval.read": APPROVER,
        "gate.approve": APPROVER,
    }


def test_an_approver_can_only_read(client, approver) -> None:
    """Every route of a session but the listed reads stays its maker's."""
    from wizard_api.main import app

    sid = at_gate(client)
    ask(client, sid)
    served = set()
    for path, methods in app.openapi()["paths"].items():
        if not path.startswith("/sessions/{session_id}"):
            continue
        url = path.replace("{session_id}", sid).replace("{gate}", "1")
        for name in ("run_id", "name", "case_id", "filename"):
            url = url.replace("{" + name + "}", "x")
        for method in methods:
            res = client.request(method.upper(), url, headers=h(APPROVER), json={})
            hidden = res.status_code == 404 and "session not found" in res.text
            if not hidden:
                served.add((method, path))
    assert served <= {("get", route) for route in gate_approval.READ_ROUTES}
    assert ("get", "/sessions/{session_id}") in served


def test_a_user_who_is_no_approver_sees_and_approves_nothing(client, approver) -> None:
    sid = at_gate(client)
    fingerprint = ask(client, sid)

    assert client.get("/approvals", headers=h(OTHER)).json() == {"waiting": []}
    assert client.get(f"/sessions/{sid}", headers=h(OTHER)).status_code == 404
    assert approve(client, sid, fingerprint, h(OTHER)).status_code == 404
    # An admin neither, while there is an approver who can: they see amounts, not content.
    assert client.get(f"/sessions/{sid}", headers=h(ADMIN, admin=True)).status_code == 404
    res = approve(client, sid, fingerprint, h(ADMIN, admin=True), reason="Kiire tilanne")
    assert res.status_code == 404


def test_what_changed_after_the_request_is_not_approved_unseen(client, approver) -> None:
    sid = at_gate(client)
    fingerprint = ask(client, sid)
    stored = client.post(
        f"/sessions/{sid}/messages",
        json={"user_content": "Lisää kenttä", "assistant_content": "ok"},
        headers=h(MAKER),
    )
    assert stored.status_code == 200

    # The change took the request back.
    assert client.get("/approvals", headers=h(APPROVER)).json() == {"waiting": []}
    assert approve(client, sid, fingerprint, h(APPROVER)).status_code == 404
    # Asked again, the approver's old page cannot approve the new content.
    renewed = ask(client, sid)
    assert renewed != fingerprint
    res = approve(client, sid, fingerprint, h(APPROVER))
    assert (res.status_code, res.json()["detail"]["error"]) == (409, "approval_changed")
    assert approve(client, sid, renewed, h(APPROVER)).status_code == 200


def test_nothing_is_approved_while_the_wizard_is_replying(client, approver, monkeypatch) -> None:
    sid = at_gate(client)
    fingerprint = ask(client, sid)
    monkeypatch.setattr(agent_service, "is_busy", lambda session_id: True)
    assert approve(client, sid, fingerprint, h(APPROVER)).status_code == 404


def test_an_admin_overrides_a_gate_nobody_can_approve_with_a_reason(client, caplog) -> None:
    caplog.set_level("INFO", logger="wizard_api.audit")
    sid = at_gate(client)
    fingerprint = ask(client, sid)
    admin = h(ADMIN, admin=True)
    assert client.get("/approvals", headers=admin).json()["waiting"][0]["role"] == "override"

    for reason in (None, "", "  ok "):
        res = approve(client, sid, fingerprint, admin, reason=reason)
        assert (res.status_code, res.json()["detail"]["error"]) == (422, "reason_required")
    res = approve(client, sid, fingerprint, admin, reason="Ei toista hyväksyjää vielä")
    assert res.status_code == 200

    entry = client.get(f"/sessions/{sid}", headers=h(MAKER)).json()["approval"]["history"][-1]
    assert (entry["action"], entry["reason"]) == ("overridden", "Ei toista hyväksyjää vielä")
    record = next(
        r.__dict__ for r in caplog.records if r.__dict__.get("event.name") == "gate.override"
    )
    assert record["gaik.gate.reason"] == "Ei toista hyväksyjää vielä"
    assert record["enduser.id"] == ADMIN
    assert "gaik.session.id" not in record


def test_an_admin_alone_overrides_their_own_gate(client, db_session) -> None:
    """The only approver is the maker: there is nobody else who could."""
    user_tiers.ensure_row(db_session, ADMIN, admin=True).approver = True
    db_session.commit()
    sid = at_gate(client, owner=ADMIN)
    fingerprint = ask(client, sid, owner=ADMIN)
    admin = h(ADMIN, admin=True)

    assert approve(client, sid, fingerprint, h(ADMIN), reason="Olen yksin").status_code == 404
    assert approve(client, sid, fingerprint, admin, reason="Olen yksin").status_code == 200


def test_only_the_poc_gate_needs_a_second_person_in_poc_mode(client, approver, monkeypatch):
    monkeypatch.setenv("WIZARD_GATE_APPROVAL", "poc")
    sid = at_gate(client)
    for body in (
        {"gate_statuses": {"gate_1": "approved"}, "step": 9},
        {"gate_statuses": {"gate_2": "approved"}, "step": 11},
    ):
        assert client.patch(f"/sessions/{sid}", json=body, headers=h(MAKER)).status_code == 200

    body = {"gate_statuses": {"gate_3": "approved"}}
    assert client.patch(f"/sessions/{sid}", json=body, headers=h(MAKER)).status_code == 403
    fingerprint = ask(client, sid, gate=3)
    assert approve(client, sid, fingerprint, h(APPROVER), gate=3).status_code == 200


def test_the_request_and_its_history_cannot_be_forged(client, approver) -> None:
    sid = at_gate(client)
    for key in (gate_approval.REQUEST_KEY, gate_approval.HISTORY_KEY, gate_approval.WAKE_KEY):
        res = client.patch(f"/sessions/{sid}", json={"metadata": {key: {}}}, headers=h(MAKER))
        assert res.status_code == 422


def test_a_changed_file_changes_what_is_approved(client, db_session, approver) -> None:
    sid = at_gate(client)
    session = db_session.get(WizardSession, uuid.UUID(sid))
    before = gate_approval.fingerprint(db_session, session)
    os.makedirs(session.output_dir, exist_ok=True)
    with open(os.path.join(session.output_dir, "use_case.blueprint.json"), "w") as f:
        f.write('{"business_spec": {"goal": "x"}}')
    assert gate_approval.fingerprint(db_session, session) != before


def test_a_gate_reopened_at_the_same_moment_is_not_approved_by_the_maker(
    client, db_session, approver, monkeypatch
) -> None:
    """The maker's check is of the row as it is written, not as it was read."""
    sid = at_gate(client)
    assert approve(client, sid, ask(client, sid), h(APPROVER)).status_code == 200
    lock = session_service.lock_fresh

    def reopened_meanwhile(db, session):
        lock(db, session)
        session.gate_statuses = {**session.gate_statuses, "gate_1": "pending"}
        return session

    monkeypatch.setattr(session_service, "lock_fresh", reopened_meanwhile)
    body = {"gate_statuses": {"gate_1": "approved"}}
    res = client.patch(f"/sessions/{sid}", json=body, headers=h(MAKER))
    assert (res.status_code, res.json()["detail"]["error"]) == (403, "second_approver_required")


def test_the_approved_content_is_what_the_approver_saw(
    client, db_session, approver, monkeypatch
) -> None:
    monkeypatch.setenv("WIZARD_GATE_APPROVAL", "poc")
    sid = at_gate(client)
    for body in (
        {"gate_statuses": {"gate_1": "approved"}, "step": 9},
        {"gate_statuses": {"gate_2": "approved"}, "step": 11},
    ):
        client.patch(f"/sessions/{sid}", json=body, headers=h(MAKER))
    seen = {"solution": "seen", "package": "seen", "package_scheme": 3}
    monkeypatch.setattr(session_service, "approved_content", lambda session: dict(seen))
    fingerprint = ask(client, sid, gate=3)
    assert approve(client, sid, fingerprint, h(APPROVER), gate=3).status_code == 200
    session = db_session.get(WizardSession, uuid.UUID(sid))
    db_session.refresh(session)
    assert session.session_metadata[session_service.APPROVED_CONTENT_KEY] == seen


def test_the_wizard_is_told_of_an_approval_once(client, db_session, approver, monkeypatch) -> None:
    sid = at_gate(client)
    approve(client, sid, ask(client, sid), h(APPROVER))

    def wake():
        db_session.expire_all()
        metadata = db_session.get(WizardSession, uuid.UUID(sid)).session_metadata
        return metadata[gate_approval.WAKE_KEY]

    seen: list = []

    async def busy(*args, **kwargs):
        seen.append(wake())
        raise agent_service.AgentKeyBusyError("busy")

    monkeypatch.setattr(agent_service, "get_or_create_session", busy)
    url, body = f"/sessions/{sid}/chat", {"message": "Gate 1 on hyväksytty", "wake": 1}

    # While the agent starts, another page has nothing to send; refused, it is still to be told.
    assert client.post(url, json=body, headers=h(MAKER)).status_code == 409
    assert (seen, wake()) == ([None], 1)
    # A gate nobody approved for them, or one already told of, is not sent.
    res = client.post(url, json={**body, "wake": 2}, headers=h(MAKER))
    assert (res.status_code, res.json()["detail"]["error"]) == (410, "wake_done")
    assert len(seen) == 1
