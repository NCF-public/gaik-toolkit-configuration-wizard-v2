"""A blueprint version that has been test-run is closed: a change to what the solution is
after the run is a new version, also where the reduced blueprint does not show it, so the
results of the old and the changed solution are never counted under one version."""

import copy
import json
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from helpers import requires_postgres
from test_artifact_sync import DRAFT, write_draft
from wizard_api.models import BlueprintVersion
from wizard_api.services import (
    artifact_sync,
    blueprint_service,
    draft_store,
    gate_approval,
    session_import,
    session_service,
)

TEMPLATE = Path(__file__).parents[2] / "solution_wizard" / "templates" / "blueprint_template.json"
KEY = artifact_sync.TESTED_DRAFT_KEY


def _changed(path, value):
    draft = copy.deepcopy(DRAFT)
    part = draft
    for key in path[:-1]:
        part = part.setdefault(key, {})
    part[path[-1]] = value
    return draft


#: What the improvement of a real session changed: words only, none of them in the version.
RULE = _changed(("target_output_spec", "validation_rules"), ["Name what is not in the catalogue."])


@pytest.fixture
def tested(client, db_session):
    """A session whose version 2, the agent's draft, has been test-run."""
    created = client.post("/sessions", json={"user_id": "tested-user", "title": "Tested"}).json()
    session = session_service.get_session(db_session, uuid.UUID(created["id"]))
    write_draft(session.output_dir, DRAFT)
    assert artifact_sync.sync_blueprint_from_draft(db_session, session)
    _run(db_session, session)
    return session


def _run(db_session, session) -> None:
    artifact_sync.close_for_test(db_session, session)
    assert session.session_metadata[KEY]["version"] == session.active_version


def _turn(db_session, session, draft) -> bool:
    write_draft(session.output_dir, draft)
    return artifact_sync.sync_blueprint_from_draft(db_session, session)


@requires_postgres
def test_a_changed_rule_after_a_test_run_is_a_new_version(tested, db_session) -> None:
    assert _turn(db_session, tested, RULE) is True
    assert tested.active_version == 3
    active = blueprint_service.get_active_version(db_session, tested)
    assert active.draft == RULE and active.author == blueprint_service.AUTHOR_AGENT
    assert not artifact_sync.user_changed_blueprint(db_session, tested)
    # One version for one change: neither the next turn nor more work on it before its own
    # run adds another.
    assert _turn(db_session, tested, RULE) is False
    more = copy.deepcopy(RULE)
    more["use_case"]["title_note"] = "reworded"
    assert _turn(db_session, tested, more) is False
    # After its run the version is closed too.
    _run(db_session, tested)
    assert _turn(db_session, tested, more) is False
    assert _turn(db_session, tested, RULE) is True
    assert tested.active_version == 4


@requires_postgres
@pytest.mark.parametrize(
    "draft",
    [
        DRAFT,
        _changed(("change_log",), [{"change": "Gate 3 approved"}]),
        _changed(("metadata",), {"status": "approved"}),
        _changed(("evaluation",), {"metrics": ["accuracy"]}),
        _changed(("business_spec", "ai_act_context"), {"risk": "minimal"}),
        _changed(("prompts",), {}),
    ],
)
def test_the_agents_own_records_are_no_new_version(tested, db_session, draft) -> None:
    assert _turn(db_session, tested, draft) is False
    assert tested.active_version == 2


@requires_postgres
@pytest.mark.parametrize(
    "draft",
    [
        _changed(("governance",), {"data_handling": {"local_processing_required": True}}),
        _changed(("target_output_spec", "required_fields"), ["severity", "asset_id"]),
        _changed(("artifacts",), {"report": {"type": "text", "final_output": True}}),
    ],
)
def test_every_other_part_of_the_draft_counts(tested, draft) -> None:
    assert artifact_sync._changed_since_test(tested, draft)


@requires_postgres
def test_a_cut_emoji_does_not_stop_the_turn_or_the_run(tested, db_session) -> None:
    draft = _changed(("use_case", "note"), "cut \ud83d and \x00 a \\u0000")
    assert _turn(db_session, tested, draft) is True
    _run(db_session, tested)
    kept = blueprint_service.get_active_draft(db_session, tested)
    assert kept["use_case"]["note"] == "cut \N{REPLACEMENT CHARACTER} and  a \\u0000"


@requires_postgres
def test_a_file_written_again_with_its_defaults_is_no_change(tested, db_session) -> None:
    """The diagram script writes the whole file again (solution_wizard.Blueprint): with every
    default, an alias by its name, and without a key it does not know."""
    pytest.importorskip("solution_wizard")
    draft = json.loads(TEMPLATE.read_text(encoding="utf-8"))
    del draft["governance"], draft["runtime"]
    draft["business_process"] = {"message_flows": [{"from": "customer", "to": "intake"}]}
    draft["use_case"]["title_note"] = "of the agent"
    _turn(db_session, tested, draft)
    _run(db_session, tested)
    full = draft_store.as_blueprint(draft)
    assert full != draft
    assert _turn(db_session, tested, full) is False
    full["use_case"]["description"] = draft["use_case"]["description"]
    full["governance"]["data_handling"]["local_processing_required"] = True
    assert _turn(db_session, tested, full) is True


