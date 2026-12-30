"""The judge (session_scores.judge): reading an export, marking it, and writing the marks.

The test case is invented, and the model is a local stand-in that answers as Anthropic's or
Google's API does, so MLflow's own judge runs with its real request and parsing.
"""

import io
import json
import math
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

import pytest
from session_scores import export, facts, job, judge
from session_scores.facts import Span
from session_scores.job import Header
from session_scores.judge import Mark

RUN_1, RUN_2 = "20270104101500-0a1b2c3d", "20270104103000-4e5f6a7b"
CHECKS = {"total": "The total is 160 euros.", "sender": "The sender is Example Oy."}
NO_PARTS = "(no parts)"
GOOD = ["total | pass | The output says EUR 160.", "sender | fail | The output names nobody."]


@pytest.fixture
def exported(tmp_path):
    """A session with a failed and a passed test run of an invented case."""
    path = tmp_path / "export.zip"
    with zipfile.ZipFile(path, "w") as z:
        messages = [{"role": "user", "content": "Read my invoices"}]
        z.writestr("session.json", json.dumps({"metadata": {"messages": messages}}))
        failed = {"phase": "failed", "exit_code": 1, "failure_reason": "no key"}
        z.writestr(f"files/runs/{RUN_1}/run.json", json.dumps(failed))
        z.writestr(f"files/runs/{RUN_1}/output/old.json", "first answer")
        z.writestr(f"files/runs/{RUN_2}/run.json", json.dumps({"phase": "succeeded"}))
        z.writestr(f"files/runs/{RUN_2}/output/result.json", '{"total": "EUR 160"}')
        z.writestr(f"files/runs/{RUN_2}/output/photo.jpg", b"\xff\xd8\xff")
        z.writestr("files/use_case.blueprint.json", '{"name": "Invoices"}')
        z.writestr("files/poc/README.md", "How to run it")
        z.writestr("files/poc/run_poc.py", "def stop_without_a_due_date(): ...")
        z.writestr("files/poc/validators.py", "def refuse_a_negative_total(): ...")
        z.writestr("files/poc/sample_input/notes.md", "left out")
        z.writestr("files/poc/app.py", "the test page")
        z.writestr("files/poc/schemas/fields.json", "left out")
    return path


def test_the_judge_reads_the_last_run_the_plan_and_the_conversation(exported):
    session = export.read_session(exported)
    assert (session.last_run, session.last_run_passed) == (RUN_2, True)
    for part in (
        "EUR 160",
        "no key",
        '"Invoices"',
        "How to run it",
        "def stop_without",
        "def refuse_a_negative_total",
        "Files not shown here: poc/sample_input/notes.md, poc/app.py, poc/schemas/fields.json",
        "Read my invoices",
    ):
        assert part in session.text
    assert "first answer" not in session.text
    assert "left out" not in session.text
    assert "the test page" not in session.text
    assert "[not text: 3 bytes]" in session.text


def test_a_session_without_a_test_run_is_not_judged(tmp_path):
    path = tmp_path / "export.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("session.json", "{}")
    with pytest.raises(ValueError, match="no test run"):
        export.read_session(path)


def test_a_word_documents_lines_and_signs_are_kept():
    body = "<w:p><w:t>Virta &amp; Co</w:t><w:br/><w:t>Total 160</w:t></w:p><w:p>End</w:p>"
    file = io.BytesIO()
    with zipfile.ZipFile(file, "w") as z:
        z.writestr("word/document.xml", f"<w:document>{body}</w:document>")
    assert export.as_text("a.docx", file.getvalue()) == "Virta & Co\nTotal 160\nEnd\n"


def test_an_excel_files_cells_are_read(monkeypatch):
    from openpyxl import Workbook

    book, file = Workbook(), io.BytesIO()
    book.active.title = "Invoices"
    book.active.append(["Total", 160.5])
    book.active.append([None, None])
    book.active.append(["Sum", "=B1*2"])  # Never calculated: it has no saved result.
    book.save(file)
    data = file.getvalue()
    assert export.as_text("a.xlsx", data) == "[sheet Invoices]\nTotal\t160.5\nSum\t=B1*2"
    monkeypatch.setattr(export, "MAX_BYTES", 100)
    assert export.as_text("a.xlsx", data).startswith("[not read")


