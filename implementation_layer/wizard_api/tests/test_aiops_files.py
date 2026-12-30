"""A session's files on their way to the AIOps stack (services/aiops_files).

Each test reads the ``wizard.file`` spans through an in-memory exporter: what a
span says of a file, and that its text goes only where the deployment and the
session's user allow it, cleaned of contact details and cut to size.
"""

import json
import time
from types import SimpleNamespace

import pytest
from wizard_api import telemetry
from wizard_api.services import aiops_files, poc_service
from wizard_api.session_state import (
    NOTICE_WITH_AUDIT,
    NOTICE_WITH_FILES,
    NOTICE_WITH_TEXT,
    NOTICE_WITH_THINKING,
    NOTICE_WITH_THINKING_AND_FILES,
    NOTICE_WITHOUT_TEXT,
    RECORDING_NOT_ASKED,
    RECORDING_NOT_STORED,
    RECORDING_STORED,
)


def _session(recording=RECORDING_STORED, notice=NOTICE_WITH_FILES):
    return SimpleNamespace(
        id="7f1c2a8e-0000-4000-8000-000000000001",
        aiops_recording=recording,
        aiops_notice_version=notice,
    )


TEXT = b"invoice,total\nB-5001,120.00\n"


@pytest.mark.parametrize("recording", [RECORDING_NOT_STORED, RECORDING_NOT_ASKED])
def test_a_session_whose_user_did_not_allow_storing_sends_nothing(
    file_spans, switches_on, recording
):
    sent = aiops_files.record_file(_session(recording), "input", "invoice.csv", TEXT)
    assert sent is None
    assert file_spans() == []


def test_a_stored_session_sends_kind_size_and_hash(file_spans, switches_on):
    aiops_files.record_file(_session(), "package", "run_poc.py", TEXT, blueprint_version=3)
    (span,) = file_spans()
    assert span[telemetry.FILE_KIND] == "package"
    assert span[telemetry.FILE_NAME] == "run_poc.py"
    assert span[telemetry.FILE_SIZE] == len(TEXT)
    assert len(span[telemetry.FILE_SHA256]) == 64
    assert span[telemetry.FILE_IS_TEXT] is True
    assert span[telemetry.FILE_CONTENT] == TEXT.decode()
    assert span[telemetry.BLUEPRINT_VERSION] == 3
    assert span["gaik.session.id"] == _session().id


def test_a_files_text_names_neither_its_session_nor_its_owner(file_spans, switches_on):
    owner, session = "o_" + "3f" * 16, _session()
    session.user_id, session.output_dir = owner, f"/data/sessions/{owner}/{session.id}"
    text = f"read {session.output_dir}/uploads/a.csv\nfor {owner} in {session.id}\n"
    aiops_files.record_file(session, "run_log", f"run-{session.id}.log", text.encode())
    (span,) = file_spans()
    assert span[telemetry.FILE_NAME] == "run-[session id].log"
    assert span[telemetry.FILE_CONTENT] == (
        "read [session folder]/uploads/a.csv\nfor [user id] in [session id]\n"
    )


def test_a_name_with_an_id_like_a_phone_number_loses_all_of_it(file_spans, switches_on):
    session = _session()
    session.id = "04012345-1234-4abc-8000-00000000000a"
    aiops_files.record_file(session, "run_output", f"{session.id}.json", b"{}")
    (span,) = file_spans()
    assert span[telemetry.FILE_NAME] == "[session id].json"


def test_with_the_text_switch_off_no_content_goes(file_spans, monkeypatch):
    monkeypatch.delenv("WIZARD_AIOPS_RECORD_TEXT", raising=False)
    monkeypatch.setenv("WIZARD_AIOPS_RECORD_FILE_CONTENT", "1")
    aiops_files.record_file(_session(), "run_log", "run.log", TEXT)
    (span,) = file_spans()
    assert telemetry.FILE_CONTENT not in span
    assert span[telemetry.FILE_SIZE] == len(TEXT)


def test_with_the_file_switch_off_no_content_goes(file_spans, monkeypatch):
    monkeypatch.setenv("WIZARD_AIOPS_RECORD_TEXT", "1")
    monkeypatch.delenv("WIZARD_AIOPS_RECORD_FILE_CONTENT", raising=False)
    aiops_files.record_file(_session(), "run_log", "run.log", TEXT)
    (span,) = file_spans()
    assert telemetry.FILE_CONTENT not in span


