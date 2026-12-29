"""Transcription services: the admin's list, the user's choice, and a run's way to an own server."""

import ast
import io
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from helpers import requires_postgres
from sqlalchemy import text
from transcription_helpers import (
    ADMIN,
    KEY,
    OTHER,
    OWNER,
    RUN_POC,
    USER,
    add,
    new_session,
    package,
    ready,
)
from wizard_api import config
from wizard_api.services import artifact_sync, poc_service, transcription
from wizard_api.services.org_settings import SettingError

# --- the address ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "address",
    [
        "whisper",
        "ftp://whisper.example.org",
        "https://user:pw@whisper.example.org",
        "https://whisper.example.org/?a=b",
        "https://whisper.example.org/#x",
        "https://whisper.example.org\\@evil.example",
        "https://",
        "https://whisper.example.org:99999",
    ],
)
def test_an_address_that_is_not_a_servers_is_refused(address):
    with pytest.raises(SettingError) as refused:
        transcription.clean_address(address)
    assert refused.value.code == "address"


def test_plain_http_is_only_for_a_host_the_installation_lists(monkeypatch):
    with pytest.raises(SettingError) as refused:
        transcription.clean_address("http://whisper.internal:8080")
    assert refused.value.code == "address_http"
    monkeypatch.setenv(transcription.HOSTS_ENV, "whisper.internal")
    assert transcription.clean_address("http://whisper.internal:8080/") == (
        "http://whisper.internal:8080"
    )


@pytest.mark.parametrize(
    ("ip", "listed", "allowed"),
    [
        ("10.1.2.3", False, False),
        ("10.1.2.3", True, True),
        ("127.0.0.1", False, False),
        ("::ffff:10.1.2.3", False, False),
        ("169.254.169.254", True, False),
        ("93.184.216.34", False, True),
        ("64:ff9b::a9fe:a9fe", True, False),
        ("64:ff9b::a01:203", False, False),
        ("::a9fe:a9fe", True, False),
        ("2002:a9fe:a9fe::", True, False),
        ("fd00:ec2::254", True, False),
        ("168.63.129.16", False, False),
        ("2606:2800:220:1::1", False, True),
    ],
)
def test_a_name_that_leads_inside_needs_to_be_listed(monkeypatch, ip, listed, allowed):
    monkeypatch.setenv(transcription.HOSTS_ENV, "whisper.example.org" if listed else "")
    monkeypatch.setattr(
        transcription.socket, "getaddrinfo", lambda *a, **k: [(0, 0, 0, "", (ip, 443))]
    )
    if allowed:
        transcription._check_reachable("https://whisper.example.org")
        return
    with pytest.raises(transcription.ServerError) as refused:
        transcription._check_reachable("https://whisper.example.org")
    assert refused.value.code == "not_listed"


MODULE = """
pipeline = AudioToStructuredData(api_config=audio)
ctor = {options}
pipeline.run(file_path=call, transcriber_ctor=ctor)
"""


# --- the package -----------------------------------------------------------------------


def test_an_import_alone_does_not_take_an_own_server(tmp_path):
    code = RUN_POC.replace("**local_transcriber_options(config, audio)", "")
    made = transcription.package(str(package(tmp_path, code=code)))
    assert made.transcribes and not made.takes_own


def test_a_slow_answer_ends_at_the_deadline(monkeypatch):
    class Slow(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.end_headers()
            for _ in range(40):
                try:
                    self.wfile.write(b" ")
                except OSError:
                    return
                time.sleep(0.1)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Slow)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv(transcription.HOSTS_ENV, "127.0.0.1")
    address = f"http://127.0.0.1:{server.server_port}"
    began = time.monotonic()
    with pytest.raises(transcription.ServerError) as ended:
        transcription.transcribe(
            transcription.Server("abcd1234", "w", address, (), "own", KEY),
            io.BytesIO(b"x"),
            "a/b",
            0.5,
        )
    assert ended.value.code == "unreachable" and time.monotonic() - began < 2
    server.shutdown()
    server.server_close()


# --- the admin's list --------------------------------------------------------------------