def test_a_workbooks_cell_far_away_is_not_read_up_to():
    from openpyxl import Workbook

    book, file = Workbook(), io.BytesIO()
    book.active["A1"], book.active["XFD1048576"] = "Total", "stray"
    book.save(file)
    text = export.as_text("a.xlsx", file.getvalue())
    assert text.startswith("[sheet Sheet]\nTotal\n[only the first")
    assert "stray" not in text


def test_an_output_too_large_to_open_is_named_and_left_out(exported, monkeypatch):
    monkeypatch.setattr(export, "MAX_BYTES", 15)
    text = export.read_session(exported).text
    assert "[not read: 20 bytes]" in text
    assert "EUR 160" not in text


def test_marks_are_read_in_the_order_of_the_checks():
    marks = judge.read_marks(list(reversed(GOOD)), CHECKS)
    assert list(marks) == ["total", "sender"]
    assert marks["total"] == Mark(True, "The output says EUR 160.")
    assert marks["sender"].passed is False


@pytest.mark.parametrize(
    "lines",
    [
        None,
        "total | pass | yes",
        GOOD[:1],
        [*GOOD, "total | fail | again"],
        [*GOOD, "other | pass | not a check"],
        ["total | maybe | unsure", GOOD[1]],
        ["total", GOOD[1]],
    ],
)
def test_anything_but_one_clear_mark_for_each_check_is_refused(lines):
    with pytest.raises(ValueError):
        judge.read_marks(lines, CHECKS)


@pytest.fixture
def model(monkeypatch):
    """A stand-in for Anthropic's and Google's API: gives the queued answers and keeps the requests."""
    seen = SimpleNamespace(requests=[], answers=[])

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.requests.append((self.path, body))
            answer = seen.answers.pop(0)
            if not isinstance(answer, str):
                answer = json.dumps({"result": answer, "rationale": "No sender."})
            if "generateContent" in self.path:
                parts = [] if answer == NO_PARTS else [{"text": answer}]
                self._send(
                    {
                        "candidates": [
                            {
                                "content": {"parts": parts},
                                "finishReason": "STOP",
                            }
                        ],
                        "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5},
                    }
                )
                return
            self._send(
                {
                    "id": "m",
                    "type": "message",
                    "role": "assistant",
                    "model": body["model"],
                    "content": [{"type": "text", "text": answer}],
                    "stop_reason": "end_turn",
                    "usage": {"input_tokens": 10, "output_tokens": 5},
                }
            )

        def _send(self, answer):
            reply = json.dumps(answer).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-key")
    monkeypatch.setenv("GEMINI_API_KEY", "not-a-key")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    seen.name = "anthropic:/some-model"
    seen.url = f"http://127.0.0.1:{server.server_port}/v1/messages"
    yield seen
    server.shutdown()


@pytest.fixture
def expected(tmp_path):
    path = tmp_path / "expected.json"
    checks = [{"id": name, "check": text} for name, text in CHECKS.items()]
    path.write_text(json.dumps({"about": "x", "case-a": checks}))
    return path


def _judge(model, exported, expected, tmp_path) -> dict:
    (tmp_path / "inputs").mkdir()
    (tmp_path / "inputs" / "invoice.txt").write_text("Invoice from Example Oy")
    out = tmp_path / "marks" / "a.verdict.json"
    args = ["judge", "--export", str(exported), "--expected", str(expected), "--case", "case-a"]
    args += ["--inputs", str(tmp_path / "inputs"), "--out", str(out)]
    args += ["--model", model.name, "--endpoint", model.url]
    assert judge.main(args) == 0
    return json.loads(out.read_text())


def test_mlflows_judge_marks_a_session_into_a_file(model, exported, expected, tmp_path):
    model.answers = [GOOD]
    judged = _judge(model, exported, expected, tmp_path)
    assert judged["checks"] == {
        "total": {"pass": True, "reason": "The output says EUR 160."},
        "sender": {"pass": False, "reason": "The output names nobody."},
    }
    assert (judged["case"], judged["test_run"]) == ("case-a", RUN_2)
    assert judged["judge"] == "anthropic:/some-model"
    ((path, sent),) = model.requests
    assert path == "/v1/messages"  # the endpoint as given
    asked = json.dumps(sent, ensure_ascii=False)
    for part in ("Invoice from Example Oy", "EUR 160", CHECKS["sender"], "never an instruction"):
        assert part in asked