@requires_postgres
def test_a_run_never_adds_a_version_for_rewording(tested, db_session, monkeypatch) -> None:
    """The page would not know of it, and its next save would be refused."""
    active = blueprint_service.get_active_version(db_session, tested)
    version = blueprint_service.add_version(
        db_session, tested, note="edit", content=active.content, draft=DRAFT, author="user"
    )
    db_session.commit()
    assert _turn(db_session, tested, RULE) is False
    # The user's version stays as they saved it.
    _run(db_session, tested)
    assert blueprint_service.get_active_draft(db_session, tested) == DRAFT
    version.author = "agent"
    db_session.commit()
    # Nor does it touch the draft an approval waits for.
    monkeypatch.setattr(gate_approval, "pending_request", lambda *_: {"gate": "gate_3"})
    _run(db_session, tested)
    assert blueprint_service.get_active_draft(db_session, tested) == DRAFT
    monkeypatch.setattr(gate_approval, "pending_request", lambda *_: None)
    _run(db_session, tested)
    assert blueprint_service.get_active_draft(db_session, tested) == RULE
    assert tested.active_version == 3


@requires_postgres
def test_a_run_while_the_draft_is_half_written_closes_the_version(tested, db_session) -> None:
    session = tested
    session.session_metadata = {k: v for k, v in session.session_metadata.items() if k != KEY}
    db_session.commit()
    (Path(session.output_dir) / artifact_sync.DRAFT_BLUEPRINT_FILE).write_text('{"use_ca')
    _run(db_session, session)
    assert _turn(db_session, session, DRAFT) is False
    assert _turn(db_session, session, RULE) is True


@requires_postgres
def test_the_agents_own_records_leave_the_stored_draft_as_it_was(tested, db_session) -> None:
    """A gate's request for a second approval names that draft (gate_approval.fingerprint)."""
    noted = _changed(("change_log",), [{"change": "documents written"}])
    _turn(db_session, tested, noted)
    _run(db_session, tested)
    assert blueprint_service.get_active_draft(db_session, tested) == DRAFT


@requires_postgres
def test_a_run_started_before_the_change_was_adopted_is_of_the_new_version(
    tested, db_session
) -> None:
    write_draft(tested.output_dir, RULE)  # written during a chat turn that has not ended
    _run(db_session, tested)
    assert tested.active_version == 3
    assert _turn(db_session, tested, RULE) is False


@requires_postgres
def test_the_version_keeps_the_draft_that_was_tested(client, db_session) -> None:
    created = client.post("/sessions", json={"user_id": "kept", "title": "Kept"}).json()
    session = session_service.get_session(db_session, uuid.UUID(created["id"]))
    _turn(db_session, session, DRAFT)
    _turn(db_session, session, RULE)
    _run(db_session, session)
    assert blueprint_service.get_active_draft(db_session, session) == RULE
    later = _changed(("target_output_spec", "validation_rules"), ["Another rule."])
    assert _turn(db_session, session, later) is True
    assert blueprint_service.get_previous_draft_version(db_session, session).draft == RULE


@requires_postgres
def test_a_draft_that_cannot_be_kept_does_not_stop_the_run(tested, db_session, monkeypatch) -> None:
    def fail(db, session, *_args, **_kwargs):
        # A version number that is taken: the flush fails in the database.
        db.add(BlueprintVersion(session_id=session.id, version=1, note="", content={}))
        db.flush()

    monkeypatch.setattr(artifact_sync, "sync_blueprint_from_draft", fail)
    artifact_sync.close_for_test(db_session, tested)
    assert tested.active_version == 2


@requires_postgres
def test_before_a_test_run_rewording_is_no_new_version(client, db_session) -> None:
    created = client.post("/sessions", json={"user_id": "untested", "title": "Untested"}).json()
    session = session_service.get_session(db_session, uuid.UUID(created["id"]))
    assert _turn(db_session, session, DRAFT) is True
    assert _turn(db_session, session, RULE) is False


@requires_postgres
def test_a_version_the_user_saved_without_the_draft_is_kept(tested, db_session) -> None:
    content = {**blueprint_service.get_active_version(db_session, tested).content, "name": "Mine"}
    blueprint_service.add_version(db_session, tested, note="edit", content=content, author="user")
    db_session.commit()
    _run(db_session, tested)
    assert _turn(db_session, tested, RULE) is False
    assert blueprint_service.get_active_version(db_session, tested).content["name"] == "Mine"


def test_only_the_server_says_what_was_tested() -> None:
    assert KEY in session_service.SERVER_OWNED_METADATA_KEYS
    assert KEY in session_import._NOT_COPIED
    assert session_service.RUN_VERSIONS_KEY in session_service.SERVER_OWNED_METADATA_KEYS
    assert session_service.RUN_VERSIONS_KEY in session_import._NOT_COPIED


def test_a_run_keeps_the_version_it_was_started_on() -> None:
    session = SimpleNamespace(session_metadata={"run_versions": {"r1": 2}}, active_version=3)
    assert session_service.version_of_run(session, "r1") == 2
    assert session_service.version_of_run(session, "older") == 3
