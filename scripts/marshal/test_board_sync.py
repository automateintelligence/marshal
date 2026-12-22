"""Tests for scripts/marshal/board_sync.py, the Decision Board sync.

The board cannot be reached from a script, so a fake one plays it under the rules checked on the real
service (2026-12-17): a query gives one JSON line per document; a write needs the document's version
and a call writes all or nothing; a file is published byte for byte and listed with its SHA-256. A
small driver plays the live Marshal's steps. Tests assert on files, the board and the relays sent.
The owner, projects, sessions and questions are made up; the settings file is written per test.
The board ships without the rules feature: RulesOffTests prove the sync needs no rule data.
Run: python3 -I scripts/marshal/test_board_sync.py   (pytest collects it too)
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from typing import Any
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import board_sync as bs

T0 = datetime(2026, 12, 10, 8, 0, 0, tzinfo=timezone.utc)
PROJECTS = [
    {"code": "AT", "name": "Atlas"},
    {"code": "BC", "name": "Beacon"},
    {"code": "CO", "name": "Comet"},
    {"code": "DL", "name": "Delta"},
    {"code": "MSL", "name": "Marshal"},
    {"code": "EX", "name": "Echo"},
]
SETTINGS: dict[str, Any] = {
    "owner_name": "Alex",
    "timezone": "America/New_York",
    "projects": PROJECTS,
    "board": {
        "artifact": "https://claude.ai/artifact/00000000-0000-4000-8000-000000000000",
        "last_sessions": ["BC-Roadmap"],
    },
}


def question(**over: Any) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "project": "AT",
        "session": "[AT] Query pipeline",
        "asked": "2026-12-09",
        "status": "open",
        "blocker": False,
        "title": "Which index?",
        "why": "Two indexes work.",
        "options": [
            {"key": "a", "text": "Index one", "effect": "Cheap."},
            {"key": "b", "text": "Index two", "effect": "Fast."},
        ],
        "rec": "a",
        "blocks": "the query PR",
        "link": "none",
    }
    doc.update(over)
    return doc


def answered(**over: Any) -> dict[str, Any]:
    base = question(
        status="answered",
        answer="a",
        answerNote="go",
        answeredAt="2026-12-09T20:00:00Z",
        answerSource="board",
    )
    base.update(over)
    return base


class Store:
    """The board: the published questions.json, and the answers and locks the page writes."""

    def __init__(self) -> None:
        self.docs: dict[str, dict[str, tuple[int, dict[str, Any]]]] = {
            "answers": {},
            "locks": {},
        }
        self.files: dict[str, bytes] = {}
        self.wraps = True  # seen on 2026-12-17: one publishing tool adds to the page
        self.published = 0
        self.unreachable = False
        self.refuse_publish = False

    def put(self, collection: str, doc_id: str, data: dict[str, Any]) -> None:
        version = self.docs[collection].get(doc_id, (0, {}))[0] + 1
        self.docs[collection][doc_id] = (version, copy.deepcopy(data))

    def get(self, collection: str, doc_id: str) -> dict[str, Any]:
        return copy.deepcopy(self.docs[collection][doc_id][1])

    def question(self, qid: str) -> dict[str, Any]:
        """What the page reads for one question."""
        rows = json.loads(self.files["questions.json"])
        return next(
            {k: v for k, v in r.items() if k != "id"} for r in rows if r["id"] == qid
        )

    def live(self) -> dict[str, str]:
        """list_files: the checksum of each file on the board."""
        if self.unreachable:
            raise ConnectionError("board down")
        return {k: hashlib.sha256(v).hexdigest() for k, v in self.files.items()}

    def publish(self, files: list[dict[str, str]]) -> bool:
        if self.refuse_publish:
            return False
        for f in files:
            data = Path(f["path"]).read_bytes()
            if f["as"] == "index.html" and self.wraps:
                data = b"<!doctype html><html><body>" + data + b"</body></html>"
            self.files[f["as"]] = data
        self.published += 1
        return True

    def query_new(self, collection: str) -> str:
        """db_query where taken == false: a document without the field does not match."""
        if self.unreachable:
            raise ConnectionError("board down")
        lines = []
        for doc_id, (version, data) in sorted(self.docs[collection].items()):
            if data.get("taken") is False:
                row = {"data": data, "id": doc_id, "version": version}
                text = json.dumps(row, ensure_ascii=False)
                for char in "&<>":
                    text = text.replace(char, f"\\u{ord(char):04x}")
                lines.append(text + "\n")
        return "".join(lines)

    def write(self, ops: list[dict[str, Any]]) -> None:
        if not 1 <= len(ops) <= 50:
            raise ValueError("a call holds 1 to 50 writes")
        for op in ops:
            collection, doc_id = op["path"].split("/")
            if self.docs[collection][doc_id][0] != op["ifVersion"]:
                raise PermissionError(f"{op['path']} has changed; nothing was written")
        for op in ops:
            collection, doc_id = op["path"].split("/")
            assert op["op"] == "update"
            self.put(collection, doc_id, {**self.get(collection, doc_id), **op["data"]})


class Marshal:
    """The live Marshal's steps around the script (the procedure in the spec and checklist)."""

    def __init__(self, store: Store, qdir: Path, tmp: Path) -> None:
        self.store, self.qdir, self.tmp = store, qdir, tmp
        self.n = 0
        self.sent: list[dict[str, Any]] = []
        self.deliverable = True
        self.refused_marks = 0

    def sync(self, now: datetime = T0, send: bool = True) -> bs.Plan:
        self.n += 1
        inbox, out = self.tmp / f"in{self.n}", self.tmp / f"out{self.n}"
        inbox.mkdir()
        counts = {}
        for collection in ("locks", "answers"):  # a lock's answer is always there then
            text = self.store.query_new(collection)
            counts[collection] = text.count("\n")  # the reply states it
            (inbox / f"{collection}.jsonl").write_text(text, encoding="utf-8")
        live = self.store.live()
        plan = bs.plan_pass(self.qdir, bs.read_inbox(inbox, counts), now, live)
        bs.write_plan(plan, out, now)
        files = json.loads((out / "publish.json").read_text())["files"]
        shown = not files or self.store.publish(files)
        for ops in json.loads((out / "taken.json").read_text())["calls"]:
            try:
                self.store.write(ops)
            except PermissionError:
                self.refused_marks += 1  # the changed ones come again next pass
        if send and shown:
            relays = json.loads((out / "relays.json").read_text())["relays"]
            delivered = relays if self.deliverable else []
            self.sent += delivered
            if delivered:
                bs.stamp_relayed(
                    self.qdir, [r["id"] for r in delivered], now + timedelta(minutes=1),
                    expected={r["id"]: r["receipt"] for r in delivered},
                )
        return plan


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.qdir = self.tmp / "questions"
        self.qdir.mkdir()
        self.settings_file = self.tmp / "config" / "marshal.json"
        self.write_settings(SETTINGS)
        patcher = mock.patch.object(bs, "SETTINGS_FILE", self.settings_file)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.store = Store()
        self.marshal = Marshal(self.store, self.qdir, self.tmp)

    def write_settings(self, data: object) -> None:
        self.settings_file.parent.mkdir(parents=True, exist_ok=True)
        self.settings_file.write_text(json.dumps(data), encoding="utf-8")

    def save(self, qid: str, doc: dict[str, Any]) -> None:
        bs.write_doc(self.qdir, qid, doc)

    def load(self, qid: str) -> dict[str, Any]:
        return json.loads((self.qdir / f"{qid}.json").read_text(encoding="utf-8"))

    def save_record(self, collection: str, qid: str, data: dict[str, Any]) -> str:
        """The page saves a record once, under its checksum, and never changes it."""
        doc_id = f"{qid}~{bs.checksum(collection, qid, data)}"
        self.store.put(collection, doc_id, {**data, "taken": False})
        return doc_id

    def page_answer(self, qid: str, choice: str, note: str, at: str) -> str:
        return self.save_record(
            "answers", qid, {"choice": choice, "note": note, "at": at}
        )

    def page_lock(
        self,
        qid: str,
        answer: str,
        answered_at: str,
        at: str,
        source: str = "board",
        state: str = "",
    ) -> str:
        """What the page writes when Alex taps Lock: the answer as the card showed it. Archive and
        Back to review write the same with a state."""
        data = {"answer": answer, "source": source, "answeredAt": answered_at, "at": at}
        if state:
            data["state"] = state
        return self.save_record("locks", qid, data)

    def converge(self) -> None:
        """Two passes on a quiet system: the second one must have nothing to do."""
        self.marshal.sync()
        plan = self.marshal.sync()
        self.assertEqual(
            (plan.publish, plan.taken, plan.relays, plan.changed), ([], [], [], [])
        )