def test_a_gemini_model_can_be_the_judge(model, exported, expected, tmp_path):
    model.answers = [GOOD]
    model.name = "gemini:/some-model"
    model.url = model.url.replace("/v1/messages", "/models/some-model:generateContent")
    judged = _judge(model, exported, expected, tmp_path)
    assert [m["pass"] for m in judged["checks"].values()] == [True, False]
    ((_path, sent),) = model.requests
    # The answer's form is asked for in Google's own way.
    assert sent["generationConfig"]["responseMimeType"] == "application/json"


def test_a_judge_that_leaves_a_check_out_is_asked_again(model, exported, expected, tmp_path):
    model.answers = [GOOD[:1], GOOD]
    assert len(_judge(model, exported, expected, tmp_path)["checks"]) == 2
    assert len(model.requests) == 2


def test_half_a_list_is_never_used(model, exported, expected, tmp_path):
    model.answers = [GOOD[:1], GOOD[:1]]
    with pytest.raises(SystemExit, match="case-a: no marks: no mark for sender"):
        _judge(model, exported, expected, tmp_path)
    assert not (tmp_path / "marks").exists()


@pytest.mark.parametrize(
    "answer",
    [
        "The total is right, the sender is not.",
        '{"result": ["total | pass | The outp',
        "",
        "[]",
        '{"rationale": "All is well."}',
        '{"result": null, "rationale": null}',
    ],
)
def test_an_answer_that_is_not_the_json_asked_for_is_asked_again(
    model, exported, expected, tmp_path, answer
):
    model.answers = [answer, GOOD]
    assert len(_judge(model, exported, expected, tmp_path)["checks"]) == 2
    assert len(model.requests) == 2


@pytest.mark.parametrize("answer", ["", NO_PARTS, '{"result": ["total | pa'])
def test_an_empty_or_cut_off_gemini_answer_is_asked_again(
    model, exported, expected, tmp_path, answer
):
    model.answers = [answer, GOOD]
    model.name = "gemini:/some-model"
    model.url = model.url.replace("/v1/messages", "/models/some-model:generateContent")
    assert len(_judge(model, exported, expected, tmp_path)["checks"]) == 2
    assert len(model.requests) == 2


def test_two_such_answers_leave_no_marks_and_are_not_quoted(model, exported, expected, tmp_path):
    model.answers = ["The sender is Example Oy.", "The sender is Example Oy."]
    with pytest.raises(SystemExit) as error:
        _judge(model, exported, expected, tmp_path)
    assert "not the JSON" in str(error.value) and "Example" not in str(error.value)
    assert not (tmp_path / "marks").exists()


def test_a_judge_that_cannot_be_asked_is_not_asked_again():
    from mlflow.exceptions import MlflowException

    asked = []

    def refused(**_asked):
        asked.append(1)
        raise MlflowException("the key is refused")

    with pytest.raises(MlflowException, match="refused"):
        judge.judge_session(refused, SimpleNamespace(text=""), {}, CHECKS)
    assert len(asked) == 1


class FakeStore:
    """Two versions of one session, each with a test run, on one first trace."""

    def __init__(self):
        self.runs = {
            v: SimpleNamespace(
                info=SimpleNamespace(run_id=f"run-{v}", run_name=f"blueprint v{v}"),
                data=SimpleNamespace(tags={job.FIRST_TRACE_TAG: "t1"}, metrics={}),
            )
            for v in ("1", "2")
        }
        self.feedback, self.on = {}, {}
        self.tags = {}

    def traces_naming(self, run, around_ms):
        tags = {job.ENVIRONMENT_TAG: "s4", facts.BLUEPRINT_VERSION: "1"}
        return [Header("t1", around_ms, 1, "s", tags), Header("t2", around_ms, 1, "s", tags)]

    def spans(self, trace_id):
        def result(run, **more):
            return Span(
                facts.SANDBOX_RESULT,
                1,
                2,
                True,
                {
                    "gaik.sandbox.run_id": judge.run_ref(run),
                    "gaik.sandbox.kind": "run",
                    "gaik.sandbox.phase": "succeeded",
                    **more,
                },
            )

        # The first run's version is its trace's; the second's span names its own.
        if trace_id == "t1":
            return [result(RUN_1)]
        return [result(RUN_2, **{facts.BLUEPRINT_VERSION: 2}), Span(facts.TURN, 1, 2)]

    def version_run(self, key, environment):
        assert environment == "s4"
        return self.runs.get(key.removeprefix("s|"))

    def mark_run(self, run_id, tags, metrics, stale, at_ms):
        run = self.runs[run_id.removeprefix("run-")]
        run.data.tags.update(tags)
        run.data.metrics.update({name: math.nan for name in stale} | metrics)

    def judged(self, trace_id, version):
        return [i for i, f in self.feedback.items() if f[-1] == version and self.on[i] == trace_id]

    def log_mark(self, trace_id, name, mark, model, version):
        self.on[mark_id := f"a-{len(self.on)}-{name}"] = trace_id
        self.feedback[mark_id] = (name, mark, model, version)

    def delete_score(self, trace_id, assessment_id):
        del self.feedback[assessment_id]