def test_a_yes_under_the_notice_without_text_sends_no_content(file_spans, switches_on):
    aiops_files.record_file(_session(notice=NOTICE_WITHOUT_TEXT), "plan", "blueprint.json", TEXT)
    (span,) = file_spans()
    assert telemetry.FILE_CONTENT not in span
    assert span[telemetry.FILE_SHA256]


@pytest.mark.parametrize("notice", [NOTICE_WITH_TEXT, NOTICE_WITH_AUDIT, NOTICE_WITH_THINKING])
@pytest.mark.parametrize("kind", ["plan", "input", "run_log", "run_output", "package", "review"])
def test_a_yes_to_the_text_of_messages_is_not_one_to_the_content_of_files(
    file_spans, switches_on, monkeypatch, notice, kind
):
    monkeypatch.setenv("WIZARD_AIOPS_RECORD_THINKING", "1")
    sent = aiops_files.record_file(_session(notice=notice), kind, "cv-matti-virtanen.csv", TEXT)
    (span,) = file_spans()
    assert telemetry.FILE_CONTENT not in span and sent.content_chars == 0
    assert span[telemetry.FILE_SIZE] == len(TEXT)
    if kind in ("input", "run_output", "package"):
        assert span[telemetry.FILE_NAME] == "file.csv"


@pytest.mark.parametrize("notice", [NOTICE_WITH_FILES, NOTICE_WITH_THINKING_AND_FILES])
def test_a_yes_to_a_notice_that_names_the_files_sends_their_content(
    file_spans, switches_on, notice
):
    aiops_files.record_file(_session(notice=notice), "input", "invoice.csv", TEXT)
    (span,) = file_spans()
    assert span[telemetry.FILE_CONTENT] == TEXT.decode()
    assert span[telemetry.FILE_NAME] == "invoice.csv"


def test_a_test_file_keeps_its_name_only_where_its_text_may_go(file_spans, monkeypatch):
    monkeypatch.delenv("WIZARD_AIOPS_RECORD_TEXT", raising=False)
    aiops_files.record_file(_session(), "input", "cv-matti-virtanen.PDF", b"%PDF-1.7\x00")
    (span,) = file_spans()
    assert span[telemetry.FILE_NAME] == "file.pdf"


def test_an_output_named_after_a_test_file_keeps_that_name_back_too(file_spans, monkeypatch):
    monkeypatch.delenv("WIZARD_AIOPS_RECORD_FILE_CONTENT", raising=False)
    aiops_files.record_file(_session(), "run_output", "cv-matti-virtanen_result.json", b"{}")
    (span,) = file_spans()
    assert span[telemetry.FILE_NAME] == "file.json"


def test_a_package_file_named_after_a_test_file_keeps_that_name_back_too(file_spans, monkeypatch):
    monkeypatch.delenv("WIZARD_AIOPS_RECORD_FILE_CONTENT", raising=False)
    name = "evals/ground_truth/cv-matti-virtanen.json"
    aiops_files.record_file(_session(), "package", name, b"{}")
    (span,) = file_spans()
    assert span[telemetry.FILE_NAME] == "file.json"


def test_a_phone_number_and_an_address_are_removed(file_spans, switches_on):
    data = b"Call 040 123 4567 or write to matti@example.fi\n"
    aiops_files.record_file(_session(), "run_output", "approval_report.txt", data)
    (span,) = file_spans()
    content = span[telemetry.FILE_CONTENT]
    assert "123 4567" not in content
    assert "matti@example.fi" not in content
    assert "[phone number removed]" in content
    assert "[email address removed]" in content


def test_an_over_size_file_is_cut_with_a_marker(file_spans, switches_on):
    data = ("x" * (aiops_files.CONTENT_MAX_CHARS + 1000)).encode()
    sent = aiops_files.record_file(_session(), "run_log", "run.log", data)
    (span,) = file_spans()
    assert span[telemetry.FILE_CONTENT].endswith(aiops_files.CUT_MARKER)
    assert len(span[telemetry.FILE_CONTENT]) == (
        aiops_files.CONTENT_MAX_CHARS + len(aiops_files.CUT_MARKER)
    )
    assert span[telemetry.FILE_CONTENT_TRUNCATED] is True
    assert span[telemetry.FILE_SIZE] == len(data)
    assert sent.truncated