class ValidationTests(Base):
    def test_ids_of_every_project_in_the_settings_are_valid(self) -> None:
        for qid, project in (
            ("AT-Query-Q42", "AT"),
            ("BC-Roadmap-Q1", "BC"),
            ("EX-Keys-Q2", "EX"),
            ("MSL-Marshal-Q3", "MSL"),
        ):
            with self.subTest(qid=qid):
                self.assertEqual(bs.validate_doc(qid, question(project=project)), [])

    def test_ids_that_fit_no_form_are_refused(self) -> None:
        for qid in (
            "at-query-q1",
            "AT-Query-42",
            "AT-Q1",
            "XX-Query-Q1",
            "AT-Query-Q",
            "CO-12",
            "MSL-Q4",
            "CO-Q1",  # the legacy forms of the workspace this was ported from
            "MSL-12",
        ):
            with self.subTest(qid=qid):
                self.assertTrue(
                    any("valid ID" in e for e in bs.validate_doc(qid, question()))
                )

    def test_project_must_match_the_id(self) -> None:
        self.assertTrue(bs.validate_doc("BC-Main-Q1", question(project="AT")))

    def test_required_fields_and_types(self) -> None:
        for name in (
            "title",
            "why",
            "blocks",
            "session",
            "link",
            "asked",
            "blocker",
            "options",
            "rec",
        ):
            doc = question()
            del doc[name]
            with self.subTest(missing=name):
                self.assertTrue(bs.validate_doc("AT-Query-Q1", doc))
        self.assertTrue(bs.validate_doc("AT-Query-Q1", question(blocker="no")))
        self.assertTrue(bs.validate_doc("AT-Query-Q1", question(asked="12/09/2026")))
        self.assertTrue(bs.validate_doc("AT-Query-Q1", question(title="  ")))
        self.assertEqual(bs.validate_doc("AT-Query-Q1", question(link="none")), [])

    def test_options_and_recommendation_rules(self) -> None:
        dup = [
            {"key": "a", "text": "x", "effect": "y"},
            {"key": "a", "text": "z", "effect": "w"},
        ]
        self.assertTrue(bs.validate_doc("AT-Query-Q1", question(options=dup)))
        self.assertTrue(bs.validate_doc("AT-Query-Q1", question(rec="c")))
        self.assertTrue(bs.validate_doc("AT-Query-Q1", question(options=[], rec="a")))
        self.assertEqual(
            bs.validate_doc("AT-Query-Q1", question(options=[], rec="")), []
        )
        self.assertTrue(
            bs.validate_doc(
                "AT-Query-Q1", question(options=[{"key": "a", "text": "x"}])
            )
        )

    def test_state_rules(self) -> None:
        good = answered()
        self.assertEqual(bs.validate_doc("AT-Query-Q1", good), [])
        self.assertTrue(
            bs.validate_doc("AT-Query-Q1", question(answer="a"))
        )  # open with an answer
        self.assertTrue(
            bs.validate_doc(
                "AT-Query-Q1", {k: v for k, v in good.items() if k != "answer"}
            )
        )
        no_time = {
            k: v for k, v in good.items() if k not in ("answeredAt", "answerSource")
        }
        self.assertTrue(bs.validate_doc("AT-Query-Q1", no_time))
        # An old file the session already has needs no answer time.
        legacy = dict(no_time, relayedAt="2026-12-09T21:00:00Z", relayedBy="marshal")
        self.assertEqual(bs.validate_doc("AT-Query-Q1", legacy), [])
        self.assertTrue(bs.validate_doc("AT-Query-Q1", answered(answerSource="web")))
        self.assertTrue(
            bs.validate_doc("AT-Query-Q1", answered(answeredAt="yesterday"))
        )
        self.assertTrue(
            bs.validate_doc("AT-Query-Q1", answered(relayedAt="2026-12-09T21:00:00Z"))
        )  # no relayedBy
        self.assertTrue(
            bs.validate_doc("AT-Query-Q1", answered(status="done"))
        )  # done needs doneNote
        self.assertEqual(
            bs.validate_doc("AT-Query-Q1", answered(status="done", doneNote="Merged.")),
            [],
        )
        self.assertTrue(
            bs.validate_doc("AT-Query-Q1", question(status="withdrawn"))
        )  # needs a reason
        self.assertEqual(
            bs.validate_doc(
                "AT-Query-Q1", question(status="withdrawn", answerNote="Moot.")
            ),
            [],
        )

    def test_unknown_fields_including_the_old_boardAt_are_refused(self) -> None:
        self.assertTrue(
            bs.validate_doc("AT-Query-Q1", question(boardAt="2026-12-09T20:00:00Z"))
        )

    def test_validate_command_reports_every_problem_and_exits_2(self) -> None:
        self.save("AT-Query-Q1", question())
        (self.qdir / "AT-Query-Q2.json").write_text(
            '{"project": "AT"}', encoding="utf-8"
        )
        (self.qdir / "AT-Query-Q3.json").write_text("not json", encoding="utf-8")
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = bs.main(["--questions", str(self.qdir), "validate"])
        self.assertEqual(code, 2)
        self.assertIn("AT-Query-Q3", out.getvalue())
        self.assertIn("AT-Query-Q2: title", out.getvalue())


class FormatTests(Base):
    def test_one_fixed_form_whatever_the_input_order(self) -> None:
        a = question()
        b = dict(reversed(list(a.items())))
        b["options"] = [dict(reversed(list(o.items()))) for o in a["options"]]
        self.assertEqual(bs.canonical_text(a), bs.canonical_text(b))
        text = bs.canonical_text(a)
        self.assertTrue(text.endswith("}\n"))
        self.assertEqual(json.loads(text), a)
        self.assertLess(text.index('"project"'), text.index('"status"'))
        self.assertLess(text.index('"key"'), text.index('"text"'))

    def test_non_ascii_text_is_kept_readable(self) -> None:
        self.assertIn("naive cafe é", bs.canonical_text(question(why="naive cafe é")))


class NewIdTests(Base):
    def test_project_codes_with_digits_can_create_and_validate_questions(self) -> None:
        self.write_settings({**SETTINGS, "projects": [{"code": "A2", "name": "Atlas 2"}]})
        qid = bs.new_question(self.qdir, "A2", "Query", self.draft(), T0)
        self.assertEqual(qid, "A2-Query-Q1")
        self.assertEqual(bs.validate_dir(self.qdir), [])

    def test_new_question_uses_the_owners_calendar_date(self) -> None:
        for zone, moment, day in (
            ("America/New_York", "2026-12-10T01:00:00Z", "2026-12-09"),
            ("Asia/Tokyo", "2026-12-10T23:00:00Z", "2026-12-11"),
        ):
            with self.subTest(zone=zone):
                self.write_settings({**SETTINGS, "timezone": zone})
                qid = bs.new_question(self.qdir, "AT", "Query", self.draft(), bs.parse_time(moment))
                self.assertEqual(self.load(qid)["asked"], day)

    def draft(self) -> dict[str, Any]:
        d = question()
        for k in ("project", "asked", "status"):
            del d[k]
        return d

    def test_the_number_is_the_highest_for_the_prefix_plus_one(self) -> None:
        for n in (1, 5, 12):
            self.save(f"AT-Query-Q{n}", question())
        self.save("AT-Graph-Q40", question())
        self.assertEqual(bs.next_id(self.qdir, "AT", "Query"), "AT-Query-Q13")
        self.assertEqual(bs.next_id(self.qdir, "AT", "Graph"), "AT-Graph-Q41")
        self.assertEqual(bs.next_id(self.qdir, "AT", "Safety"), "AT-Safety-Q1")

    def test_a_name_taken_on_github_is_skipped(self) -> None:
        self.save("AT-Query-Q4", question())
        self.assertEqual(
            bs.next_id(self.qdir, "AT", "Query", taken={"AT-Query-Q5", "AT-Query-Q6"}),
            "AT-Query-Q7",
        )

    def test_two_new_questions_never_share_an_id(self) -> None:
        a = bs.new_question(self.qdir, "AT", "Query", self.draft(), T0)
        b = bs.new_question(self.qdir, "AT", "Query", self.draft(), T0)
        self.assertEqual((a, b), ("AT-Query-Q1", "AT-Query-Q2"))
        doc = self.load(a)
        self.assertEqual(
            (doc["status"], doc["asked"], doc["project"]), ("open", "2026-12-10", "AT")
        )
        self.assertEqual(bs.validate_dir(self.qdir), [])

    def test_the_first_question_of_a_new_workspace_makes_the_folder(self) -> None:
        fresh = self.tmp / "state" / "questions"
        self.assertEqual(bs.validate_dir(fresh), [])  # no folder yet: nothing to check
        self.assertEqual(
            bs.new_question(fresh, "AT", "Query", self.draft(), T0), "AT-Query-Q1"
        )
        self.assertEqual(bs.validate_dir(fresh), [])

    def test_bad_project_line_or_draft_is_refused_and_writes_nothing(self) -> None:
        for project, line in (
            ("XX", "Query"),
            ("AT", "two words"),
            ("AT", "9lives"),
            ("AT", ""),
        ):
            with (
                self.subTest(project=project, line=line),
                self.assertRaises(bs.BoardError),
            ):
                bs.new_question(self.qdir, project, line, self.draft(), T0)
        with self.assertRaises(bs.BoardError):
            bs.new_question(self.qdir, "AT", "Query", {"title": "only a title"}, T0)
        self.assertEqual(list(self.qdir.iterdir()), [])

    def test_names_in_a_git_ref_count_as_taken(self) -> None:
        repo = self.tmp / "repo"
        (repo / "state" / "questions").mkdir(parents=True)
        for qid in ("AT-Query-Q1", "AT-Query-Q2"):
            (repo / "state" / "questions" / f"{qid}.json").write_text(
                "{}", encoding="utf-8"
            )
        for cmd in (
            ["init", "-q", "-b", "main"],
            ["-c", "user.name=t", "-c", "user.email=t@t", "add", "."],
            ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "x"],
        ):
            subprocess.run(["git", *cmd], cwd=repo, check=True, capture_output=True)
        local = repo / "state" / "questions"
        (local / "AT-Query-Q2.json").unlink()  # the local copy is behind the ref
        draft = self.tmp / "draft.json"
        draft.write_text(json.dumps(self.draft()), encoding="utf-8")
        out = StringIO()
        with redirect_stdout(out):
            code = bs.main(
                [
                    "--questions",
                    str(local),
                    "new",
                    "--project",
                    "AT",
                    "--line",
                    "Query",
                    "--draft",
                    str(draft),
                    "--remote-ref",
                    "main",
                ]
            )
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue().strip(), "AT-Query-Q3")


