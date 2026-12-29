"""Offline checks of the runner's own logic.

Run in this folder: python -m unittest test_run_usecases
"""

import argparse
import http.server
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
import zipfile
from pathlib import Path
from unittest import mock

import make_inputs
import run_usecases

HERE = Path(__file__).resolve().parent
EVALUATION = HERE.parents[2] / "evaluation_layer/eval_methods/Solution wizard evaluation/use cases"
WEB_APP = HERE.parents[2] / "implementation_layer/solution_wizard_v2"
# Invented keys of each provider's form: never real ones.
ANTHROPIC_KEY = "sk-ant-" + "x" * 30
OPENAI_KEY = "sk-" + "y" * 30
ANSWERS = [
    {"id": "A1", "topic": "users_and_reviewers", "text": "Technicians use it."},
    {"id": "A2", "keywords": ["schema", "fields", "types"], "text": "Use the Ticket schema."},
    {"id": "A3", "keywords": ["privacy", "retention", "fields"], "text": "Keep nothing."},
    {"id": "A4", "topic": "budget", "text": "No budget is set.", "repeatable": True},
]


class FakeApi:
    """A chat that takes every message and replies "ok", or refuses each one."""

    user = "u"

    def __init__(self, refuse=False):
        self.refuse = refuse
        self.said = []

    def call(self, method, path, body=None, stream=False, raw=None):
        if self.refuse:
            return {"_error": 500, "_body": "refused"}
        self.said.append(body["message"])
        return [b'data: {"delta": "ok"}\n', b'data: {"done": true}\n']


class QuestionsIn(unittest.TestCase):
    def test_list_items_that_ask_are_the_questions(self):
        reply = (
            "Tarvitsen vielä muutaman tiedon:\n\n"
            "1. Missä muodossa laskut tulevat?\n"
            "2. Kuka tarkistaa tuloksen,\n   ja kuinka usein?\n"
            "- Oletan, että kieli on suomi.\n"
        )
        self.assertEqual(len(run_usecases.questions_in(reply)), 2)

    def test_code_addresses_and_fenced_blocks_do_not_ask(self):
        reply = (
            "- Run `ls ?` first\n"
            "- See https://example.org/search?q=1 for more.\n"
            "```\n- is this a question?\n```\n"
        )
        self.assertEqual(run_usecases.questions_in(reply), [])

    def test_a_closing_question_in_prose_is_one_question(self):
        self.assertEqual(len(run_usecases.questions_in("Got it.\n\nWho reads the result?")), 1)
        self.assertEqual(run_usecases.questions_in("Is it? Yes.\n\nI will go on."), [])

    def test_a_statement_asks_nothing(self):
        self.assertEqual(run_usecases.questions_in("Here is the specification.\n- Input: PDF"), [])

    def test_a_bullet_that_asks_under_a_question_is_a_question_of_its_own(self):
        # As the web app's form reads it, whatever the indent: two questions.
        for indent in ("   ", "    ", "      "):
            reply = f"1. Which fields do you need?\n{indent}- And which of them are required?\n"
            self.assertEqual(
                run_usecases.questions_in(reply),
                ["Which fields do you need?", "And which of them are required?"],
                repr(indent),
            )

    def test_options_under_a_question_are_no_questions(self):
        reply = (
            "1. Which format do the invoices come in?\n"
            "    - PDF\n"
            "    - Scanned images\n"
            "- Is one invoice one file?\n"
        )
        self.assertEqual(len(run_usecases.questions_in(reply)), 2)

    def test_what_an_item_ending_in_a_colon_lists_is_not_its_text(self):
        reply = "- My default is:\n  Who reviews it?\n"
        self.assertEqual(run_usecases.questions_in(reply), [])
        wrapped = "- Who reviews\n  the result?\n"
        self.assertEqual(run_usecases.questions_in(wrapped), ["Who reviews the result?"])


class PackageAndTurnLimit(unittest.TestCase):
    def test_the_package_is_named_by_the_digest_gate_3_compares(self):
        files = {"generated": True, "version": "v1", "package_digest": "d1"}
        self.assertEqual(run_usecases.package_id(files), "d1")
        # A changed prompt changes the digest and not the version: a new run is due.
        changed = dict(files, package_digest="d2")
        self.assertTrue(
            run_usecases.run_due(
                1, True, run_usecases.package_id(files), run_usecases.package_id(changed), False
            )
        )

    def test_an_older_api_names_the_package_by_its_version(self):
        self.assertEqual(run_usecases.package_id({"generated": True, "version": "v1"}), "v1")
        self.assertIsNone(run_usecases.package_id({"generated": False, "files": []}))
        self.assertIsNone(run_usecases.package_id({"_error": 0, "_body": "lost"}))

    def test_a_stop_at_the_turn_limit_is_no_error_frame(self):
        with tempfile.TemporaryDirectory() as folder:
            case = {"id": "t", "title": "t", "locale": "en", "description": "d"}
            walk = run_usecases.Walk(None, case, Path(folder), argparse.Namespace(pace=None))
            limit = {"error": True, "limit": "turns", "message": "stopped"}
            walk.take_problems([limit, {"error": True, "message": "failed"}])
            self.assertEqual(walk.turn_limits, 1)
            self.assertEqual(walk.stream_errors, [{"error": True, "message": "failed"}])
            walk.log_file.close()