def test_a_phone_number_across_the_cut_is_still_removed(file_spans, switches_on):
    head = "x" * (aiops_files.CONTENT_MAX_CHARS - 6) + " "
    data = (head + "040 123 4567 and more").encode()
    aiops_files.record_file(_session(), "run_log", "run.log", data)
    (span,) = file_spans()
    assert "040 1" not in span[telemetry.FILE_CONTENT]


def test_a_binary_file_sends_no_content(file_spans, switches_on):
    data = b"%PDF-1.7\n\x00\x01\x02\xff"
    aiops_files.record_file(_session(), "input", "invoice.pdf", data)
    (span,) = file_spans()
    assert span[telemetry.FILE_IS_TEXT] is False
    assert telemetry.FILE_CONTENT not in span
    assert telemetry.FILE_CONTENT_TRUNCATED not in span
    assert span[telemetry.FILE_SIZE] == len(data)


def test_a_pdf_that_is_valid_text_sends_no_content(file_spans, switches_on):
    """The privacy notice says a PDF's content is not stored; a PDF written without
    compression is valid UTF-8, with its words readable in it."""
    data = poc_service._minimal_pdf_bytes("CV", ["Matti Virtanen"])
    assert "Matti Virtanen" in data.decode("utf-8")
    for kind in ("input", "run_output", "package"):
        aiops_files.record_file(_session(), kind, "cv.pdf", data)
    spans = file_spans()
    assert len(spans) == 3
    for span in spans:
        assert span[telemetry.FILE_IS_TEXT] is False
        assert telemetry.FILE_CONTENT not in span


def test_one_call_sends_at_most_its_budget_of_text(file_spans, switches_on):
    big = ("y" * aiops_files.CONTENT_MAX_CHARS).encode()
    count = aiops_files.CALL_CONTENT_MAX_CHARS // aiops_files.CONTENT_MAX_CHARS + 2
    sent = aiops_files.record_files(
        _session(), "package", [(f"f{i}.py", big) for i in range(count)]
    )
    spans = file_spans()
    assert len(spans) == count
    total = sum(len(s.get(telemetry.FILE_CONTENT, "")) for s in spans)
    assert total <= aiops_files.CALL_CONTENT_MAX_CHARS
    # The last file had text to send and none fitted: it goes with its hash, marked cut.
    assert telemetry.FILE_CONTENT not in spans[-1]
    assert spans[-1][telemetry.FILE_CONTENT_TRUNCATED] is True
    assert spans[-1][telemetry.FILE_SHA256] == sent[-1].sha256


def test_a_run_file_names_its_run(file_spans, switches_on):
    aiops_files.record_file(
        _session(), "run_output", "out.json", b"{}", run_id="20261215120000-abc"
    )
    (span,) = file_spans()
    assert span["gaik.sandbox.run_id"] == telemetry.run_ref("20261215120000-abc")


def test_an_unknown_kind_is_refused(switches_on):
    with pytest.raises(ValueError):
        aiops_files.record_file(_session(), "chat", "x.txt", b"x")


CONTACT = (
    "Matti M\u00e4kinen\n040\u00a0123\u00a04567\n131052-308T\t"
    "matti.m\u00e4kinen@example.fi\r+358 40 765 4321"
)


@pytest.mark.parametrize("ascii_only", [True, False])
@pytest.mark.parametrize("nested", [False, True])
def test_contact_details_after_an_escape_in_json_are_removed(
    file_spans, switches_on, ascii_only, nested
):
    """In JSON a line break is a backslash and an n, which is no part of the number after it."""
    data = json.dumps({"contact": CONTACT, "order": "B-5001"}, ensure_ascii=ascii_only)
    if nested:
        data = json.dumps({"reply": data}, ensure_ascii=ascii_only)
    aiops_files.record_file(_session(), "run_output", "result.json", data.encode())
    (span,) = file_spans()
    content = span[telemetry.FILE_CONTENT]
    for detail in ("4567", "4321", "308T", "kinen@"):
        assert detail not in content
    assert "B-5001" in content
    json.loads(content)


