"""Every blueprint version records who made it: the user, the agent or the system.

A save or an edit through the API is the user's and carries the session's owner
id (never an e-mail address); the agent's file adopted after its turn, or kept
before a user's write replaces it, is the agent's; a new session's seed is the
system's. A version stored before the author was (migration 007) reads as
``unknown``.
"""

import json
import os
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from alembic import command
from alembic.config import Config
from helpers import requires_postgres
from sqlalchemy import create_engine, inspect, make_url, text
from test_artifact_sync import DRAFT, write_draft
from test_blueprint_operations_api import RENAME, _post, _versions, _write_draft
from wizard_api import config as wizard_config
from wizard_api.ownership import USER_HEADER
from wizard_api.services import (
    agent_service,
    artifact_sync,
    blueprint_ops,
    blueprint_service,
    session_export,
    session_import,
    session_service,
)

ALEMBIC_DIR = Path(__file__).resolve().parents[1] / "alembic"
OWNER = "o_" + "0123456789abcdef" * 2
AS_OWNER = {USER_HEADER: OWNER}

needs_solution_wizard = pytest.mark.skipif(
    not blueprint_ops.solution_wizard_available(),
    reason="solution_wizard package not installed",
)


@pytest.fixture
def not_busy(monkeypatch):
    monkeypatch.setattr(agent_service, "is_busy", lambda session_id: False)


def _create(client, user: str = OWNER) -> dict:
    res = client.post(
        "/sessions", json={"user_id": user, "title": "Authors"}, headers={USER_HEADER: user}
    )
    assert res.status_code == 201, res.text
    return res.json()


def _listed(client, sid: str, user: str = OWNER) -> list[dict]:
    res = client.get(f"/sessions/{sid}", headers={USER_HEADER: user})
    assert res.status_code == 200, res.text
    return res.json()["versions"]


# --- what the API lists ---------------------------------------------------


@requires_postgres
def test_a_new_sessions_seed_is_listed_as_the_systems(client) -> None:
    created = _create(client)

    (seed,) = _listed(client, created["id"])

    assert seed["author"] == "system"
    assert seed["author_id"] is None


@requires_postgres
def test_a_blueprint_save_without_a_draft_is_the_users_with_the_owner_id(client) -> None:
    created = _create(client)
    sid = created["id"]
    content = {**created["blueprint"], "name": "Saved by the user"}

    res = client.patch(
        f"/sessions/{sid}/blueprint",
        json={"note": "form save", "content": content},
        headers=AS_OWNER,
    )

    assert res.status_code == 200, res.text
    newest = res.json()["versions"][-1]
    assert newest["note"] == "form save"
    assert newest["author"] == "user"
    assert newest["author_id"] == OWNER


@requires_postgres
def test_a_version_posted_by_the_user_is_the_users(client) -> None:
    created = _create(client)

    res = client.post(
        f"/sessions/{created['id']}/versions",
        json={"note": "step done", "content": created["blueprint"]},
        headers=AS_OWNER,
    )

    assert res.status_code == 200, res.text
    newest = res.json()["versions"][-1]
    assert (newest["author"], newest["author_id"]) == ("user", OWNER)


@requires_postgres
def test_an_owner_named_by_an_email_address_is_never_stored_as_the_author(
    client, db_session
) -> None:
    created = _create(client, user="someone@example.com")
    sid = created["id"]
    content = {**created["blueprint"], "name": "Older session"}

    res = client.patch(
        f"/sessions/{sid}/blueprint",
        json={"note": "form save", "content": content},
        headers={USER_HEADER: "someone@example.com"},
    )

    assert res.status_code == 200, res.text
    newest = res.json()["versions"][-1]
    assert (newest["author"], newest["author_id"]) == ("user", None)
    stored = db_session.execute(
        text("SELECT count(*) FROM blueprint_versions WHERE author_id LIKE '%@%'")
    ).scalar_one()
    assert stored == 0