class ScriptedAnswers(unittest.TestCase):
    def picks(self, questions, sent=frozenset()):
        return [index for index, _ in run_usecases.match_answers(questions, ANSWERS, sent)]

    def test_a_question_takes_the_answer_its_words_name(self):
        asked = ["Who are the users?", "What is the retention period?", "Which colour is best?"]
        self.assertEqual(self.picks(asked), [0, 2, None])

    def test_keywords_come_from_the_topic_when_none_are_given(self):
        self.assertEqual(run_usecases.answer_keywords(ANSWERS[0]), ["users", "reviewers"])
        self.assertEqual(run_usecases.answer_keywords(ANSWERS[1]), ["schema", "fields", "types"])

    def test_a_keyword_two_answers_share_does_not_decide(self):
        # "fields" is in A2 and A3; "privacy" is in A3 alone.
        self.assertEqual(self.picks(["Which fields raise privacy concerns?"]), [2])
        self.assertEqual(self.picks(["Which fields are there?"]), [1])  # a tie: the first listed

    def test_a_word_form_still_hits(self):
        self.assertEqual(self.picks(["Who will review the result?"]), [0])
        self.assertEqual(self.picks(["What field type is the date?"]), [1])

    def test_an_answer_goes_out_once_unless_repeatable(self):
        self.assertEqual(self.picks(["What is the schema?", "And its types?"]), [1, None])
        self.assertEqual(self.picks(["What is the schema?"], sent={1}), [None])
        self.assertEqual(self.picks(["Is there a budget?"], sent={3}), [3])

    def test_code_and_addresses_in_a_question_do_not_match(self):
        self.assertEqual(self.picks(["Is `schema` at https://example.org/fields fine?"]), [None])

    def walk(self, folder, answers, api=None):
        case = {"id": "t", "title": "t", "locale": "en", "description": "d", "answers": answers}
        walk = run_usecases.Walk(api, case, Path(folder), argparse.Namespace(pace=None))
        walk.sid = "s"
        return walk

    def test_the_reply_carries_the_matched_answers_and_the_generic_line(self):
        with tempfile.TemporaryDirectory() as folder:
            api = FakeApi()
            walk = self.walk(folder, ANSWERS, api)
            message, answered = walk.reply_to(["What is the schema?", "Which colour?"])
            self.assertTrue(answered)
            self.assertEqual(message, "- Use the Ticket schema.\n\n" + run_usecases.GO_ON["en"])
            self.assertEqual(walk.sent, set())  # given once the API takes the message
            walk.say(message)
            self.assertEqual(walk.sent, {1})
            self.assertEqual(walk.reply_to(["Which colour?"]), (run_usecases.GO_ON["en"], False))
            self.assertTrue(walk.send_unsent_answers())
            self.assertEqual(
                api.said[-1],
                "Also note:\n- Technicians use it.\n- Keep nothing.\n- No budget is set.",
            )
            self.assertFalse(walk.send_unsent_answers())  # each of them once
            walk.log_file.close()

    def test_answers_in_a_refused_message_are_still_to_give(self):
        with tempfile.TemporaryDirectory() as folder:
            api = FakeApi(refuse=True)
            walk = self.walk(folder, ANSWERS, api)
            message, _ = walk.reply_to(["What is the schema?"])
            walk.say(message)
            self.assertEqual((walk.sent, walk.answer_log), (set(), []))
            api.refuse = False
            self.assertTrue(walk.send_unsent_answers())
            self.assertIn("- Use the Ticket schema.", api.said[-1])
            self.assertEqual(walk.sent, {0, 1, 2, 3})
            walk.log_file.close()

    def test_a_note_refused_on_every_try_is_left_out(self):
        with tempfile.TemporaryDirectory() as folder:
            api = FakeApi(refuse=True)
            walk = self.walk(folder, ANSWERS, api)
            # Tried again after a refusal; after the last try the walk goes on without it,
            # also when it comes back to Gate 1 later.
            tries = [walk.send_unsent_answers() for _ in range(run_usecases.NOTE_TRIES + 1)]
            self.assertEqual(tries, [True] * (run_usecases.NOTE_TRIES - 1) + [False, False])
            api.refuse = False
            self.assertFalse(walk.send_unsent_answers())
            self.assertEqual((api.said, walk.sent), ([], set()))
            walk.log_file.close()

    def test_a_case_without_answers_says_the_generic_line(self):
        with tempfile.TemporaryDirectory() as folder:
            walk = self.walk(folder, [])
            said = walk.reply_to(["What is the schema?"])
            self.assertEqual(said, (run_usecases.GO_ON["en"], False))
            walk.log_file.close()


class RunDue(unittest.TestCase):
    def test_the_first_run_is_due(self):
        self.assertTrue(run_usecases.run_due(0, False, None, "v1", False))

    def test_a_changed_package_is_run_again(self):
        self.assertTrue(run_usecases.run_due(1, False, "v1", "v2", True))
        self.assertTrue(run_usecases.run_due(1, True, "v1", "v2", False))  # after a reopened gate

    def test_the_same_package_is_not_run_again(self):
        self.assertFalse(run_usecases.run_due(1, False, "v1", "v1", True))
        self.assertFalse(run_usecases.run_due(1, True, "v1", "v1", True))

    def test_without_a_version_a_reply_after_a_failed_run_is_enough(self):
        self.assertTrue(run_usecases.run_due(1, False, None, None, True))
        self.assertFalse(run_usecases.run_due(1, False, None, None, False))
        self.assertFalse(run_usecases.run_due(1, True, None, None, True))

    def test_three_runs_a_case(self):
        self.assertTrue(run_usecases.run_due(2, False, "v2", "v3", True))
        self.assertFalse(run_usecases.run_due(3, False, "v3", "v4", True))


class AnswerSheets(unittest.TestCase):
    """A sheet of scripted answers in a shape the conversion did not expect."""

    def convert(self, sheets: dict[str, str]) -> tuple[dict[str, dict], list[str]]:
        with tempfile.TemporaryDirectory() as folder:
            for name, sheet in sheets.items():
                uc = Path(folder) / f"{name}_evaluation"
                uc.mkdir()
                (uc / "initial_prompt.txt").write_text("Describe.", encoding="utf-8")
                (uc / "scripted_answers.json").write_text(sheet, encoding="utf-8")
            notes: list[str] = []
            cases = run_usecases.cases_from_evaluation(Path(folder), notes)
        return {c["id"]: c for c in cases}, notes

    def test_an_entry_without_an_answer_is_left_out_and_the_rest_are_kept(self):
        sheet = json.dumps(
            {
                "answers": [
                    {"id": "SA01", "topic": "output fields", "answer": "Use these."},
                    {"id": "SA02", "topic": "privacy"},
                    "not an entry",
                    {"id": "SA04", "topic": "language", "answer": "   "},
                    {"topic": "review", "trigger": None, "answer": "A person checks."},
                ]
            }
        )
        cases, notes = self.convert({"UC01_a": sheet})
        answers = cases["uc01-a"]["answers"]
        self.assertEqual([a["id"] for a in answers], ["SA01", "review"])
        self.assertEqual(answers[1]["keywords"], run_usecases.words_of("review"))
        self.assertEqual(len(notes), 3)
        self.assertTrue(
            all(note.startswith("UC01_a: scripted_answers.json: entry ") for note in notes)
        )

    def test_a_sheet_that_is_a_list_is_read_as_its_answers(self):
        cases, notes = self.convert(
            {"UC02_b": json.dumps([{"topic": "fields", "answer": "Three."}])}
        )
        self.assertEqual([a["text"] for a in cases["uc02-b"]["answers"]], ["Three."])
        self.assertEqual(notes, [])

    def test_an_odd_sheet_does_not_stop_the_other_cases(self):
        good = json.dumps(
            {"scripted_answers": [{"answer_id": "A1", "topic": "t", "answer": "Yes."}]}
        )
        cases, notes = self.convert(
            {"UC03_c": "{ not json", "UC04_d": '{"answers": "none"}', "UC05_e": good}
        )
        self.assertEqual(sorted(cases), ["uc03-c", "uc04-d", "uc05-e"])
        self.assertEqual(cases["uc03-c"]["answers"], [])
        self.assertEqual(cases["uc04-d"]["answers"], [])
        self.assertEqual([a["id"] for a in cases["uc05-e"]["answers"]], ["A1"])
        self.assertEqual(len(notes), 2)