class AnswerRecordingTests(Base):
    def test_a_later_answer_is_dated_after_one_from_a_fast_phone(self) -> None:
        # The page shows the latest answer; the one given last must also be dated last.
        for at, now in (
            ("2026-12-10T09:00:00.250Z", T0),
            ("2026-12-10T08:00:00Z", T0),
            ("2026-12-10T08:00:00.500Z", T0 + timedelta(milliseconds=700)),
        ):
            with self.subTest(at=at):
                self.save("AT-Query-Q1", answered(answeredAt=at))
                doc = bs.record_answer(self.qdir, "AT-Query-Q1", "b", "", "chat", now)
                self.assertGreater(bs.parse_time(doc["answeredAt"]), bs.parse_time(at))
                self.assertEqual(bs.validate_doc("AT-Query-Q1", doc), [])

    def test_a_chat_answer_is_recorded_with_the_clock_and_the_source(self) -> None:
        self.save("AT-Query-Q1", question())
        bs.record_answer(self.qdir, "AT-Query-Q1", "b", "do it", "chat", T0)
        doc = self.load("AT-Query-Q1")
        self.assertEqual(
            (
                doc["status"],
                doc["answer"],
                doc["answerNote"],
                doc["answeredAt"],
                doc["answerSource"],
            ),
            ("answered", "b", "do it", "2026-12-10T08:00:00Z", "chat"),
        )
        self.assertNotIn("relayedAt", doc)
        self.assertEqual(bs.validate_dir(self.qdir), [])

    def test_his_own_answer_has_no_option(self) -> None:
        self.save("AT-Query-Q1", question())
        bs.record_answer(
            self.qdir, "AT-Query-Q1", "", "neither, use a third", "chat", T0
        )
        self.assertEqual(self.load("AT-Query-Q1")["answer"], bs.OWN_ANSWER)

    def test_an_answer_that_is_not_an_option_or_empty_is_refused(self) -> None:
        self.save("AT-Query-Q1", question())
        for choice, note in (("z", ""), ("", " ")):
            with self.subTest(choice=choice), self.assertRaises(bs.BoardError):
                bs.record_answer(self.qdir, "AT-Query-Q1", choice, note, "chat", T0)
        self.assertEqual(self.load("AT-Query-Q1")["status"], "open")

    def test_a_session_answer_needs_no_relay(self) -> None:
        self.save("AT-Query-Q1", question())
        bs.record_answer(self.qdir, "AT-Query-Q1", "a", "", "session", T0)
        doc = self.load("AT-Query-Q1")
        self.assertEqual(
            (doc["relayedBy"], doc["relayedAt"]), ("session", "2026-12-10T08:00:00Z")
        )
        self.assertFalse(bs.is_due(doc))

    def test_the_owner_replaces_a_marshal_call_but_a_marshal_call_never_replaces_them(
        self,
    ) -> None:
        self.save("AT-Query-Q1", question())
        bs.record_answer(self.qdir, "AT-Query-Q1", "a", "call", "marshal", T0)
        bs.record_answer(
            self.qdir, "AT-Query-Q1", "b", "mine", "chat", T0 + timedelta(minutes=5)
        )
        self.assertEqual(self.load("AT-Query-Q1")["answerSource"], "chat")
        with self.assertRaises(bs.BoardError):
            bs.record_answer(
                self.qdir,
                "AT-Query-Q1",
                "a",
                "call",
                "marshal",
                T0 + timedelta(minutes=9),
            )
        self.assertEqual(self.load("AT-Query-Q1")["answer"], "b")

    def test_a_marshal_call_never_replaces_an_answer_of_unknown_origin(self) -> None:
        # Old files carry no answerSource: they may well be Alex's own word.
        legacy = {
            k: v
            for k, v in answered().items()
            if k not in ("answeredAt", "answerSource")
        }
        legacy.update(relayedAt="2026-12-10T07:00:00Z", relayedBy="migration")
        self.save("AT-Query-Q1", legacy)
        with self.assertRaises(bs.BoardError):
            bs.record_answer(self.qdir, "AT-Query-Q1", "b", "call", "marshal", T0)
        self.assertEqual(self.load("AT-Query-Q1")["answer"], "a")
        bs.record_answer(self.qdir, "AT-Query-Q1", "b", "their word", "chat", T0)
        self.assertEqual(self.load("AT-Query-Q1")["answer"], "b")

    def test_closed_and_unknown_questions_cannot_be_answered(self) -> None:
        self.save("AT-Query-Q1", question(status="withdrawn", answerNote="Moot."))
        self.save("AT-Query-Q2", answered(status="done", doneNote="Merged."))
        for qid in ("AT-Query-Q1", "AT-Query-Q2", "AT-Query-Q9"):
            with self.subTest(qid=qid), self.assertRaises(bs.BoardError):
                bs.record_answer(self.qdir, qid, "a", "", "chat", T0)

    def test_the_answer_command_prints_what_it_recorded(self) -> None:
        self.save("AT-Query-Q1", question())
        out = StringIO()
        with redirect_stdout(out), mock.patch.object(bs, "utcnow", return_value=T0):
            code = bs.main(
                [
                    "--questions",
                    str(self.qdir),
                    "answer",
                    "AT-Query-Q1",
                    "--choice",
                    "a",
                    "--source",
                    "chat",
                ]
            )
        self.assertEqual(code, 0)
        self.assertEqual(
            json.loads(out.getvalue())["answeredAt"], "2026-12-10T08:00:00Z"
        )


class PublishTests(Base):
    """Questions go up as one file, built from the question files."""

    def test_the_page_gets_every_question_exactly_as_its_file_has_it(self) -> None:
        odd = question(title="“Ünïcode” <b>&amp;</b> \\ \u2028 end", why="two\nlines")
        self.save("AT-Query-Q2", odd)
        sent = answered(relayedAt="2026-12-09T21:00:00Z", relayedBy="marshal")
        self.save("AT-Query-Q10", sent)
        self.marshal.sync()
        self.assertEqual(self.store.question("AT-Query-Q2"), odd)
        self.assertEqual(self.store.question("AT-Query-Q10"), sent)
        self.converge()

    def test_it_is_published_only_when_something_changed(self) -> None:
        self.save("AT-Query-Q1", question())
        self.marshal.sync()
        self.marshal.sync()
        self.assertEqual(self.store.published, 1)
        self.save("AT-Query-Q1", question(title="Which index, final?"))
        self.marshal.sync()
        self.assertEqual(self.store.published, 2)
        self.assertEqual(
            self.store.question("AT-Query-Q1")["title"], "Which index, final?"
        )

    def test_a_changed_page_is_published_even_when_no_question_changed(self) -> None:
        self.save("AT-Query-Q1", question())
        for wraps in (True, False):
            with self.subTest(wraps=wraps):
                self.store.files, self.store.wraps = {}, wraps
                everything = ["index.html", "page.json", "board.json", "questions.json"]
                self.assertEqual(self.marshal.sync().publish, everything)
                self.assertIn(bs.PAGE.read_bytes(), self.store.files["index.html"])
                self.assertEqual(self.marshal.sync().publish, [])
                newer = self.tmp / "newer.html"
                newer.write_text("<!DOCTYPE html><title>newer</title>")
                with mock.patch.object(bs, "PAGE", newer):
                    self.assertEqual(
                        self.marshal.sync().publish, ["index.html", "page.json"]
                    )
                    self.assertIn(b"newer", self.store.files["index.html"])
                    self.assertEqual(self.marshal.sync().publish, [])

    def test_no_session_hears_an_answer_the_board_does_not_show(self) -> None:
        self.save("AT-Query-Q1", question())
        self.marshal.sync()
        bs.record_answer(self.qdir, "AT-Query-Q1", "a", "", "chat", T0)
        self.store.refuse_publish = True
        self.marshal.sync()
        self.assertEqual(self.marshal.sent, [])
        self.store.refuse_publish = False
        self.marshal.sync(T0 + timedelta(minutes=15))
        self.assertEqual([r["id"] for r in self.marshal.sent], ["AT-Query-Q1"])