@requires_postgres
def test_a_key_is_stored_encrypted_and_never_given_out(client, db_session, data_key, caplog):
    added = add(client)
    assert added.status_code == 201, added.text
    listed = client.get("/admin/transcription", headers=ADMIN)
    assert KEY not in added.text + listed.text + caplog.text
    assert listed.json()["servers"][0]["name"] == "Own Whisper"
    stored = db_session.execute(
        text("SELECT secret::text FROM wizard_settings WHERE name LIKE 'transcription:%'")
    ).scalar_one()
    assert KEY not in stored and "_enc" in stored


@requires_postgres
def test_only_an_admin_reads_or_changes_the_list(client, data_key):
    server = add(client).json()["saved"]
    assert client.get("/admin/transcription", headers=USER).status_code == 403
    for method, path in (
        ("put", "/admin/transcription"),
        ("post", "/admin/transcription/servers"),
        ("put", f"/admin/transcription/servers/{server}"),
        ("delete", f"/admin/transcription/servers/{server}"),
        ("post", f"/admin/transcription/servers/{server}/test"),
    ):
        body = {"json": {"cloud": False, "name": "x", "address": "https://x", "processed": "own"}}
        res = getattr(client, method)(path, headers=USER, **({} if method == "delete" else body))
        assert res.status_code == 403, path


@requires_postgres
def test_a_new_address_needs_its_key_again(client, data_key):
    server = add(client).json()["saved"]
    path = f"/admin/transcription/servers/{server}"
    body = {"name": "Renamed", "address": "https://whisper.example.org", "processed": "own"}
    assert client.put(path, json=body, headers=ADMIN).json()["servers"][0]["name"] == "Renamed"
    moved = client.put(path, json={**body, "address": "https://other.example"}, headers=ADMIN)
    assert moved.json()["detail"]["error"] == "key_needed"
    moved = client.put(
        path, json={**body, "address": "https://other.example", "key": "k2"}, headers=ADMIN
    )
    assert moved.json()["servers"][0]["address"] == "https://other.example"


@requires_postgres
def test_without_a_data_key_or_when_locked_nothing_is_saved(client, monkeypatch):
    monkeypatch.delenv("WIZARD_DATA_KEYS", raising=False)
    config.forget_consumed_secret("WIZARD_DATA_KEYS")
    assert add(client).json()["detail"]["error"] == "no_data_key"
    monkeypatch.setenv("WIZARD_LOCKED_SETTINGS", "transcription")
    assert add(client).json()["detail"]["error"] == "locked"


@requires_postgres
def test_the_connection_test_says_what_is_wrong(client, data_key, whisper):
    def tried(server):
        res = client.post(f"/admin/transcription/servers/{server}/test", headers=ADMIN)
        return res.json()["result"]

    good = add(client, whisper.address).json()["saved"]
    assert tried(good) == "ok"
    path, key, content_type, body = whisper.seen[0]
    assert (path, key) == ("/transcribe", KEY)
    assert content_type.startswith("multipart/form-data") and b"RIFF" in body
    assert tried(add(client, whisper.address, name="Bad", key="wrong").json()["saved"]) == "refused"
    whisper.handler.status = 302
    assert tried(good) == "failed"
    assert [seen[0] for seen in whisper.seen].count("/elsewhere") == 0
    whisper.handler.status = 500
    assert tried(good) == "failed"
    for from_a_proxy in (502, 503, 504):
        whisper.handler.status = from_a_proxy
        assert tried(good) == "unreachable"
    gone = add(client, "http://127.0.0.1:1", name="Gone").json()["saved"]
    assert tried(gone) == "unreachable"


# --- the user's choice --------------------------------------------------------------------


@requires_postgres
def test_the_cloud_model_is_the_choice_until_an_admin_says_otherwise(client, db_session, tmp_path):
    view = client.get(
        f"/sessions/{new_session(db_session, tmp_path)}/transcription", headers=USER
    ).json()
    assert view["chosen"] == "cloud"
    assert [s["id"] for s in view["services"]] == ["cloud"]