@unittest.skipUnless(EVALUATION.is_dir(), "the evaluation cases are not in this checkout")
class FromEvaluation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = {c["id"]: c for c in run_usecases.cases_from_evaluation(EVALUATION)}

    def test_every_evaluation_case_becomes_a_case(self):
        self.assertEqual(len(self.cases), 5)
        for case in self.cases.values():
            self.assertTrue(case["description"], case["id"])
            self.assertGreaterEqual(len(case["answers"]), 9, case["id"])
            for answer in case["answers"]:
                self.assertRegex(answer["id"], r"^SA\d\d$")
                self.assertTrue(answer["text"] and answer["keywords"], answer["id"])
            self.assertTrue(case["inputs"], case["id"])
            for name in case["inputs"]:
                self.assertTrue(Path(name).is_file(), name)

    def test_the_inputs_are_what_a_run_reads_not_what_it_is_checked_against(self):
        names = [Path(p).name for p in self.cases["uc01-audio-incident"]["inputs"]]
        self.assertEqual(names, ["incident_report_fi.wav"])
        names = {Path(p).name for p in self.cases["uc03-document-rag"]["inputs"]}
        self.assertEqual(len(names), 6)  # three documents, two JSON files and the bundle
        self.assertIn("poc_input_bundle.json", names)
        for case in self.cases.values():
            for name in case["inputs"]:
                self.assertNotIn("expected", Path(name).name)

    def test_a_question_about_the_schema_gets_the_schema_answer(self):
        answers = self.cases["uc01-audio-incident"]["answers"]
        asked = [
            "Which fields should the ticket contain, and which are required?",
            "Who reviews the ticket before it goes into the system?",
        ]
        picked = [answers[i]["id"] for i, _ in run_usecases.match_answers(asked, answers)]
        self.assertEqual(picked[0], "SA03")
        self.assertIn(picked[1], ("SA01", "SA05"))

    def test_the_cases_file_is_not_written_into_a_repository(self):
        self.assertIsNotNone(run_usecases.repository_of(HERE))
        self.assertIsNone(run_usecases.repository_of(Path(tempfile.gettempdir())))


class Cases(unittest.TestCase):
    def test_every_listed_input_exists_and_is_small(self):
        cases = json.loads((HERE / "usecases.json").read_text(encoding="utf-8"))["cases"]
        total = 0
        for case in cases:
            self.assertIn(case.get("pace"), (None, "quick", "thorough"), case["id"])
            for name in case.get("inputs", []):
                path = HERE / name
                self.assertTrue(path.is_file(), f"{case['id']}: {name}")
                total += path.stat().st_size
        self.assertLess(total, 600_000)

    def test_pace_lines_exist_in_both_languages(self):
        for pace in ("quick", "thorough"):
            self.assertEqual(set(run_usecases.PACE[pace]), {"fi", "en"})

    def test_generated_inputs_are_the_committed_ones(self):
        files = make_inputs.generated()
        self.assertEqual(
            set(files),
            {"invoice-1001.pdf", "invoice-1002.pdf", "condition-earlier-report.pdf"}
            | {"condition-notes.txt", "sales-rows.xlsx"}
            | {"policy-leave.pdf", "policy-remote-work.pdf", "policy-questions.txt"}
            | {"sales-questions.txt"}
            | {"road-works-2026-041.pdf", "road-works-2026-042.pdf", "road-works-2026-043.pdf"},
        )
        for name, data in files.items():
            with self.subTest(name):
                self.assertEqual(data, (HERE / "inputs" / name).read_bytes())
        for name in sorted(name for name in files if name.endswith(".pdf")):
            self.assertTrue(
                files[name].startswith(b"%PDF-") and files[name].rstrip().endswith(b"%%EOF")
            )

    def test_the_spreadsheet_names_one_creating_system_on_every_os(self):
        # ZipInfo takes the creating system from the OS it runs on: without a
        # fixed one the bytes differ between Windows and macOS or Linux.
        with zipfile.ZipFile(io.BytesIO(make_inputs.generated()["sales-rows.xlsx"])) as archive:
            self.assertEqual({info.create_system for info in archive.infolist()}, {0})

    def test_piper_reads_the_finnish_letters_on_every_os(self):
        # The recordings once spoke "ä" as two characters: Python on Windows
        # decodes stdin with the local code page unless told otherwise.
        with mock.patch.object(make_inputs.subprocess, "run") as run:
            make_inputs.speak("Sää: pöly", Path("unused.mp3"))
        (call,) = [call for call in run.call_args_list if "input" in call.kwargs]
        echo = "import sys; print(ascii(sys.stdin.read()))"
        heard = subprocess.run(
            [sys.executable, "-c", echo],
            input=call.kwargs["input"],
            env=call.kwargs.get("env"),
            capture_output=True,
            check=True,
        )
        self.assertEqual(heard.stdout.decode().strip(), ascii("Sää: pöly"))


class QuickPace(unittest.TestCase):
    def test_one_round_passes_and_two_fail(self):
        self.assertEqual(run_usecases.quick_pace_result(0, 0), "pass")
        self.assertEqual(run_usecases.quick_pace_result(1, 0), "pass")
        self.assertEqual(run_usecases.quick_pace_result(2, 0), "fail")

    def test_a_lost_reply_leaves_it_open(self):
        self.assertEqual(run_usecases.quick_pace_result(1, 1), "info")
        self.assertEqual(run_usecases.quick_pace_result(0, 2), "info")
        # Two counted rounds fail whatever was lost.
        self.assertEqual(run_usecases.quick_pace_result(2, 1), "fail")


class SessionLimit(unittest.TestCase):
    def test_a_full_set_of_places_names_the_limit_and_the_way_out(self):
        class FullApi:
            user = "dev@gaik.local"

            def call(self, method, path, body=None, stream=False, raw=None):
                body = '{"detail":{"error":"session_limit","message":"3 sessions in progress"}}'
                return {"_error": 429, "_body": body}

        case = {"id": "inv", "title": "t", "locale": "en", "description": "d"}
        opts = argparse.Namespace(pace=None, snapshot="", stop_at_gate=1, run=False)
        with tempfile.TemporaryDirectory() as folder:
            result = run_usecases.Walk(FullApi(), case, Path(folder), opts).walk()
        walk = next(c for c in result["checks"] if c["name"] == "walk")
        self.assertEqual(walk["result"], "fail")
        self.assertIn("WIZARD_MAX_SESSIONS_PER_USER", walk["detail"])
        self.assertIn("dev@gaik.local", walk["detail"])


