"""What changed in the package since the latest test run, shown before the next one."""

import os
import time
import uuid

import pytest
from helpers import requires_postgres
from sqlalchemy import text
from test_run_package import _session_at_the_poc_step, _write_package
from wizard_api import data_crypto
from wizard_api.models import RunPackage
from wizard_api.ownership import USER_HEADER
from wizard_api.services import poc_service, run_changes, sandbox_runner


@pytest.fixture
def sandbox(monkeypatch):
    monkeypatch.setattr(sandbox_runner, "kubernetes_available", lambda: True)
    monkeypatch.setenv("WIZARD_POC_RUNNER_IMAGE", "runner:test")


def _write(poc: str, name: str, data: str | bytes) -> None:
    path = os.path.join(poc, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data.encode() if isinstance(data, str) else data)


def _mend(poc: str) -> None:
    with open(os.path.join(poc, "run_poc.py"), "a", encoding="utf-8") as fh:
        fh.write("print('mended')\n")


def _changes(before: dict, poc: str) -> dict[str, dict]:
    return {c["path"]: c for c in run_changes.changes(before, run_changes.files_of(poc))}


def test_changed_added_and_removed_files_are_listed_with_their_lines(tmp_path) -> None:
    poc = _write_package(str(tmp_path))
    _write(poc, "helpers.py", "x = 1\n")
    before = run_changes.files_of(poc)
    _write(
        poc, "run_poc.py", "import os\nfrom gaik.software_components.extractor import Extractor\n"
    )
    _write(poc, "labels.json", "{}\n")
    os.remove(os.path.join(poc, "helpers.py"))

    found = _changes(before, poc)

    assert {name: c["status"] for name, c in found.items()} == {
        "helpers.py": "removed",
        "run_poc.py": "changed",
        "labels.json": "added",
    }
    assert found["run_poc.py"]["added"] == 1 and found["run_poc.py"]["removed"] == 0
    assert "+import os" in found["run_poc.py"]["diff"].split("\n")
    assert found["helpers.py"]["diff"].split("\n")[1:] == ["-x = 1", "-"]
    # The code comes first.
    assert [c["code"] for c in found.values()] == [True, True, False]


def test_every_change_to_the_tested_package_is_listed(tmp_path) -> None:
    """The list and the package's version cover the same files, so no change goes unseen."""
    poc = _write_package(str(tmp_path))
    for name in (
        "prompts/answer.md",
        "data/a.bin",
        "config.yaml",
        "new_module.py",
        "templates/t.txt",
    ):
        before, version = run_changes.files_of(poc), poc_service.package_version(poc)
        _write(poc, name, b"\x00\x01" + name.encode())
        assert poc_service.package_version(poc) != version
        assert list(_changes(before, poc)) == [name]


def test_what_a_run_does_not_read_is_no_change(tmp_path) -> None:
    poc = _write_package(str(tmp_path))
    before = run_changes.files_of(poc)
    _write(poc, "sample_input/a.txt", "material")
    _write(poc, "output/result.json", "{}")
    _write(poc, "README.md", "# Other\n")
    assert _changes(before, poc) == {}


def test_a_file_that_cannot_be_shown_is_still_listed(tmp_path) -> None:
    poc = _write_package(str(tmp_path))
    _write(poc, "data.bin", b"\xff\x00")
    _write(poc, "large.py", "x = 1\n" * 60_000)
    before = run_changes.files_of(poc)
    _write(poc, "data.bin", b"\xff\x01")
    _write(poc, "large.py", "x = 2\n" * 60_000)
    found = _changes(before, poc)
    assert set(found) == {"data.bin", "large.py"}
    assert all(c["diff"] is None and c["added"] is None for c in found.values())


def test_a_changed_line_ending_is_a_changed_line(tmp_path) -> None:
    poc = _write_package(str(tmp_path))
    _write(poc, "a.py", "x = 1\ny = 2\n")
    before = run_changes.files_of(poc)
    _write(poc, "a.py", "x = 1\r\ny = 2\n")
    assert _changes(before, poc)["a.py"]["added"] == 1


def test_a_long_change_is_cut_and_says_so(tmp_path) -> None:
    poc = _write_package(str(tmp_path))
    before = run_changes.files_of(poc)
    _write(poc, "a.py", "".join(f"value_{n} = '{'x' * 60}'\n" for n in range(2000)))
    found = _changes(before, poc)["a.py"]
    assert found["cut"] and len(found["diff"]) == run_changes.MAX_DIFF_CHARS
    assert found["added"] == 2001


def test_the_slowest_comparison_is_short(tmp_path) -> None:
    # Each line often, and just too seldom for difflib to leave it out.
    half = run_changes.MAX_COMPARED_LINES // 25
    old = "\n".join(f"line {n % half}" for n in range(run_changes.MAX_COMPARED_LINES))
    new = "\n".join(f"line {(n * 7) % half}" for n in range(run_changes.MAX_COMPARED_LINES))
    started = time.monotonic()
    assert run_changes._diff(old, new)
    assert time.monotonic() - started < 10