@requires_postgres
def test_the_users_choice_stands_and_a_gone_service_is_not_replaced(
    client, db_session, tmp_path, data_key
):
    server = add(client).json()["saved"]
    path = f"/sessions/{new_session(db_session, tmp_path)}/transcription"
    assert client.get(path, headers=USER).json()["chosen"] == "cloud"
    chosen = client.put(path, json={"service": server}, headers=USER)
    assert chosen.json()["chosen"] == server
    assert "whisper.example.org" not in chosen.text
    removed = client.delete(f"/admin/transcription/servers/{server}", headers=ADMIN)
    assert removed.status_code == 204
    view = client.get(path, headers=USER).json()
    assert view["chosen"] is None and view["choice_gone"]


@requires_postgres
def test_an_external_service_is_refused_where_none_is_allowed(
    client, db_session, tmp_path, data_key
):
    own = add(client).json()["saved"]
    external = add(client, name="Hosted", processed="external").json()["saved"]
    session = new_session(db_session, tmp_path, governance={"external_model_api_allowed": False})
    path = f"/sessions/{session}/transcription"
    view = client.get(path, headers=USER).json()
    assert view["chosen"] == own and not view["text_may_leave"]
    for service in ("cloud", external):
        res = client.put(path, json={"service": service}, headers=USER)
        assert res.json()["detail"]["error"] == "transcription_not_allowed"


@requires_postgres
def test_another_users_session_is_not_found(client, db_session, tmp_path):
    path = f"/sessions/{new_session(db_session, tmp_path)}/transcription"
    other = {"X-Wizard-User-Id": OTHER}
    assert client.get(path, headers=other).status_code == 404
    assert client.put(path, json={"service": "cloud"}, headers=other).status_code == 404


@pytest.mark.parametrize(
    "governance",
    [
        {"external_model_api_allowed": False},
        {"external_model_api_allowed": "false"},
        {"external_model_api_allowed": 0},
        {"local_processing_required": True},
        ["not a mapping"],
    ],
)
def test_flags_that_do_not_plainly_allow_forbid(tmp_path, governance):
    assert transcription.package(str(package(tmp_path, governance=governance))).external_forbidden


def test_the_blueprint_forbids_although_the_package_does_not_say_so(tmp_path):
    poc = str(package(tmp_path))
    assert not transcription.package(poc).external_forbidden
    draft = {"governance": {"data_handling": {"external_model_api_allowed": False}}}
    assert transcription.package(poc, draft).external_forbidden
    (tmp_path / "poc" / "config.yaml").write_text("a: [")
    assert transcription.package(poc).external_forbidden


@pytest.mark.parametrize(
    "code",
    [
        "SourceNormalizer(config)",
        "MultiSourceReportGenerator(config)",
        "client.audio.transcriptions.create(model='x', file=f)",
        RUN_POC.replace(
            "Transcriber(audio, ", "Transcriber(audio, transcription_model='whisper', "
        ),
        "ReportWriter(config)",
        "ParallelTranscriber(**local_transcriber_options(config, audio))",
        RUN_POC + "Transcriber(audio).transcribe(second)",
        RUN_POC + "options = {'transcription_model': 'gpt-4o-transcribe'}",
        RUN_POC + "MODEL = 'whisper-1'\nTranscriber(audio, transcription_model=MODEL, **options)",
        RUN_POC + "make = Transcriber\nmake(audio)",
        RUN_POC + "from gaik.software_components.transcriber import Transcriber as T\nT(audio)",
        MODULE.format(options="{'language': 'fi'}"),
        MODULE.format(
            options="{'transcription_model': 'whisper-1', "
            "**local_transcriber_options(config, audio)}"
        ),
        MODULE.format(options="{**local_transcriber_options(config, audio)}")
        + "pipeline.run(file_path=second)",
    ],
)
def test_code_that_would_not_use_the_own_server_is_known(tmp_path, code):
    made = transcription.package(str(package(tmp_path, code=code)))
    assert made.transcribes and not made.takes_own


