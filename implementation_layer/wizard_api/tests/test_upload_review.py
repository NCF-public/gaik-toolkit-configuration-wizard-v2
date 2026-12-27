"""A refused upload is recorded, its owner may ask for a review, a reviewer decides.

The content check is the local stand-in of test_content_safety (``FakeService``):
a text with the marker word gets the severity a test asks for.
"""

from __future__ import annotations

import asyncio
import os
import stat
import time
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from helpers import requires_postgres
from test_content_safety import MARKER, FakeService
from test_input_content import _case_upload, _poc_session
from wizard_api import ops_metrics, upload_review
from wizard_api.models import UploadAllowance, UploadRefusal
from wizard_api.ownership import USER_HEADER
from wizard_api.services import upload_refusals

REFUSED = f"notes {MARKER}\n".encode()
OWNER = {USER_HEADER: "case-user"}


@pytest.fixture
def service(monkeypatch):
    fake = FakeService()
    monkeypatch.setenv("WIZARD_CONTENT_SAFETY_ENDPOINT", fake.url)
    monkeypatch.setenv("WIZARD_CONTENT_SAFETY_KEY", "test-key")
    monkeypatch.delenv("WIZARD_CONTENT_SAFETY", raising=False)
    monkeypatch.delenv("WIZARD_CONTENT_SAFETY_BLOCK_AT", raising=False)
    monkeypatch.delenv("WIZARD_CONTENT_SAFETY_BLOCK_AT_VIOLENCE", raising=False)
    yield fake
    fake.close()


def _refuse(client, url, data: bytes = REFUSED, name: str = "notes.txt"):
    res = client.post(url, files={"file": (name, data, "text/plain")}, headers=OWNER)
    assert res.status_code == 422, res.text
    return res.json()["detail"]


def _appeal(client, sid: str, reference: str, data: bytes = REFUSED, note: str = "a report"):
    return client.post(
        f"/sessions/{sid}/upload-refusals/{reference}/appeal",
        data={"note": note},
        files={"file": ("notes.txt", data, "text/plain")},
        headers=OWNER,
    )


def _sid(url: str) -> str:
    return url.split("/")[2]


# ---------------------------------------------------------------- the record


@requires_postgres
def test_a_refusal_is_recorded_without_the_file_and_answers_its_reference(
    client, db_session, service
):
    url, folder = _case_upload(client, db_session, ["text"])
    service.text_severity = 6

    detail = _refuse(client, url)

    assert detail["error"] == "content_refused" and set(detail) >= {"message", "trace_id"}
    assert detail["reference"] not in detail["message"]
    row = db_session.get(UploadRefusal, uuid.UUID(detail["reference"]))
    assert row.owner_id == "case-user" and str(row.session_id) == _sid(url)
    assert row.case_id == url.split("/")[4]
    assert (row.kind, row.size, row.category, row.severity, row.threshold) == (
        "txt",
        len(REFUSED),
        "Violence",
        6,
        4,
    )
    assert row.sha256 == upload_refusals.digest(REFUSED)
    assert row.appealed_at is None and row.quarantine_path is None
    assert not (folder / "notes.txt").exists()


@requires_postgres
def test_a_poc_input_refusal_is_recorded_too(client, db_session, service):
    url, _ = _poc_session(client, db_session, ["text"])
    service.text_severity = 6
    detail = _refuse(client, url)
    row = db_session.get(UploadRefusal, uuid.UUID(detail["reference"]))
    assert row.case_id is None and str(row.session_id) == _sid(url)


@requires_postgres
def test_a_malware_refusal_has_no_reference(client, db_session, service, monkeypatch):
    from wizard_api.services import malware_scan

    url, _ = _case_upload(client, db_session, ["text"])

    async def refuse(data):
        raise malware_scan.UnsafeInputError("the file was refused by the malware check", "Test")

    monkeypatch.setattr(malware_scan, "check_upload", refuse)
    detail = _refuse(client, url, b"plain notes\n")
    assert "reference" not in detail


# ---------------------------------------------------------------- the appeal


@requires_postgres
def test_the_owner_appeals_with_the_same_file_and_it_is_kept_apart(client, db_session, service):
    url, _ = _case_upload(client, db_session, ["text"])
    service.text_severity = 6
    reference = _refuse(client, url)["reference"]

    res = _appeal(client, _sid(url), reference)

    assert res.status_code == 201, res.text
    assert res.json() == {"reference": reference, "appealed": True, "kept_days": 14}
    db_session.expire_all()
    row = db_session.get(UploadRefusal, uuid.UUID(reference))
    assert row.appeal_note == "a report" and row.appealed_at is not None
    kept = upload_refusals.quarantined_file(row)
    assert kept is not None and kept.read_bytes() == REFUSED
    assert stat.S_IMODE(os.stat(kept).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(kept.parent).st_mode) == 0o700
    # Outside every session folder.
    output_dir = db_session.get(UploadRefusal, uuid.UUID(reference)).session_id
    assert str(output_dir) not in str(kept)
    # One appeal per refusal.
    again = _appeal(client, _sid(url), reference)
    assert again.status_code == 409 and again.json()["detail"]["error"] == "appeal_exists"


@requires_postgres
def test_an_appeal_needs_the_same_file(client, db_session, service):
    url, _ = _case_upload(client, db_session, ["text"])
    service.text_severity = 6
    reference = _refuse(client, url)["reference"]

    res = _appeal(client, _sid(url), reference, data=b"another file\n")

    assert res.status_code == 422 and res.json()["detail"]["error"] == "appeal_file_differs"
    db_session.expire_all()
    assert db_session.get(UploadRefusal, uuid.UUID(reference)).appealed_at is None
    assert not os.path.exists(upload_refusals.review_root()) or not os.listdir(
        upload_refusals.review_root()
    )