@requires_postgres
def test_the_page_gets_the_changes_until_the_next_run(client, monkeypatch, sandbox) -> None:
    created = _session_at_the_poc_step(client, monkeypatch, "changes")
    sid, poc = created["id"], os.path.join(created["output_dir"], "poc")

    first = client.get(f"/sessions/{sid}/poc/changes")
    assert first.headers["cache-control"] == "no-store"
    version = poc_service.package_version(poc)
    assert first.json() == {"compared": False, "version": version, "files": []}

    assert client.post(f"/sessions/{sid}/runs").status_code == 201
    same = client.get(f"/sessions/{sid}/poc/changes").json()
    assert same == {"compared": True, "version": version, "files": []}

    _mend(poc)
    changed = client.get(f"/sessions/{sid}/poc/changes").json()
    assert [f["path"] for f in changed["files"]] == ["run_poc.py"]
    assert changed["version"] == poc_service.package_version(poc) != version

    assert client.post(f"/sessions/{sid}/runs").status_code == 201
    assert client.get(f"/sessions/{sid}/poc/changes").json()["files"] == []


@requires_postgres
def test_a_run_of_another_version_than_was_shown_does_not_start(
    client, monkeypatch, sandbox
) -> None:
    created = _session_at_the_poc_step(client, monkeypatch, "changes-moved-on")
    sid, poc = created["id"], os.path.join(created["output_dir"], "poc")
    assert client.post(f"/sessions/{sid}/runs").status_code == 201
    _mend(poc)
    shown = client.get(f"/sessions/{sid}/poc/changes").json()["version"]
    _write(poc, "extra.py", "x = 1\n")

    refused = client.post(f"/sessions/{sid}/runs", json={"version": shown})
    assert refused.status_code == 409
    assert refused.json()["detail"]["error"] == "package_moved_on"
    changed = client.get(f"/sessions/{sid}/poc/changes").json()
    assert {f["path"] for f in changed["files"]} == {"run_poc.py", "extra.py"}

    again = client.post(f"/sessions/{sid}/runs", json={"version": changed["version"]})
    assert again.status_code == 201
    assert client.get(f"/sessions/{sid}/poc/changes").json()["files"] == []


@requires_postgres
def test_a_run_that_did_not_start_leaves_the_changes(client, monkeypatch, sandbox) -> None:
    created = _session_at_the_poc_step(client, monkeypatch, "changes-busy")
    sid, poc = created["id"], os.path.join(created["output_dir"], "poc")
    assert client.post(f"/sessions/{sid}/runs").status_code == 201
    _mend(poc)

    def full(*_args, **_kwargs):
        raise sandbox_runner.RunLimitError("full")

    monkeypatch.setattr(sandbox_runner.SandboxRunner, "create_run", full)
    assert client.post(f"/sessions/{sid}/runs").status_code == 429
    assert len(client.get(f"/sessions/{sid}/poc/changes").json()["files"]) == 1


@requires_postgres
def test_the_kept_package_is_encrypted_and_goes_with_the_session(
    client, db_session, monkeypatch, sandbox
) -> None:
    monkeypatch.setenv("WIZARD_DATA_KEYS", f"k1:{data_crypto.new_key()}")
    created = _session_at_the_poc_step(client, monkeypatch, "changes-kept")
    sid, poc = created["id"], os.path.join(created["output_dir"], "poc")
    _write(poc, "data.json", '"Virtanen"\n')
    assert client.post(f"/sessions/{sid}/runs").status_code == 201

    stored = db_session.execute(text("SELECT content::text FROM run_packages")).scalar_one()
    assert "Virtanen" not in stored and data_crypto.ENC in stored
    kept = run_changes.of_latest_run(db_session, uuid.UUID(sid))
    assert kept["data.json"]["text"] == '"Virtanen"\n'

    monkeypatch.setattr(
        sandbox_runner.SandboxRunner, "delete_session_runs", lambda *_a: None, raising=False
    )
    assert (
        client.delete(f"/sessions/{sid}", headers={USER_HEADER: "changes-kept"}).status_code == 204
    )
    assert db_session.query(RunPackage).count() == 0


@requires_postgres
def test_the_migration_makes_the_table_the_model_describes(db_engine) -> None:
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine, inspect
    from sqlalchemy.engine import make_url
    from wizard_api import config

    schema = f"wizard_migration_{uuid.uuid4().hex[:12]}"
    base = make_url(config.get_database_url())
    url = base.update_query_dict({"options": f"-csearch_path={schema}"})
    with db_engine.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(url)
    settings = Config()
    settings.set_main_option(
        "script_location", os.path.join(os.path.dirname(__file__), "..", "alembic")
    )
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(config, "get_database_url", lambda: url.render_as_string(False))
        try:
            command.upgrade(settings, "head")
            made = {
                c["name"]: c["nullable"]
                for c in inspect(engine).get_columns("run_packages", schema)
            }
            assert made == {c.name: c.nullable for c in RunPackage.__table__.columns}
            (key,) = inspect(engine).get_foreign_keys("run_packages", schema)
            assert key["options"] == {"ondelete": "CASCADE"}
            command.downgrade(settings, "010")
            assert "run_packages" not in inspect(engine).get_table_names(schema)
        finally:
            engine.dispose()
            with db_engine.begin() as conn:
                conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
