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