@requires_postgres
def test_an_appeal_is_served_only_for_the_owners_session(client, db_session, service):
    url, _ = _case_upload(client, db_session, ["text"])
    service.text_severity = 6
    reference = _refuse(client, url)["reference"]

    other = client.post(
        f"/sessions/{_sid(url)}/upload-refusals/{reference}/appeal",
        data={"note": ""},
        files={"file": ("notes.txt", REFUSED, "text/plain")},
        headers={USER_HEADER: "someone-else"},
    )
    url2, _ = _case_upload(client, db_session, ["text"])
    elsewhere = _appeal(client, _sid(url2), reference)
    unknown = _appeal(client, _sid(url), str(uuid.uuid4()))
    malformed = _appeal(client, _sid(url), "not-a-reference")

    assert other.status_code == 404
    assert elsewhere.status_code == 404
    assert unknown.status_code == 404 and malformed.status_code == 404


@requires_postgres
def test_the_appeal_route_needs_the_service_token(client, db_session, service, monkeypatch):
    url, _ = _case_upload(client, db_session, ["text"])
    service.text_severity = 6
    reference = _refuse(client, url)["reference"]
    monkeypatch.setenv("WIZARD_API_TOKEN", "secret-token")

    res = _appeal(client, _sid(url), reference)

    assert res.status_code == 401


@requires_postgres
def test_a_note_is_at_most_1000_characters(client, db_session, service):
    url, _ = _case_upload(client, db_session, ["text"])
    service.text_severity = 6
    reference = _refuse(client, url)["reference"]
    res = _appeal(client, _sid(url), reference, note="x" * 1001)
    assert res.status_code == 422
    # A form sends line breaks as CRLF; they count as one character each.
    ok = _appeal(client, _sid(url), reference, note="ab\r\n" * 333 + "x")
    assert ok.status_code == 201, ok.text
    db_session.expire_all()
    assert len(db_session.get(UploadRefusal, uuid.UUID(reference)).appeal_note) == 1000


@requires_postgres
def test_appeals_are_limited_per_user_per_day(client, db_session, service, monkeypatch):
    monkeypatch.setattr(upload_refusals, "APPEALS_PER_DAY", 2)
    url, _ = _case_upload(client, db_session, ["text"])
    service.text_severity = 6
    answers = []
    for i in range(3):
        data = f"notes {MARKER} {i}\n".encode()
        reference = _refuse(client, url, data, f"n{i}.txt")["reference"]
        answers.append(_appeal(client, _sid(url), reference, data=data))
    assert [a.status_code for a in answers] == [201, 201, 429]
    assert answers[2].json()["detail"]["error"] == "appeal_rate_limited"


# ---------------------------------------------------------------- decisions


def _appealed(client, db_session, service):
    url, folder = _case_upload(client, db_session, ["text"])
    service.text_severity = 6
    reference = _refuse(client, url)["reference"]
    assert _appeal(client, _sid(url), reference).status_code == 201
    return url, folder, reference


@requires_postgres
def test_allow_lets_only_this_owner_upload_only_this_file(client, db_session, service, capsys):
    url, folder, reference = _appealed(client, db_session, service)
    upload_review.main(["allow", reference, "--by", "reviewer"])
    db_session.expire_all()

    row = db_session.get(UploadRefusal, uuid.UUID(reference))
    assert (row.decision, row.decided_by) == ("allowed", "reviewer")
    assert row.quarantine_path is None and not os.listdir(upload_refusals.review_root())
    sent = len(service.texts)
    ok = client.post(url, files={"file": ("notes.txt", REFUSED, "text/plain")}, headers=OWNER)
    assert ok.status_code == 201, ok.text
    assert (folder / "notes.txt").read_bytes() == REFUSED
    assert len(service.texts) == sent  # not sent to the check again
    # Another file of the same owner is checked as before.
    _refuse(client, url, f"other {MARKER}\n".encode(), "other.txt")
    # The same file in another owner's session is checked as before.
    db_session.query(UploadAllowance).update({"owner_id": "someone-else"})
    db_session.commit()
    _refuse(client, url, REFUSED, "again.txt")


@requires_postgres
def test_an_allowed_file_still_gets_the_malware_scan(client, db_session, service, monkeypatch):
    from wizard_api.services import malware_scan

    url, _, reference = _appealed(client, db_session, service)
    upload_review.main(["allow", reference, "--by", "reviewer"])

    async def refuse(data):
        raise malware_scan.UnsafeInputError("the file was refused by the malware check", "Test")

    monkeypatch.setattr(malware_scan, "check_upload", refuse)
    res = client.post(url, files={"file": ("notes.txt", REFUSED, "text/plain")}, headers=OWNER)
    assert res.status_code == 422 and "reference" not in res.json()["detail"]


@requires_postgres
def test_uphold_keeps_it_refused_and_removes_the_kept_file(client, db_session, service):
    url, _, reference = _appealed(client, db_session, service)
    upload_review.main(["uphold", reference, "--by", "reviewer"])
    db_session.expire_all()
    row = db_session.get(UploadRefusal, uuid.UUID(reference))
    assert row.decision == "upheld" and row.quarantine_path is None
    assert db_session.query(UploadAllowance).count() == 0
    _refuse(client, url)


@requires_postgres
def test_list_show_and_export_name_no_file(client, db_session, service, capsys, tmp_path):
    _, _, reference = _appealed(client, db_session, service)
    capsys.readouterr()

    upload_review.main(["list", "--open"])
    listed = capsys.readouterr().out
    upload_review.main(["show", reference])
    shown = capsys.readouterr().out
    upload_review.main(["export", reference, "--out", str(tmp_path / "review")])

    assert reference in listed and "1 refusal(s)" in listed and "notes.txt" not in listed
    assert "a report" in shown and "notes.txt" not in shown
    assert "kept" in listed and "kept" in shown
    assert (tmp_path / "review" / f"{reference}.txt").read_bytes() == REFUSED