class InboxTests(Base):
    def test_equal_time_lock_waits_for_the_exact_answer_record(self) -> None:
        qid, at = "AT-Query-Q1", "2026-12-10T07:00:00.000Z"
        self.save(qid, question())
        records = sorted((bs.checksum("answers", qid, {"choice": "a", "note": n, "at": at}), n)
                         for n in ("one", "two"))
        low, high = records
        self.page_answer(qid, "a", low[1], at)
        self.marshal.sync()
        self.save_record("locks", qid, {"answer": "a", "source": "board", "answeredAt": at,
                         "at": "2026-12-10T07:01:00Z", "answerKey": f"{qid}~{high[0]}"})
        plan = self.marshal.sync()
        self.assertEqual([r["kind"] for r in plan.reports], ["lock_waits"])
        self.assertNotIn("lockedAt", self.load(qid))
        self.page_answer(qid, "a", high[1], at)
        self.marshal.sync()
        self.assertIn("lockedAt", self.load(qid))
        self.assertEqual(self.load(qid)["answerNote"], high[1])

    def test_equal_time_answers_converge_across_separate_passes(self) -> None:
        qid, at = "AT-Query-Q1", "2026-12-10T07:00:00.000Z"
        self.save(qid, question())
        records = sorted((bs.checksum("answers", qid, {"choice": c, "note": "", "at": at}), c)
                         for c in ("a", "b"))
        low, high = records
        self.page_answer(qid, low[1], "", at)
        self.marshal.sync()
        self.page_answer(qid, high[1], "", at)
        self.marshal.sync()
        self.assertEqual(self.load(qid)["answer"], high[1])
        self.assertEqual(self.load(qid)["answerKey"], f"{qid}~{high[0]}")
        self.assertEqual(len(self.marshal.sent), 2)
        self.page_answer(qid, low[1], "", at)
        self.marshal.sync()
        self.assertEqual(self.load(qid)["answer"], high[1])
        self.assertEqual(len(self.marshal.sent), 2)
        bs.record_answer(self.qdir, qid, "a", "", "chat", T0)
        self.assertNotIn("answerKey", self.load(qid))

    """Answers and locks come down a few at a time, copied by Marshal from a query's reply."""

    def lines(self, answers: str = "", locks: str = "") -> Path:
        folder = Path(tempfile.mkdtemp(dir=self.tmp))
        (folder / "answers.jsonl").write_text(answers, encoding="utf-8")
        (folder / "locks.jsonl").write_text(locks, encoding="utf-8")
        return folder

    def test_each_answer_is_taken_once_and_his_fields_are_never_changed(self) -> None:
        self.save("AT-Query-Q1", question())
        self.page_answer("AT-Query-Q1", "b", "ship it", "2026-12-10T07:30:00.000Z")
        [doc_id] = self.store.docs["answers"]
        before = self.store.get("answers", doc_id)
        self.marshal.sync()
        self.assertEqual(self.store.get("answers", doc_id), {**before, "taken": True})
        self.assertEqual(self.store.query_new("answers"), "")

    def test_a_wrongly_copied_line_stops_the_pass(self) -> None:
        self.save("AT-Query-Q1", question())
        self.page_answer("AT-Query-Q1", "b", "do not ship it", "2026-12-10T07:30:00Z")
        self.page_lock(
            "AT-Query-Q1", "b", "2026-12-10T07:30:00Z", "2026-12-10T07:31:00Z"
        )
        answer, lock = (self.store.query_new(c) for c in ("answers", "locks"))
        one = {"answers": 1, "locks": 1}
        bs.read_inbox(self.lines(answer, lock), one)
        for bad in (
            (answer.replace("do not", "do"), lock),
            (answer.replace('"choice": "b"', '"choice": "a"'), lock),
            (answer.replace("07:30", "07:31"), lock),
            (answer.replace("AT-Query-Q1", "AT-Query-Q2"), lock),
            (re.sub(r"~\w+", "", answer), lock),
            (answer[:-9], lock),
            (answer + answer, lock),
            ("", lock),
            (answer, ""),
            ("null\n", lock),
            (answer.replace('"version": 1', '"version": "1"'), lock),
            (answer, lock.replace('"answer": "b"', '"answer": "a"')),
            (answer, lock.replace('"source": "board"', '"source": "chat"')),
        ):
            with self.subTest(bad=bad), self.assertRaises(bs.InvalidFiles):
                bs.read_inbox(self.lines(*bad), one)

    def test_both_lists_are_needed(self) -> None:
        folder = self.lines()
        (folder / "locks.jsonl").unlink()
        with self.assertRaises(bs.InvalidFiles):
            bs.read_inbox(folder, {"answers": 0, "locks": 0})

    def test_an_answer_he_changes_during_the_pass_is_never_marked_unseen(self) -> None:
        # Even when Marshal also copies a wrong version: the mark names the one record it took.
        self.save("AT-Query-Q1", question())
        self.page_answer("AT-Query-Q1", "a", "", "2026-12-10T07:00:00.000Z")
        real = self.store.publish

        def publish_then_change(files: list[dict[str, str]]) -> bool:
            self.page_answer("AT-Query-Q1", "b", "", "2026-12-10T07:59:00.000Z")
            return real(files)

        with mock.patch.object(self.store, "publish", publish_then_change):
            self.marshal.sync()
        self.assertIn('"b"', self.store.query_new("answers"))
        self.marshal.sync(T0 + timedelta(minutes=15))
        self.assertEqual(self.load("AT-Query-Q1")["answer"], "b")
        self.assertEqual(len(self.marshal.sent), 2)
        self.marshal.sync(T0 + timedelta(minutes=30))
        self.converge()

    def test_a_wrong_version_marks_nothing_and_the_answer_is_not_sent_twice(
        self,
    ) -> None:
        self.save("AT-Query-Q1", question())
        self.page_answer("AT-Query-Q1", "a", "", "2026-12-10T07:00:00.000Z")
        real = self.store.query_new

        def miscopied(collection: str) -> str:
            return real(collection).replace('"version": 1', '"version": 2')

        with mock.patch.object(self.store, "query_new", miscopied):
            self.marshal.sync()
        self.assertEqual(self.marshal.refused_marks, 1)
        self.assertNotEqual(self.store.query_new("answers"), "")
        self.marshal.sync(T0 + timedelta(minutes=15))
        self.assertEqual(self.store.query_new("answers"), "")
        self.assertEqual(len(self.marshal.sent), 1)

    def test_several_saves_of_one_question_give_the_last_one_sent_once(self) -> None:
        self.save("AT-Query-Q1", question())
        for minute, choice in ((3, "b"), (1, "a"), (2, "a")):
            self.page_answer("AT-Query-Q1", choice, "", f"2026-12-10T07:0{minute}:00Z")
        self.marshal.sync()
        self.assertEqual(self.load("AT-Query-Q1")["answer"], "b")
        self.assertEqual(len(self.marshal.sent), 1)
        self.assertEqual(self.store.query_new("answers"), "")

    def test_a_missed_answer_keeps_its_lock_waiting_also_over_a_marshals_call(
        self,
    ) -> None:
        # Alex beats a Marshal's call whatever the times, so their answer is still to come.
        self.save(
            "AT-Query-Q1",
            answered(answerSource="marshal", answeredAt="2026-12-10T07:00:00Z"),
        )
        at = "2026-12-10T06:00:00Z"
        self.page_answer("AT-Query-Q1", "b", "", at)
        self.page_lock("AT-Query-Q1", "b", at, "2026-12-10T06:01:00Z")
        real = self.store.query_new

        def missed(collection: str) -> str:
            return "" if collection == "answers" else real(collection)

        with mock.patch.object(self.store, "query_new", missed):
            plan = self.marshal.sync()
        self.assertEqual([r["kind"] for r in plan.reports], ["lock_waits"])
        self.marshal.sync()
        self.assertIn("lockedAt", self.load("AT-Query-Q1"))
        self.assertEqual(self.store.query_new("locks"), "")

    def test_while_a_lock_waits_nothing_of_that_question_is_settled_or_sent(
        self,
    ) -> None:
        # Two devices: answer and lock a, then answer and lock b; only b's answer is missing.
        self.save("AT-Query-Q1", question())
        for minute, choice in ((1, "a"), (3, "b")):
            at = f"2026-12-10T06:0{minute}:00.000Z"
            self.page_answer("AT-Query-Q1", choice, "", at)
            self.page_lock(
                "AT-Query-Q1", choice, at, f"2026-12-10T06:0{minute + 1}:00Z"
            )
        real = self.store.query_new

        def without_b(collection: str) -> str:
            lines = real(collection).splitlines(keepends=True)
            return "".join(
                x for x in lines if collection == "locks" or '"choice": "b"' not in x
            )

        with mock.patch.object(self.store, "query_new", without_b):
            self.marshal.sync()
        self.assertNotIn("lockedAt", self.load("AT-Query-Q1"))
        self.assertEqual(self.marshal.sent, [])
        self.marshal.sync()
        doc = self.load("AT-Query-Q1")
        self.assertEqual((doc["answer"], "lockedAt" in doc), ("b", True))
        self.assertEqual(len(self.marshal.sent), 1)
        self.assertEqual(self.store.query_new("locks"), "")

    def test_of_two_answers_of_the_same_moment_the_greater_name_counts(self) -> None:
        # The page picks the same one (test_decision_board_page.py).
        at = "2026-12-10T07:00:00.000Z"
        self.save("AT-Query-Q1", question())
        names = {self.page_answer("AT-Query-Q1", c, "", at): c for c in ("a", "b")}
        self.marshal.sync()
        self.assertEqual(self.load("AT-Query-Q1")["answer"], names[max(names)])

    def test_a_lock_does_not_wait_for_an_answer_that_came_too_late(self) -> None:
        done = answered(status="done", doneNote="landed")
        self.save("AT-Query-Q1", done)
        at = "2026-12-10T06:00:00Z"
        self.page_answer("AT-Query-Q1", "b", "", at)
        self.page_lock("AT-Query-Q1", "b", at, "2026-12-10T06:01:00Z")
        plan = self.marshal.sync()
        self.assertEqual(
            sorted(r["kind"] for r in plan.reports), ["answer_on_closed", "lock_stale"]
        )
        self.assertEqual(self.store.query_new("locks"), "")
        self.assertEqual(self.load("AT-Query-Q1"), done)

    def test_an_answer_for_no_question_is_left_on_the_board(self) -> None:
        self.page_answer("AT-Query-Q9", "a", "", "2026-12-10T07:00:00.000Z")
        self.page_lock(
            "AT-Query-Q9", "a", "2026-12-10T07:00:00.000Z", "2026-12-10T07:01:00Z"
        )
        self.marshal.sync()
        self.assertIn("AT-Query-Q9", self.store.query_new("answers"))
        self.assertIn("AT-Query-Q9", self.store.query_new("locks"))

    def test_a_lock_that_arrives_before_its_answer_waits_for_it(self) -> None:
        self.save("AT-Query-Q1", answered())
        at = "2026-12-10T06:00:00Z"
        self.page_lock("AT-Query-Q1", "b", at, "2026-12-10T06:01:00Z")
        plan = self.marshal.sync()
        self.assertEqual([r["kind"] for r in plan.reports], ["lock_waits"])
        self.assertNotIn("lockedAt", self.load("AT-Query-Q1"))
        self.page_answer("AT-Query-Q1", "b", "", at)
        self.marshal.sync()
        self.assertIn("lockedAt", self.load("AT-Query-Q1"))
        self.assertEqual(self.store.query_new("locks"), "")

    def test_many_marks_go_fifty_at_a_time(self) -> None:
        for n in range(1, 121):
            self.save(f"AT-Query-Q{n}", question())
            self.page_answer(f"AT-Query-Q{n}", "a", "", "2026-12-10T07:00:00.000Z")
        self.marshal.sync()
        self.assertEqual(self.store.query_new("answers"), "")
        self.assertEqual(len(self.marshal.sent), 120)

    def test_the_checksum_is_crc32_of_the_fields_in_order(self) -> None:
        data = {"choice": "b", "note": "é “x”\n<&>", "at": "2026-12-17T20:00:00.000Z"}
        self.assertEqual(bs.checksum("answers", "AT-Query-Q1", data), "ac433a1f")