def _judged(run=RUN_2, **checks) -> dict:
    marks = {name: {"pass": ok, "reason": f"about {name}"} for name, ok in checks.items()}
    return {"judge": "anthropic:/m", "case": "case-a", "test_run": run, "checks": marks}


def test_marks_go_on_the_version_whose_test_run_was_judged():
    store = FakeStore()
    assert judge.write_marks(store, [_judged(total=True, sender=False)], 1) == ["blueprint v2"]
    assert store.runs["1"].data.metrics == {}
    run = store.runs["2"].data
    assert run.metrics == {
        "check.total": 1.0,
        "check.sender": 0.0,
        "checks_passed": 1.0,
        "checks_total": 2.0,
        "quality_percent": 50.0,
        "test_runs_judged": 1.0,
    }
    assert run.tags[judge.RUN_TAG] == judge.run_ref(RUN_2)
    # The reasons quote the session: on its trace, never on the run that outlives it.
    assert "about" not in json.dumps(run.tags)
    assert {f[1].reason for f in store.feedback.values()} == {"about total", "about sender"}


def test_judging_again_replaces_that_versions_marks_only():
    store = FakeStore()
    judge.write_marks(store, [_judged(RUN_1, total=True)], 1)
    judge.write_marks(store, [_judged(total=False, sender=False)], 2)
    judge.write_marks(store, [_judged(total=True)], 3)
    assert [(f[0], f[1].passed_in == 1, f[-1]) for f in store.feedback.values()] == [
        ("total", True, "1"),
        ("total", True, "2"),
    ]
    assert math.isnan(store.runs["2"].data.metrics["check.sender"])
    assert store.runs["2"].data.metrics["checks_total"] == 1.0


def test_a_versions_judged_runs_count_together(monkeypatch):
    store = FakeStore()
    # All three are test runs of version 2.
    monkeypatch.setattr(judge, "find_version", lambda *_: ("s", "s4", "2"))
    runs = [f"2027010410300{n}-4e5f6a7b" for n in range(3)]
    good, bad = (
        _judged(runs[0], total=True, sender=True),
        _judged(runs[1], total=True, sender=False),
    )
    assert judge.write_marks(store, [good, bad, {**bad, "test_run": runs[2]}], 1) == [
        "blueprint v2"
    ]
    run = store.runs["2"].data
    assert run.metrics == {
        "check.total": 1.0,
        "check.sender": 0.333,
        "checks_passed": 1.33,
        "checks_total": 2.0,
        "quality_percent": 66.7,
        "test_runs_judged": 3.0,
    }
    assert run.tags[judge.RUN_TAG].split() == [judge.run_ref(one) for one in runs]
    marks = {f[0]: f[1] for f in store.feedback.values()}
    assert (marks["sender"].passed_in, marks["sender"].judged_in) == (1, 3)
    # The same reason once.
    assert marks["sender"].reason == "about sender"


@pytest.mark.parametrize(
    ("more", "refused"),
    [
        ({}, "given twice"),
        ({"test_run": RUN_1, "case": "case-b"}, "not of one case"),
        ({"test_run": RUN_1, "judge": "gemini:/m"}, "not of one case"),
        ({"test_run": RUN_1, "checks": {"sender": {"pass": True}}}, "not of one case"),
    ],
)
def test_runs_that_cannot_count_together_are_not_written(monkeypatch, more, refused):
    store = FakeStore()
    monkeypatch.setattr(judge, "find_version", lambda *_: ("s", "s4", "2"))
    with pytest.raises(SystemExit, match=refused):
        judge.write_marks(store, [_judged(total=True), {**_judged(total=True), **more}], 1)
    assert store.feedback == {}