class WalkEdges(unittest.TestCase):
    OPTS = argparse.Namespace(pace=None, snapshot="", stop_at_gate=0, run=True, cases="")

    def walk(self, folder, api, **case):
        case = {"id": "inv", "title": "t", "locale": "en", "description": "d", **case}
        walk = run_usecases.Walk(api, case, Path(folder), self.OPTS)
        walk.sid = "s1"
        return walk

    def test_a_change_of_a_step_setting_is_a_change(self):
        detail = {"blueprint": {"steps": [{"id": "x", "type": "ai", "settings": {"a": 1}}]}}
        changed = {"blueprint": {"steps": [{"id": "x", "type": "ai", "settings": {"a": 2}}]}}
        self.assertNotEqual(
            run_usecases.content_digest(detail), run_usecases.content_digest(changed)
        )

    def test_a_run_that_did_not_start_is_tried_again_after_a_reply(self):
        class NoStartApi:
            user = "u"

            def call(self, method, path, body=None, stream=False, raw=None):
                if path.endswith("/poc/files"):
                    return {"generated": True, "files": ["run_poc.py"], "package_digest": "p1"}
                return {"_error": 500, "_body": "the sandbox did not answer"}

        with tempfile.TemporaryDirectory() as folder:
            walk = self.walk(folder, NoStartApi())
            walk.run_poc()
            self.assertIsNone(walk.runs[0]["version"])
            self.assertFalse(walk.another_run_due())  # the same package, no reply yet
            walk.replies += 1
            self.assertTrue(walk.another_run_due())
            walk.log_file.close()

    def test_waiting_items_are_decided_and_the_test_is_run_again(self):
        class WaitingApi:
            user = "u"
            gates = {"gate_1": "approved", "gate_2": "approved", "gate_3": "pending"}

            def call(self, method, path, body=None, stream=False, raw=None):
                if path == "/sessions" and method == "POST":
                    return {"id": "s1"}
                if path.endswith("/poc/files"):
                    return {"generated": True, "files": ["run_poc.py"], "package_digest": "p1"}
                if method == "PATCH" and "gate_statuses" in (body or {}):
                    if len(walk.runs) < 2:
                        return {"_error": 409, "_body": '{"reason":"review_pending","waiting":1}'}
                    self.gates = {**self.gates, "gate_3": "approved"}
                return {"step": 11, "gate_statuses": self.gates, "blueprint": {}}

        def run_poc():
            walk.runs.append({**walk.runs[0], "number": len(walk.runs) + 1})

        with tempfile.TemporaryDirectory() as folder:
            opts = argparse.Namespace(**{**vars(self.OPTS), "stop_at_gate": 3})
            case = {"id": "inv", "title": "t", "locale": "en", "description": "d"}
            walk = run_usecases.Walk(WaitingApi(), case, Path(folder), opts)
            said = []
            walk.say, walk.run_poc = said.append, run_poc
            walk.snapshot = lambda gate: None
            walk.runs.append({"number": 1, "version": "p1", "ok": True, "replies": 0})
            walk._walk()
            walk.log_file.close()
        self.assertEqual(said, ["d", run_usecases.APPROVE_WAITING["en"]])
        self.assertEqual(len(walk.runs), 2)
        self.assertEqual(walk.api.gates["gate_3"], "approved")

    def test_a_run_stream_that_ends_before_the_run_is_not_done(self):
        interrupted = [
            b'data: {"log": "done"}\n',
            b'data: {"error": true, "code": "run_stream_interrupted"}\n',
        ]
        self.assertFalse(run_usecases.run_stream_done(interrupted))
        unsettled = [b'data: {"done": true, "phase": "running"}\n']
        self.assertFalse(run_usecases.run_stream_done(unsettled))
        finished = [b'data: {"log": "x"}\n', b'data: {"done": true, "phase": "succeeded"}\n']
        self.assertTrue(run_usecases.run_stream_done(finished))

    def test_an_unreadable_session_does_not_pass_end_session(self):
        class GoneApi:
            user = "u"

            def call(self, method, path, body=None, stream=False, raw=None):
                if path.endswith("/agent/end"):
                    return {}
                return {"_error": 500, "_body": "down"}

        with tempfile.TemporaryDirectory() as folder:
            walk = self.walk(folder, GoneApi(), scenarios=["end_session"])
            walk.replies = 1
            result = walk.finish()
        check = next(c for c in result["checks"] if c["name"] == "end_session")
        self.assertEqual(check["result"], "fail")
        self.assertIn("could not be read", check["detail"])


class ExportApi:
    """An API whose export answers with a zip, or refuses it."""

    user = "u"

    def __init__(self, refuse=False):
        self.refuse = refuse
        self.calls = []

    def call(self, method, path, body=None, stream=False, raw=None):
        self.calls.append((method, path))
        if self.refuse:
            return {"_error": 404, "_body": "no such session"}
        return io.BytesIO(f"PK zip {len(self.calls)} of {path}".encode())


class Snapshots(unittest.TestCase):
    def walk(self, folder, api, snapshot):
        case = {"id": "inv", "title": "t", "locale": "en", "description": "d"}
        opts = argparse.Namespace(pace=None, snapshot=snapshot)
        walk = run_usecases.Walk(api, case, Path(folder), opts)
        walk.sid = "s1"
        return walk

    def test_the_zip_that_stays_is_the_one_the_gate_was_approved_in(self):
        with tempfile.TemporaryDirectory() as folder:
            api = ExportApi()
            walk = self.walk(folder, api, folder)
            walk.snapshot(3)  # an attempt the API refuses
            walk.snapshot(3)  # the attempt that is approved
            walk.snapshotted.add(3)  # as the walk does once the gate is approved
            walk.snapshot(3)  # back at the gate after it was reopened
            walk.log_file.close()
            self.assertEqual(api.calls, [("GET", "/sessions/s1/export")] * 2)
            saved = Path(folder, "inv-gate3.zip").read_bytes()
            self.assertEqual(saved, b"PK zip 2 of /sessions/s1/export")  # the approved one

    def test_nothing_is_saved_without_the_option(self):
        with tempfile.TemporaryDirectory() as folder:
            api = ExportApi()
            walk = self.walk(folder, api, "")
            walk.snapshot(1)
            walk.log_file.close()
            self.assertEqual(api.calls, [])

    def test_a_download_that_breaks_keeps_the_earlier_zip_and_the_walk_goes_on(self):
        class Broken(io.BytesIO):
            def read(self, *args):
                raise ConnectionResetError("the forward dropped")

        with tempfile.TemporaryDirectory() as folder:
            api = ExportApi()
            walk = self.walk(folder, api, folder)
            walk.snapshot(2)
            api.call = lambda *args, **kwargs: Broken()
            walk.snapshot(2)
            walk.log_file.close()
            self.assertEqual(
                Path(folder, "inv-gate2.zip").read_bytes(), b"PK zip 1 of /sessions/s1/export"
            )
            self.assertFalse(Path(folder, "inv-gate2.zip.part").exists())
            self.assertIn(
                "not saved: the forward dropped",
                Path(folder, "inv.log").read_text(encoding="utf-8"),
            )

    def test_a_refused_export_is_noted_and_the_walk_goes_on(self):
        with tempfile.TemporaryDirectory() as folder:
            walk = self.walk(folder, ExportApi(refuse=True), folder)
            walk.snapshot(3)
            walk.log_file.close()
            self.assertFalse(Path(folder, "inv-gate3.zip").exists())
            self.assertIn(
                "not saved: no such session", Path(folder, "inv.log").read_text(encoding="utf-8")
            )