class SyncTests(Base):
    def test_a_board_answer_is_pulled_shown_on_the_board_and_relayed_once(self) -> None:
        self.save("AT-Query-Q1", question())
        self.marshal.sync()
        self.page_answer("AT-Query-Q1", "b", "ship it", "2026-12-10T07:30:00.123Z")
        plan = self.marshal.sync(T0)
        doc = self.load("AT-Query-Q1")
        self.assertEqual(plan.changed, ["AT-Query-Q1"])
        self.assertEqual(
            (
                doc["status"],
                doc["answer"],
                doc["answerNote"],
                doc["answeredAt"],
                doc["answerSource"],
            ),
            ("answered", "b", "ship it", "2026-12-10T07:30:00.123Z", "board"),
        )
        self.assertEqual(self.store.question("AT-Query-Q1")["status"], "answered")
        self.assertEqual([r["id"] for r in self.marshal.sent], ["AT-Query-Q1"])
        sent = self.marshal.sent[0]
        for text in (
            "AT-Query-Q1",
            "Which index?",
            "b (Index two)",
            "ship it",
            "2026-12-10T07:30:00.123Z",
            "2026-12-10T08:00:00Z",
        ):
            self.assertIn(text, sent["message"])
        # Times are also given in the owner's time zone from the settings.
        self.assertIn("2026-12-10 02:30 EST", sent["message"])
        self.assertEqual(self.load("AT-Query-Q1")["relayedAt"], "2026-12-10T08:01:00Z")
        # The next pass carries the relay mark to the board; nothing is relayed twice.
        self.marshal.sync(T0 + timedelta(minutes=15))
        self.assertEqual(
            self.store.question("AT-Query-Q1")["relayedAt"],
            "2026-12-10T08:01:00Z",
        )
        self.assertEqual(len(self.marshal.sent), 1)
        self.converge()

    def test_an_old_answer_is_never_skipped_for_its_age(self) -> None:
        # 2026-12-09 lesson: a time filter hid answers for 20 hours. Every answer without a relay is due.
        self.save("AT-Query-Q1", question())
        self.save("AT-Query-Q2", question())
        self.marshal.sync()
        self.page_answer("AT-Query-Q1", "a", "", "2026-12-08T01:00:00.000Z")
        self.page_answer("AT-Query-Q2", "b", "", "2026-12-10T07:59:00.000Z")
        self.marshal.sync(T0 + timedelta(days=5))
        self.assertEqual(
            sorted(r["id"] for r in self.marshal.sent), ["AT-Query-Q1", "AT-Query-Q2"]
        )

    def test_the_owners_board_answer_beats_a_marshal_call_whatever_the_times(
        self,
    ) -> None:
        self.save(
            "AT-Query-Q1",
            answered(
                answer="a",
                answerNote="call",
                answeredAt="2026-12-10T07:50:00Z",
                answerSource="marshal",
                relayedAt="2026-12-10T07:51:00Z",
                relayedBy="marshal",
            ),
        )
        self.marshal.sync()
        self.page_answer(
            "AT-Query-Q1", "b", "no, b", "2026-12-10T06:00:00.000Z"
        )  # older than the call
        self.marshal.sync(T0)
        doc = self.load("AT-Query-Q1")
        self.assertEqual((doc["answer"], doc["answerSource"]), ("b", "board"))
        self.assertEqual(len(self.marshal.sent), 1)
        self.assertIn("Alex's answer", self.marshal.sent[0]["message"])

    def test_between_two_of_his_answers_the_later_wins_and_is_relayed_again(
        self,
    ) -> None:
        self.save("AT-Query-Q1", question())
        self.marshal.sync()
        self.page_answer("AT-Query-Q1", "a", "", "2026-12-10T06:00:00.000Z")
        self.marshal.sync(T0)
        # Older than the recorded answer: ignored.
        self.page_answer("AT-Query-Q1", "b", "older", "2026-12-10T05:00:00.000Z")
        self.marshal.sync(T0 + timedelta(minutes=15))
        self.assertEqual(self.load("AT-Query-Q1")["answer"], "a")
        # A later one from the board replaces it and is relayed again.
        self.page_answer(
            "AT-Query-Q1", "b", "changed my mind", "2026-12-10T08:20:00.000Z"
        )
        self.marshal.sync(T0 + timedelta(minutes=30))
        doc = self.load("AT-Query-Q1")
        self.assertEqual((doc["answer"], doc["answerNote"]), ("b", "changed my mind"))
        self.assertEqual(len(self.marshal.sent), 2)
        self.assertIn("changed my mind", self.marshal.sent[1]["message"])
        self.assertIn("replaces it", self.marshal.sent[1]["message"])
        self.marshal.sync(T0 + timedelta(minutes=45))
        self.assertEqual(len(self.marshal.sent), 2)

    def test_a_revision_saved_before_the_relay_stamp_is_still_relayed(self) -> None:
        # Alex answers at 07:00, the relay is stamped 07:02, Alex revises at 07:01 by the phone's clock.
        self.save(
            "AT-Query-Q1",
            answered(
                answeredAt="2026-12-10T07:00:00.000Z",
                relayedAt="2026-12-10T07:02:00Z",
                relayedBy="marshal",
            ),
        )
        self.marshal.sync()
        self.page_answer("AT-Query-Q1", "b", "revised", "2026-12-10T07:01:00.000Z")
        self.marshal.sync(T0)
        self.assertEqual(
            [(r["id"], r["answeredAt"]) for r in self.marshal.sent],
            [("AT-Query-Q1", "2026-12-10T07:01:00.000Z")],
        )

    def test_a_later_chat_answer_beats_an_earlier_board_answer(self) -> None:
        self.save("AT-Query-Q1", question())
        self.marshal.sync()
        self.page_answer("AT-Query-Q1", "a", "", "2026-12-10T06:00:00.000Z")
        self.marshal.sync(T0)
        bs.record_answer(
            self.qdir,
            "AT-Query-Q1",
            "b",
            "chat says b",
            "chat",
            T0 + timedelta(minutes=20),
        )
        self.marshal.sync(T0 + timedelta(minutes=30))
        self.assertEqual(
            self.load("AT-Query-Q1")["answer"], "b"
        )  # the stale board answer does not return
        self.assertEqual(
            [r["answeredAt"] for r in self.marshal.sent],
            ["2026-12-10T06:00:00.000Z", "2026-12-10T08:20:00Z"],
        )
        self.assertEqual(self.store.question("AT-Query-Q1")["answer"], "b")

    def test_an_answer_for_a_closed_or_unknown_question_is_reported_and_changes_nothing(
        self,
    ) -> None:
        self.save("AT-Query-Q1", question(status="withdrawn", answerNote="Moot."))
        self.marshal.sync()
        self.page_answer("AT-Query-Q1", "a", "", "2026-12-10T07:00:00.000Z")
        self.page_answer("AT-Query-Q9", "a", "", "2026-12-10T07:00:00.000Z")
        before = self.load("AT-Query-Q1")
        plan = self.marshal.sync()
        self.assertEqual(
            sorted((r["kind"], r["id"]) for r in plan.reports),
            [
                ("answer_on_closed", "AT-Query-Q1"),
                ("answer_without_question", "AT-Query-Q9"),
            ],
        )
        self.assertEqual(self.load("AT-Query-Q1"), before)
        self.assertEqual(self.marshal.sent, [])

    def test_a_chat_answer_given_while_the_board_is_down_reaches_the_board_first_then_the_session(
        self,
    ) -> None:
        self.save("AT-Query-Q1", question())
        self.marshal.sync()
        bs.record_answer(self.qdir, "AT-Query-Q1", "a", "board is down", "chat", T0)
        self.store.unreachable = True
        with self.assertRaises(ConnectionError):
            self.marshal.sync()
        self.assertEqual(self.marshal.sent, [])  # nothing relayed without the board
        self.assertEqual(
            self.load("AT-Query-Q1")["answerSource"], "chat"
        )  # but not lost
        self.store.unreachable = False
        plan = self.marshal.sync(T0 + timedelta(minutes=20))
        self.assertEqual(plan.publish, ["questions.json"])
        self.assertEqual(self.store.question("AT-Query-Q1")["answerSource"], "chat")
        self.assertEqual([r["id"] for r in self.marshal.sent], ["AT-Query-Q1"])
        self.assertIn("in Marshal's chat", self.marshal.sent[0]["message"])

    def test_an_undelivered_relay_stays_due_and_the_stamp_waits(self) -> None:
        self.save("AT-Query-Q1", question())
        self.marshal.sync()
        self.page_answer("AT-Query-Q1", "a", "", "2026-12-10T07:00:00.000Z")
        self.marshal.deliverable = False
        self.marshal.sync(T0)
        self.assertNotIn("relayedAt", self.load("AT-Query-Q1"))
        self.marshal.deliverable = True
        plan = self.marshal.sync(T0 + timedelta(minutes=15))
        self.assertEqual([r["id"] for r in plan.relays], ["AT-Query-Q1"])
        self.assertEqual(len(self.marshal.sent), 1)

    def test_a_crash_between_delivery_and_stamp_repeats_the_same_answer(self) -> None:
        self.save("AT-Query-Q1", question())
        self.marshal.sync()
        self.page_answer("AT-Query-Q1", "a", "", "2026-12-10T07:00:00.000Z")
        self.marshal.sync(
            T0, send=False
        )  # delivered by hand, then Marshal died before the stamp
        first = self.marshal.sync(T0 + timedelta(minutes=15))
        self.assertEqual(len(first.relays), 1)
        self.assertEqual(first.relays[0]["answeredAt"], "2026-12-10T07:00:00.000Z")

    def test_a_session_typed_answer_is_never_relayed(self) -> None:
        self.save("AT-Query-Q1", question())
        bs.record_answer(self.qdir, "AT-Query-Q1", "a", "", "session", T0)
        self.marshal.sync()
        self.assertEqual(self.marshal.sent, [])
        self.assertEqual(self.store.question("AT-Query-Q1")["answerSource"], "session")

    def test_a_marshal_call_is_never_worded_as_the_owners(self) -> None:
        self.save("AT-Query-Q1", question())
        bs.record_answer(
            self.qdir, "AT-Query-Q1", "a", "undoable, follows your rule", "marshal", T0
        )
        self.marshal.sync(T0 + timedelta(minutes=1))
        message = self.marshal.sent[0]["message"]
        self.assertIn("Marshal's call", message)
        self.assertIn("not", message.split("\n")[0])
        self.assertNotIn("Alex's answer on", message)

    def test_an_invalid_file_stops_the_pass_before_any_write(self) -> None:
        self.save("AT-Query-Q1", question())
        (self.qdir / "AT-Query-Q2.json").write_text(
            json.dumps({"project": "AT"}), encoding="utf-8"
        )
        with self.assertRaises(bs.InvalidFiles):
            self.marshal.sync()
        self.assertEqual(self.store.files, {})