@requires_postgres
def test_the_agents_draft_adopted_after_its_turn_is_the_agents(client, db_session) -> None:
    created = _create(client)
    session = session_service.get_session(db_session, uuid.UUID(created["id"]))
    write_draft(session.output_dir, DRAFT)

    assert artifact_sync.sync_blueprint_from_draft(db_session, session) is True

    newest = _listed(client, created["id"])[-1]
    assert newest["note"] == artifact_sync.AGENT_DRAFT_NOTE
    assert (newest["author"], newest["author_id"]) == ("agent", None)


@requires_postgres
def test_a_version_stored_without_an_author_is_listed_as_unknown(client, db_session) -> None:
    created = _create(client)
    db_session.execute(
        text("UPDATE blueprint_versions SET author = NULL WHERE session_id = :sid"),
        {"sid": uuid.UUID(created["id"])},
    )
    db_session.commit()

    (seed,) = _listed(client, created["id"])

    assert (seed["author"], seed["author_id"]) == ("unknown", None)


@requires_postgres
def test_add_version_refuses_an_author_it_does_not_know(client, db_session) -> None:
    created = _create(client)
    session = session_service.get_session(db_session, uuid.UUID(created["id"]))

    with pytest.raises(ValueError, match="author"):
        blueprint_service.add_version(db_session, session, note="x", author="someone")


@requires_postgres
def test_the_database_refuses_an_author_it_does_not_know(client, db_session) -> None:
    created = _create(client)

    with pytest.raises(Exception, match="ck_blueprint_versions_author"):
        db_session.execute(
            text("UPDATE blueprint_versions SET author = 'admin' WHERE session_id = :sid"),
            {"sid": uuid.UUID(created["id"])},
        )
        db_session.commit()
    db_session.rollback()


# --- edits of the agent's draft ---------------------------------------------


@requires_postgres
@needs_solution_wizard
def test_a_workspace_edit_of_the_draft_is_the_users(client, db_session, not_busy) -> None:
    created = _create(client)
    sid = created["id"]
    _write_draft(created["output_dir"])

    res = _post(client, sid, created["active_version"], RENAME, headers=AS_OWNER)

    assert res.status_code == 200, res.text
    newest = _versions(db_session, sid)[-1]
    assert newest.note.startswith("Workspace edit:")
    assert (newest.author, newest.author_id) == ("user", OWNER)


@requires_postgres
@needs_solution_wizard
def test_an_undo_is_the_users(client, db_session, not_busy) -> None:
    created = _create(client)
    sid = created["id"]
    _write_draft(created["output_dir"])
    edited = _post(client, sid, created["active_version"], RENAME, headers=AS_OWNER).json()

    res = client.post(
        f"/sessions/{sid}/blueprint/undo",
        json={"base_version": edited["session"]["active_version"]},
        headers=AS_OWNER,
    )

    assert res.status_code == 200, res.text
    newest = _versions(db_session, sid)[-1]
    assert newest.note == "Undo"
    assert (newest.author, newest.author_id) == ("user", OWNER)


@requires_postgres
@needs_solution_wizard
def test_the_agents_work_kept_before_a_users_edit_is_the_agents(
    client, db_session, not_busy
) -> None:
    created = _create(client)
    sid = created["id"]
    _write_draft(created["output_dir"])
    first = _post(client, sid, created["active_version"], RENAME, headers=AS_OWNER).json()
    # The agent changes what the reduced view does not show: no version holds it.
    path = os.path.join(created["output_dir"], artifact_sync.DRAFT_BLUEPRINT_FILE)
    with open(path, encoding="utf-8") as fh:
        agent_file = json.load(fh)
    agent_file["business_spec"]["current_process"] = "by hand, written by the agent"
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(agent_file, fh)
    active = first["session"]["active_version"]

    res = _post(client, sid, active, {**RENAME, "name": "Read the receipt"}, headers=AS_OWNER)

    assert res.status_code == 200, res.text
    by_number = {v.version: v for v in _versions(db_session, sid)}
    kept, edit = by_number[active + 1], by_number[active + 2]
    assert kept.note == "Agent changes kept"
    assert (kept.author, kept.author_id) == ("agent", None)
    assert (edit.author, edit.author_id) == ("user", OWNER)


# --- export and import ------------------------------------------------------