def i18n_text(locale: str, block: str, key: str) -> str:
    """A string of the web app's dictionary for a locale (solution_wizard_v2/lib/i18n.ts)."""
    source = (WEB_APP / "lib/i18n.ts").read_text(encoding="utf-8")
    start = source.index(f"\nconst {locale}: Dict = {{")
    words = source[start : source.index("\n};", start)]
    begin = words.index(f"\n  {block}: {{")
    found = re.search(
        rf'^\s*{key}: ("(?:[^"\\]|\\.)*"),$', words[begin : words.index("\n  },", begin)], re.M
    )
    return json.loads(found[1])


def account_args(**given) -> argparse.Namespace:
    options = ("agent_provider", "agent_key_env", "agent_model", "agent_harness", "agent_resource")
    return argparse.Namespace(**{name: given.get(name) for name in options})


class OwnAccount(unittest.TestCase):
    def own(self, environ, **given):
        return run_usecases.own_account(account_args(**given), environ)

    def test_no_options_is_the_deployments_own_account(self):
        self.assertEqual(self.own({}), (None, ""))
        self.assertEqual(run_usecases.account_label(None), "the deployment's own model account")

    def test_an_option_without_a_provider_is_refused(self):
        account, problem = self.own({}, agent_model="gpt-6.2-sol")
        self.assertIsNone(account)
        self.assertEqual(problem, "--agent-model needs --agent-provider")

    def test_an_anthropic_key_runs_on_claude_code_and_carries_the_older_header(self):
        account, problem = self.own(
            {"K": ANTHROPIC_KEY + "\n"}, agent_provider="anthropic", agent_key_env="K"
        )
        self.assertEqual(problem, "")
        self.assertEqual(
            run_usecases.account_headers(account),
            {
                "X-Wizard-Agent-Provider": "anthropic",
                "X-Wizard-Agent-Key": ANTHROPIC_KEY,
                "X-Wizard-Agent-Harness": "claude-code",
                "X-Wizard-Anthropic-Key": ANTHROPIC_KEY,
            },
        )
        on_opencode, _ = self.own(
            {"K": ANTHROPIC_KEY},
            agent_provider="anthropic",
            agent_key_env="K",
            agent_harness="opencode",
        )
        self.assertNotIn("X-Wizard-Anthropic-Key", run_usecases.account_headers(on_opencode))

    def test_another_provider_runs_on_opencode_with_the_model_named(self):
        account, _ = self.own(
            {"K": OPENAI_KEY}, agent_provider="openai", agent_key_env="K", agent_model="gpt-6-luna"
        )
        self.assertEqual(
            run_usecases.account_headers(account),
            {
                "X-Wizard-Agent-Provider": "openai",
                "X-Wizard-Agent-Key": OPENAI_KEY,
                "X-Wizard-Agent-Harness": "opencode",
                "X-Wizard-Agent-Model": "gpt-6-luna",
            },
        )
        self.assertEqual(
            run_usecases.account_label(account),
            "own key: openai, model gpt-6-luna, harness opencode",
        )

    def test_claude_code_takes_an_anthropic_key_only(self):
        _, problem = self.own(
            {"K": OPENAI_KEY},
            agent_provider="openai",
            agent_key_env="K",
            agent_harness="claude-code",
        )
        self.assertIn("Anthropic key only", problem)

    def test_azure_needs_its_resource_and_no_one_else_takes_one(self):
        env = {"K": "a" * 32}
        _, problem = self.own(env, agent_provider="azure", agent_key_env="K")
        self.assertIn("--agent-resource", problem)
        _, problem = self.own(
            env, agent_provider="azure", agent_key_env="K", agent_resource="My_Resource"
        )
        self.assertIn("not an Azure OpenAI resource name", problem)
        account, _ = self.own(
            env, agent_provider="azure", agent_key_env="K", agent_resource="contoso-ai"
        )
        self.assertEqual(
            run_usecases.account_headers(account)["X-Wizard-Agent-Resource"], "contoso-ai"
        )
        self.assertIn("(resource contoso-ai)", run_usecases.account_label(account))
        _, problem = self.own(
            {"K": OPENAI_KEY}, agent_provider="openai", agent_key_env="K", agent_resource="x1"
        )
        self.assertEqual(problem, "--agent-resource is for Azure OpenAI only")

    def test_a_missing_or_odd_key_is_refused_without_showing_it(self):
        _, problem = self.own({}, agent_provider="openai")
        self.assertIn("--agent-key-env", problem)
        _, problem = self.own({"K": "  "}, agent_provider="openai", agent_key_env="K")
        self.assertIn("is empty or not set", problem)
        _, problem = self.own({}, agent_provider="openai", agent_key_env=OPENAI_KEY)
        self.assertIn("is empty or not set", problem)
        self.assertNotIn(OPENAI_KEY, problem)
        odd = 'sk-"' + "z" * 30
        account, problem = self.own({"K": odd}, agent_provider="openai", agent_key_env="K")
        self.assertIsNone(account)
        self.assertEqual(problem, "K does not hold an API key")
        _, problem = self.own(
            {"K": OPENAI_KEY}, agent_provider="openai", agent_key_env="K", agent_model="a b"
        )
        self.assertIn("is not a model id", problem)

    def test_the_longest_key_the_web_app_takes_is_taken(self):
        # lib/providers.ts: sk-ant- and up to 250 characters after it.
        longest = "sk-ant-" + "a" * 250
        account, problem = self.own({"K": longest}, agent_provider="anthropic", agent_key_env="K")
        self.assertEqual(problem, "")
        self.assertEqual(account.key, longest)

    def test_a_google_cloud_key_with_a_dot_is_taken(self):
        dotted = "AQ." + "a" * 40
        account, problem = self.own({"K": dotted}, agent_provider="google", agent_key_env="K")
        self.assertEqual((problem, account.key), ("", dotted))

    def test_the_key_is_not_in_the_accounts_repr_or_label(self):
        account, _ = self.own({"K": OPENAI_KEY}, agent_provider="openai", agent_key_env="K")
        self.assertNotIn(OPENAI_KEY, repr(account))
        self.assertNotIn(OPENAI_KEY, run_usecases.account_label(account))
        self.assertIn("the provider's default", run_usecases.account_label(account))

    def test_the_providers_formats_and_headers_are_the_web_apps(self):
        source = (WEB_APP / "lib/providers.ts").read_text(encoding="utf-8")
        ids = re.search(r"PROVIDER_IDS = \[(.*?)\] as const", source, re.S)[1]
        self.assertEqual(tuple(re.findall(r'"([a-z]+)"', ids)), run_usecases.PROVIDER_IDS)
        harnesses = re.search(r"export type Harness = (.*);", source)[1]
        self.assertEqual(tuple(re.findall(r'"([a-z-]+)"', harnesses)), run_usecases.HARNESSES)
        for name in ("MODEL_FORMAT", "RESOURCE_FORMAT"):
            web = re.search(rf"export const {name} = /\^(.*)\$/;", source)[1]
            self.assertEqual(web, getattr(run_usecases, name).pattern, name)
        account = run_usecases.Account("anthropic", ANTHROPIC_KEY, "claude-code", "m", "r")
        for header in run_usecases.account_headers(account):
            self.assertIn(f'"{header}"', source)


