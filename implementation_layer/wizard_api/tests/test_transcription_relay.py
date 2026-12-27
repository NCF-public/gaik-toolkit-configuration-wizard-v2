"""A test run's way to the organisation's own transcription server."""

import dataclasses
import io
import json
import threading
import uuid

import pytest
import yaml
from fastapi import HTTPException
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
    told = transcription_relay.notes("run-way")
    assert told["failed"] == told["reason"] == "This run has sent too many recordings."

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


@requires_postgres
@pytest.mark.parametrize("change", ["removed", "external"])
def test_a_server_changed_while_a_run_starts_does_not_send_it_to_the_cloud(
    client, db_session, tmp_path, data_key, runs, monkeypatch, change
):
    from wizard_api.services import case_service

    session = ready(db_session, tmp_path)
    server = add(client).json()["saved"]
    client.put(f"/sessions/{session}/transcription", json={"service": server}, headers=USER)
    case = case_service.create_case(str(tmp_path), created_by=OWNER)["id"]
    case_service.inputs_dir(str(tmp_path), case).mkdir(parents=True, exist_ok=True)
    (case_service.inputs_dir(str(tmp_path), case) / "call.wav").write_bytes(b"x")
    seen = transcription.session_view

    def then_changed(patch):
        def view(*args):
            shown = seen(*args)
            now = [dataclasses.replace(s, processed="external") for s in listed(args[0])]
            patch.setattr(transcription, "servers", lambda db: now if change == "external" else [])
            return shown

        return view

    listed = transcription.servers
    for path in (f"/sessions/{session}/runs", f"/sessions/{session}/cases/{case}/submit"):
        with monkeypatch.context() as patch:
            patch.setattr(transcription, "session_view", then_changed(patch))
            res = client.post(path, json={}, headers=USER)
        assert res.status_code == 409, res.text
        assert res.json()["detail"]["error"] == "transcription_not_chosen"
    assert runs == []


def test_an_own_server_without_its_address_is_not_the_cloud():
    from wizard_api.routers.sessions import own_server

    assert own_server(None) is None
    assert own_server({"id": transcription.CLOUD, "ref": None}) is None
    with pytest.raises(HTTPException) as refused:
        own_server({"id": "abcd1234", "ref": None})
    assert refused.value.status_code == 409


HTTP_ERROR = (
    "requests.exceptions.HTTPError: 502 Server Error: Bad Gateway for url: "
    "http://wizard-v2-api:8100/transcription/transcribe"
)


@requires_postgres
def test_a_failed_run_and_case_say_why_the_recording_was_not_transcribed(
    client, data_key, whisper, tmp_path
):
    from types import SimpleNamespace

    from wizard_api.services import case_service, run_context

    server = add(client, whisper.address, key="wrong-key").json()["saved"]
    files = {"file": ("call.wav", b"sound")}

    def send(run):
        ticket = transcription_relay.ticket(run, ref(server))
        return client.post("/transcription/transcribe", files=files, headers={"key": ticket})

    assert send("run-why").status_code == 502
    why = "The transcription service did not accept its key. Ask your administrator."
    assert case_service.run_failure_message("failed", HTTP_ERROR, None, "run-why") == why
    status = SimpleNamespace(phase="failed", exit_code=1, message=None)
    assert run_context.save(str(tmp_path), "run-why", status, HTTP_ERROR)["failure_reason"] == why

    case = case_service.create_case(str(tmp_path), created_by=OWNER)["id"]
    case_service.save_input(str(tmp_path), case, "call.wav", b"x")
    case_service.mark_submitted(str(tmp_path), case, run_id="run-why", role="user", note="")
    settled = case_service.finish_run(
        str(tmp_path), case, phase="failed", log=HTTP_ERROR, message=None, spec=None
    )
    assert settled["run_message"] == why

    # A later recording that was transcribed: the run failed for a reason of its own.
    client.put(
        f"/admin/transcription/servers/{server}",
        json={"name": "W", "address": whisper.address, "processed": "own", "key": KEY},
        headers=ADMIN,
    )
    assert send("run-why").status_code == 200
    assert case_service.run_failure_message("failed", "KeyError: 'x'", None, "run-why") == (
        "KeyError: 'x'"
    )
    assert transcription_relay.notes("run-why")["failed"] == why


@requires_postgres
@pytest.mark.parametrize("places", ["_places", "_uploads"])
def test_a_recording_waits_for_a_free_place(client, data_key, whisper, monkeypatch, places):
    from wizard_api.routers import transcription as router

    server = add(client, whisper.address).json()["saved"]
    full = threading.BoundedSemaphore(1)
    monkeypatch.setattr(router, places, full)
    files = {"file": ("call.wav", b"sound")}

    def send(run):
        ticket = transcription_relay.ticket(run, ref(server))
        return client.post("/transcription/transcribe", files=files, headers={"key": ticket})

    full.acquire()
    freed = threading.Timer(0.6, full.release)
    freed.start()
    assert send(f"run-waits{places}").status_code == 200
    freed.join()

    full.acquire()
    monkeypatch.setattr(router, "WAIT_S", 0.3)
    assert send(f"run-late{places}").status_code == 503
    full.release()
    assert len(whisper.seen) == 1
