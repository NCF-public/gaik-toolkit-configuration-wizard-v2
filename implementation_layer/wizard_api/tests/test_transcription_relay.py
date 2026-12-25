"""A test run's way to the organisation's own transcription server."""

import io
import json
import uuid

import yaml
from helpers import requires_postgres
from transcription_helpers import (
    ADMIN,
    KEY,
    OWNER,
    USER,
    add,
    new_session,
    package,
    ready,
)
from wizard_api.services import sandbox_runner, transcription, transcription_relay


def ref(server_id):
    from wizard_api import db

    with db.SessionLocal() as session:
        return transcription.server_with_key(session, server_id).ref


def test_a_ticket_opens_its_own_run_and_server_for_a_while():
    ticket = transcription_relay.ticket("run-1", "abcd1234")
    assert transcription_relay.read_ticket(ticket) == ("run-1", "abcd1234")
    body, _, signature = transcription_relay.ticket("run-2", "abcd1234").partition(".")
    assert transcription_relay.read_ticket(f"{body}.{ticket.partition('.')[2]}") is None
    assert transcription_relay.read_ticket(f"{body}.é") is None
    assert transcription_relay.read_ticket("") is None
    assert (
        transcription_relay.read_ticket(transcription_relay.ticket("run-1", "abcd1234", now=0))
        is None
    )


def test_the_job_gets_this_apis_address_and_a_ticket_and_no_key(monkeypatch):
    monkeypatch.setenv("WIZARD_INSTANCE_NAME", "wizard-v2-s4")
    case = str(uuid.uuid4())
    manifest = sandbox_runner.render_job_manifest(
        str(uuid.uuid4()),
        "run-1",
        "registry/runner@sha256:1",
        case_id=case,
        transcription_server="abcd1234",
    )
    spec = manifest["spec"]["template"]["spec"]
    env = {e["name"]: e.get("value") for e in spec["containers"][0]["env"]}
    # The ticket travels in the variable gaik reads a key from; it is no key itself.
    [run_ticket] = [
        e["value"] for e in spec["containers"][0]["env"] if e["name"] == "LOCAL_TRANSCRIBER_API_KEY"
    ]
    assert env["LOCAL_TRANSCRIBER_API_BASE"] == "http://wizard-v2-s4-api:8100/transcription"
    assert transcription_relay.read_ticket(run_ticket) == (
        "run-1",
        "abcd1234",
    )
    fetch = next(c for c in spec["initContainers"] if c["name"] == "fetch-poc")
    assert f'/poc?case={case}&transcription=own"' in fetch["command"][-1]


def test_a_run_on_the_cloud_model_and_a_preflight_get_neither():
    for options in ({}, {"kind": sandbox_runner.CHECK_KIND, "transcription_server": "abcd1234"}):
        manifest = sandbox_runner.render_job_manifest(
            str(uuid.uuid4()), "run-1", "registry/runner@sha256:1", **options
        )
        dumped = json.dumps(manifest)
        assert "LOCAL_TRANSCRIBER" not in dumped
        assert "transcription=own" not in dumped


def test_the_runs_config_names_the_own_server_and_keeps_the_rest(tmp_path):
    poc = package(tmp_path, governance={"external_model_api_allowed": False})
    settings = yaml.safe_load(
        transcription_relay.config_for_own_server(
            (poc / "config.yaml").read_text(), "wizard-v2-api"
        )
    )
    assert settings["stages"]["transcription"] == {
        "provider": "azure",
        "transcription_model": "whisper_local",
    }
    assert settings["models"] == {"transcription": "whisper_local"}
    assert settings["governance"] == {
        "external_model_api_allowed": False,
        "local_endpoints": ["wizard-v2-api"],
    }


def test_odd_values_in_the_config_are_left_out():
    text = """
stages: {transcription: {model: gpt-4o-transcribe}}
governance: {local_endpoints: [a.example, [x, y], 5]}
"""
    settings = yaml.safe_load(transcription_relay.config_for_own_server(text, "api"))
    assert settings["governance"]["local_endpoints"] == ["a.example", "api"]
    assert settings["stages"]["transcription"] == {"transcription_model": "whisper_local"}
    for odd in ("5", "true", "{a: 1}"):
        transcription_relay.config_for_own_server(f"governance: {{local_endpoints: {odd}}}", "api")