class FakeResponse(io.BytesIO):
    status = 200


class AccountOnTheWire(unittest.TestCase):
    def sent(self, account, method, path, token=None):
        """The request Api.call made: its headers, and those a redirect would not take on."""
        seen = []

        def open_(opener, request, timeout):
            seen.append(request)
            return FakeResponse(b"{}")

        with mock.patch.object(urllib.request.OpenerDirector, "open", open_):
            api = run_usecases.Api("http://localhost:8100", "u", token, account)
            api.call(method, path, {"message": "m"} if method != "GET" else None)
        return seen[0]

    def test_only_a_chat_message_carries_the_account(self):
        account = run_usecases.Account("openai", OPENAI_KEY, "opencode", "gpt-6-luna")
        chat = self.sent(account, "POST", "/sessions/s1/chat")
        headers = {name.lower(): value for name, value in chat.header_items()}
        self.assertEqual(headers["x-wizard-agent-key"], OPENAI_KEY)
        self.assertEqual(headers["x-wizard-agent-model"], "gpt-6-luna")
        for method, path in (
            ("POST", "/sessions"),
            ("GET", "/sessions/s1"),
            ("GET", "/sessions/s1/chat/stream"),
            ("POST", "/sessions/s1/runs"),
            ("PATCH", "/sessions/s1"),
        ):
            other = self.sent(account, method, path)
            names = {name.lower() for name, _ in other.header_items()}
            self.assertFalse(any(n.startswith("x-wizard-agent") for n in names), path)

    def test_a_redirect_does_not_take_the_key_along(self):
        account = run_usecases.Account("anthropic", ANTHROPIC_KEY, "claude-code")
        chat = self.sent(account, "POST", "/sessions/s1/chat")
        moved = urllib_redirect(chat, "http://elsewhere.example/chat")
        self.assertNotIn(ANTHROPIC_KEY, json.dumps(moved.header_items()))
        self.assertIn("X-wizard-user-id", dict(moved.header_items()))

    def test_a_redirect_does_not_take_the_service_token_along(self):
        token = "service-token-" + "t" * 24
        for method, path in (("GET", "/sessions/s1"), ("POST", "/sessions/s1/chat")):
            sent = self.sent(None, method, path, token=token)
            self.assertEqual(dict(sent.header_items())["X-wizard-service-token"], token)
            moved = urllib_redirect(sent, "http://elsewhere.example/sessions/s1")
            self.assertNotIn(token, json.dumps(moved.header_items()), path)

    def test_no_account_sends_no_account_headers(self):
        chat = self.sent(None, "POST", "/sessions/s1/chat")
        names = {name.lower() for name, _ in chat.header_items()}
        self.assertFalse(any(n.startswith("x-wizard-agent") for n in names))

    def test_a_secret_goes_over_https_or_to_this_machine_only(self):
        for base, plain in (
            ("http://localhost:8100", False),
            ("http://127.0.0.1:8100", False),
            ("http://[::1]:8100", False),
            ("https://wizard.example", False),
            ("http://wizard.example", True),
            ("http://localhost.example:8100", True),
        ):
            self.assertEqual(run_usecases.plain_to_remote(base), plain, base)

    def test_a_harness_the_api_does_not_list_is_not_offered(self):
        offered = run_usecases.harness_offered
        self.assertTrue(offered({"agent_harnesses": ["claude-code", "opencode"]}, "opencode"))
        self.assertFalse(offered({"agent_harnesses": ["claude-code"]}, "opencode"))
        self.assertFalse(offered({"status": "ok"}, "claude-code"))  # from before own keys
        self.assertFalse(offered({"_error": 0, "_body": "down"}, "claude-code"))


def urllib_redirect(request, to: str):
    """The request urllib makes when a POST is answered with 303 See Other."""
    handler = run_usecases.urllib.request.HTTPRedirectHandler()
    return handler.redirect_request(request, io.BytesIO(), 303, "See Other", {}, to)


class OwnAccountRun(unittest.TestCase):
    """main() with an own key: what it refuses before a chat message is sent."""

    def main(self, argv, calls, answers=None):
        def call(api, method, path, body=None, stream=False, raw=None):
            calls.append((method, path))
            if answers and path in answers:
                return answers[path]
            raise AssertionError(f"{method} {path} was not to be called")

        env = {"MY_TEST_KEY": OPENAI_KEY}
        argv = [*argv, "--token-env", "NO_TOKEN_IN_THIS_TEST", "--agent-key-env", "MY_TEST_KEY"]
        self.addCleanup(run_usecases.HIDDEN.clear)
        with (
            mock.patch.object(run_usecases.Api, "call", call),
            mock.patch.dict(run_usecases.os.environ, env),
            mock.patch.object(run_usecases.sys, "argv", ["run_usecases.py", *argv]),
        ):
            return run_usecases.main()

    def test_a_key_given_to_an_option_that_does_not_exist_is_not_printed(self):
        for given in (["--agent-key", ANTHROPIC_KEY], [f"--agent-key={ANTHROPIC_KEY}"]):
            with (
                mock.patch.object(sys, "stderr", io.StringIO()) as printed,
                self.assertRaises(SystemExit),
            ):
                self.main(["--agent-provider", "openai", *given], [])
            self.assertIn("unknown options: --agent-key", printed.getvalue())
            self.assertNotIn(ANTHROPIC_KEY, printed.getvalue())

    def test_a_key_is_not_sent_over_plain_http_to_another_machine(self):
        calls = []
        code = self.main(["--base", "http://wizard.example", "--agent-provider", "openai"], calls)
        self.assertEqual((code, calls), (2, []))

    def test_an_api_that_does_not_offer_the_harness_gets_no_turn(self):
        calls = []
        answers = {
            "/sessions/00000000-0000-0000-0000-000000000000": {"_error": 404, "_body": ""},
            "/health": {"status": "ok", "agent_harnesses": ["claude-code"]},
        }
        with tempfile.TemporaryDirectory() as folder:
            argv = [
                "--base",
                "http://localhost:8100",
                "--out",
                folder,
                "--agent-provider",
                "openai",
            ]
            code = self.main(argv, calls, answers)
        self.assertEqual(code, 2)
        self.assertEqual([path for _, path in calls], list(answers))


