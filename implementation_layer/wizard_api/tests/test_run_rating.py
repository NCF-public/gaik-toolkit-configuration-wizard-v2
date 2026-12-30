"""A user's thumbs up or down on a test run's result (M4, services/run_rating).

The rating is kept on the session against the blueprint version, its comment
cleaned of contact details first, and goes to AIOps as one ``wizard.rating``
span. A session whose user did not allow storing is never asked, and a rating
of it is refused.
"""

import json
import os
import uuid

import pytest
from helpers import requires_postgres
from wizard_api.ownership import USER_HEADER
from wizard_api.services import run_context, session_service

OWNER = "rater@example.com"
AS_OWNER = {USER_HEADER: OWNER}
RUN = "20261217120000-a1b2c3"


def _session(client, db_session, answer: str | None = "stored", notice: int = 3) -> str:
    """A session of OWNER with one saved test run, RUN, and the storing answer given."""
    created = client.post("/sessions", json={"user_id": OWNER, "title": "Rate"}, headers=AS_OWNER)
    assert created.status_code == 201, created.text
    sid = created.json()["id"]
    if answer is not None:
        answered = client.post(
            f"/sessions/{sid}/recording",
            json={"aiops_recording": answer, "notice_version": notice},
            headers=AS_OWNER,
        )
        assert answered.status_code == 200, answered.text
    output_dir = session_service.get_session(db_session, uuid.UUID(sid)).output_dir
    os.makedirs(run_context.run_dir(output_dir, RUN), exist_ok=True)
    with open(os.path.join(run_context.run_dir(output_dir, RUN), "run.json"), "w") as fh:
        json.dump({"run_id": RUN, "phase": "succeeded"}, fh)
    return sid


def _rate(client, sid: str, rating: str = "up", comment=None, run: str = RUN, headers=None):
    return client.post(
        f"/sessions/{sid}/runs/{run}/rating",
        json={"rating": rating, "comment": comment},
        headers=AS_OWNER if headers is None else headers,
    )


@pytest.fixture(autouse=True)
def _no_rate_limit_from_another_test():
    from wizard_api.services import run_rating

    run_rating.forget_counts()
    yield
    run_rating.forget_counts()


# --- the route --------------------------------------------------------------


@requires_postgres
def test_a_rating_is_kept_against_the_active_blueprint_version(client, db_session):
    sid = _session(client, db_session)
    assert client.post(f"/sessions/{sid}/versions", json={"note": "v2"}).status_code == 200

    rated = _rate(client, sid, "down", "The totals are wrong")

    assert rated.status_code == 201, rated.text
    body = rated.json()
    assert body["run_id"] == RUN
    assert body["rating"] == "down"
    assert body["comment"] == "The totals are wrong"
    assert body["blueprint_version"] == 2
    assert body["rated_at"]
    assert client.get(f"/sessions/{sid}/ratings", headers=AS_OWNER).json() == [body]


@requires_postgres
def test_a_rating_is_of_the_version_its_run_was_started_on(client, db_session):
    sid = _session(client, db_session)
    session = session_service.get_session(db_session, uuid.UUID(sid))
    session.session_metadata = {**session.session_metadata, "run_versions": {RUN: 1}}
    db_session.commit()
    assert client.post(f"/sessions/{sid}/versions", json={"note": "v2"}).status_code == 200

    assert _rate(client, sid, "down", "Wrong").json()["blueprint_version"] == 1


@requires_postgres
def test_a_rating_without_a_comment_is_kept(client, db_session):
    sid = _session(client, db_session)

    rated = client.post(f"/sessions/{sid}/runs/{RUN}/rating", json={"rating": "up"})

    assert rated.status_code == 201
    assert rated.json()["comment"] is None


@requires_postgres
def test_a_new_rating_of_the_same_run_replaces_the_old_one(client, db_session):
    sid = _session(client, db_session)
    _rate(client, sid, "down", "Wrong totals")

    again = _rate(client, sid, "up", "Fixed now")

    assert again.status_code == 201
    listed = client.get(f"/sessions/{sid}/ratings", headers=AS_OWNER).json()
    assert [(r["rating"], r["comment"]) for r in listed] == [("up", "Fixed now")]