class StampTests(Base):
    def test_receipt_checks_content_and_destination_even_when_time_is_unchanged(self) -> None:
        qid = "AT-Query-Q1"
        original = answered()
        receipt = bs.relay_receipt(qid, original)
        for changed in ({"answerNote": "revised"}, {"session": "[AT] Other session"}):
            with self.subTest(changed=changed):
                self.save(qid, {**original, **changed})
                with self.assertRaisesRegex(bs.BoardError, "changed"):
                    bs.stamp_relayed(self.qdir, [qid], T0, expected={qid: receipt})
                self.assertTrue(bs.is_due(self.load(qid)))

    def stamp_current(self, ids: list[str]) -> list[str]:
        expected = {qid: bs.relay_receipt(qid, self.load(qid)) for qid in ids}
        return bs.stamp_relayed(self.qdir, ids, T0, expected=expected)

    def test_a_relay_receipt_cannot_stamp_a_replacement_answer(self) -> None:
        qid = "AT-Query-Q1"
        self.save(qid, answered())
        plan = bs.plan_pass(self.qdir, bs.Inbox([], []), T0, {})
        bs.record_answer(self.qdir, qid, "b", "new answer", "chat", T0)
        with self.assertRaisesRegex(bs.BoardError, "changed"):
            bs.stamp_relayed(self.qdir, [qid], T0, expected={qid: plan.relays[0]["receipt"]})
        self.assertTrue(bs.is_due(self.load(qid)))

    def test_stamp_uses_the_clock_and_refuses_what_is_not_due(self) -> None:
        self.save("AT-Query-Q1", answered())
        self.save("AT-Query-Q2", question())
        with self.assertRaises(bs.BoardError):
            self.stamp_current(["AT-Query-Q1", "AT-Query-Q2"])
        self.assertNotIn("relayedAt", self.load("AT-Query-Q1"))  # all or none
        self.stamp_current(["AT-Query-Q1"])
        doc = self.load("AT-Query-Q1")
        self.assertEqual(
            (doc["relayedAt"], doc["relayedBy"]), ("2026-12-10T08:00:00Z", "marshal")
        )
        with self.assertRaises(bs.BoardError):
            self.stamp_current(["AT-Query-Q1"])

    def test_a_relay_is_never_stamped_before_the_answer_even_with_a_fast_phone_clock(
        self,
    ) -> None:
        self.save("AT-Query-Q1", answered(answeredAt="2026-12-10T08:00:05Z"))
        self.stamp_current(["AT-Query-Q1"])
        self.assertFalse(bs.is_due(self.load("AT-Query-Q1")))

    def test_the_stamp_keeps_the_fraction_of_a_second_of_the_answer_time(self) -> None:
        # Truncating 08:00:05.123 to 08:00:05 would leave the answer due for ever.
        self.save("AT-Query-Q1", answered(answeredAt="2026-12-10T08:00:05.123Z"))
        self.save("AT-Query-Q2", answered(answeredAt="2026-12-10T07:59:59.500Z"))
        self.stamp_current(["AT-Query-Q1", "AT-Query-Q2"])
        for qid in ("AT-Query-Q1", "AT-Query-Q2"):
            self.assertFalse(bs.is_due(self.load(qid)), qid)

    def test_a_later_answer_makes_a_relayed_question_due_again(self) -> None:
        doc = answered(relayedAt="2026-12-09T21:00:00Z", relayedBy="marshal")
        self.assertFalse(bs.is_due(doc))
        doc["answeredAt"] = "2026-12-10T01:00:00Z"
        self.assertTrue(bs.is_due(doc))