class Redaction(unittest.TestCase):
    def setUp(self):
        run_usecases.hide(OPENAI_KEY)
        self.addCleanup(run_usecases.HIDDEN.clear)

    def test_the_key_stays_out_of_the_log_and_the_summary_which_names_the_account(self):
        with tempfile.TemporaryDirectory() as folder:
            case = {"id": "t", "title": "t", "locale": "en", "description": "d"}
            walk = run_usecases.Walk(None, case, Path(folder), argparse.Namespace(pace=None))
            walk.note(f"the agent printed {OPENAI_KEY}")
            walk.log_file.close()
            log = Path(folder, "t.log").read_text(encoding="utf-8")
            self.assertNotIn(OPENAI_KEY, log)
            self.assertIn("[hidden]", log)
            failed = {"name": "walk", "result": "fail", "detail": f"refused: {OPENAI_KEY}"}
            result = {
                "id": "t",
                "title": "t",
                "session": "s",
                "step": 5,
                "minutes": 1,
                "question_rounds": 0,
                "questions": 0,
                "components": [],
                "package_files": 0,
                "runs": 0,
                "checks": [failed],
            }
            opts = argparse.Namespace(
                base="http://localhost:8100", run=False, pace=None, stop_at_gate=0
            )
            account = run_usecases.Account("openai", OPENAI_KEY, "opencode", "gpt-6.2-sol")
            run_usecases.write_summary(Path(folder), [result], opts, account)
            summary = Path(folder, "summary.md").read_text(encoding="utf-8")
            data = Path(folder, "summary.json").read_text(encoding="utf-8")
        self.assertIn("Agent: own key: openai, model gpt-6.2-sol, harness opencode", summary)
        self.assertNotIn(OPENAI_KEY, summary + data)

    def test_a_key_at_the_cut_of_a_stream_error_is_redacted_whole(self):
        run_usecases.hide(OPENAI_KEY)
        self.addCleanup(run_usecases.HIDDEN.clear)
        noted = []
        walk = mock.Mock(turn_limits=0, stream_errors=[], note=noted.append)
        for before in range(240, 300):
            run_usecases.Walk.take_problems(walk, [{"error": "x" * before + OPENAI_KEY}])
        self.assertEqual(len(noted), 60)
        self.assertNotIn(OPENAI_KEY[:12], "".join(noted))

    def test_an_error_body_that_echoes_the_key_is_redacted(self):
        def open_(opener, request, timeout):
            body = io.BytesIO(f"bad key {OPENAI_KEY}".encode())
            raise run_usecases.urllib.error.HTTPError(request.full_url, 422, "x", {}, body)

        with mock.patch.object(urllib.request.OpenerDirector, "open", open_):
            refused = run_usecases.Api("http://localhost:8100", "u", None).call("GET", "/x")
        self.assertEqual(refused, {"_error": 422, "_body": "bad key [hidden]"})


class Listener(http.server.BaseHTTPRequestHandler):
    """Answers every request with {} and keeps its path and headers."""

    def do_GET(self):
        self.server.seen.append((self.path, dict(self.headers)))
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    def do_POST(self):
        self.do_GET()

    def do_CONNECT(self):
        self.server.seen.append((self.path, dict(self.headers)))
        self.send_error(502)

    def log_message(self, *args):
        pass


class NoProxyOnTheWay(unittest.TestCase):
    """A plain-http request hands a proxy its headers, so none goes through one."""

    def listen(self) -> http.server.HTTPServer:
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Listener)
        server.seen = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def proxied(self, port: int):
        """An environment that sends everything through a proxy on this port."""
        proxy = f"http://127.0.0.1:{port}"
        env = {k: v for k, v in os.environ.items() if k.lower() != "no_proxy"}
        env.update(http_proxy=proxy, https_proxy=proxy)
        return mock.patch.dict(os.environ, env, clear=True)

    def test_a_local_api_gets_the_token_and_the_key_and_the_proxy_nothing(self):
        api, proxy = self.listen(), self.listen()
        account = run_usecases.Account("openai", OPENAI_KEY, "opencode", "gpt-6-luna")
        with self.proxied(proxy.server_port):
            base = f"http://127.0.0.1:{api.server_port}"
            # What the environment asks for: without the runner's own opener, the proxy sees it.
            urllib.request.urlopen(base + "/plain", timeout=10).close()
            self.assertEqual([path for path, _ in proxy.seen], [base + "/plain"])
            proxy.seen.clear()
            runner = run_usecases.Api(base, "u", "service-token", account)
            runner.call("GET", "/sessions/s1")
            runner.call("POST", "/sessions/s1/chat", {"message": "m"}, stream=True).close()
        self.assertEqual(proxy.seen, [])
        self.assertEqual([path for path, _ in api.seen], ["/sessions/s1", "/sessions/s1/chat"])
        headers = {name.lower(): value for name, value in api.seen[1][1].items()}
        self.assertEqual(headers["x-wizard-service-token"], "service-token")
        self.assertEqual(headers["x-wizard-agent-key"], OPENAI_KEY)

    def test_a_repeated_https_read_only_asks_the_proxy_for_a_tunnel(self):
        proxy = self.listen()
        with (
            self.proxied(proxy.server_port),
            mock.patch.object(run_usecases.time, "sleep"),
        ):
            runner = run_usecases.Api("https://wizard.example.test", "u", "service-token")
            lost = runner.call("GET", "/sessions/s1")
        self.assertEqual(lost["_error"], 0)
        self.assertEqual([path for path, _ in proxy.seen], ["wizard.example.test:443"] * 4)
        self.assertNotIn("service-token", str(proxy.seen))

    def test_an_https_api_keeps_the_environments_proxy(self):
        def proxies(base):
            opener = run_usecases.opener_for(base)
            return [h.proxies for h in opener.handlers if hasattr(h, "proxies")]

        with self.proxied(9):
            self.assertEqual(proxies("http://wizard.example.test"), [])
            self.assertEqual(proxies("http://localhost:8100"), [])
            self.assertEqual(
                proxies("https://wizard.example.test")[0]["https"], "http://127.0.0.1:9"
            )


def proposal_detail(gate_1="approved", gate_2="pending", proposal=None, **more) -> dict:
    gates = {"gate_1": gate_1, "gate_2": gate_2, "gate_3": "pending", "gate_4": "pending"}
    awaiting = {"prompt_markdown": "# Rules", "schema_generated": False}
    detail = {"step": 5, "gate_statuses": gates, "extraction_proposal": proposal or awaiting}
    detail.update(more)
    return detail