@pytest.mark.parametrize("answer", ["not_stored", None])
@requires_postgres
def test_a_session_that_does_not_store_its_data_is_not_rated(client, db_session, answer):
    sid = _session(client, db_session, answer=answer)

    refused = _rate(client, sid, "up", "Fine")

    assert refused.status_code == 409
    assert refused.json()["detail"]["error"] == "rating_not_asked"
    assert client.get(f"/sessions/{sid}/ratings", headers=AS_OWNER).json() == []


@requires_postgres
def test_a_run_the_session_does_not_have_is_not_found(client, db_session):
    sid = _session(client, db_session)

    assert _rate(client, sid, run="20261217120000-zzzzzz").status_code == 404
    assert _rate(client, sid, run="..").status_code == 404
    assert client.get(f"/sessions/{sid}/ratings", headers=AS_OWNER).json() == []


@requires_postgres
def test_a_run_of_another_session_is_not_found(client, db_session):
    rated = _session(client, db_session)
    other = client.post("/sessions", json={"user_id": OWNER, "title": "Other"}, headers=AS_OWNER)
    other_id = other.json()["id"]
    client.post(
        f"/sessions/{other_id}/recording",
        json={"aiops_recording": "stored", "notice_version": 3},
        headers=AS_OWNER,
    )

    assert _rate(client, other_id).status_code == 404
    assert _rate(client, rated).status_code == 201


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"rating": "sideways"},
        {"rating": 5},
        {"rating": "up", "comment": 3},
        {"rating": "up", "comment": "x" * 1001},
    ],
)
@requires_postgres
def test_a_bad_body_is_refused(client, db_session, body):
    sid = _session(client, db_session)

    refused = client.post(f"/sessions/{sid}/runs/{RUN}/rating", json=body, headers=AS_OWNER)

    assert refused.status_code == 422
    assert client.get(f"/sessions/{sid}/ratings", headers=AS_OWNER).json() == []


@requires_postgres
def test_a_comment_of_the_longest_length_is_kept(client, db_session):
    sid = _session(client, db_session)

    rated = _rate(client, sid, "up", "x" * 1000)

    assert rated.status_code == 201
    assert rated.json()["comment"] == "x" * 1000


@requires_postgres
def test_the_ratings_cannot_be_set_with_a_patch(client, db_session):
    sid = _session(client, db_session)

    patched = client.patch(
        f"/sessions/{sid}",
        json={"metadata": {"ratings": [{"run_id": RUN, "rating": "up"}]}},
        headers=AS_OWNER,
    )

    assert patched.status_code in (400, 403, 409, 422)
    assert client.get(f"/sessions/{sid}/ratings", headers=AS_OWNER).json() == []


# --- ownership --------------------------------------------------------------

OTHER = {USER_HEADER: "someone-else@example.com"}


@requires_postgres
def test_another_user_can_neither_rate_nor_read_the_ratings(client, db_session):
    sid = _session(client, db_session)
    _rate(client, sid, "up", "Good")

    refused = _rate(client, sid, "down", "Not mine", headers=OTHER)
    listed = client.get(f"/sessions/{sid}/ratings", headers=OTHER)

    # The 404 a missing session gets, so a caller cannot tell "not yours" from "none".
    assert refused.status_code == 404
    assert listed.status_code == 404
    kept = client.get(f"/sessions/{sid}/ratings", headers=AS_OWNER).json()
    assert [(r["rating"], r["comment"]) for r in kept] == [("up", "Good")]


@requires_postgres
def test_a_session_that_does_not_exist_is_not_found(client):
    missing = str(uuid.uuid4())

    assert _rate(client, missing).status_code == 404
    assert client.get(f"/sessions/{missing}/ratings", headers=AS_OWNER).status_code == 404


# --- the comment is cleaned of contact details --------------------------------


