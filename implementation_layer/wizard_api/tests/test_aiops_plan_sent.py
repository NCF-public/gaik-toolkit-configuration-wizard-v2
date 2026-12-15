"""The approved blueprint goes to AIOps when its gate is approved (services/aiops_files).

A judge reads a session's plan from MLflow, so approving Gate 1 or Gate 2 sends the
active blueprint version's content as a ``wizard.file`` span of kind ``plan``.
"""

import json

from helpers import requires_postgres, write_gate_artifacts
from wizard_api import telemetry

USER = {"X-Wizard-User-Id": "plan-maker"}


def _session(client, answer: str = "stored") -> dict:
    created = client.post(
        "/sessions", json={"user_id": "plan-maker", "title": "Plan"}, headers=USER
    ).json()
    client.post(
        f"/sessions/{created['id']}/recording",
        json={"aiops_recording": answer, "notice_version": 3},
        headers=USER,
    )
    client.post(
        f"/sessions/{created['id']}/versions",
        json={"content": {"use_case": {"name": "Invoices"}}, "note": "first"},
        headers=USER,
    )
    write_gate_artifacts(created["output_dir"], through="gate_1")
    return created


def _approve_gate_1(client, session_id: str) -> None:
    res = client.patch(
        f"/sessions/{session_id}", json={"gate_statuses": {"gate_1": "approved"}}, headers=USER
    )
    assert res.status_code == 200, res.text


@requires_postgres
def test_approving_gate_1_sends_the_active_blueprint(client, file_spans, switches_on):
    created = _session(client)
    version = client.get(f"/sessions/{created['id']}", headers=USER).json()["active_version"]
    _approve_gate_1(client, created["id"])
    plans = [s for s in file_spans() if s[telemetry.FILE_KIND] == "plan"]
    assert len(plans) == 1
    (plan,) = plans
    assert plan[telemetry.FILE_NAME] == f"blueprint-v{version}.json"
    assert plan[telemetry.BLUEPRINT_VERSION] == version
    assert json.loads(plan[telemetry.FILE_CONTENT]) == {"use_case": {"name": "Invoices"}}


@requires_postgres
def test_a_session_that_is_not_stored_sends_no_plan(client, file_spans, switches_on):
    created = _session(client, answer="not_stored")
    _approve_gate_1(client, created["id"])
    assert file_spans() == []


@requires_postgres
def test_a_step_change_without_an_approval_sends_no_plan(client, file_spans, switches_on):
    created = _session(client)
    client.patch(f"/sessions/{created['id']}", json={"title": "Renamed"}, headers=USER)
    assert file_spans() == []