class ExtractionButton(unittest.TestCase):
    def test_the_label_and_message_are_the_web_apps(self):
        for locale in ("fi", "en"):
            with self.subTest(locale):
                self.assertEqual(
                    run_usecases.BUTTON_LABEL[locale],
                    i18n_text(locale, "extractionProposal", "approve"),
                )
                self.assertEqual(
                    run_usecases.BUTTON_MESSAGE[locale],
                    i18n_text(locale, "extractionProposal", "approveMessage"),
                )

    def test_a_reply_that_names_the_button_asks_for_it(self):
        asks = run_usecases.asks_for_button
        self.assertTrue(asks("Tarkista ehdotus ja paina **Hyväksy poimintaohje** -painiketta."))
        self.assertTrue(asks('Use the "Approve extraction rules" button when it looks right.'))
        self.assertTrue(asks("Paina Hyväksy\npoimintaohje, kun olet valmis."))
        self.assertFalse(asks("Hyvä. Jatketaan ratkaisun rakenteeseen."))

    def test_the_button_is_shown_as_the_web_app_shows_it(self):
        shown = run_usecases.button_shown
        self.assertTrue(shown(proposal_detail()))
        self.assertFalse(shown(proposal_detail(gate_2="approved")))  # #325
        self.assertFalse(shown(proposal_detail(gate_1="pending")))
        generated = {"prompt_markdown": "# Rules", "schema_generated": True}
        self.assertFalse(shown(proposal_detail(proposal=generated)))
        self.assertFalse(shown(proposal_detail(extraction_proposal=None)))  # nothing written
        older = proposal_detail()
        del older["extraction_proposal"]  # an API from before the proposal
        self.assertTrue(shown(older))
        self.assertFalse(
            shown({**older, "gate_statuses": proposal_detail(gate_2="approved")["gate_statuses"]})
        )

    def walk(self, folder, api, locale="en"):
        case = {"id": "t", "title": "t", "locale": locale, "description": "d"}
        walk = run_usecases.Walk(api, case, Path(folder), argparse.Namespace(pace=None))
        walk.sid = "s1"
        return walk

    def test_pressed_when_asked_and_shown_at_most_a_few_times(self):
        with tempfile.TemporaryDirectory() as folder:
            api = FakeApi()
            walk = self.walk(folder, api)
            walk.last_reply = "Review it and press Approve extraction rules."
            presses = [walk.press_button(proposal_detail()) for _ in range(4)]
            walk.log_file.close()
            log = Path(folder, "t.log").read_text(encoding="utf-8")
        self.assertEqual(presses, [True, False, False, False])  # FakeApi replies "ok"
        self.assertEqual(api.said, [run_usecases.BUTTON_MESSAGE["en"]])
        self.assertIn('BUTTON "Approve extraction rules" pressed at step 5 (1 of at most 3)', log)
        with tempfile.TemporaryDirectory() as folder:
            api = FakeApi()
            walk = self.walk(folder, api)
            for _ in range(run_usecases.MAX_PRESSES + 1):
                walk.last_reply = "Press Approve extraction rules."
                walk.press_button(proposal_detail())
            walk.log_file.close()
        self.assertEqual(len(api.said), run_usecases.MAX_PRESSES)

    def test_never_pressed_past_gate_2_or_unasked(self):
        with tempfile.TemporaryDirectory() as folder:
            api = FakeApi()
            walk = self.walk(folder, api)
            walk.last_reply = "Press Approve extraction rules."
            self.assertFalse(walk.press_button(proposal_detail(gate_2="approved")))
            walk.last_reply = "The fields are ready."
            self.assertFalse(walk.press_button(proposal_detail()))
            walk.log_file.close()
            log = Path(folder, "t.log").read_text(encoding="utf-8")
        self.assertEqual(api.said, [])
        self.assertIn("does not show it now", log)


class ButtonApi:
    """A session that waits at step 5 for the extraction button, as Haiku's did."""

    user = "u"

    def __init__(self, generates=True):
        self.generates = generates  # whether the button's message gets the definitions made
        self.step = 4
        self.gates = {f"gate_{n}": "pending" for n in (1, 2, 3, 4)}
        self.proposal = None
        self.said = []

    def detail(self):
        return {
            "id": "s1",
            "step": self.step,
            "status": "active",
            "gate_statuses": dict(self.gates),
            "blueprint": {"steps": []},
            "metadata": {},
            "extraction_proposal": self.proposal,
        }

    def call(self, method, path, body=None, stream=False, raw=None):
        if (method, path) == ("POST", "/sessions"):
            return {"id": "s1"}
        if (method, path) == ("GET", "/sessions/s1"):
            return self.detail()
        if (method, path) == ("PATCH", "/sessions/s1"):
            self.gates.update(body.get("gate_statuses") or {})
            self.step = body.get("step", self.step)
            return self.detail()
        if (method, path) == ("POST", "/sessions/s1/chat"):
            self.said.append(body["message"])
            if body["message"] == run_usecases.BUTTON_MESSAGE["fi"] and self.generates:
                self.proposal = {"prompt_markdown": "# Säännöt", "schema_generated": True}
                self.step = 9
                text = "Kenttämääritelmät on luotu."
            elif self.step == 5:
                self.proposal = {"prompt_markdown": "# Säännöt", "schema_generated": False}
                text = "Tarkista ehdotus työtilassa ja paina **Hyväksy poimintaohje**."
            else:
                text = "Tässä on määrittely."
            return [f"data: {json.dumps({'delta': text})}\n".encode(), b'data: {"done": true}\n']
        return {"_error": 404, "_body": "not here"}


class ButtonInTheWalk(unittest.TestCase):
    OPTS = argparse.Namespace(pace=None, snapshot="", stop_at_gate=2, run=False)

    def walk(self, api):
        case = {"id": "inv", "title": "t", "locale": "fi", "description": "Laskut."}
        with tempfile.TemporaryDirectory() as folder:
            result = run_usecases.Walk(api, case, Path(folder), self.OPTS).walk()
            log = Path(folder, "inv.log").read_text(encoding="utf-8")
        return result, log

    def test_the_walk_presses_the_button_where_the_wizard_waits_for_it(self):
        api = ButtonApi()
        result, log = self.walk(api)
        wake = run_usecases.WAKE["fi"].format(n=1)
        self.assertEqual(api.said, ["Laskut.", wake, run_usecases.BUTTON_MESSAGE["fi"]])
        self.assertIn('BUTTON "Hyväksy poimintaohje" pressed at step 5', log)
        checks = {c["name"]: c for c in result["checks"]}
        self.assertEqual(checks["reaches_gate_2"]["result"], "pass")
        self.assertEqual(checks["extraction_button"]["detail"], "pressed 1 times, at steps 5")
        self.assertEqual(result["button_presses"], 1)

    def test_a_wizard_that_keeps_asking_gets_a_few_presses_then_the_generic_line(self):
        api = ButtonApi(generates=False)
        result, _ = self.walk(api)
        presses = api.said.count(run_usecases.BUTTON_MESSAGE["fi"])
        self.assertEqual(presses, run_usecases.MAX_PRESSES)
        self.assertIn(run_usecases.GO_ON["fi"], api.said)
        self.assertEqual(result["button_presses"], run_usecases.MAX_PRESSES)


if __name__ == "__main__":
    unittest.main()