@pytest.mark.parametrize(
    "written",
    [
        "+358 40 123 4567",
        "040-1234567",
        "0401234567",
        "matti.meikalainen@example.com",
    ],
)
@requires_postgres
def test_contact_details_are_removed_before_the_comment_is_kept(client, db_session, written):
    from wizard_api.services.contact_details import EMAIL_REMOVED, PHONE_REMOVED

    sid = _session(client, db_session)

    rated = _rate(client, sid, "down", f"Call me at {written} about invoice 4711")

    marker = EMAIL_REMOVED if "@" in written else PHONE_REMOVED
    expected = f"Call me at {marker} about invoice 4711"
    assert rated.json()["comment"] == expected
    stored = client.get(f"/sessions/{sid}/ratings", headers=AS_OWNER).json()
    assert [r["comment"] for r in stored] == [expected]
    session = session_service.get_session(db_session, uuid.UUID(sid))
    assert written not in json.dumps(session.session_metadata)


@requires_postgres
def test_a_blank_comment_is_kept_as_none(client, db_session):
    sid = _session(client, db_session)

    assert _rate(client, sid, "up", "   ").json()["comment"] is None


# --- the wizard.rating span ---------------------------------------------------


def _one_span(rating_spans) -> dict:
    (span,) = rating_spans()
    return span


@requires_postgres
def test_a_rating_is_one_span_with_its_value_run_session_and_version(
    client, db_session, rating_spans, monkeypatch
):
    from wizard_api import telemetry

    monkeypatch.setenv("WIZARD_AIOPS_RECORD_TEXT", "1")
    sid = _session(client, db_session, notice=3)
    client.post(f"/sessions/{sid}/versions", json={"note": "v2"})

    _rate(client, sid, "down", "Totals wrong, call 040-1234567")

    span = _one_span(rating_spans)
    assert span[telemetry.RATING_VALUE] == "down"
    assert span[telemetry.RATING_RUN_ID] == telemetry.run_ref(RUN)
    assert span["gaik.session.id"] == sid
    assert span[telemetry.BLUEPRINT_VERSION] == 2
    # The text is allowed here: the comment goes, cleaned like the stored one.
    assert span[telemetry.RATING_COMMENT] == "Totals wrong, call [phone number removed]"
    # The run's own id never leaves the pod, nor does the number.
    assert RUN not in json.dumps(span)
    assert "1234567" not in json.dumps(span)


@requires_postgres
def test_without_the_text_switch_the_span_has_no_comment(
    client, db_session, rating_spans, monkeypatch
):
    from wizard_api import telemetry

    monkeypatch.delenv("WIZARD_AIOPS_RECORD_TEXT", raising=False)
    sid = _session(client, db_session, notice=3)

    _rate(client, sid, "up", "Looks right")

    span = _one_span(rating_spans)
    assert span[telemetry.RATING_VALUE] == "up"
    assert telemetry.RATING_COMMENT not in span
    assert "Looks right" not in json.dumps(span)


@requires_postgres
def test_under_the_notice_without_text_the_span_has_no_comment(
    client, db_session, rating_spans, monkeypatch
):
    from wizard_api import telemetry
    from wizard_api.session_state import NOTICE_WITH_AUDIT_WITHOUT_TEXT

    monkeypatch.setenv("WIZARD_AIOPS_RECORD_TEXT", "1")
    sid = _session(client, db_session, notice=NOTICE_WITH_AUDIT_WITHOUT_TEXT)

    _rate(client, sid, "up", "Looks right")

    span = _one_span(rating_spans)
    assert span[telemetry.RATING_VALUE] == "up"
    assert telemetry.RATING_COMMENT not in span
    # The comment is still kept on the session for its user.
    assert client.get(f"/sessions/{sid}/ratings", headers=AS_OWNER).json()[0]["comment"] == (
        "Looks right"
    )


@requires_postgres
def test_a_refused_rating_sends_no_span(client, db_session, rating_spans):
    sid = _session(client, db_session, answer="not_stored")

    assert _rate(client, sid, "up", "Fine").status_code == 409
    assert _rate(client, _session(client, db_session), run="..").status_code == 404

    assert rating_spans() == []


def test_a_comment_on_its_span_names_no_session(monkeypatch):
    from types import SimpleNamespace

    from wizard_api import telemetry
    from wizard_api.services import run_rating

    monkeypatch.setenv("WIZARD_AIOPS_RECORD_TEXT", "1")
    sid = "04012345-1234-4abc-8000-00000000000a"
    session = SimpleNamespace(id=sid, aiops_recording="stored", aiops_notice_version=8)
    entry = {"rating": "down", "run_id": "r", "comment": f"See /sessions/{sid}"}
    sent = run_rating.span_attributes(session, entry)
    assert sent[telemetry.RATING_COMMENT] == "See /sessions/[session id]"