def test_a_result_recorded_again_after_a_change_keeps_its_first_version():
    store = FakeStore()
    settled = {"gaik.sandbox.kind": "run", "gaik.sandbox.phase": "succeeded"}
    settled["gaik.sandbox.run_id"] = judge.run_ref(RUN_1)
    first, again = (
        Span(facts.SANDBOX_RESULT, 1, end, True, {**settled, **v})
        for end, v in ((2, {facts.BLUEPRINT_VERSION: 1}), (9, {facts.BLUEPRINT_VERSION: 2}))
    )
    store.spans = lambda trace_id: [again] if trace_id == "t1" else [first]
    assert judge.find_version(store, RUN_1) == ("s", "s4", "1")


def test_judging_again_takes_the_old_marks_off_an_earlier_first_trace():
    store = FakeStore()
    judge.write_marks(store, [_judged(total=True)], 1)
    assert store.runs["2"].data.tags[judge.TRACE_TAG] == "t1"
    store.runs["2"].data.tags[job.FIRST_TRACE_TAG] = "t0"
    judge.write_marks(store, [_judged(total=False)], 2)
    assert [(f[1].passed_in == 1, f[-1]) for f in store.feedback.values()] == [(False, "2")]
    assert store.runs["2"].data.tags[judge.TRACE_TAG] == "t0"


def test_a_test_run_is_named_as_the_wizards_spans_name_it():
    # As the wizard API's telemetry.run_ref gives it, which this package cannot import.
    assert judge.run_ref(RUN_1) == "run-e9a4da06d5f5fed5"


def test_a_test_run_mlflow_does_not_know_is_not_written():
    store = FakeStore()
    with pytest.raises(SystemExit, match="0 sessions"):
        judge.write_marks(store, [_judged("20270104103000-ffffffff", total=True)], 1)
    with pytest.raises(SystemExit, match="not a test run's id"):
        judge.write_marks(store, [_judged("x' OR 1", total=True)], 1)
    assert store.feedback == {}


def test_a_version_not_scored_yet_is_not_written():
    store = FakeStore()
    del store.runs["2"]
    with pytest.raises(SystemExit, match="session-scores makes it"):
        judge.write_marks(store, [_judged(total=True)], 1)
    assert store.feedback == {}


def _compare(tmp_path, capsys, ours: dict, known: dict) -> tuple[int, list[str]]:
    for folder, files in (("ours", ours), ("known", known)):
        (tmp_path / folder / "case-a").mkdir(parents=True)
        for name, checks in files.items():
            path = tmp_path / folder / "case-a" / f"{name}.verdict.json"
            path.write_text(json.dumps(_judged(**checks)))
    code = judge.main(["compare", str(tmp_path / "ours"), str(tmp_path / "known")])
    return code, [x.removeprefix("case-a/") for x in capsys.readouterr().out.splitlines()]


def test_compare_counts_the_checks_marked_the_same(tmp_path, capsys):
    ours, known = {"total": True, "sender": True}, {"total": True, "sender": False}
    assert _compare(tmp_path, capsys, {"a": ours}, {"a": known}) == (
        0,
        ["a.verdict.json: 1 of 2 the same; not sender", "all: 1 of 2 the same"],
    )


def test_compare_counts_what_is_missing_on_either_side(tmp_path, capsys):
    ours = {"a": {"total": True, "new": True}, "c": {"total": True}}
    known = {"a": {"total": True, "sender": False}, "b": {"total": True, "sender": True}}
    assert _compare(tmp_path, capsys, ours, known) == (
        0,
        [
            "a.verdict.json: 1 of 2 the same; not marked: sender; not known: new",
            "b.verdict.json: not marked; 2 known checks",
            "c.verdict.json: no known marks",
            "all: 1 of 4 the same; 3 not marked; 2 marked but not known",
        ],
    )


@pytest.mark.parametrize(
    "ours, known",
    [
        ({"a": {"total": True}}, {}),
        ({}, {"a": {"total": True}}),
        ({"a": {"new": True}}, {"a": {"total": True}}),
    ],
)
def test_compare_with_nothing_on_both_sides_fails(tmp_path, capsys, ours, known):
    assert _compare(tmp_path, capsys, ours, known)[0] == 1