def test_a_number_at_the_cut_of_a_text_that_cleaning_shortened_is_not_sent(file_spans, switches_on):
    address = "a-long-first-name.and-a-long-last-name@department.example.fi "
    size = aiops_files.CONTENT_MAX_CHARS + aiops_files._CLEAN_MARGIN
    head = (address * (size // len(address) + 1))[: size - 8] + " "
    aiops_files.record_file(_session(), "run_log", "run.log", (head + "040 123 4567").encode())
    (span,) = file_spans()
    assert "040 12" not in span[telemetry.FILE_CONTENT]
    assert span[telemetry.FILE_CONTENT].endswith(aiops_files.CUT_MARKER)


def test_a_key_in_a_file_is_removed(file_spans, switches_on):
    key = "a1B2" * 8
    aiops_files.record_file(_session(), "package", "config.yaml", f"api_key: {key}\n".encode())
    (span,) = file_spans()
    assert span[telemetry.FILE_CONTENT] == "api_key: [key removed]\n"


def test_a_long_run_of_backslashes_is_cleaned_at_once(file_spans, switches_on):
    started = time.monotonic()
    aiops_files.record_file(_session(), "run_log", "run.log", b"\\" * 200_000)
    assert time.monotonic() - started < 5


# -- a case: what the PoC answered and what a reviewer decided ------------------

AI_RECORD = {"task_type": "", "quantity": 2, "location": "A15"}
APPROVED = {"task_type": "kerää", "quantity": 15, "location": "A15"}


def _case(run_id, status="approved", action="approve", record=APPROVED, comment=""):
    return {
        "id": "8714e2c3-73d7-4471-9040-af15b0ece726",
        "run_id": run_id,
        "status": status,
        "comment": comment,
        "result": {"record": AI_RECORD, "pending_items": 1},
        "record": record,
        "events": [{"role": "Esimies", "action": action, "detail": ""}],
    }


def test_a_case_run_sends_its_answer_once_with_its_case_and_run(file_spans, switches_on):
    case = _case("20261221120605-aaaa0001", status="review")
    sent = aiops_files.record_case_run(_session(), case)
    again = aiops_files.record_case_run(_session(), case)
    (span,) = file_spans()
    assert [s.kind for s in sent] == ["run_output"] and again == []
    assert span[telemetry.FILE_NAME] == "record.json"
    assert json.loads(span[telemetry.FILE_CONTENT]) == AI_RECORD
    assert span[telemetry.CASE_ID] == telemetry.case_ref(case["id"])
    assert span["gaik.sandbox.run_id"] == telemetry.run_ref(case["run_id"])
    assert span[aiops_files.RUN_PENDING_ITEMS] == 1


def test_a_case_run_without_a_result_sends_nothing(file_spans, switches_on):
    case = {**_case("20261221120605-aaaa0002", status="failed"), "result": None}
    assert aiops_files.record_case_run(_session(), case) == []
    assert file_spans() == []


@pytest.mark.parametrize("recording", [RECORDING_NOT_STORED, RECORDING_NOT_ASKED])
def test_a_session_not_stored_sends_no_case_run_and_no_review(
    file_spans, review_spans, switches_on, recording
):
    session = _session(recording)
    assert aiops_files.record_case_run(session, _case("20261221120605-aaaa0003")) == []
    assert aiops_files.record_review(session, _case("20261221120605-aaaa0003"), "approve") is None
    assert file_spans() == [] and review_spans() == []


def test_an_approval_counts_the_fields_the_reviewer_changed(review_spans, file_spans, switches_on):
    aiops_files.record_review(_session(), _case("20261221120605-aaaa0004"), "approve")
    (span,) = review_spans()
    assert span[telemetry.REVIEW_ACTION] == "approve"
    assert span[telemetry.REVIEW_FIELDS_TOTAL] == 3
    assert span[telemetry.REVIEW_FIELDS_CHANGED] == 2
    assert span[telemetry.CASE_ID].startswith("case-")
    (decision,) = file_spans()
    assert decision[telemetry.FILE_KIND] == "review"
    content = json.loads(decision[telemetry.FILE_CONTENT])
    assert content["changed"] == ["task_type", "quantity"]
    assert content["record"] == APPROVED and content["role"] == "Esimies"


def test_without_the_file_switch_a_review_sends_its_numbers_and_no_text(
    review_spans, file_spans, monkeypatch
):
    monkeypatch.setenv("WIZARD_AIOPS_RECORD_TEXT", "1")
    monkeypatch.delenv("WIZARD_AIOPS_RECORD_FILE_CONTENT", raising=False)
    aiops_files.record_review(_session(), _case("20261221120605-aaaa0005"), "approve")
    (span,) = review_spans()
    assert span[telemetry.REVIEW_FIELDS_CHANGED] == 2
    (decision,) = file_spans()
    assert telemetry.FILE_CONTENT not in decision


@pytest.mark.parametrize("kind", ["run_output", "review"])
def test_an_answer_or_a_review_goes_without_its_hash_where_its_text_may_not(
    file_spans, monkeypatch, kind
):
    monkeypatch.setenv("WIZARD_AIOPS_RECORD_TEXT", "1")
    monkeypatch.delenv("WIZARD_AIOPS_RECORD_FILE_CONTENT", raising=False)
    sent = aiops_files.record_file(_session(), kind, "record.json", TEXT)
    monkeypatch.setenv("WIZARD_AIOPS_RECORD_FILE_CONTENT", "1")
    aiops_files.record_file(_session(), kind, "record.json", TEXT)
    without, with_text = file_spans()
    assert telemetry.FILE_SHA256 not in without and sent.sha256 is None
    assert without[telemetry.FILE_SIZE] == len(TEXT)
    assert len(with_text[telemetry.FILE_SHA256]) == 64


def test_a_settled_case_with_no_record_sends_nothing(file_spans, switches_on):
    case = {**_case("20261221120605-aaaa0013", status="review"), "result": {"record": None}}
    assert aiops_files.record_case_run(_session(), case) == []
    assert file_spans() == []


def test_a_rejection_has_no_field_counts_and_keeps_its_reason(
    review_spans, file_spans, switches_on
):
    case = _case("20261221120605-aaaa0006", "rejected", "reject", AI_RECORD, "väärä hylly")
    aiops_files.record_review(_session(), case, "reject")
    (span,) = review_spans()
    assert span[telemetry.REVIEW_ACTION] == "reject"
    assert telemetry.REVIEW_FIELDS_TOTAL not in span
    content = json.loads(file_spans()[0][telemetry.FILE_CONTENT])
    assert content == {"action": "reject", "role": "Esimies", "comment": "väärä hylly"}


def test_an_approval_does_not_repeat_the_comment_of_an_earlier_return(file_spans, switches_on):
    case = _case("20261221120605-aaaa0007", comment="korjaa määrä")
    aiops_files.record_review(_session(), case, "approve")
    assert json.loads(file_spans()[0][telemetry.FILE_CONTENT])["comment"] == ""


def test_a_failed_rerun_does_not_send_the_answer_of_an_earlier_round(file_spans, switches_on):
    # A failed run leaves the earlier round's result on the case.
    case = _case("20261221120605-aaaa0008", status="failed")
    assert aiops_files.record_case_run(_session(), case) == []
    assert file_spans() == []


def test_a_case_completed_without_a_review_sends_its_answer(file_spans, switches_on):
    case = _case("20261221120605-aaaa0009", status="completed")
    assert [s.kind for s in aiops_files.record_case_run(_session(), case)] == ["run_output"]


def test_the_review_status_an_approval_sets_is_no_change_by_the_reviewer(review_spans, switches_on):
    case = {
        **_case("20261221120605-aaaa0010"),
        "result": {"record": {"topic": "budget", "review_status": "pending"}},
        "record": {"topic": "budget", "review_status": "approved"},
    }
    aiops_files.record_review(_session(), case, "approve")
    (span,) = review_spans()
    assert span[telemetry.REVIEW_FIELDS_CHANGED] == 0
    assert span[telemetry.REVIEW_FIELDS_TOTAL] == 2


def test_a_case_answer_and_review_count_on_the_version_the_case_ran_on(
    review_spans, file_spans, switches_on
):
    session = SimpleNamespace(**vars(_session()), active_version=3)
    case = {**_case("20261221120605-aaaa0011", status="review"), "blueprint_version": 2}
    aiops_files.record_case_run(session, case)
    aiops_files.record_review(session, {**case, "status": "approved"}, "approve")
    assert review_spans()[0][telemetry.BLUEPRINT_VERSION] == 2
    assert {s[telemetry.BLUEPRINT_VERSION] for s in file_spans()} == {2}


def test_a_case_from_before_the_case_kept_its_version_counts_on_the_active_one(
    review_spans, switches_on
):
    session = SimpleNamespace(**vars(_session()), active_version=3)
    aiops_files.record_review(session, _case("20261221120605-aaaa0012"), "approve")
    assert review_spans()[0][telemetry.BLUEPRINT_VERSION] == 3