@requires_postgres
def test_a_kept_file_is_purged_after_14_days(client, db_session, service, capsys):
    _, _, reference = _appealed(client, db_session, service)
    row = db_session.get(UploadRefusal, uuid.UUID(reference))
    row.appealed_at = datetime.now(UTC) - timedelta(days=15)
    db_session.commit()
    stray = upload_refusals.review_root() / "left-over"
    stray.write_bytes(b"x")
    old = (datetime.now(UTC) - timedelta(hours=2)).timestamp()
    os.utime(stray, (old, old))

    upload_review.main(["purge"])
    assert upload_refusals.quarantined_file(row) is not None
    upload_review.main(["purge", "--apply"])
    out = capsys.readouterr().out

    db_session.expire_all()
    assert db_session.get(UploadRefusal, uuid.UUID(reference)).quarantine_path is None
    assert os.listdir(upload_refusals.review_root()) == []
    assert "2 file(s) and 0 record(s) removed" in out


def test_the_review_folder_is_beside_the_sessions_unless_set(monkeypatch, tmp_path):
    monkeypatch.delenv(upload_refusals.REVIEW_ROOT_ENV, raising=False)
    monkeypatch.setenv("WIZARD_SESSION_OUTPUT_ROOT", str(tmp_path / "sessions"))
    assert upload_refusals.review_root() == tmp_path / "upload-review" / "files"


def test_the_review_counters_are_primed():
    assert {"outcome": "received"} in ops_metrics._PRIMED["upload_appeals"]
    assert {"outcome": "allowed"} in ops_metrics._PRIMED["upload_decisions"]
    assert {"category": "Violence"} in ops_metrics._PRIMED["upload_refusals"]
    assert {"result": "allowed_by_review"} in ops_metrics._PRIMED["uploads_content_checked"]


@pytest.mark.parametrize("decision", ["maybe", ""])
def test_a_decision_is_allow_or_uphold(decision):
    with pytest.raises(ValueError):
        upload_refusals.decide(None, UploadRefusal(), decision, "reviewer")


@requires_postgres
def test_a_refusal_whose_kept_file_was_lost_can_be_sent_again(client, db_session, service):
    url, _, reference = _appealed(client, db_session, service)
    for path in upload_refusals.review_root().iterdir():
        path.unlink()

    again = _appeal(client, _sid(url), reference)

    assert again.status_code == 201, again.text
    db_session.expire_all()
    row = db_session.get(UploadRefusal, uuid.UUID(reference))
    assert upload_refusals.quarantined_file(row).read_bytes() == REFUSED


def test_health_says_whether_uploads_are_content_checked(api_client, monkeypatch):
    monkeypatch.setenv("WIZARD_CONTENT_SAFETY", "off")
    assert api_client.get("/health").json()["content_check"] is False
    monkeypatch.setenv("WIZARD_CONTENT_SAFETY", "required")
    assert api_client.get("/health").json()["content_check"] is True


# ---------------------------------------------------------------- review folder, retention


def _record(db_session, owner="case-user", session_id=None, created=None, **values):
    row = UploadRefusal(
        id=uuid.uuid4(),
        owner_id=owner,
        session_id=session_id or uuid.uuid4(),
        kind="txt",
        size=1,
        sha256=values.pop("sha256", uuid.uuid4().hex * 2),
        category="Violence",
        severity=6,
        threshold=4,
        **values,
    )
    if created is not None:
        row.created_at = created
    db_session.add(row)
    db_session.commit()
    return row


def _age(path, **delta) -> None:
    old = (datetime.now(UTC) - timedelta(**delta)).timestamp()
    os.utime(path, (old, old))


@requires_postgres
def test_an_appeal_is_turned_away_while_the_review_folder_is_near_its_limit(
    client, db_session, service, monkeypatch
):
    url, _ = _case_upload(client, db_session, ["text"])
    service.text_severity = 6
    reference = _refuse(client, url)["reference"]
    root = upload_refusals._ensure_root()
    (root / "exports").mkdir()
    (root / "exports" / "copy.txt").write_bytes(b"x" * 100)
    monkeypatch.setattr(upload_refusals, "REVIEW_MAX_BYTES", 100 + len(REFUSED) - 1)

    full = _appeal(client, _sid(url), reference)

    assert full.status_code == 503, full.text
    assert full.json()["detail"]["error"] == "review_full"
    assert "review cannot take files right now" in full.json()["detail"]["message"]
    db_session.expire_all()
    row = db_session.get(UploadRefusal, uuid.UUID(reference))
    assert row.appealed_at is None and row.quarantine_path is None
    assert not (root / reference).exists()
    # The record stays: once there is room, the same refusal is sent.
    monkeypatch.setattr(upload_refusals, "REVIEW_MAX_BYTES", 100 + len(REFUSED))
    assert _appeal(client, _sid(url), reference).status_code == 201