@pytest.mark.parametrize(
    "code",
    [
        RUN_POC,
        MODULE.format(options="{'language': 'fi', **local_transcriber_options(config, audio)}"),
        MODULE.format(options="local_transcriber_options(config, audio)"),
        "own = local_transcriber_options(config, audio)\n"
        "Transcriber(audio, transcription_model='whisper_local', **own)",
    ],
)
def test_code_that_hands_on_the_own_servers_options_can_use_it(tmp_path, code):
    assert transcription.package(str(package(tmp_path, code=code))).takes_own


SKILL = Path(__file__).parents[2] / "solution_wizard"


@pytest.mark.parametrize("template", ["audio_to_structured", "hybrid_*", "_generic"])
def test_the_wizards_own_templates_are_read_right(tmp_path, template):
    [source] = (SKILL / "templates" / "poc").glob(f"{template}/run_poc.py.tmpl")
    code = re.sub(r"\$\{\w+\}", "", source.read_text(encoding="utf-8"))
    ast.parse(code)
    if template == "_generic":  # it only imports the options
        code += "\nTranscriber(audio, **local_transcriber_options(config, audio))\n"
    assert transcription.package(str(package(tmp_path, code=code))).takes_own


requires_scaffolder = pytest.mark.skipif(
    not poc_service.solution_wizard_available(), reason="solution_wizard is not installed"
)


def _generated(tmp_path, module, kind):
    """A whole package as the wizard writes it, with the files every package gets."""
    draft = {
        "use_case": {"id": "uc", "name": "Notes", "description": "Notes.", "domain": "service"},
        "technical_spec": {"input_types": [kind]},
        "target_output_spec": {
            "schema_name": "Notes",
            "fields": ["topic"],
            "field_types": {"topic": "str"},
        },
        "components": {
            "selected_modules": [{"id": module, "name": module}],
            "selected_building_blocks": [],
        },
        "models": {"provider": "azure", "extraction_model": "chat", "transcription_model": "audio"},
    }
    path = artifact_sync.artifact_path(str(tmp_path), artifact_sync.DRAFT_BLUEPRINT_FILE)
    Path(path).write_text(json.dumps(draft), encoding="utf-8")
    poc_service.generate_poc(
        {"use_case": {"title": "Notes"}}, session_id="notes", output_dir=str(tmp_path)
    )
    assert (tmp_path / "poc" / "poc_output.py").is_file()
    return str(tmp_path / "poc")


@requires_scaffolder
def test_a_package_the_wizard_writes_can_use_an_own_server(tmp_path):
    made = transcription.package(_generated(tmp_path, "audio_to_structured_data", "audio"))
    assert made.transcribes and made.takes_own


@requires_scaffolder
def test_a_package_without_audio_does_not_transcribe(tmp_path):
    poc = _generated(tmp_path, "documents_to_structured_data", "pdf")
    assert not transcription.package(poc).transcribes


def test_a_component_named_only_in_a_comment_or_a_docstring_does_not_count(tmp_path):
    note = '"""Not for ReportWriter."""\n# Nor MultiSourceReportGenerator.\n'
    helper = note + "def shown():\n    " + '"""SourceNormalizer, ParallelTranscriber."""\n'
    assert transcription.package(str(package(tmp_path, code=helper + RUN_POC))).takes_own
    assert not transcription.package(str(package(tmp_path, code=helper))).transcribes
    # Used by its name in a string, or in code that does not parse, it does.
    for code in ('getattr(gaik, "ReportWriter")(config)', "ReportWriter(config"):
        made = transcription.package(str(package(tmp_path, code=RUN_POC + code)))
        assert made.transcribes and not made.takes_own


@pytest.mark.parametrize(
    "code",
    [
        'exec("""\nfrom gaik.report import *\nReportWriter(config).run()\n""")\n',
        'exec(f"""\nReportWriter({config}).run()\n""")\n',
        'exec(b"""\n\taudio.transcriptions.create()\n""")\n',
        'names = """\n\tReportWriter\n""".split()\n',
    ],
)
def test_a_component_at_the_start_of_a_line_in_a_string_counts(tmp_path, code):
    assert transcription.package(str(package(tmp_path, code=code))).transcribes
    assert not transcription.package(str(package(tmp_path, code=RUN_POC + code))).takes_own