def test_a_session_not_stored_gets_no_span_attributes():
    from types import SimpleNamespace

    from wizard_api.services import run_rating

    session = SimpleNamespace(id=uuid.uuid4(), aiops_recording="not_stored", aiops_notice_version=3)
    entry = {"run_id": RUN, "rating": "up", "comment": "x", "blueprint_version": 1}

    assert run_rating.span_attributes(session, entry) is None


# --- the per-user rate limit --------------------------------------------------


@requires_postgres
def test_a_user_over_the_limit_is_refused_until_the_minute_has_passed(
    client, db_session, monkeypatch
):
    monkeypatch.setenv("WIZARD_MAX_RATINGS_PER_MINUTE", "2")
    sid = _session(client, db_session)

    assert _rate(client, sid, "up").status_code == 201
    assert _rate(client, sid, "down").status_code == 201
    refused = _rate(client, sid, "up", "Third")

    assert refused.status_code == 429
    assert refused.json()["detail"]["error"] == "rating_rate_limited"
    assert 1 <= int(refused.headers["Retry-After"]) <= 60
    # The refused rating was not kept.
    assert client.get(f"/sessions/{sid}/ratings", headers=AS_OWNER).json()[0]["rating"] == "down"


def test_the_limit_counts_a_sliding_minute_and_only_stored_ratings(monkeypatch):
    from wizard_api.services import run_rating

    monkeypatch.setenv("WIZARD_MAX_RATINGS_PER_MINUTE", "2")
    run_rating.count_rating("u", now=100.0)
    run_rating.check_rate("u", now=100.0)  # a check alone counts nothing
    run_rating.count_rating("u", now=130.0)

    with pytest.raises(run_rating.RatingRateLimitError) as refused:
        run_rating.check_rate("u", now=150.0)
    assert refused.value.retry_after_s == 10
    run_rating.check_rate("other", now=150.0)  # per user
    run_rating.check_rate("u", now=160.5)  # the first one has left the minute


def test_the_limit_is_ten_a_minute_by_default_and_zero_turns_it_off(monkeypatch):
    from wizard_api import config
    from wizard_api.services import run_rating

    monkeypatch.delenv("WIZARD_MAX_RATINGS_PER_MINUTE", raising=False)
    assert config.max_ratings_per_minute() == 10
    monkeypatch.setenv("WIZARD_MAX_RATINGS_PER_MINUTE", "not a number")
    assert config.max_ratings_per_minute() == 10

    monkeypatch.setenv("WIZARD_MAX_RATINGS_PER_MINUTE", "0")
    for _ in range(50):
        run_rating.count_rating("u", now=1.0)
    run_rating.check_rate("u", now=1.0)


# --- the comment stays out of the logs ----------------------------------------

#: A comment no log line would hold by chance.
SECRET_WORDS = "Kumquat-zebra remark"


@requires_postgres
def test_the_comment_is_in_no_log_line(client, db_session, rating_spans, monkeypatch, caplog):
    from wizard_api import telemetry

    monkeypatch.setenv("WIZARD_AIOPS_RECORD_TEXT", "1")
    monkeypatch.setenv("WIZARD_MAX_RATINGS_PER_MINUTE", "1")
    caplog.set_level("DEBUG")
    sid = _session(client, db_session)
    refused_sid = _session(client, db_session, answer="not_stored")

    assert _rate(client, sid, "down", SECRET_WORDS).status_code == 201
    assert _rate(client, sid, "down", SECRET_WORDS).status_code == 429
    assert _rate(client, refused_sid, "down", SECRET_WORDS).status_code == 409
    assert _rate(client, sid, "down", SECRET_WORDS, run="..").status_code == 404
    assert _rate(client, sid, "down", SECRET_WORDS + "x" * 1000).status_code == 422
    client.get(f"/sessions/{sid}/ratings", headers=AS_OWNER)

    assert caplog.records, "nothing was logged: the check would hold without a log"
    assert SECRET_WORDS not in caplog.text
    assert all(SECRET_WORDS not in str(r.args) for r in caplog.records)
    assert rating_spans()[0][telemetry.RATING_COMMENT] == SECRET_WORDS