def test_an_export_carries_each_versions_author() -> None:
    version = SimpleNamespace(
        version=2,
        note="form save",
        content={},
        draft=None,
        author="user",
        author_id=OWNER,
        created_at=SimpleNamespace(isoformat=lambda: "2026-12-08T00:00:00+00:00"),
    )
    session = SimpleNamespace(
        id=uuid.uuid4(),
        user_id=OWNER,
        step=1,
        gate_statuses={},
        session_metadata={},
        active_version=2,
        output_dir="sessions/x",
        aiops_recording="not_asked",
        aiops_notice_version=1,
        created_at=version.created_at,
        updated_at=version.created_at,
        blueprint_versions=[version],
    )

    (exported,) = session_export.session_record(session)["blueprint_versions"]

    assert (exported["author"], exported["author_id"]) == ("user", OWNER)


@pytest.mark.parametrize(
    ("version", "importer", "expected"),
    [
        ({"author": "user", "author_id": OWNER}, OWNER, ("user", OWNER)),
        # Another user's copy names no one else as its author.
        ({"author": "user", "author_id": OWNER}, "o_" + "f" * 32, ("user", None)),
        ({"author": "agent", "author_id": None}, OWNER, ("agent", None)),
        ({"author": "agent", "author_id": OWNER}, OWNER, ("agent", None)),
        ({"author": "system"}, OWNER, ("system", None)),
        # An export made before authors were stored, or an author the API does not know.
        ({}, OWNER, (None, None)),
        ({"author": "admin", "author_id": OWNER}, OWNER, (None, None)),
        # An address is never stored as an author id.
        (
            {"author": "user", "author_id": "someone@example.com"},
            "someone@example.com",
            ("user", None),
        ),
    ],
)
def test_an_imported_version_keeps_only_an_author_it_can_vouch_for(
    version, importer, expected
) -> None:
    got = session_import._imported_author(version, importer)

    assert (got["author"], got["author_id"]) == expected


# --- the migration ----------------------------------------------------------


@requires_postgres
def test_the_migration_adds_the_author_columns_and_existing_versions_read_unknown(
    monkeypatch,
) -> None:
    """Runs Alembic in a throwaway schema of its own, created and dropped here
    (as tests/test_blueprint_version_draft.py does for migration 004)."""
    base_url = make_url(wizard_config.get_database_url())
    schema = f"wizard_migration_{uuid.uuid4().hex[:12]}"
    url = base_url.update_query_dict({"options": f"-csearch_path={schema}"})
    admin = create_engine(base_url)
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(url)
    monkeypatch.setattr(
        wizard_config, "get_database_url", lambda: url.render_as_string(hide_password=False)
    )
    alembic_config = Config()
    alembic_config.set_main_option("script_location", str(ALEMBIC_DIR))

    def columns() -> dict[str, dict]:
        return {c["name"]: c for c in inspect(engine).get_columns("blueprint_versions", schema)}

    try:
        command.upgrade(alembic_config, "006")
        session_id = uuid.uuid4()
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO wizard_sessions (id, user_id, step, gate_statuses, metadata, "
                    "output_dir, active_version) VALUES (:id, :user, 1, '{}', '{}', 'x', 1)"
                ),
                {"id": session_id, "user": OWNER},
            )
            conn.execute(
                text(
                    "INSERT INTO blueprint_versions (id, session_id, version, note, content) "
                    "VALUES (:id, :sid, 1, 'old', '{}')"
                ),
                {"id": uuid.uuid4(), "sid": session_id},
            )

        command.upgrade(alembic_config, "007")

        cols = columns()
        assert cols["author"]["nullable"] is True
        assert cols["author_id"]["nullable"] is True
        with engine.connect() as conn:
            row = conn.execute(text("SELECT author, author_id FROM blueprint_versions")).one()
        assert tuple(row) == (None, None)
        assert blueprint_service.author_of(SimpleNamespace(author=row.author)) == "unknown"
        checks = {c["name"] for c in inspect(engine).get_check_constraints("blueprint_versions")}
        assert "ck_blueprint_versions_author" in checks

        command.downgrade(alembic_config, "006")
        assert "author" not in columns()
        assert "author_id" not in columns()
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()