def test_the_review_folder_has_a_volume_of_its_own_larger_than_its_limit():
    from pathlib import Path

    import yaml

    folder = Path(__file__).resolve().parents[2] / "deploy" / "openshift"
    claim = yaml.safe_load((folder / "pvc-upload-review.yaml").read_text())
    size = claim["spec"]["resources"]["requests"]["storage"]
    assert size.endswith("Gi")
    assert upload_refusals.REVIEW_MAX_BYTES <= int(size[:-2]) * 1024**3 * 0.8
    [spec] = [
        doc["spec"]["template"]["spec"]
        for doc in yaml.safe_load_all((folder / "deployment-api.yaml").read_text())
        if doc and doc["kind"] == "Deployment"
    ]
    [volume] = [v for v in spec["volumes"] if v["name"] == "upload-review"]
    assert volume["persistentVolumeClaim"]["claimName"] == claim["metadata"]["name"]
    mounting = [
        c["name"]
        for c in spec["containers"]
        if any(m["name"] == "upload-review" for m in c.get("volumeMounts", []))
    ]
    assert mounting == ["NAME_PLACEHOLDER-api"]
    assert " pvc-upload-review.yaml " in (folder / "deploy.sh").read_text()


@requires_postgres
def test_an_appeal_that_would_be_turned_away_is_not_scanned(
    client, db_session, service, monkeypatch
):
    from wizard_api.services import malware_scan

    url, _ = _case_upload(client, db_session, ["text"])
    service.text_severity = 6
    reference = _refuse(client, url)["reference"]
    scanned = []

    async def scan(data):
        scanned.append(data)

    monkeypatch.setattr(malware_scan, "check_upload", scan)
    differs = _appeal(client, _sid(url), reference, data=b"another file\n")
    assert differs.status_code == 422 and scanned == []
    assert _appeal(client, _sid(url), reference).status_code == 201 and len(scanned) == 1
    again = _appeal(client, _sid(url), reference)
    assert again.status_code == 409 and len(scanned) == 1


@requires_postgres
def test_the_note_is_stored_without_control_characters(client, db_session, service):
    url, _ = _case_upload(client, db_session, ["text"])
    service.text_severity = 6
    reference = _refuse(client, url)["reference"]
    note = "first line\r\nsecond\x00 line\x1b[31m\u202eend\tok\rlast"

    assert _appeal(client, _sid(url), reference, note=note).status_code == 201

    db_session.expire_all()
    stored = db_session.get(UploadRefusal, uuid.UUID(reference)).appeal_note
    assert stored == "first line\nsecond line[31mend ok\nlast"


def test_clean_note_keeps_line_breaks_and_the_limit():
    assert upload_refusals.clean_note("a\r\n\r\nb") == "a\n\nb"
    assert len(upload_refusals.clean_note("x" * 2000)) == 1000
    assert upload_refusals.clean_note("  \x07 ") == ""


@requires_postgres
def test_the_purge_keeps_a_recent_kept_file_and_a_recent_stray_file(client, db_session, service):
    _, _, reference = _appealed(client, db_session, service)
    row = db_session.get(UploadRefusal, uuid.UUID(reference))
    row.appealed_at = datetime.now(UTC) - timedelta(days=13)
    db_session.commit()
    root = upload_refusals.review_root()
    fresh = root / "just-written"
    fresh.write_bytes(b"x")
    _age(fresh, minutes=50)

    removed = upload_refusals.purge(db_session)

    assert removed == []
    db_session.expire_all()
    assert upload_refusals.quarantined_file(db_session.get(UploadRefusal, row.id)) is not None
    assert fresh.exists()


@requires_postgres
def test_the_purge_removes_exports_after_an_hour(db_session):
    folder = upload_refusals.exports_dir()
    folder.mkdir(parents=True)
    old, new = folder / "old.txt", folder / "new.txt"
    old.write_bytes(b"x")
    new.write_bytes(b"y")
    _age(old, minutes=61)

    assert upload_refusals.purge(db_session) == ["export"]
    assert not old.exists() and new.exists()


@requires_postgres
def test_records_past_the_session_retention_go_with_their_allowances(db_session, monkeypatch):
    monkeypatch.setenv("WIZARD_SESSION_RETENTION_DAYS", "30")
    now = datetime.now(UTC)
    old = _record(db_session, created=now - timedelta(days=31), quarantine_path="kept-old")
    recent = _record(db_session, created=now - timedelta(days=29))
    db_session.add_all(
        [
            UploadAllowance(owner_id="case-user", sha256=old.sha256, refusal_id=old.id),
            UploadAllowance(owner_id="case-user", sha256=recent.sha256, refusal_id=recent.id),
        ]
    )
    db_session.commit()
    root = upload_refusals._ensure_root()
    (root / "kept-old").write_bytes(b"x")

    assert upload_refusals.purge(db_session, apply=False) == [f"record {old.id}"]
    upload_refusals.purge(db_session)

    db_session.expire_all()
    assert db_session.get(UploadRefusal, old.id) is None
    assert db_session.get(UploadRefusal, recent.id) is not None
    assert [a.refusal_id for a in db_session.query(UploadAllowance).all()] == [recent.id]
    assert not (root / "kept-old").exists()