class MigrationTests(Base):
    def test_interrupted_formatting_preserves_the_original_answer(self) -> None:
        qid = "AT-Query-Q1"
        self.write_raw(qid, answered())
        path = self.qdir / f"{qid}.json"
        original = path.read_bytes()
        real = Path.write_text

        def interrupted(target: Path, text: str, *args: Any, **kwargs: Any) -> int:
            real(target, text[: len(text) // 2], *args, **kwargs)
            raise OSError("disk full")

        with mock.patch.object(Path, "write_text", interrupted), self.assertRaises(OSError):
            bs.migrate_format(self.qdir)
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(bs.migrate_format(self.qdir), [qid])
        self.assertEqual(self.load(qid), answered())

    def write_raw(self, qid: str, doc: dict[str, Any], newline: bool = False) -> None:
        text = json.dumps(dict(sorted(doc.items())), indent=1)
        (self.qdir / f"{qid}.json").write_text(
            text + ("\n" if newline else ""), encoding="utf-8"
        )

    def test_format_adds_the_newline_fixes_the_key_order_and_changes_nothing_else(
        self,
    ) -> None:
        self.write_raw("AT-Query-Q1", question())
        self.write_raw("AT-Search-Q56", answered(options=[], rec="a"))
        before = {p.stem: json.loads(p.read_text()) for p in self.qdir.glob("*.json")}
        touched = bs.migrate_format(self.qdir)
        self.assertEqual(touched, ["AT-Query-Q1", "AT-Search-Q56"])
        for p in self.qdir.glob("*.json"):
            text = p.read_text()
            self.assertTrue(text.endswith("}\n"))
            self.assertEqual(text, bs.canonical_text(json.loads(text)))
        after = {p.stem: json.loads(p.read_text()) for p in self.qdir.glob("*.json")}
        self.assertEqual(after["AT-Query-Q1"], before["AT-Query-Q1"])
        self.assertEqual(after["AT-Search-Q56"], dict(before["AT-Search-Q56"], rec=""))
        self.assertEqual(bs.migrate_format(self.qdir), [])  # idempotent


class LockFieldTests(Base):
    def test_an_answered_or_done_question_may_carry_a_lock_time(self) -> None:
        lock = {"lockedAt": "2026-12-17T09:00:00Z"}
        self.assertEqual(bs.validate_doc("AT-Query-Q1", answered(**lock)), [])
        done = answered(status="done", doneNote="landed in #1", **lock)
        self.assertEqual(bs.validate_doc("AT-Query-Q1", done), [])

    def test_an_open_or_withdrawn_question_cannot_be_locked(self) -> None:
        lock = {"lockedAt": "2026-12-17T09:00:00Z"}
        self.assertTrue(bs.validate_doc("AT-Query-Q1", question(**lock)))
        gone = question(status="withdrawn", answerNote="moot", **lock)
        self.assertTrue(bs.validate_doc("AT-Query-Q1", gone))

    def test_a_lock_time_must_be_a_utc_time(self) -> None:
        self.assertTrue(bs.validate_doc("AT-Query-Q1", answered(lockedAt="today")))


class LockTests(Base):
    AT = "2026-12-09T20:00:00Z"  # the answer time of answered()

    def test_no_source_can_replace_a_locked_answer(self) -> None:
        for source in ("chat", "session", "marshal"):
            for given_by in ("board", "marshal"):
                with self.subTest(source=source, given_by=given_by):
                    doc = answered(answerSource=given_by, lockedAt=self.AT)
                    self.save("AT-Query-Q1", doc)
                    with self.assertRaises(bs.BoardError):
                        bs.record_answer(self.qdir, "AT-Query-Q1", "b", "", source, T0)
                    self.assertEqual(self.load("AT-Query-Q1"), doc)

    def test_a_board_lock_reaches_the_file_and_the_board_once(self) -> None:
        self.save("AT-Query-Q1", answered())
        self.page_lock("AT-Query-Q1", "a", self.AT, "2026-12-10T07:00:00Z")
        self.marshal.sync()
        self.converge()
        self.assertEqual(self.load("AT-Query-Q1")["lockedAt"], "2026-12-10T08:00:00Z")
        self.assertEqual(
            self.store.question("AT-Query-Q1")["lockedAt"],
            "2026-12-10T08:00:00Z",
        )

    def test_a_lock_does_not_send_the_answer_to_the_session_again(self) -> None:
        relayed = answered(relayedAt="2026-12-09T21:00:00Z", relayedBy="marshal")
        self.save("AT-Query-Q1", relayed)
        self.page_lock("AT-Query-Q1", "a", self.AT, "2026-12-10T07:00:00Z")
        self.marshal.sync()
        self.assertEqual(self.marshal.sent, [])
        self.assertIn("lockedAt", self.load("AT-Query-Q1"))

    def test_an_unlocked_answer_is_still_sent_to_its_session(self) -> None:
        self.save("AT-Query-Q1", answered())
        self.marshal.sync()
        self.assertEqual([r["id"] for r in self.marshal.sent], ["AT-Query-Q1"])
        self.assertNotIn("lockedAt", self.load("AT-Query-Q1"))

    def test_an_old_answer_without_a_time_can_be_locked(self) -> None:
        old = answered(relayedAt="2026-12-09T21:00:00Z", relayedBy="migration")
        del old["answeredAt"], old["answerSource"]
        self.save("AT-Query-Q1", old)
        self.page_lock("AT-Query-Q1", "a", "", "2026-12-10T07:00:00Z", "")
        self.marshal.sync()
        self.assertIn("lockedAt", self.load("AT-Query-Q1"))

    def test_answer_then_lock_before_one_sync_locks_the_new_answer(self) -> None:
        self.save("AT-Query-Q1", answered(answerSource="marshal"))
        self.page_answer("AT-Query-Q1", "b", "my reason", "2026-12-10T06:00:00Z")
        self.page_lock(
            "AT-Query-Q1", "b", "2026-12-10T06:00:00Z", "2026-12-10T06:01:00Z"
        )
        self.marshal.sync()
        got = self.load("AT-Query-Q1")
        self.assertEqual((got["answer"], got["answerSource"]), ("b", "board"))
        self.assertIn("lockedAt", got)

    def test_his_own_answer_with_no_option_can_be_locked(self) -> None:
        self.save("AT-Query-Q1", question())
        self.page_answer("AT-Query-Q1", "", "neither", "2026-12-10T06:00:00Z")
        self.page_lock(
            "AT-Query-Q1", bs.OWN_ANSWER, "2026-12-10T06:00:00Z", "2026-12-10T06:01:00Z"
        )
        self.marshal.sync()
        self.assertIn("lockedAt", self.load("AT-Query-Q1"))

    def test_a_lock_on_an_answer_he_did_not_see_is_reported_and_not_applied(
        self,
    ) -> None:
        # Marshal replaced its own call after the card Alex locked was drawn.
        self.save(
            "AT-Query-Q1",
            answered(
                answer="b", answerSource="marshal", answeredAt="2026-12-10T05:00:00Z"
            ),
        )
        for at in ("2026-12-10T04:00:00Z", "2026-12-10T06:00:00Z"):
            with self.subTest(locked_at=at):
                self.page_lock("AT-Query-Q1", "a", self.AT, at, "marshal")
                plan = self.marshal.sync()
                self.assertIn(
                    ("lock_stale", "AT-Query-Q1"),
                    [(r["kind"], r["id"]) for r in plan.reports],
                )
                self.assertNotIn("lockedAt", self.load("AT-Query-Q1"))

    def test_his_newer_answer_quietly_outdates_his_older_lock(self) -> None:
        self.save("AT-Query-Q1", answered())
        self.page_lock("AT-Query-Q1", "a", self.AT, "2026-12-10T05:00:00Z")
        self.page_answer("AT-Query-Q1", "b", "", "2026-12-10T06:00:00Z")
        plan = self.marshal.sync()
        self.assertEqual(plan.reports, [])
        self.assertEqual(self.load("AT-Query-Q1")["answer"], "b")
        self.assertNotIn("lockedAt", self.load("AT-Query-Q1"))

    def test_a_later_board_answer_does_not_replace_a_locked_one(self) -> None:
        for given_by in ("board", "marshal"):
            with self.subTest(given_by=given_by):
                doc = answered(
                    answerSource=given_by,
                    relayedAt="2026-12-09T21:00:00Z",
                    relayedBy="marshal",
                    lockedAt="2026-12-10T01:00:00Z",
                )
                self.save("AT-Query-Q1", doc)
                self.page_answer("AT-Query-Q1", "b", "", "2026-12-10T06:00:00Z")
                plan = self.marshal.sync()
                self.assertIn(
                    ("answer_on_locked", "AT-Query-Q1"),
                    [(r["kind"], r["id"]) for r in plan.reports],
                )
                self.assertEqual(self.load("AT-Query-Q1"), doc)
                self.assertEqual(self.marshal.sent, [])

    def test_a_locked_answer_not_yet_sent_is_still_sent(self) -> None:
        self.save("AT-Query-Q1", question())
        self.page_answer("AT-Query-Q1", "b", "", "2026-12-10T06:00:00Z")
        self.page_lock(
            "AT-Query-Q1", "b", "2026-12-10T06:00:00Z", "2026-12-10T06:01:00Z"
        )
        self.marshal.sync()
        self.assertEqual([r["id"] for r in self.marshal.sent], ["AT-Query-Q1"])

    def test_locks_that_fit_no_answer_are_reported(self) -> None:
        self.save("AT-Query-Q1", question())
        self.save("AT-Query-Q2", question(status="withdrawn", answerNote="moot"))
        self.save("AT-Query-Q3", answered())
        self.page_lock("AT-Query-Q1", "a", "", "2026-12-10T07:00:00Z", "")
        self.page_lock("AT-Query-Q2", "", "", "2026-12-10T07:00:00Z")
        self.page_lock("AT-Query-Q3", "a", self.AT, "yesterday")
        self.page_lock("AT-Query-Q9", "a", "", "2026-12-10T07:00:00Z")
        plan = self.marshal.sync()
        self.assertEqual(
            sorted((r["kind"], r["id"]) for r in plan.reports),
            [
                ("bad_lock", "AT-Query-Q3"),
                ("lock_stale", "AT-Query-Q1"),
                ("lock_stale", "AT-Query-Q2"),
                ("lock_without_question", "AT-Query-Q9"),
            ],
        )
        for qid in ("AT-Query-Q1", "AT-Query-Q2", "AT-Query-Q3"):
            self.assertNotIn("lockedAt", self.load(qid))


class ArchiveTests(Base):
    """Reviewed, and nothing more to do: it leaves the list."""

    AT = "2026-12-09T20:00:00Z"  # the answer time of answered()
    SENT = {"relayedAt": "2026-12-09T21:00:00Z", "relayedBy": "marshal"}

    def review(self, minute: int, state: str) -> str:
        """Returns the key the file keeps: when, and which record."""
        at = f"2026-12-10T07:{minute:02}:00.000Z"
        name = self.page_lock("AT-Query-Q1", "a", self.AT, at, state=state)
        return f"{at}~{name.split('~')[1]}"

    def archived(self) -> bool:
        return self.load("AT-Query-Q1").get("review", {}).get("state") == "archived"

    def test_a_review_belongs_to_a_decided_question_without_a_lock(self) -> None:
        key = "2026-12-17T09:00:00.000Z~1a2b3c4d"
        at = {"review": {"state": "archived", "key": key}}
        done = answered(status="done", doneNote="landed")
        for doc in (answered(**at), {**done, **at}):
            self.assertEqual(bs.validate_doc("AT-Query-Q1", doc), [])
        for doc in (
            question(**at),
            question(status="withdrawn", answerNote="moot", **at),
            answered(review="archived"),
            answered(review={"state": "archived"}),
            answered(review={"state": "locked", "key": key}),
            answered(review={"state": "open", "key": "today"}),
            answered(review={"state": "open", "key": key, "by": "Alex"}),
            answered(lockedAt="2026-12-17T09:00:00Z", **at),
        ):
            with self.subTest(doc=doc):
                self.assertTrue(bs.validate_doc("AT-Query-Q1", doc))

    def test_archive_and_undo_reach_the_file_and_the_board(self) -> None:
        doc = answered(**self.SENT)
        self.save("AT-Query-Q1", doc)
        key = self.review(1, "archived")
        self.marshal.sync()
        want = {**doc, "review": {"state": "archived", "key": key}}
        self.assertEqual(self.load("AT-Query-Q1"), want)
        self.assertEqual(self.store.question("AT-Query-Q1"), want)
        self.converge()
        key = self.review(2, "open")
        self.marshal.sync()
        self.assertEqual(
            self.load("AT-Query-Q1"), {**doc, "review": {"state": "open", "key": key}}
        )
        self.assertEqual(self.marshal.sent, [])
        self.converge()

    def test_an_older_review_that_comes_again_changes_nothing(self) -> None:
        # Its mark did not land, or Marshal ran an old inbox twice.
        for first, second in (("archived", "open"), ("open", "archived")):
            with self.subTest(first=first):
                self.store.docs["locks"].clear()
                self.save("AT-Query-Q1", answered(**self.SENT))
                self.review(1, first)
                old = self.store.query_new("locks")
                self.review(2, second)
                self.marshal.sync()
                after = self.load("AT-Query-Q1")
                with mock.patch.object(
                    self.store, "query_new", lambda c: old if c == "locks" else ""
                ):
                    self.marshal.sync()
                self.assertEqual(self.load("AT-Query-Q1"), after)
                self.assertEqual(self.archived(), second == "archived")

    def test_of_two_reviews_of_the_same_moment_the_greater_name_counts(self) -> None:
        # The page picks the same one (test_decision_board_page.py).
        keys = {self.review(1, state): state for state in ("archived", "open")}
        both = self.store.query_new("locks").splitlines(keepends=True)
        for lines in (["".join(both)], both, both[::-1]):  # together, or one per pass
            with self.subTest(passes=len(lines)):
                self.save("AT-Query-Q1", answered(**self.SENT))
                for text in lines:
                    with mock.patch.object(
                        self.store,
                        "query_new",
                        lambda c, t=text: t if c == "locks" else "",
                    ):
                        self.marshal.sync()
                self.assertEqual(self.archived(), keys[max(keys)] == "archived")

    def test_the_last_tap_counts_when_several_come_at_once(self) -> None:
        for states, archived in (
            (("archived", "open"), False),
            (("archived", "open", "archived"), True),
        ):
            with self.subTest(states=states):
                self.store.docs["locks"].clear()
                self.save("AT-Query-Q1", answered(**self.SENT))
                for minute, state in enumerate(states):
                    self.review(minute, state)
                self.marshal.sync()
                self.assertEqual(self.archived(), archived)

    def test_a_lock_is_final_and_takes_an_answer_out_of_the_archive(self) -> None:
        self.save("AT-Query-Q1", answered(**self.SENT))
        self.review(1, "archived")
        self.marshal.sync()
        self.review(2, "")
        self.review(3, "archived")
        self.marshal.sync()
        doc = self.load("AT-Query-Q1")
        self.assertIn("lockedAt", doc)
        self.assertNotIn("review", doc)
        self.converge()

    def test_a_new_answer_is_up_for_review_again(self) -> None:
        for give in ("chat", "board"):
            with self.subTest(give=give):
                review = {
                    "state": "archived",
                    "key": "2026-12-10T01:00:00.000Z~1a2b3c4d",
                }
                self.save("AT-Query-Q1", answered(review=review, **self.SENT))
                if give == "chat":
                    bs.record_answer(self.qdir, "AT-Query-Q1", "b", "", "chat", T0)
                else:
                    self.page_answer("AT-Query-Q1", "b", "", "2026-12-10T07:00:00.000Z")
                self.marshal.sync()
                doc = self.load("AT-Query-Q1")
                self.assertEqual(doc["answer"], "b")
                self.assertNotIn("review", doc)

    def test_an_archive_of_an_answer_he_did_not_see_is_not_applied(self) -> None:
        self.save("AT-Query-Q1", answered(answer="b", answerSource="marshal"))
        self.page_lock(
            "AT-Query-Q1", "a", self.AT, "2026-12-10T07:00:00Z", "marshal", "archived"
        )
        plan = self.marshal.sync()
        self.assertEqual([r["kind"] for r in plan.reports], ["lock_stale"])
        self.assertNotIn("review", self.load("AT-Query-Q1"))

    def test_a_state_that_was_lost_or_changed_in_copying_is_refused(self) -> None:
        self.save("AT-Query-Q1", answered(**self.SENT))
        self.review(1, "archived")
        line = self.store.query_new("locks")
        folder = self.tmp / "copied"
        folder.mkdir()
        (folder / "answers.jsonl").write_text("")
        for bad in (
            line.replace(', "state": "archived"', ""),
            line.replace("archived", "open"),
        ):
            (folder / "locks.jsonl").write_text(bad)
            with self.subTest(bad=bad), self.assertRaises(bs.InvalidFiles):
                bs.read_inbox(folder, {"answers": 0, "locks": 1})

    def test_an_unknown_state_is_reported_and_locks_nothing(self) -> None:
        doc = answered(**self.SENT)
        self.save("AT-Query-Q1", doc)
        self.review(1, "later")
        plan = self.marshal.sync()
        self.assertEqual([r["kind"] for r in plan.reports], ["bad_lock"])
        self.assertEqual(self.load("AT-Query-Q1"), doc)


class WholeFileTests(Base):
    """A question file is written in one step: a pass that stops midway leaves it whole."""

    def test_a_write_cut_off_halfway_leaves_the_question_file_whole(self) -> None:
        self.save("AT-Query-Q1", question())
        self.page_answer("AT-Query-Q1", "b", "ship it", "2026-12-10T07:30:00.000Z")
        real = Path.write_text

        def half(path: Path, text: str, *a: Any, **k: Any) -> int:
            if path.name.startswith("AT-Query-Q1."):
                real(path, text[: len(text) // 2], *a, **k)
                raise KeyboardInterrupt
            return real(path, text, *a, **k)

        with (
            mock.patch.object(Path, "write_text", half),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.marshal.sync()
        self.assertEqual(self.load("AT-Query-Q1"), question())  # whole, and unchanged
        self.marshal.sync(T0 + timedelta(minutes=15))
        self.assertEqual(self.load("AT-Query-Q1")["answer"], "b")
        self.assertEqual(list(self.qdir.glob("*.tmp")), [])
        self.assertEqual(bs.validate_dir(self.qdir), [])


class SettingsTests(Base):
    """Owner, time zone, projects and the board's link come from config/marshal.json."""

    def published(self, name: str) -> Any:
        return json.loads(self.store.files[name])

    def test_the_page_gets_the_owner_time_zone_and_projects_in_order(self) -> None:
        self.save("AT-Query-Q1", question())
        self.marshal.sync()
        self.assertEqual(
            self.published("board.json"),
            {
                "owner": "Alex",
                "timezone": "America/New_York",
                "projects": PROJECTS,
                "lastSessions": ["BC-Roadmap"],
            },
        )
        # A change of settings publishes board.json again, and nothing else.
        self.write_settings({**SETTINGS, "owner_name": "Sam", "board": {}})
        plan = self.marshal.sync()
        self.assertEqual(plan.publish, ["board.json"])
        self.assertEqual(self.published("board.json")["owner"], "Sam")
        self.assertEqual(self.published("board.json")["lastSessions"], [])
        self.converge()

    def test_relays_name_the_owner_and_use_their_time_zone(self) -> None:
        self.write_settings({**SETTINGS, "owner_name": "Sam", "timezone": "Asia/Tokyo"})
        self.save("AT-Query-Q1", question())
        self.page_answer("AT-Query-Q1", "a", "", "2026-12-10T07:30:00.000Z")
        self.marshal.sync()
        message = self.marshal.sent[0]["message"]
        self.assertTrue(message.startswith("Sam's answer on AT-Query-Q1"), message)
        self.assertIn("2026-12-10 16:30 JST", message)
        self.assertNotIn("Alex", message)

    def test_the_project_codes_are_the_settings_codes(self) -> None:
        self.assertTrue(bs.validate_doc("ZZ-Main-Q1", question(project="ZZ")))
        with self.assertRaises(bs.BoardError):
            bs.next_id(self.qdir, "ZZ", "Main")
        self.write_settings(
            {**SETTINGS, "projects": [*PROJECTS, {"code": "ZZ", "name": "Zed"}]}
        )
        self.assertEqual(bs.validate_doc("ZZ-Main-Q1", question(project="ZZ")), [])
        self.assertEqual(bs.next_id(self.qdir, "ZZ", "Main"), "ZZ-Main-Q1")

    def test_publish_json_names_the_board_and_null_before_the_first_publish(
        self,
    ) -> None:
        self.save("AT-Query-Q1", question())
        out = self.tmp / "out"
        for board, artifact in (
            (SETTINGS["board"], SETTINGS["board"]["artifact"]),
            ({"artifact": ""}, None),
            (None, None),
        ):
            with self.subTest(board=board):
                data = {k: v for k, v in SETTINGS.items() if k != "board"}
                self.write_settings(data if board is None else {**data, "board": board})
                plan = bs.plan_pass(self.qdir, bs.Inbox([], []), T0, {})
                bs.write_plan(plan, out, T0)
                sent = json.loads((out / "publish.json").read_text())
                self.assertEqual(sent["artifact"], artifact)
                self.assertEqual(
                    [f["as"] for f in sent["files"]],
                    ["index.html", "page.json", "board.json", "questions.json"],
                )

    def test_missing_or_wrong_settings_stop_every_command_with_the_key(self) -> None:
        self.save("AT-Query-Q1", question())
        inbox = self.tmp / "inbox"
        inbox.mkdir()
        for name in ("answers.jsonl", "locks.jsonl"):
            (inbox / name).write_text("")
        plan = ("plan", "--inbox", str(inbox), "--out", str(self.tmp / "o"))
        plan += ("--count", "answers=0", "locks=0")
        no_owner = {k: v for k, v in SETTINGS.items() if k != "owner_name"}
        for data, says in (
            (None, "no settings file"),
            ("not json", "not valid JSON"),
            (no_owner, "'owner_name'"),
            ({**SETTINGS, "timezone": "Mars/Base"}, "'timezone'"),
            ({**SETTINGS, "projects": []}, "'projects'"),
            ({**SETTINGS, "projects": [{"code": "at", "name": "x"}]}, "'code'"),
            (
                {**SETTINGS, "board": {"last_sessions": "BC-Roadmap"}},
                "board.last_sessions",
            ),
            ({**SETTINGS, "board": []}, "'board'"),
        ):
            for args in (("validate",), plan):
                with self.subTest(says=says, command=args[0]):
                    if data is None:
                        self.settings_file.unlink(missing_ok=True)
                    elif isinstance(data, str):
                        self.settings_file.write_text(data)
                    else:
                        self.write_settings(data)
                    err = StringIO()
                    with redirect_stdout(StringIO()), redirect_stderr(err):
                        code = bs.main(["--questions", str(self.qdir), *args])
                    self.assertEqual(code, 2)
                    self.assertIn(says, err.getvalue())

    def test_the_settings_flag_names_another_file(self) -> None:
        other = self.tmp / "elsewhere.json"
        other.write_text(
            json.dumps({**SETTINGS, "projects": [{"code": "QQ", "name": "Q"}]})
        )
        self.save("AT-Query-Q1", question())
        out = StringIO()
        with redirect_stdout(out), redirect_stderr(StringIO()):
            code = bs.main(
                ["--questions", str(self.qdir), "--settings", str(other), "validate"]
            )
        self.assertEqual(code, 2)  # AT is not a project there
        self.assertIn("not a valid ID", out.getvalue())


class RulesOffTests(Base):
    """The public board ships without the rules feature (DISABLED-IN-PUBLIC: rules feature). The sync
    runs with no rule data anywhere and never asks for any."""

    def test_a_whole_cycle_runs_with_no_rules_folder_or_module(self) -> None:
        self.assertFalse((self.tmp / "rules").exists())
        self.save("AT-Query-Q1", question())
        self.save("BC-Main-Q1", answered(project="BC", session="[BC] Main"))
        self.page_answer("AT-Query-Q1", "b", "ship it", "2026-12-10T07:30:00.000Z")
        self.page_lock(
            "BC-Main-Q1", "a", "2026-12-09T20:00:00Z", "2026-12-10T07:31:00Z"
        )
        with mock.patch.dict(sys.modules, {"rules_update": None}):  # any import fails
            plan = self.marshal.sync()
            self.converge()
        self.assertEqual(plan.reports, [])
        self.assertEqual(
            sorted(r["id"] for r in self.marshal.sent), ["AT-Query-Q1", "BC-Main-Q1"]
        )
        self.assertIn("lockedAt", self.load("BC-Main-Q1"))
        rows = json.loads(self.store.files["questions.json"])
        self.assertFalse(any("proposal" in row or "rule" in row for row in rows))
        self.assertNotIn("rules", bs.summary(plan))
        self.assertFalse(hasattr(plan, "rules"))
        self.assertFalse((self.tmp / "rules").exists())

    def test_rule_fields_in_a_question_file_are_unknown_fields(self) -> None:
        locked = {"lockedAt": "2026-12-10T01:00:00Z"}
        for doc in (
            question(rule={"id": "AT-R001", "predicts": "a"}),
            answered(ruleKey="2026-12-10T07:01:00.000Z~1a2b3c4d", **locked),
            answered(noRuleAt="2026-12-10T07:01:00Z", **locked),
        ):
            with self.subTest(doc=doc):
                errors = bs.validate_doc("AT-Query-Q1", doc)
                self.assertTrue(any("unknown field" in e for e in errors), errors)

    def test_a_stray_decision_on_a_rule_is_reported_taken_and_changes_nothing(
        self,
    ) -> None:
        sent = {"relayedAt": "2026-12-09T21:00:00Z", "relayedBy": "marshal"}
        doc = answered(lockedAt="2026-12-10T01:00:00Z", **sent)
        self.save("AT-Query-Q1", doc)
        data = {"answer": "a", "source": "board", "answeredAt": "2026-12-09T20:00:00Z"}
        for state in ("adopted", "rejected"):
            self.save_record(
                "locks",
                "AT-Query-Q1",
                {**data, "at": "2026-12-10T07:01:00.000Z", "state": state, "rule": "x"},
            )
        plan = self.marshal.sync()
        self.assertEqual([r["kind"] for r in plan.reports], ["bad_lock", "bad_lock"])
        self.assertEqual(self.load("AT-Query-Q1"), doc)
        self.assertEqual(self.store.query_new("locks"), "")

    def test_there_is_no_rule_command(self) -> None:
        self.save("AT-Query-Q1", question())
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as stop:
            bs.main(
                [
                    "--questions",
                    str(self.qdir),
                    "rule",
                    "AT-Query-Q1",
                    "--rule",
                    "AT-R001",
                    "--predicts",
                    "a",
                ]
            )
        self.assertEqual(stop.exception.code, 2)
        self.assertNotIn("rule", self.load("AT-Query-Q1"))


class CommandLineTests(Base):
    def test_stamp_command_and_exit_codes(self) -> None:
        self.save("AT-Query-Q1", answered())
        out = self.tmp / "out"
        bs.write_plan(bs.plan_pass(self.qdir, bs.Inbox([], []), T0, {}), out, T0)
        with mock.patch.object(bs, "utcnow", return_value=T0):
            self.assertEqual(self.run_cli("stamp", "--relays", str(out / "relays.json"), "AT-Query-Q1"), 0)
            self.assertEqual(self.run_cli("stamp", "--relays", str(out / "relays.json"), "AT-Query-Q1"), 1)
            self.assertEqual(
                self.run_cli(
                    "answer", "AT-Query-Q9", "--choice", "a", "--source", "chat"
                ),
                1,
            )
            self.assertEqual(self.run_cli("migrate"), 1)

    def test_a_count_that_is_no_number_is_refused(self) -> None:
        args = (
            "plan",
            "--inbox",
            "x",
            "--out",
            "y",
            "--count",
            "answers=two",
            "locks=0",
        )
        self.assertEqual(self.run_cli(*args), 1)

    def run_cli(self, *args: str) -> int:
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            return bs.main(["--questions", str(self.qdir), *args])

    def test_plan_exits_2_without_an_inbox(self) -> None:
        self.save("AT-Query-Q1", question())
        self.assertEqual(
            self.run_cli(
                "plan",
                "--inbox",
                str(self.tmp / "none"),
                "--out",
                str(self.tmp / "o"),
                "--count",
                "answers=0",
                "locks=0",
            ),
            2,
        )


if __name__ == "__main__":
    unittest.main()