def test_a_span_that_fails_is_logged_without_the_comment(monkeypatch, caplog):
    from types import SimpleNamespace

    from wizard_api import telemetry
    from wizard_api.services import run_rating

    class Failing:
        def start_as_current_span(self, name):
            raise RuntimeError(f"could not send {SECRET_WORDS}")

    monkeypatch.setenv("WIZARD_AIOPS_RECORD_TEXT", "1")
    monkeypatch.setattr(telemetry, "tracer", Failing())
    caplog.set_level("DEBUG")
    session = SimpleNamespace(id=uuid.uuid4(), aiops_recording="stored", aiops_notice_version=3)
    entry = {"run_id": RUN, "rating": "down", "comment": SECRET_WORDS, "blueprint_version": 1}

    run_rating.record_span(session, entry)  # does not raise

    assert "was not sent to AIOps (RuntimeError)" in caplog.text
    assert SECRET_WORDS not in caplog.text
    assert all(r.exc_info is None for r in caplog.records)


# --- taking a rating back ---------------------------------------------------


def _remove(client, sid: str, run: str = RUN, headers=None):
    return client.delete(
        f"/sessions/{sid}/runs/{run}/rating", headers=AS_OWNER if headers is None else headers
    )


@requires_postgres
def test_a_rating_taken_back_is_gone_and_the_others_stay(client, db_session):
    sid = _session(client, db_session)
    _rate(client, sid, "up", "Good")
    session = session_service.get_session(db_session, uuid.UUID(sid))
    other = "20261217130000-d4e5f6"
    os.makedirs(run_context.run_dir(session.output_dir, other), exist_ok=True)
    with open(os.path.join(run_context.run_dir(session.output_dir, other), "run.json"), "w") as fh:
        json.dump({"run_id": other, "phase": "succeeded"}, fh)
    _rate(client, sid, "down", run=other)

    removed = _remove(client, sid)

    assert removed.status_code == 204
    kept = client.get(f"/sessions/{sid}/ratings", headers=AS_OWNER).json()
    assert [(r["run_id"], r["rating"]) for r in kept] == [(other, "down")]


@requires_postgres
def test_taking_back_a_rating_that_is_not_there_changes_nothing(client, db_session, rating_spans):
    sid = _session(client, db_session)

    assert _remove(client, sid).status_code == 204
    assert client.get(f"/sessions/{sid}/ratings", headers=AS_OWNER).json() == []
    assert rating_spans() == []


@requires_postgres
@pytest.mark.parametrize("answer", [None, "not_stored"])
def test_a_session_that_does_not_store_its_data_takes_nothing_back(client, db_session, answer):
    sid = _session(client, db_session, answer=answer)

    refused = _remove(client, sid)

    assert refused.status_code == 409
    assert refused.json()["detail"]["error"] == "rating_not_asked"


@requires_postgres
def test_another_user_cannot_take_a_rating_back(client, db_session):
    sid = _session(client, db_session)
    _rate(client, sid, "up", "Good")

    assert _remove(client, sid, headers=OTHER).status_code == 404
    kept = client.get(f"/sessions/{sid}/ratings", headers=AS_OWNER).json()
    assert [r["rating"] for r in kept] == ["up"]


@requires_postgres
def test_a_rating_taken_back_is_one_span_that_says_removed_without_a_comment(
    client, db_session, rating_spans, monkeypatch
):
    from wizard_api import telemetry

    monkeypatch.setenv("WIZARD_AIOPS_RECORD_TEXT", "1")
    sid = _session(client, db_session, notice=3)
    _rate(client, sid, "down", "Totals wrong")

    _remove(client, sid)

    rated, removed = rating_spans()
    assert rated[telemetry.RATING_VALUE] == "down"
    assert removed[telemetry.RATING_VALUE] == telemetry.RATING_REMOVED
    assert removed[telemetry.RATING_RUN_ID] == telemetry.run_ref(RUN)
    assert removed["gaik.session.id"] == sid
    assert removed[telemetry.BLUEPRINT_VERSION] == rated[telemetry.BLUEPRINT_VERSION]
    assert telemetry.RATING_COMMENT not in removed