@requires_postgres
def test_the_api_purges_every_hour_while_it_runs(monkeypatch):
    import asyncio

    runs = []
    monkeypatch.setattr(upload_refusals, "run_purge", lambda: runs.append(1))

    async def run():
        task = asyncio.create_task(upload_refusals.purge_periodically(every=0.01))
        await asyncio.sleep(0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
    assert len(runs) >= 2
    assert upload_refusals.PURGE_EVERY_SECONDS == 3600


def test_the_lifespan_starts_and_stops_the_periodic_purge(monkeypatch):
    import asyncio

    from fastapi.testclient import TestClient
    from wizard_api.main import app

    state = {}

    async def periodically():
        state["started"] = True
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            state["cancelled"] = True
            raise

    monkeypatch.setattr(upload_refusals, "run_purge", lambda: None)
    monkeypatch.setattr(upload_refusals, "purge_periodically", periodically)
    with TestClient(app):
        pass
    assert state == {"started": True, "cancelled": True}


@requires_postgres
def test_deleting_a_session_removes_its_records_allowances_and_kept_file(
    client, db_session, service
):
    url, _, reference = _appealed(client, db_session, service)
    upload_review.main(["allow", reference, "--by", "reviewer"])
    # Kept again, as before a decision, to see the file go with the session.
    other = _refuse(client, url, f"more {MARKER}\n".encode(), "more.txt")["reference"]
    assert _appeal(client, _sid(url), other, data=f"more {MARKER}\n".encode()).status_code == 201
    elsewhere = _record(db_session)
    kept = upload_refusals.review_root() / other
    assert kept.exists()

    assert client.delete(f"/sessions/{_sid(url)}", headers=OWNER).status_code == 204

    db_session.expire_all()
    assert [r.id for r in db_session.query(UploadRefusal).all()] == [elsewhere.id]
    assert db_session.query(UploadAllowance).count() == 0
    assert not kept.exists()


@requires_postgres
def test_moving_an_owner_moves_their_records_and_allowances(client, db_session):
    from wizard_api.services import session_service

    legacy, owner = "ann@example.test", "owner-1"
    mine = _record(db_session, owner=legacy, sha256="a" * 64)
    both = _record(db_session, owner=legacy, sha256="b" * 64)
    theirs = _record(db_session, owner=owner, sha256="b" * 64)
    db_session.add_all(
        [
            UploadAllowance(owner_id=legacy, sha256="a" * 64, refusal_id=mine.id),
            UploadAllowance(owner_id=legacy, sha256="b" * 64, refusal_id=both.id),
            UploadAllowance(owner_id=owner, sha256="b" * 64, refusal_id=theirs.id),
        ]
    )
    db_session.commit()

    session_service.move_owner(db_session, legacy, owner)

    db_session.expire_all()
    assert {r.owner_id for r in db_session.query(UploadRefusal).all()} == {owner}
    allowances = {(a.owner_id, a.sha256) for a in db_session.query(UploadAllowance).all()}
    assert allowances == {(owner, "a" * 64), (owner, "b" * 64)}


@requires_postgres
def test_list_and_show_say_when_a_kept_file_is_lost(client, db_session, service, capsys):
    _, _, reference = _appealed(client, db_session, service)
    for path in upload_refusals.review_root().iterdir():
        path.unlink()
    capsys.readouterr()

    upload_review.main(["list"])
    listed = capsys.readouterr().out
    upload_review.main(["show", reference])
    shown = capsys.readouterr().out
    with pytest.raises(SystemExit, match="lost"):
        upload_review.main(["export", reference])

    assert "lost" in listed and "lost" in shown


@requires_postgres
def test_export_writes_into_the_review_folders_exports_by_default(
    client, db_session, service, capsys
):
    _, _, reference = _appealed(client, db_session, service)

    upload_review.main(["export", reference])

    copy = upload_refusals.exports_dir() / f"{reference}.txt"
    assert copy.read_bytes() == REFUSED
    assert stat.S_IMODE(os.stat(copy).st_mode) == 0o600
    assert "removed after an hour" in capsys.readouterr().out
    # Not taken for a file no record keeps.
    assert upload_refusals.stray_files(db_session, datetime.now(UTC) + timedelta(hours=2)) == []


# ---------------------------------------------------------------- a case reuses a PoC input


def _poc_input_and_case(client, db_session, service, name="notes.txt", data=b"plain notes\n"):
    url, _ = _case_upload(client, db_session, ["text"])
    sid = _sid(url)
    res = client.post(
        f"/sessions/{sid}/poc/input", files={"file": (name, data, "text/plain")}, headers=OWNER
    )
    assert res.status_code == 201, res.text
    return sid, url.split("/")[4]


def _reuse(client, sid, case_id, name="notes.txt"):
    return client.post(
        f"/sessions/{sid}/cases/{case_id}/inputs/from-poc", json={"filename": name}, headers=OWNER
    )


@requires_postgres
def test_a_poc_input_the_person_added_is_not_checked_again_in_a_case(client, db_session, service):
    sid, case_id = _poc_input_and_case(client, db_session, service)
    sent = len(service.texts)
    assert sent == 1

    res = _reuse(client, sid, case_id)

    assert res.status_code == 201, res.text
    assert len(service.texts) == sent  # not sent to the check again


@requires_postgres
def test_a_poc_input_changed_since_it_was_added_is_checked_again(client, db_session, service):
    from wizard_api.services import poc_service, session_service

    sid, case_id = _poc_input_and_case(client, db_session, service)
    out = session_service.get_session(db_session, uuid.UUID(sid)).output_dir
    path = os.path.join(poc_service.sample_input_dir(os.path.join(out, "poc")), "notes.txt")
    with open(path, "wb") as fh:
        fh.write(f"notes {MARKER}\n".encode())
    service.text_severity = 6

    res = _reuse(client, sid, case_id)

    assert res.status_code == 422, res.text
    detail = res.json()["detail"]
    assert detail["error"] == "content_refused" and detail["from_poc"] is True
    assert "reference" not in detail
    assert db_session.query(UploadRefusal).count() == 0


@requires_postgres
def test_a_sample_the_wizard_made_is_checked_and_refused_without_a_reference(
    client, db_session, service
):
    from wizard_api.services import poc_service, session_service

    url, _ = _case_upload(client, db_session, ["text"])
    sid, case_id = _sid(url), url.split("/")[4]
    out = session_service.get_session(db_session, uuid.UUID(sid)).output_dir
    folder = poc_service.sample_input_dir(os.path.join(out, "poc"))
    with open(os.path.join(folder, "made.txt"), "wb") as fh:
        fh.write(f"sample {MARKER}\n".encode())
    service.text_severity = 6

    res = _reuse(client, sid, case_id, "made.txt")

    assert res.status_code == 422, res.text
    detail = res.json()["detail"]
    assert detail["from_poc"] is True and "reference" not in detail
    assert db_session.query(UploadRefusal).count() == 0
    # A clean one passes the check.
    with open(os.path.join(folder, "clean.txt"), "wb") as fh:
        fh.write(b"plain sample\n")
    assert _reuse(client, sid, case_id, "clean.txt").status_code == 201
    assert "plain sample" in service.texts[-1]


@requires_postgres
def test_the_checked_poc_inputs_are_kept_by_the_server_only(client, db_session, service):
    sid, _ = _poc_input_and_case(client, db_session, service)
    res = client.patch(
        f"/sessions/{sid}",
        json={"metadata": {"checked_poc_inputs": {"x.txt": "0" * 64}}},
        headers=OWNER,
    )
    assert res.status_code == 422 and res.json()["detail"]["error"] == "server_owned_metadata"


# ------------------------------------------------- the admin's page and switch

ADMIN = {USER_HEADER: "o_" + "a" * 32, "X-Wizard-User-Admin": "1"}


@requires_postgres
def test_an_admin_sees_opens_and_allows_an_appealed_file(client, db_session, service):
    url, reference, _ = _appealed_ref(client, db_session, service)

    listed = client.get("/admin/upload-reviews", headers=ADMIN).json()
    assert [r["reference"] for r in listed["waiting"]] == [reference]
    review = listed["waiting"][0]
    assert (review["category"], review["severity"], review["note"]) == ("Violence", 6, "a report")
    assert review["file_kept"] is True

    opened = client.get(f"/admin/upload-reviews/{reference}/file", headers=ADMIN)
    assert opened.content == REFUSED
    assert opened.headers["content-disposition"].startswith("attachment")
    assert opened.headers["x-content-type-options"] == "nosniff"

    decide = f"/admin/upload-reviews/{reference}"
    assert client.post(decide, json={"decision": "allowed"}, headers=ADMIN).status_code == 204
    assert client.post(decide, json={"decision": "upheld"}, headers=ADMIN).status_code == 409
    assert client.get("/admin/upload-reviews", headers=ADMIN).json()["waiting"] == []
    assert client.get(f"{decide}/file", headers=ADMIN).status_code == 404

    # The user reads the answer, and the file is taken now.
    told = client.get(f"/sessions/{_sid(url)}/upload-refusals", headers=OWNER).json()["reviews"]
    assert [(r["reference"], r["decision"]) for r in told] == [(reference, "allowed")]
    again = client.post(url, files={"file": ("notes.txt", REFUSED, "text/plain")}, headers=OWNER)
    assert again.status_code == 201, again.text


def _appealed_ref(client, db_session, service):
    url, folder = _case_upload(client, db_session, ["text"])
    service.text_severity = 6
    reference = _refuse(client, url)["reference"]
    assert _appeal(client, _sid(url), reference).status_code == 201
    return url, reference, folder


@requires_postgres
def test_only_an_admin_reviews_and_only_what_was_sent_for_review(client, db_session, service):
    url, _ = _case_upload(client, db_session, ["text"])
    service.text_severity = 6
    reference = _refuse(client, url)["reference"]

    # Nobody asked for this one to be seen.
    assert client.get("/admin/upload-reviews", headers=ADMIN).json()["waiting"] == []
    decide = f"/admin/upload-reviews/{reference}"
    assert client.get(f"{decide}/file", headers=ADMIN).status_code == 404
    assert client.post(decide, json={"decision": "allowed"}, headers=ADMIN).status_code == 404

    assert _appeal(client, _sid(url), reference).status_code == 201
    assert client.get("/admin/upload-reviews", headers=OWNER).status_code == 403
    assert client.get(f"{decide}/file", headers=OWNER).status_code == 403
    assert client.post(decide, json={"decision": "allowed"}, headers=OWNER).status_code == 403


@requires_postgres
def test_the_kept_file_and_the_note_are_encrypted_with_the_data_key(
    client, db_session, service, monkeypatch
):
    from sqlalchemy import text
    from wizard_api import config, data_crypto

    monkeypatch.setenv("WIZARD_DATA_KEYS", f"k1:{data_crypto.new_key()}")
    config.forget_consumed_secret("WIZARD_DATA_KEYS")
    try:
        _, reference, _ = _appealed_ref(client, db_session, service)
        stored = (upload_refusals.review_root() / reference).read_bytes()
        assert MARKER.encode() not in stored
        note = db_session.execute(text("SELECT appeal_note::text FROM upload_refusals")).scalar()
        assert "a report" not in note
        opened = client.get(f"/admin/upload-reviews/{reference}/file", headers=ADMIN)
        assert opened.content == REFUSED
        with pytest.raises(data_crypto.DataKeyError):
            data_crypto.open_file(stored, "upload_review.another")
    finally:
        monkeypatch.delenv("WIZARD_DATA_KEYS", raising=False)
        config.forget_consumed_secret("WIZARD_DATA_KEYS")


@requires_postgres
def test_an_admin_turns_the_check_off_and_on_again(client, db_session, service):
    url, _ = _case_upload(client, db_session, ["text"])
    service.text_severity = 6
    _refuse(client, url)

    def switch(on: bool):
        body = {"values": {"content_check": on}}
        return client.put("/admin/settings", json=body, headers=ADMIN)

    assert switch(False).status_code == 200
    assert client.get("/health").json()["content_check"] is False
    asked = len(service.texts)
    stored = client.post(url, files={"file": ("a.txt", REFUSED, "text/plain")}, headers=OWNER)
    assert stored.status_code == 201 and len(service.texts) == asked

    assert switch(True).status_code == 200
    _refuse(client, url, REFUSED + b"b\n", "b.txt")


@requires_postgres
def test_an_admin_cannot_turn_on_a_check_the_installation_lacks(client, db_session, monkeypatch):
    monkeypatch.delenv("WIZARD_CONTENT_SAFETY_ENDPOINT", raising=False)
    monkeypatch.delenv("WIZARD_CONTENT_SAFETY", raising=False)
    body = {"values": {"content_check": True}}
    refused = client.put("/admin/settings", json=body, headers=ADMIN)
    assert refused.status_code == 422 and refused.json()["detail"]["error"] == "above_bound"


@requires_postgres
def test_a_refused_chat_attachment_is_not_kept_and_can_be_sent_for_review(
    client, db_session, service
):
    url, _ = _case_upload(client, db_session, ["text"])
    service.text_severity = 6
    chat = f"/sessions/{_sid(url)}/attachments"
    reference = _refuse(client, chat)["reference"]
    assert client.get(chat, headers=OWNER).json() == {"files": []}
    assert _appeal(client, _sid(url), reference).status_code == 201


@requires_postgres
def test_reviews_that_wait_are_counted(client, db_session, service):
    _, reference, _ = _appealed_ref(client, db_session, service)
    assert ops_metrics._review_state() == {"waiting": 1.0}
    client.post(f"/admin/upload-reviews/{reference}", json={"decision": "upheld"}, headers=ADMIN)
    assert ops_metrics._review_state() == {"waiting": 0.0}


# ---------------------------------------------------------------- the check beside the api


@requires_postgres
def test_the_database_connection_is_free_while_the_check_waits(
    client, db_session, service, monkeypatch
):
    url, _ = _case_upload(client, db_session, ["text"])
    in_use = []

    async def check(kind, data, owner=None):
        in_use.append(held[0].in_transaction())

    held = []
    real = upload_refusals.check

    async def spy(db, *args, **kwargs):
        held.append(db)
        return await real(db, *args, **kwargs)

    monkeypatch.setattr(upload_refusals, "check", spy)
    monkeypatch.setattr(upload_refusals.content_safety, "check_upload", check)
    res = client.post(url, files={"file": ("n.txt", b"plain\n", "text/plain")}, headers=OWNER)
    assert res.status_code == 201, res.text
    assert in_use == [False]


def _send(client, sid, case_id, route):
    """One upload by ``route``: the four ways a file comes into a session."""
    if route == "from-poc":
        return _reuse(client, sid, case_id)
    path = {
        "poc": "poc/input",
        "case": f"cases/{case_id}/inputs",
        "chat": "attachments",
    }[route]
    return client.post(
        f"/sessions/{sid}/{path}",
        files={"file": ("n.txt", b"plain\n", "text/plain")},
        headers=OWNER,
    )


@requires_postgres
@pytest.mark.parametrize("route", ["poc", "case", "chat", "from-poc"])
def test_the_database_connection_is_free_while_a_file_waits_for_its_own_checks(
    client, db_session, service, monkeypatch, route
):
    from wizard_api.services import input_content, malware_scan

    sid, case_id = _poc_input_and_case(client, db_session, service)
    in_use = []

    def spied(real):
        async def spy(*args, **kwargs):
            in_use.append(db_session.in_transaction())
            return await real(*args, **kwargs)

        return spy

    for module, name in (
        (input_content, "check_in_pool"),
        (malware_scan, "check_upload"),
        (input_content, "without_image_metadata_in_pool"),
    ):
        monkeypatch.setattr(module, name, spied(getattr(module, name)))
    res = _send(client, sid, case_id, route)
    assert res.status_code == 201, res.text
    assert in_use == [False, False, False]


@requires_postgres
@pytest.mark.parametrize("route", ["poc", "case", "chat", "from-poc"])
def test_a_session_removed_during_a_files_own_checks_takes_no_file(
    client, db_session, service, monkeypatch, route
):
    from wizard_api.models import WizardSession
    from wizard_api.services import malware_scan

    sid, case_id = _poc_input_and_case(client, db_session, service)
    sent = len(service.texts)

    async def scan(data):
        db_session.query(WizardSession).filter(WizardSession.id == uuid.UUID(sid)).delete()
        db_session.commit()

    monkeypatch.setattr(malware_scan, "check_upload", scan)
    res = _send(client, sid, case_id, route)
    assert res.status_code == 404, res.text
    assert len(service.texts) == sent


@requires_postgres
@pytest.mark.parametrize("route", ["poc", "case", "chat", "from-poc"])
def test_more_uploads_at_once_than_the_pool_has_connections(
    client, db_session, service, monkeypatch, route
):
    """None of them may wait for a connection on the event loop, where the ones that
    hold a connection could not go on to give it back."""
    import httpx
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from wizard_api.config import get_database_url
    from wizard_api.db import get_db
    from wizard_api.main import app

    sid, case_id = _poc_input_and_case(client, db_session, service)
    engine = create_engine(get_database_url(), pool_size=2, max_overflow=0, pool_timeout=10)
    make = sessionmaker(bind=engine, autocommit=False, autoflush=False)

    def own_session():
        db = make()
        try:
            yield db
        finally:
            db.close()

    monkeypatch.setitem(app.dependency_overrides, get_db, own_session)

    async def all_at_once():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://api") as http:
            if route == "from-poc":
                url = f"/sessions/{sid}/cases/{case_id}/inputs/from-poc"
                sends = [
                    http.post(url, json={"filename": "notes.txt"}, headers=OWNER) for _ in range(8)
                ]
            else:
                path = {
                    "poc": "poc/input",
                    "case": f"cases/{case_id}/inputs",
                    "chat": "attachments",
                }[route]
                sends = [
                    http.post(
                        f"/sessions/{sid}/{path}",
                        files={"file": (f"n{n}.txt", b"plain\n", "text/plain")},
                        headers=OWNER,
                    )
                    for n in range(8)
                ]
            return await asyncio.gather(*sends)

    started = time.monotonic()
    try:
        answers = asyncio.run(all_at_once())
    finally:
        engine.dispose()
    # The same PoC file is in the case after the first: 409 for the others.
    expected = {201, 409} if route == "from-poc" else {201}
    assert {a.status_code for a in answers} == expected, [a.text for a in answers]
    assert time.monotonic() - started < 8


@requires_postgres
def test_a_session_removed_during_the_check_takes_no_file(client, db_session, service, monkeypatch):
    from wizard_api.models import WizardSession

    url, folder = _case_upload(client, db_session, ["text"])
    sid = uuid.UUID(_sid(url))

    async def check(kind, data, owner=None):
        db_session.query(WizardSession).filter(WizardSession.id == sid).delete()
        db_session.commit()

    monkeypatch.setattr(upload_refusals.content_safety, "check_upload", check)
    res = client.post(url, files={"file": ("n.txt", b"plain\n", "text/plain")}, headers=OWNER)
    assert res.status_code == 404, res.text


@requires_postgres
def test_a_user_over_the_hours_limit_is_told_when_to_try_again(
    client, db_session, service, monkeypatch
):
    monkeypatch.setattr(upload_refusals.content_safety, "_spent", {})
    monkeypatch.setenv("WIZARD_CONTENT_SAFETY_MAX_REQUESTS_PER_HOUR", "1")
    url, _ = _case_upload(client, db_session, ["text"])
    first = client.post(url, files={"file": ("a.txt", b"plain\n", "text/plain")}, headers=OWNER)
    assert first.status_code == 201, first.text
    res = client.post(url, files={"file": ("b.txt", b"other\n", "text/plain")}, headers=OWNER)
    assert res.status_code == 429, res.text
    assert res.json()["detail"]["error"] == "upload_rate_limited"
    assert int(res.headers["Retry-After"]) > 0


# ---------------------------------------------------------------- the kept file


@requires_postgres
def test_a_review_is_taken_when_the_folder_above_cannot_be_changed(
    client, db_session, service, monkeypatch
):
    """A volume's mount point belongs to root: only what is made in it is the api's."""
    above = upload_refusals.review_root().parent
    real = os.chmod

    def chmod(path, mode, **kwargs):
        if os.fspath(path) == str(above):
            raise PermissionError(path)
        real(path, mode, **kwargs)

    monkeypatch.setattr(os, "chmod", chmod)
    _appealed(client, db_session, service)
    assert stat.S_IMODE(os.stat(upload_refusals.review_root()).st_mode) == 0o700


@requires_postgres
def test_the_sessions_list_says_whether_the_file_is_still_there(client, db_session, service):
    url, _, _ = _appealed(client, db_session, service)

    def kept():
        res = client.get(f"/sessions/{_sid(url)}/upload-refusals", headers=OWNER)
        return [r["file_kept"] for r in res.json()["reviews"]]

    assert kept() == [True]
    for path in upload_refusals.review_root().iterdir():
        path.unlink()
    assert kept() == [False]


@requires_postgres
def test_a_kept_file_follows_a_new_data_key(client, db_session, service, monkeypatch):
    from wizard_api import config, data_crypto

    def keys(value):
        config.forget_consumed_secret(config.DATA_KEYS_ENV)
        monkeypatch.setenv(config.DATA_KEYS_ENV, value)

    def key(name):
        return f"{name}:{data_crypto.new_key().rpartition(':')[2]}"

    old, new = key("k1"), key("k2")
    try:
        keys(old)
        _, _, reference = _appealed(client, db_session, service)
        row = db_session.get(UploadRefusal, uuid.UUID(reference))
        keys(f"{new},{old}")
        assert upload_refusals.reseal(db_session) == 1
        assert upload_refusals.reseal(db_session) == 0
        keys(new)
        assert upload_refusals.read_copy(row) == REFUSED
        # A key that is gone: the file counts as lost, not as an error.
        keys(key("k3"))
        assert upload_refusals.read_copy(row) is None
    finally:
        config.forget_consumed_secret(config.DATA_KEYS_ENV)


@requires_postgres
def test_the_latest_decision_on_a_file_holds(client, db_session, service):
    url, _, first = _appealed(client, db_session, service)
    second = _refuse(client, url)["reference"]
    assert _appeal(client, _sid(url), second).status_code == 201
    rows = [db_session.get(UploadRefusal, uuid.UUID(r)) for r in (first, second)]
    upload_refusals.decide(db_session, rows[0], "allowed", "reviewer")
    assert db_session.query(UploadAllowance).count() == 1
    upload_refusals.decide(db_session, rows[1], "upheld", "reviewer")
    assert db_session.query(UploadAllowance).count() == 0


@requires_postgres
def test_an_operators_command_leaves_a_record_without_the_file(
    client, db_session, service, caplog, monkeypatch
):
    from wizard_api import telemetry

    monkeypatch.setattr(telemetry, "setup_for_command", lambda: None)
    monkeypatch.setattr(telemetry, "shutdown", lambda: None)
    _, _, reference = _appealed(client, db_session, service)
    caplog.set_level("INFO")
    caplog.clear()
    upload_review.main(["show", reference])
    upload_review.main(["allow", reference, "--by", "Some Reviewer"])
    records = [r for r in caplog.records if r.getMessage() == "audit.operator.upload_review"]
    assert [getattr(r, "gaik.operator.command") for r in records] == ["show", "allow"]
    assert {getattr(r, "gaik.review.id") for r in records} == {reference}
    assert "Some Reviewer" not in str([vars(r) for r in records])
