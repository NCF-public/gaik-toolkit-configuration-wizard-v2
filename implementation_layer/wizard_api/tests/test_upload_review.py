"""A refused upload is recorded, its owner may ask for a review, a reviewer decides.

The content check is the local stand-in of test_content_safety (``FakeService``):
a text with the marker word gets the severity a test asks for.
"""

from __future__ import annotations

import os
import stat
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

    assert detail["error"] == "input_unsafe" and set(detail) >= {"message", "trace_id"}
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
    assert "2 kept file(s) removed" in out


def test_the_review_folder_is_beside_the_sessions_unless_set(monkeypatch, tmp_path):
    monkeypatch.delenv(upload_refusals.REVIEW_ROOT_ENV, raising=False)
    monkeypatch.setenv("WIZARD_SESSION_OUTPUT_ROOT", str(tmp_path / "sessions"))
    assert upload_refusals.review_root() == tmp_path / "upload-review"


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