@requires_postgres
def test_a_run_goes_to_the_chosen_server_or_does_not_start(
    client, db_session, tmp_path, data_key, runs
):
    session = ready(db_session, tmp_path)
    assert client.post(f"/sessions/{session}/runs", headers=USER).status_code in (200, 201, 202)
    assert runs == [None]
    server = add(client).json()["saved"]
    path = f"/sessions/{session}/transcription"
    client.put(path, json={"service": server}, headers=USER)
    client.post(f"/sessions/{session}/runs", headers=USER)
    assert runs[-1].startswith(f"{server}-")
    client.delete(f"/admin/transcription/servers/{server}", headers=ADMIN)
    refused = client.post(f"/sessions/{session}/runs", headers=USER)
    assert refused.status_code == 409
    assert refused.json()["detail"]["error"] == "transcription_not_chosen"
    assert len(runs) == 2


@requires_postgres
def test_a_case_goes_to_the_chosen_server(client, db_session, tmp_path, data_key, runs):
    from wizard_api.services import case_service

    session = ready(db_session, tmp_path)
    server = add(client).json()["saved"]
    client.put(f"/sessions/{session}/transcription", json={"service": server}, headers=USER)
    case = case_service.create_case(str(tmp_path), created_by=OWNER)["id"]
    case_service.inputs_dir(str(tmp_path), case).mkdir(parents=True, exist_ok=True)
    (case_service.inputs_dir(str(tmp_path), case) / "call.wav").write_bytes(b"x")
    res = client.post(f"/sessions/{session}/cases/{case}/submit", json={}, headers=USER)
    assert res.status_code < 300, res.text
    assert runs[-1].startswith(f"{server}-")


@requires_postgres
def test_a_runs_recording_reaches_the_server_with_the_servers_key(
    client, data_key, whisper, monkeypatch
):
    monkeypatch.setenv("WIZARD_API_TOKEN", "service-token")
    admin = {**ADMIN, "X-Wizard-Service-Token": "service-token"}
    body = {"name": "W", "address": whisper.address, "processed": "own", "key": KEY}
    server = client.post("/admin/transcription/servers", json=body, headers=admin).json()["saved"]
    ticket = transcription_relay.ticket("run-way", ref(server))
    files = {"file": ("call.wav", b"sound")}

    res = client.post("/transcription/transcribe", files=files, headers={"key": ticket})
    assert res.json() == {"text": "hei", "segments": []}
    assert whisper.seen[-1][1] == KEY and b"sound" in whisper.seen[-1][3]
    assert ticket.encode() not in whisper.seen[-1][3]

    sent = len(whisper.seen)
    for headers in ({}, {"key": "x.y"}, {"X-Wizard-Service-Token": "service-token"}):
        res = client.post("/transcription/transcribe", files=files, headers=headers)
        assert res.status_code == 401
    monkeypatch.setattr(transcription_relay, "MAX_CALLS_PER_RUN", 1)
    assert not transcription_relay._sending
    res = client.post("/transcription/transcribe", files=files, headers={"key": ticket})
    assert res.status_code == 429
    assert len(whisper.seen) == sent
    assert transcription_relay.notes("run-way") == {
        "failed": "This run has sent too many recordings."
    }

    # Moved to an external service since the run began.
    ticket = transcription_relay.ticket("run-moved", ref(server))
    client.put(
        f"/admin/transcription/servers/{server}",
        json={**body, "processed": "external"},
        headers=admin,
    )
    res = client.post("/transcription/transcribe", files=files, headers={"key": ticket})
    assert res.status_code == 409
    assert len(whisper.seen) == sent


@requires_postgres
def test_a_recording_over_the_limit_is_not_passed_on(client, data_key, whisper, monkeypatch):
    server = add(client, whisper.address).json()["saved"]
    monkeypatch.setattr("wizard_api.routers.transcription.MAX_BODY_BYTES", 10)
    res = client.post(
        "/transcription/transcribe",
        files={"file": ("call.wav", b"x" * 100)},
        headers={"key": transcription_relay.ticket("run-large", ref(server))},
    )
    assert res.status_code == 413 and not whisper.seen


@requires_postgres
def test_the_package_for_an_own_server_differs_in_its_config_only(client, db_session, tmp_path):
    import zipfile

    session = new_session(db_session, tmp_path)
    (tmp_path / "poc" / "requirements.txt").write_text("gaik\n")
    (tmp_path / "poc" / "README.md").write_text("# PoC\n")

    def fetch(query):
        res = client.get(f"/sessions/{session}/poc{query}", headers=USER)
        assert res.status_code == 200, res.text
        with zipfile.ZipFile(io.BytesIO(res.content)) as archive:
            return {n: archive.read(n) for n in archive.namelist() if n != "poc/AI-GENERATED.json"}

    plain, own = fetch(""), fetch("?transcription=own")
    assert [n for n in plain if plain[n] != own[n]] == ["poc/config.yaml"]
    stage = yaml.safe_load(own["poc/config.yaml"])["stages"]["transcription"]
    assert stage["transcription_model"] == "whisper_local"