def test_code_nested_too_deep_to_parse_is_read_whole(tmp_path):
    code = "x = " + "-" * 50000 + "1  # ReportWriter\n"
    assert transcription._code_only(code) == code


def test_every_part_of_gaik_that_transcribes_is_recognised(tmp_path):
    registry = SKILL / "registries" / "gaik_component_registry.json"
    entries = json.loads(registry.read_text(encoding="utf-8"))
    names = {e["name"] for e in entries if "Transcriber" in e["uses_components"]}
    assert {"ReportWriter", "AudioToStructuredData"} <= names
    for name in names | {"Transcriber", "ParallelTranscriber"}:
        made = transcription.package(str(package(tmp_path, code=f"{name}(config)")))
        assert made.transcribes, name
        assert not made.takes_own, name


@requires_postgres
def test_a_default_that_is_gone_or_unusable_does_not_become_the_cloud(
    client, db_session, tmp_path, data_key
):
    server = add(client).json()["saved"]
    body = {"cloud": True, "default": server}
    assert client.put("/admin/transcription", json=body, headers=ADMIN).json()["default"] == server
    session = new_session(db_session, tmp_path)
    path = f"/sessions/{session}/transcription"
    assert client.get(path, headers=USER).json()["chosen"] == server
    package(tmp_path, code=RUN_POC.replace("**local_transcriber_options(config, audio)", ""))
    assert client.get(path, headers=USER).json()["chosen"] is None
    package(tmp_path)
    client.delete(f"/admin/transcription/servers/{server}", headers=ADMIN)
    assert client.get("/admin/transcription", headers=ADMIN).json()["default"] is None
    assert client.get(path, headers=USER).json()["chosen"] is None


@requires_postgres
@pytest.mark.parametrize(("recording", "starts"), [("call.wav", False), ("report.pdf", True)])
def test_the_cloud_model_turned_off_stops_only_runs_with_a_recording(
    client, db_session, tmp_path, runs, recording, starts
):
    session = ready(db_session, tmp_path, recording)
    client.put("/admin/transcription", json={"cloud": False}, headers=ADMIN)
    res = client.post(f"/sessions/{session}/runs", headers=USER)
    assert (res.status_code != 409, len(runs)) == (starts, int(starts))


@requires_postgres
def test_a_recording_in_a_folder_is_noticed(client, db_session, tmp_path, runs):
    session = ready(db_session, tmp_path, "poc_input_bundle.json")
    client.put("/admin/transcription", json={"cloud": False}, headers=ADMIN)
    folder = tmp_path / "poc" / "sample_input" / "input"
    folder.mkdir()
    (folder / ".gitkeep").write_text("")
    path = f"/sessions/{session}/transcription"
    assert not client.get(path, headers=USER).json()["recording_in_folder"]
    (folder / "call.wav").write_bytes(b"x")
    assert client.get(path, headers=USER).json()["recording_in_folder"]
    res = client.post(f"/sessions/{session}/runs", headers=USER)
    assert res.json()["detail"]["error"] == "transcription_not_set_up"
    assert runs == []


@requires_postgres
def test_a_recording_among_the_packages_documents_counts_in_a_case(
    client, db_session, tmp_path, runs
):
    from wizard_api.services import case_service

    session = ready(db_session, tmp_path, "query.json")
    client.put("/admin/transcription", json={"cloud": False}, headers=ADMIN)
    folder = tmp_path / "poc" / "sample_input" / "corpus"
    folder.mkdir()
    (folder / "call.wav").write_bytes(b"x")
    (folder / "manifest.json").write_text(json.dumps([{"file": "call.wav"}]))
    case = case_service.create_case(str(tmp_path), created_by=OWNER)["id"]
    case_service.save_input(str(tmp_path), case, "question.json", b"{}")
    res = client.post(f"/sessions/{session}/cases/{case}/submit", json={}, headers=USER)
    assert res.status_code == 409, res.text
    assert res.json()["detail"]["error"] == "transcription_not_set_up"
    assert runs == []
