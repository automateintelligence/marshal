"""Tests for cost_board.py: per-session, per-day usage and estimated cost from Claude Code transcripts.
Fixtures are in fixtures/cost-board/: a fake ~/.claude/projects and a fake workspace (config/marshal.json
with made-up prices, time zone and calibration, and state/). Every run gets a fixed --now, so nothing
depends on the real clock or on real transcripts. The script is run as a command; tests read the two
files it writes.
Run: python3 -I scripts/usage/test_cost_board.py
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

here = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(here, "cost_board.py")
FIX = os.path.join(here, "fixtures", "cost-board")
PROJECTS = os.path.join(FIX, "projects")
STATE = os.path.join(FIX, "state")
SETTINGS = os.path.join(FIX, "config", "marshal.json")
MARSHAL = os.path.join(here, "..", "marshal", "settings.py")
EXAMPLE = os.path.join(here, "..", "..", "config", "marshal.example.json")
RATES = ("input", "output", "cache_write_5m", "cache_write_1h", "cache_read")

# The fixture's time zone is America/New_York. resets_at in the fixture is 1797267600
# = Mon 2026-12-14 12:00 EST = 2026-12-14T17:00:00Z.
NOW = "2026-12-09T20:00:00Z"
S1 = "11111111-1111-4111-8111-111111111111"
S2 = "22222222-2222-4222-8222-222222222222"
S3 = "33333333-3333-4333-8333-333333333333"
SECRET = "sk-FAKE-SECRET-DO-NOT-LEAK-12345"
EM_DASH = chr(0x2014)
DROP = object()  # marks a key to leave out


def read_text(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def write_text(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def fixture_settings():
    return json.loads(read_text(SETTINGS))


def workspace(folder, change=None, text=None, usage=None):
    """A workspace in `folder`: the fixture's state/ and settings. `change` edits the settings;
    `text` replaces the settings file; `usage` replaces state/usage.md."""
    shutil.copytree(STATE, os.path.join(folder, "state"), dirs_exist_ok=True)
    if text is None:
        settings = fixture_settings()
        if change:
            change(settings)
        text = json.dumps(settings)
    write_text(os.path.join(folder, "config", "marshal.json"), text)
    if usage is not None:
        write_text(os.path.join(folder, "state", "usage.md"), usage)
    return folder


def run_board(out_dir, *extra, projects=PROJECTS, root=FIX, now=NOW):
    cmd = [
        sys.executable,
        "-I",
        SCRIPT,
        "--root",
        root,
        "--projects-dir",
        projects,
        "--out-dir",
        out_dir,
        "--now",
        now,
        *extra,
    ]
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


def load(out_dir):
    board = json.loads(read_text(os.path.join(out_dir, "cost-board.json")))
    return board, read_text(os.path.join(out_dir, "cost-board.md"))


def by_key(board):
    return {(r["session_id"], r["date"]): r for r in board["rows"]}


def jsonl(path, records):
    write_text(path, "".join(json.dumps(rec) + "\n" for rec in records))


def assistant(sid, ts, mid, model="claude-test-a", inp=0, out=0):
    return {
        "type": "assistant",
        "timestamp": ts,
        "sessionId": sid,
        "gitBranch": "main",
        "requestId": "req_" + mid,
        "message": {
            "id": mid,
            "role": "assistant",
            "model": model,
            "content": [{"type": "text", "text": "x"}],
            "usage": {
                "input_tokens": inp,
                "output_tokens": out,
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 0,
            },
        },
    }


class FixtureRunTests(unittest.TestCase):
    """One run over the fixture week; each test reads a different part of the result."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.out = cls.tmp.name
        cls.proc = run_board(cls.out)
        cls.board, cls.md = load(cls.out)
        cls.rows = by_key(cls.board)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_run_succeeds(self):
        self.assertEqual(self.proc.returncode, 0, self.proc.stderr)

    def test_totals_per_session_and_day(self):
        self.assertEqual(
            sorted(d for (s, d) in self.rows if s == S1),
            ["2026-12-07", "2026-12-08", "2026-12-09"],
        )
        day = self.rows[(S1, "2026-12-08")]
        self.assertEqual(day["turns"], 3)
        self.assertEqual(day["input_tokens"], 4_000_000)
        self.assertEqual(day["output_tokens"], 200_000)
        self.assertEqual(day["cache_write_tokens"], 750_000)
        self.assertEqual(day["cache_read_tokens"], 10_000_000)
        self.assertEqual(day["cost_usd"], 9.0)
        self.assertEqual(day["models"], ["claude-test-a"])
        self.assertEqual(day["git_branches"], ["main"])
        self.assertEqual(day["project_dir"], "-home-test-programming-alpha")

    def test_days_are_in_the_settings_time_zone_not_utc(self):
        # 04:30Z on Dec 9 is 23:30 EST on Dec 8; 05:30Z on Dec 9 is 00:30 EST on Dec 9.
        self.assertEqual(self.rows[(S1, "2026-12-09")]["input_tokens"], 1_000_000)
        self.assertEqual(self.rows[(S1, "2026-12-09")]["git_branches"], ["feat/x"])
        self.assertNotIn((S1, "2026-12-10"), self.rows)
        self.assertEqual(self.board["window"]["timezone"], "America/New_York")
        self.assertIn("days are in America/New_York", self.md)

    def test_one_reply_written_as_several_lines_counts_once(self):
        # Dec 8 has five assistant lines (two blocks of one reply in the session file, a copy of that
        # reply in a subagent file, and two other replies) but three model responses.
        self.assertEqual(self.rows[(S1, "2026-12-08")]["turns"], 3)

    def test_subagent_usage_rolled_into_parent(self):
        self.assertEqual({s for (s, d) in self.rows}, {S1, S2, S3})
        # The subagent reply (100,000 output tokens) is in the parent's Dec 8 row.
        self.assertEqual(self.rows[(S1, "2026-12-08")]["output_tokens"], 200_000)

    def test_latest_custom_title_wins(self):
        for (sid, _), row in self.rows.items():
            if sid == S1:
                self.assertEqual(row["session_name"], "[AT] BUILD: Atlas work -srv")

    def test_name_falls_back_to_sessions_table_then_short_id(self):
        self.assertEqual(
            self.rows[(S2, "2026-12-08")]["session_name"],
            "[BC] BUILD: Beacon fallback name -srv",
        )
        self.assertEqual(
            self.rows[(S3, "2026-12-10")]["session_name"], "(untitled) 33333333"
        )

    def test_unknown_model_has_null_cost_and_is_listed(self):
        row = self.rows[(S2, "2026-12-08")]
        self.assertIsNone(row["cost_usd"])
        self.assertEqual(row["models"], ["claude-mystery-9", "claude-test-a"])
        self.assertIsNone(row["by_model"]["claude-mystery-9"]["cost_usd"])
        self.assertEqual(row["by_model"]["claude-test-a"]["cost_usd"], 1.0)
        self.assertEqual(self.board["no_price_models"], ["claude-mystery-9"])
        self.assertIn("no price", self.md.lower())
        self.assertIn("claude-mystery-9", self.md)

    def test_window_is_seven_days_before_resets_at(self):
        self.assertEqual(self.board["window"]["start"], "2026-12-07T17:00:00Z")
        self.assertEqual(self.board["window"]["end"], "2026-12-14T17:00:00Z")

    def test_window_start_inclusive_end_exclusive(self):
        # One second before the start and exactly at the end hold 9,000,000 input tokens each.
        self.assertEqual(self.rows[(S1, "2026-12-07")]["input_tokens"], 1_000_000)
        self.assertTrue(all(r["input_tokens"] != 9_000_000 for r in self.board["rows"]))

    def test_malformed_lines_skipped_and_counted(self):
        self.assertEqual(
            self.board["malformed_lines"], 2
        )  # blank lines are not counted
        self.assertEqual(
            self.board["unusable_records"], 1
        )  # an assistant line with no usage block

    def test_jsonl_that_is_not_a_transcript_is_ignored(self):
        total_input = sum(r["input_tokens"] for r in self.board["rows"])
        self.assertEqual(total_input, 10_500_000)

    def test_long_prompt_rate_card_and_default_cache_write_rate(self):
        row = self.rows[(S3, "2026-12-10")]
        # msg 1: prompt 2,000,000 tokens is over the 1,000,000 threshold: 1M*2 + 1M*0.2 = 2.2
        # msg 2: prompt 900,000 tokens: 0.5M*1 + 0.4M*0.1 = 0.54
        # msg 3: prompt exactly 1,000,000 is not over; 1M cache write with no 5m/1h split priced as 5m: 2.0
        self.assertEqual(row["by_model"]["claude-test-long"]["cost_usd"], 4.74)
        self.assertEqual(row["cache_write_tokens"], 1_000_000)
        self.assertEqual(row["cost_usd"], 5.74)

    def test_fast_mode_records_are_counted_as_nonstandard(self):
        self.assertEqual(self.board["nonstandard_records"], 1)

    def test_outputs_note_the_price_source(self):
        self.assertEqual(
            self.board["prices"]["source_url"], "https://example.test/fixture-prices"
        )
        self.assertEqual(self.board["prices"]["date_read"], "2026-01-01")
        self.assertIn("https://example.test/fixture-prices", self.md)

    def test_markdown_summary(self):
        for heading in (
            "## Total by session",
            "## Top 10 session-days",
            "## Total by project",
        ):
            self.assertIn(heading, self.md)
        self.assertIn("[AT] BUILD: Atlas work -srv", self.md)
        self.assertNotIn(EM_DASH, self.md)
        # Sessions and projects are ordered by estimated cost, highest first.
        by_session = self.md.split("## Total by session")[1].split("## ")[0]
        self.assertLess(
            by_session.index("Atlas work"), by_session.index("(untitled) 33333333")
        )
        top = self.md.split("## Top 10 session-days")[1].split("## ")[0]
        first_row = next(
            ln for ln in top.splitlines() if ln.startswith("| ") and "2026-" in ln
        )
        self.assertIn("2026-12-08", first_row)
        self.assertIn("$9.00", first_row)
        # Worktree folders roll up into their project: S1 (11.00) and S2's priced slice (1.00).
        by_project = self.md.split("## Total by project")[1].split("## ")[0]
        self.assertIn("programming-alpha", by_project)
        self.assertIn("$12.00", by_project)
        self.assertNotIn("claude-worktrees", by_project)

    def test_footer_says_headless_runs_are_already_counted(self):
        # Headless `claude -p` runs (Conductor's, for example) write transcripts, so they are in the
        # totals above. A tool's own per-run accounting (run.json) breaks down the same spend and is
        # not added. Codex runs leave no Claude transcript, so they are not in the board at all.
        footer = self.md.split("\n## ")[-1]
        self.assertTrue(footer.startswith("Not added"), footer)
        for word in ("Conductor", "claude -p", "run.json", "Codex"):
            self.assertIn(word, footer)

    def test_plan_cost_is_the_api_cost_times_the_factor_on_every_row_and_slice(self):
        # Fixture factor 0.5: Plan $ is half of the API list price. Unpriced stays null.
        self.assertTrue(self.board["rows"])
        for row in self.board["rows"]:
            for part in [row, *row["by_model"].values()]:
                if part["cost_usd"] is None:
                    self.assertIsNone(part["plan_usd"])
                else:
                    self.assertAlmostEqual(
                        part["plan_usd"], part["cost_usd"] * 0.5, places=6
                    )
        self.assertEqual(self.rows[(S1, "2026-12-08")]["cost_usd"], 9.0)
        self.assertEqual(self.rows[(S1, "2026-12-08")]["plan_usd"], 4.5)
        mixed = self.rows[(S2, "2026-12-08")]
        self.assertIsNone(mixed["plan_usd"])
        self.assertEqual(mixed["by_model"]["claude-test-a"]["plan_usd"], 0.5)
        self.assertIsNone(mixed["by_model"]["claude-mystery-9"]["plan_usd"])

    def test_calibration_block_repeats_the_settings_it_was_read_from(self):
        self.assertEqual(
            self.board["calibration"],
            fixture_settings()["cost_board"]["calibration"],
        )

    def test_markdown_has_plan_dollars_first_and_api_list_dollars_second(self):
        self.assertNotIn("Est. cost", self.md)
        for heading in ("Session", "Date", "Project"):
            lines = [
                ln for ln in self.md.splitlines() if ln.startswith(f"| {heading} ")
            ]
            self.assertTrue(lines, heading)
            for line in lines:
                cells = [c.strip() for c in line.strip("|").split("|")]
                self.assertEqual(cells[-3:], ["Plan $", "API list $", "Share"], line)
        by_session = self.md.split("## Total by session")[1].split("\n## ")[0]
        alpha = next(ln for ln in by_session.splitlines() if "Atlas work" in ln)
        cells = [c.strip() for c in alpha.strip("|").split("|")]
        self.assertEqual(cells[-3:], ["$5.50", "$11.00", "62%"])
        # A session with an unpriced model keeps its star in both columns.
        beta = next(ln for ln in by_session.splitlines() if "Beacon fallback" in ln)
        self.assertEqual(
            [c.strip() for c in beta.strip("|").split("|")][-3:],
            ["$0.50*", "$1.00*", "6%"],
        )

    def test_window_total_gives_plan_and_api_list_dollars(self):
        # API list 17.74 (11.00 + 1.00 + 5.74), Plan 8.87 at factor 0.5.
        total = next(ln for ln in self.md.splitlines() if ln.startswith("Window total"))
        self.assertIn("Plan $8.87", total)
        self.assertIn("API list $17.74", total)

    def test_markdown_says_in_one_line_how_plan_dollars_are_calibrated(self):
        line = next(
            ln for ln in self.md.splitlines() if ln.startswith("Plan $ is calibrated")
        )
        for text in (
            "$25 a week",
            "$100 a month",
            "Mon 2026-12-07 00:00 EST",
            "Wed 2026-12-09 12:00 EST",
            "80%",
            "$40.00",
            "0.5",
            "2026-12-09",
        ):
            self.assertIn(text, line)
        self.assertNotIn(EM_DASH, line)

    def test_plan_dollars_are_named_after_the_owner_in_the_settings(self):
        self.assertIn("scaled to Alex's subscription", self.md)

    def test_row_fields_are_exactly_the_documented_ones(self):
        # Spec section 4. A new field here is a new way for transcript text to reach the output.
        self.assertEqual(
            sorted(self.board["rows"][0]),
            sorted(
                [
                    "date",
                    "session_id",
                    "session_name",
                    "project_dir",
                    "project",
                    "git_branches",
                    "models",
                    "turns",
                    "input_tokens",
                    "output_tokens",
                    "cache_write_tokens",
                    "cache_write_1h_tokens",
                    "cache_read_tokens",
                    "cost_usd",
                    "plan_usd",
                    "by_model",
                ]
            ),
        )
        self.assertEqual(
            sorted(self.board),
            sorted(
                [
                    "generated_at",
                    "window",
                    "prices",
                    "calibration",
                    "files_read",
                    "malformed_lines",
                    "unusable_records",
                    "nonstandard_records",
                    "no_price_models",
                    "rows",
                ]
            ),
        )

    def test_secret_in_messages_never_reaches_the_outputs(self):
        raw = read_text(os.path.join(self.out, "cost-board.json")) + self.md
        self.assertNotIn(SECRET, raw)
        for text in (
            "please do the thing",
            "second block of the same reply",
            "export TOKEN",
        ):
            self.assertNotIn(text, raw)

    def test_same_input_gives_identical_files(self):
        with tempfile.TemporaryDirectory() as again:
            self.assertEqual(run_board(again).returncode, 0)
            for name in ("cost-board.json", "cost-board.md"):
                self.assertEqual(
                    read_text(os.path.join(again, name)),
                    read_text(os.path.join(self.out, name)),
                )


class NoCalibrationTests(unittest.TestCase):
    """Without cost_board.calibration there is no Plan $: the board shows API list prices only."""

    def board_without(self, change):
        with (
            tempfile.TemporaryDirectory() as root,
            tempfile.TemporaryDirectory() as out,
        ):
            workspace(root, change)
            proc = run_board(out, root=root)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            return load(out)

    def test_no_plan_dollars_anywhere(self):
        def absent(settings):
            del settings["cost_board"]["calibration"]

        def null(settings):
            settings["cost_board"]["calibration"] = None

        for change in (absent, null):
            board, md = self.board_without(change)
            self.assertIsNone(board["calibration"])
            for row in board["rows"]:
                for part in [row, *row["by_model"].values()]:
                    self.assertIsNone(part["plan_usd"])
            self.assertIn("--calibrate", md)
            self.assertNotIn("Plan $ is", md)
            headers = [
                ln for ln in md.splitlines() if ln.startswith("| ") and "Turns" in ln
            ]
            self.assertEqual(len(headers), 3)
            for line in headers:
                self.assertNotIn("Plan $", line)
                self.assertTrue(line.endswith("| API list $ | Share |"), line)
            total = next(ln for ln in md.splitlines() if ln.startswith("Window total"))
            self.assertIn("API list $17.74", total)
            alpha = next(ln for ln in md.splitlines() if "Atlas work" in ln)
            self.assertTrue(alpha.endswith("| $11.00 | 62% |"), alpha)


class WindowTests(unittest.TestCase):
    def test_window_rolls_forward_when_the_reset_is_past(self):
        with tempfile.TemporaryDirectory() as out:
            run_board(out, now="2026-12-20T00:00:00Z")
            board, _ = load(out)
            self.assertEqual(board["window"]["start"], "2026-12-14T17:00:00Z")
            self.assertEqual(board["window"]["end"], "2026-12-21T17:00:00Z")
            # The line stamped exactly at the old end now falls inside the window.
            self.assertEqual(
                [(r["date"], r["input_tokens"]) for r in board["rows"]],
                [("2026-12-14", 9_000_000)],
            )

    def test_since_until_are_inclusive_local_dates(self):
        with tempfile.TemporaryDirectory() as out:
            self.assertEqual(
                run_board(
                    out, "--since", "2026-12-09", "--until", "2026-12-09"
                ).returncode,
                0,
            )
            board, _ = load(out)
            self.assertEqual(board["window"]["start"], "2026-12-09T05:00:00Z")
            self.assertEqual(board["window"]["end"], "2026-12-10T05:00:00Z")
            self.assertEqual(
                [(r["session_id"], r["date"]) for r in board["rows"]],
                [(S1, "2026-12-09")],
            )

    def test_another_time_zone_moves_the_day_boundaries(self):
        def tokyo(settings):
            settings["timezone"] = "Asia/Tokyo"

        with (
            tempfile.TemporaryDirectory() as root,
            tempfile.TemporaryDirectory() as out,
        ):
            workspace(root, tokyo)
            self.assertEqual(run_board(out, root=root).returncode, 0)
            board, md = load(out)
            # 18:00Z, 19:00Z on Dec 8 and 04:30Z, 05:30Z on Dec 9 are all Dec 9 in Tokyo.
            self.assertEqual(by_key(board)[(S1, "2026-12-09")]["turns"], 4)
            self.assertEqual(board["window"]["timezone"], "Asia/Tokyo")
            self.assertIn("days are in Asia/Tokyo", md)

    def test_no_reset_line_and_no_dates_is_an_error(self):
        with (
            tempfile.TemporaryDirectory() as root,
            tempfile.TemporaryDirectory() as out,
        ):
            workspace(root, usage="# Usage\n\nState: absent\n")
            proc = run_board(out, root=root)
            self.assertEqual(proc.returncode, 2)
            self.assertIn("resets_at", proc.stderr)
            self.assertIn("--since", proc.stderr)
            self.assertFalse(os.path.exists(os.path.join(out, "cost-board.json")))

    def test_both_dates_work_without_any_usage_reading(self):
        with (
            tempfile.TemporaryDirectory() as root,
            tempfile.TemporaryDirectory() as out,
        ):
            workspace(root)
            os.remove(os.path.join(root, "state", "usage.md"))
            proc = run_board(
                out, "--since", "2026-12-08", "--until", "2026-12-08", root=root
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            board, _ = load(out)
            self.assertIsNone(board["window"]["resets_at_epoch"])
            self.assertEqual(sorted(r["session_id"] for r in board["rows"]), [S1, S2])


class ResetLineTests(unittest.TestCase):
    """state/usage.md has a weekly and a five-hour section; only the weekly reset sets the window."""

    def run_with_usage(self, text):
        with (
            tempfile.TemporaryDirectory() as root,
            tempfile.TemporaryDirectory() as out,
        ):
            workspace(root, usage=text)
            proc = run_board(out, root=root)
            board = load(out)[0] if proc.returncode == 0 else {}
            return proc, board

    WEEKLY_ABSENT = "## Weekly limit (all models)\n\nState: absent\nThe statusline did not report this limit.\n\n"
    WEEKLY_OK = (
        "## Weekly limit (all models)\n\nState: ok\nUsed: 4%\nResets: Mon\n"
        "resets_at (UTC epoch seconds, the truth): 1797267600\n\n"
    )
    FIVE_HOUR_OK = (
        "## Five-hour limit\n\nState: ok\nUsed: 9%\nResets: Wed\n"
        "resets_at (UTC epoch seconds, the truth): 1796900000\n"
    )

    def test_five_hour_reset_is_never_taken_for_the_weekly_one(self):
        proc, _ = self.run_with_usage(
            "# Usage\n\n" + self.WEEKLY_ABSENT + self.FIVE_HOUR_OK
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("resets_at", proc.stderr)

    def test_weekly_reset_is_found_whichever_section_comes_first(self):
        proc, board = self.run_with_usage(
            "# Usage\n\n" + self.FIVE_HOUR_OK + "\n" + self.WEEKLY_OK
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(board["window"]["end"], "2026-12-14T17:00:00Z")


class SanitizingTests(unittest.TestCase):
    def test_title_is_one_clean_table_cell(self):
        sid = "44444444-4444-4444-8444-444444444444"
        with (
            tempfile.TemporaryDirectory() as projects,
            tempfile.TemporaryDirectory() as out,
        ):
            jsonl(
                os.path.join(projects, "-home-x-y", sid + ".jsonl"),
                [
                    {
                        "type": "custom-title",
                        "customTitle": "A | B " + EM_DASH + " C\nsecond line\x07",
                        "sessionId": sid,
                    },
                    assistant(sid, "2026-12-08T18:00:00.000Z", "msg_t", inp=1_000_000),
                ],
            )
            self.assertEqual(run_board(out, projects=projects).returncode, 0)
            board, md = load(out)
            name = board["rows"][0]["session_name"]
            self.assertTrue(name.startswith("A | B"))
            self.assertNotRegex(name, r"[\x00-\x1f]")
            self.assertNotIn(EM_DASH, md)
            section = md.split("## Total by session")[1].split("## ")[0]
            table = [ln for ln in section.splitlines() if ln.startswith("|")]
            self.assertTrue(any(ln.startswith("| A ") for ln in table))
            cells = [len(re.findall(r"(?<!\\)\|", ln)) for ln in table]
            self.assertEqual(len(set(cells)), 1, table)


class ReadingTests(unittest.TestCase):
    """Small transcripts built per test, for cases the shared fixture does not cover."""

    def board_for(self, files, *extra):
        """files: {relative path under a fake projects dir: [records]}. Returns (board, md)."""
        with (
            tempfile.TemporaryDirectory() as projects,
            tempfile.TemporaryDirectory() as out,
        ):
            for rel, records in files.items():
                jsonl(os.path.join(projects, rel), records)
            proc = run_board(out, *extra, projects=projects)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            return load(out)

    def test_streamed_lines_of_one_reply_count_once_with_the_final_usage(self):
        sid = "55555555-5555-4555-8555-555555555555"
        first = assistant(sid, "2026-12-08T18:00:00.000Z", "msg_s", inp=1000, out=1)
        last = assistant(sid, "2026-12-08T18:00:09.000Z", "msg_s", inp=1000, out=500)
        board, _ = self.board_for({"-home-x-y/" + sid + ".jsonl": [first, last]})
        (row,) = board["rows"]
        self.assertEqual(row["turns"], 1)
        self.assertEqual(row["input_tokens"], 1000)
        self.assertEqual(row["output_tokens"], 500)

    def test_subagent_record_without_session_id_belongs_to_the_parent_folder(self):
        sid = "66666666-6666-4666-8666-666666666666"
        sub = assistant(sid, "2026-12-08T18:00:00.000Z", "msg_sub", inp=2000)
        del sub["sessionId"]
        board, _ = self.board_for(
            {
                "-home-x-y/" + sid + ".jsonl": [
                    assistant(sid, "2026-12-08T17:30:00.000Z", "msg_top", inp=1000)
                ],
                "-home-x-y/" + sid + "/subagents/agent-a.jsonl": [sub],
            }
        )
        (row,) = board["rows"]
        self.assertEqual((row["session_id"], row["input_tokens"]), (sid, 3000))

    def test_worktree_folders_roll_up_and_odd_folders_keep_their_name(self):
        a = "77777777-7777-4777-8777-777777777777"
        b = "88888888-8888-4888-8888-888888888888"
        c = "99999999-9999-4999-8999-999999999999"
        d = "abababab-abab-4bab-8bab-abababababab"
        ts = "2026-12-08T18:00:00.000Z"
        board, _ = self.board_for(
            {
                "-home-alex-programming-atlas/" + a + ".jsonl": [
                    assistant(a, ts, "m_a")
                ],
                "-home-alex-programming-atlas--claude-worktrees-wt9/" + b + ".jsonl": [
                    assistant(b, ts, "m_b")
                ],
                "-home-alex--cache-tool-wt/" + c + ".jsonl": [assistant(c, ts, "m_c")],
                "-Users-alex-code-beacon/" + d + ".jsonl": [assistant(d, ts, "m_d")],
            }
        )
        label = {r["session_id"]: r["project"] for r in board["rows"]}
        self.assertEqual(label[a], "programming-atlas")
        self.assertEqual(label[b], "programming-atlas")
        self.assertEqual(label[c], "cache-tool-wt")
        self.assertEqual(label[d], "code-beacon")
        # The raw folder name stays in the row for anyone who needs it.
        dirs = {r["session_id"]: r["project_dir"] for r in board["rows"]}
        self.assertEqual(dirs[b], "-home-alex-programming-atlas--claude-worktrees-wt9")

    def test_a_dated_model_id_uses_the_undated_price_unless_it_has_its_own(self):
        sid = "abcdabcd-abcd-4bcd-8bcd-abcdabcdabcd"
        ts = "2026-12-08T18:00:00.000Z"
        files = {
            f"-home-x-y/{sid}.jsonl": [
                assistant(sid, ts, "m1", "claude-test-a-20260101", inp=1_000_000),
                assistant(sid, ts, "m2", "claude-mystery-9-20260101", inp=1_000_000),
            ]
        }
        board, _ = self.board_for(files)
        by_model = board["rows"][0]["by_model"]
        self.assertEqual(by_model["claude-test-a-20260101"]["cost_usd"], 1.0)
        self.assertIsNone(by_model["claude-mystery-9-20260101"]["cost_usd"])
        self.assertEqual(board["no_price_models"], ["claude-mystery-9-20260101"])

        def dated(settings):
            models = settings["cost_board"]["prices"]["models"]
            models["claude-test-a-20260101"] = dict(models["claude-test-a"], input=7)

        with (
            tempfile.TemporaryDirectory() as root,
            tempfile.TemporaryDirectory() as projects,
            tempfile.TemporaryDirectory() as out,
        ):
            workspace(root, dated)
            for rel, records in files.items():
                jsonl(os.path.join(projects, rel), records)
            self.assertEqual(run_board(out, root=root, projects=projects).returncode, 0)
            row = load(out)[0]["rows"][0]
            self.assertEqual(row["by_model"]["claude-test-a-20260101"]["cost_usd"], 7.0)

    def test_notes_among_the_prices_are_not_models(self):
        def note(settings):
            settings["cost_board"]["prices"]["models"]["_about"] = "checked today"

        with (
            tempfile.TemporaryDirectory() as root,
            tempfile.TemporaryDirectory() as out,
        ):
            workspace(root, note)
            proc = run_board(out, root=root)
            self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_day_of_the_clock_change_is_25_hours_long(self):
        # US clocks went back on 2026-11-01: midnight to midnight is 04:00Z to 05:00Z next day.
        sid = "acacacac-acac-4cac-8cac-acacacacacac"
        stamps = {
            "2026-11-01T03:59:00.000Z": "before",  # 23:59 EDT on Oct 31
            "2026-11-01T04:00:00.000Z": "first",  # 00:00 EDT on Nov 1
            "2026-11-02T04:59:00.000Z": "last",  # 23:59 EST on Nov 1
            "2026-11-02T05:00:00.000Z": "after",  # 00:00 EST on Nov 2
        }
        records = [
            assistant(sid, ts, "m_" + name, inp=1000) for ts, name in stamps.items()
        ]
        board, _ = self.board_for(
            {"-home-x-y/" + sid + ".jsonl": records},
            "--since",
            "2026-11-01",
            "--until",
            "2026-11-01",
        )
        self.assertEqual(board["window"]["start"], "2026-11-01T04:00:00Z")
        self.assertEqual(board["window"]["end"], "2026-11-02T05:00:00Z")
        self.assertEqual(
            [(r["date"], r["turns"]) for r in board["rows"]], [("2026-11-01", 2)]
        )

    def test_only_the_top_30_sessions_get_a_row_and_the_rest_are_summed(self):
        files = {}
        for i in range(
            1, 33
        ):  # session i spent exactly i dollars at 1 dollar per million
            sid = f"{i:08d}-0000-4000-8000-000000000000"
            files[f"-home-x-y/{sid}.jsonl"] = [
                assistant(sid, "2026-12-08T18:00:00.000Z", f"m{i}", inp=i * 1_000_000)
            ]
        board, md = self.board_for(files)
        self.assertEqual(len(board["rows"]), 32)
        section = md.split("## Total by session")[1].split("\n## ")[0]
        rows = [ln for ln in section.splitlines() if ln.startswith("| ")][1:]
        self.assertEqual(
            len(rows), 31
        )  # header is skipped above; 30 sessions + one summed line
        self.assertIn("$32.00", rows[0])
        self.assertIn("(untitled) 00000032", rows[0])
        self.assertTrue(rows[-1].startswith("| 2 other sessions "), rows[-1])
        self.assertIn("$3.00", rows[-1])  # sessions 1 and 2: the two cheapest

    def test_session_with_only_an_unpriced_model_says_no_price(self):
        sid = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
        board, md = self.board_for(
            {
                f"-home-x-y/{sid}.jsonl": [
                    assistant(
                        sid, "2026-12-08T18:00:00.000Z", "m1", "claude-mystery-9", 1000
                    )
                ]
            }
        )
        self.assertIsNone(board["rows"][0]["cost_usd"])
        line = next(ln for ln in md.splitlines() if "(untitled) bbbbbbbb" in ln)
        self.assertIn("no price", line)
        self.assertNotIn("$0.00", line)

    def test_lines_without_a_message_id_use_the_line_id_and_else_count_each(self):
        sid = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"

        def bare(ts, uuid=None):
            rec = assistant(sid, ts, "x", inp=1000)
            del rec["message"]["id"], rec["requestId"]
            if uuid:
                rec["uuid"] = uuid
            return rec

        records = [
            bare("2026-12-08T18:00:00.000Z", "u1"),
            bare("2026-12-08T18:00:00.000Z", "u1"),  # same line written twice
            bare("2026-12-08T18:01:00.000Z"),
            bare("2026-12-08T18:02:00.000Z"),
        ]
        board, _ = self.board_for({f"-home-x-y/{sid}.jsonl": records})
        self.assertEqual(board["rows"][0]["turns"], 3)

    def test_time_zones_in_timestamps_are_honoured(self):
        sid = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
        records = [
            # 2026-12-09 01:30 EST written with its offset: 06:30Z, so Dec 9 in New York.
            assistant(sid, "2026-12-09T01:30:00.000-05:00", "m1", inp=1000),
            # No zone at all: read as UTC (Dec 8 22:00 EST).
            assistant(sid, "2026-12-09T03:00:00", "m2", inp=1000),
        ]
        board, _ = self.board_for({f"-home-x-y/{sid}.jsonl": records})
        self.assertEqual(
            [(r["date"], r["turns"]) for r in board["rows"]],
            [("2026-12-08", 1), ("2026-12-09", 1)],
        )

    def test_garbage_token_counts_and_unusable_lines_do_not_break_the_run(self):
        sid = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"
        odd = assistant(sid, "2026-12-08T18:00:00.000Z", "m1", inp=1000)
        odd["message"]["usage"]["output_tokens"] = "lots"
        odd["message"]["usage"]["cache_read_input_tokens"] = -5
        no_model = assistant(sid, "2026-12-08T18:01:00.000Z", "m2", inp=1000)
        del no_model["message"]["model"]
        no_time = assistant(sid, "2026-12-08T18:02:00.000Z", "m3", inp=1000)
        no_time["timestamp"] = "yesterday"
        board, _ = self.board_for({f"-home-x-y/{sid}.jsonl": [odd, no_model, no_time]})
        (row,) = board["rows"]
        self.assertEqual(
            (row["turns"], row["input_tokens"], row["output_tokens"]), (1, 1000, 0)
        )
        self.assertEqual(row["cache_read_tokens"], 0)
        self.assertEqual(board["unusable_records"], 2)

    def test_since_alone_keeps_the_end_of_the_usage_week(self):
        board, _ = self.board_for({}, "--since", "2026-12-08")
        self.assertEqual(board["window"]["start"], "2026-12-08T05:00:00Z")
        self.assertEqual(board["window"]["end"], "2026-12-14T17:00:00Z")

    def test_until_alone_keeps_the_start_of_the_usage_week(self):
        board, _ = self.board_for({}, "--until", "2026-12-09")
        self.assertEqual(board["window"]["start"], "2026-12-07T17:00:00Z")
        self.assertEqual(board["window"]["end"], "2026-12-10T05:00:00Z")


class CommandLineTests(unittest.TestCase):
    def test_since_after_until_is_an_error_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as out:
            proc = run_board(out, "--since", "2026-12-09", "--until", "2026-12-08")
            self.assertEqual(proc.returncode, 2)
            self.assertIn("--since", proc.stderr)
            self.assertFalse(os.path.exists(os.path.join(out, "cost-board.json")))

    def test_bad_now_is_an_error(self):
        with tempfile.TemporaryDirectory() as out:
            proc = run_board(out, now="not a time")
            self.assertEqual(proc.returncode, 2)
            self.assertIn("--now", proc.stderr)

    def test_bad_date_is_an_error(self):
        with tempfile.TemporaryDirectory() as out:
            proc = run_board(out, "--since", "12/09/2026", "--until", "2026-12-09")
            self.assertEqual(proc.returncode, 2)
            self.assertNotIn("Traceback", proc.stderr)

    def test_without_flags_it_uses_the_workspace_it_is_installed_in(self):
        with (
            tempfile.TemporaryDirectory() as root,
            tempfile.TemporaryDirectory() as home,
        ):
            workspace(root)
            for source, rel in (
                (SCRIPT, "scripts/usage/cost_board.py"),
                (MARSHAL, "scripts/marshal/settings.py"),
            ):
                write_text(os.path.join(root, rel), read_text(source))
            shutil.copytree(PROJECTS, os.path.join(home, ".claude", "projects"))
            proc = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    os.path.join(root, "scripts/usage/cost_board.py"),
                    "--now",
                    NOW,
                ],
                capture_output=True,
                text=True,
                check=False,
                env={**os.environ, "HOME": home},
                cwd=home,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            board, _ = load(os.path.join(root, "state"))
            self.assertEqual({r["session_id"] for r in board["rows"]}, {S1, S2, S3})


class SettingsErrorTests(unittest.TestCase):
    """Missing or damaged settings are a clear exit 2, never a traceback or a half-made board."""

    def refused(self, change=None, text=None):
        with (
            tempfile.TemporaryDirectory() as root,
            tempfile.TemporaryDirectory() as out,
        ):
            workspace(root, change, text=text)
            proc = run_board(out, root=root)
            self.assertEqual(proc.returncode, 2, proc.stderr)
            self.assertNotIn("Traceback", proc.stderr)
            self.assertIn("marshal.json", proc.stderr)
            self.assertEqual(os.listdir(out), [])
            return proc.stderr

    def test_missing_file(self):
        with (
            tempfile.TemporaryDirectory() as root,
            tempfile.TemporaryDirectory() as out,
        ):
            proc = run_board(out, root=root)
            self.assertEqual(proc.returncode, 2)
            self.assertIn("config/marshal.json", proc.stderr)
            self.assertIn("marshal.example.json", proc.stderr)
            self.assertNotIn("Traceback", proc.stderr)

    def test_directory_instead_of_a_file(self):
        with (
            tempfile.TemporaryDirectory() as root,
            tempfile.TemporaryDirectory() as out,
        ):
            os.makedirs(os.path.join(root, "config", "marshal.json"))
            proc = run_board(out, root=root)
            self.assertEqual(proc.returncode, 2)
            self.assertNotIn("Traceback", proc.stderr)

    def test_not_json_or_not_an_object(self):
        for text in ("", "{not json", "timezone: UTC\n", "[1, 2]", "null", '"x"'):
            self.refused(text=text)

    def test_each_missing_key_is_named(self):
        for key in ("owner_name", "timezone", "projects", "cost_board"):

            def drop(settings, key=key):
                del settings[key]

            self.assertIn(f"missing key '{key}'", self.refused(drop))
        for key in ("prices", "models"):

            def drop_price(settings, key=key):
                section = settings["cost_board"]
                del (section if key == "prices" else section["prices"])[key]

            self.assertIn("cost_board.prices", self.refused(drop_price))

    def test_shared_settings_checks_stop_the_board_too(self):
        # scripts/marshal/settings.py checks the shared keys itself and raises its own SettingsError.
        for bad in ([], [{"code": "at", "name": "Atlas"}], [{"code": "AT"}]):

            def projects(settings, bad=bad):
                settings["projects"] = bad

            self.assertIn("'projects'", self.refused(projects))

    def test_time_zone_must_be_a_real_one(self):
        for bad in ("Mars/Olympus", "", "../etc/passwd", "{{TIMEZONE}}", 5, None):

            def zone(settings, bad=bad):
                settings["timezone"] = bad

            self.assertIn("'timezone'", self.refused(zone))

    def test_a_broken_price_is_named(self):
        for bad in (
            "free",
            {"input": 1},
            {**{key: 1 for key in RATES}, "output": "1"},
            {**{key: 1 for key in RATES}, "input": -1},
            {**{key: 1 for key in RATES}, "long_prompt": "no"},
            {**{key: 1 for key in RATES}, "long_prompt": {key: 1 for key in RATES}},
            {
                **{key: 1 for key in RATES},
                "long_prompt": {"threshold_tokens": 5, "input": 1},
            },
        ):

            def price(settings, bad=bad):
                settings["cost_board"]["prices"]["models"]["claude-x"] = bad

            self.assertIn("claude-x", self.refused(price))


class CalibrationSettingTests(unittest.TestCase):
    """A damaged calibration is refused: it never turns into a silent factor of 1."""

    def refused(self, value):
        def calibration(settings):
            settings["cost_board"]["calibration"] = value

        with (
            tempfile.TemporaryDirectory() as root,
            tempfile.TemporaryDirectory() as out,
        ):
            workspace(root, calibration)
            proc = run_board(out, root=root)
            self.assertEqual(proc.returncode, 2, value)
            self.assertIn("calibration", proc.stderr, value)
            self.assertIn("--calibrate", proc.stderr, value)
            self.assertNotIn("Traceback", proc.stderr, value)
            self.assertEqual(os.listdir(out), [], value)
            return proc.stderr

    def with_change(self, **change):
        data = dict(fixture_settings()["cost_board"]["calibration"], **change)
        return {k: v for k, v in data.items() if v is not DROP}

    def test_not_an_object(self):
        for value in ([1, 2], 0.5, "factor", True):
            self.refused(value)

    def test_every_key_is_required(self):
        for key in fixture_settings()["cost_board"]["calibration"]:
            self.assertIn(key, self.refused(self.with_change(**{key: DROP})))

    def test_factor_must_be_a_positive_finite_number(self):
        for bad in (0, -0.5, "0.5", True, None, [0.5], float("inf"), float("nan")):
            self.refused(self.with_change(factor=bad))

    def test_other_numbers_must_be_positive_and_the_percent_at_most_100(self):
        for key, bad in (
            ("weekly_usd", 0),
            ("monthly_usd", -100),
            ("api_total_usd", 0),
            ("reading_percent", 0),
            ("reading_percent", 100.5),
            ("weekly_usd", "25"),
        ):
            self.assertIn(key, self.refused(self.with_change(**{key: bad})))

    def test_window_and_date_must_be_real_times(self):
        for key, bad in (
            ("window_start", "yesterday"),
            # Valid ISO times, but not the "...Z" form the settings are written in and the board prints.
            ("window_start", "2026-12-07T05:00:00+00:00"),
            ("window_end", "2026-12-09T17:00:00"),
            ("window_end", 20261209),
            ("computed_on", "12/09/2026"),
            ("computed_on", 3),
        ):
            self.assertIn(key, self.refused(self.with_change(**{key: bad})))
        self.refused(
            self.with_change(
                window_start="2026-12-09T17:00:00Z", window_end="2026-12-07T05:00:00Z"
            )
        )

    def test_keys_the_board_does_not_document_are_not_copied_into_its_outputs(self):
        def extra(settings):
            settings["cost_board"]["calibration"]["note"] = SECRET

        with (
            tempfile.TemporaryDirectory() as root,
            tempfile.TemporaryDirectory() as out,
        ):
            workspace(root, extra)
            self.assertEqual(run_board(out, root=root).returncode, 0)
            board, md = load(out)
            self.assertEqual(
                sorted(board["calibration"]),
                sorted(fixture_settings()["cost_board"]["calibration"]),
            )
            self.assertNotIn(SECRET, json.dumps(board) + md)


class RecomputeTests(unittest.TestCase):
    """--calibrate START END PERCENT: API list total of the window, scaled so a full week is a quarter
    of the monthly price, written into the settings."""

    SID = "12121212-1212-4121-8121-121212121212"
    WINDOW = ("2026-12-07T00:00:00Z", "2026-12-09T12:00:00Z", "72")

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.addCleanup(self._tmp.cleanup)
        self.projects = os.path.join(self.tmp, "projects")
        self.root = os.path.join(self.tmp, "ws")
        self.settings = os.path.join(self.root, "config", "marshal.json")
        workspace(self.root)
        # 1 dollar per million input tokens in the fixture prices. Only the middle two are in the
        # window (start inclusive, end exclusive), together 3M + 6M = 9 dollars.
        stamps = [
            ("2026-12-06T23:59:59Z", 5_000_000),
            ("2026-12-07T06:00:00Z", 3_000_000),
            ("2026-12-09T11:59:59Z", 6_000_000),
            ("2026-12-09T12:00:00Z", 7_000_000),
        ]
        records = [
            assistant(self.SID, ts, f"m{i}", inp=tokens)
            for i, (ts, tokens) in enumerate(stamps)
        ]
        # The secret sits in message text, which the calibration must never copy.
        records[1]["message"]["content"][0]["text"] = SECRET
        jsonl(os.path.join(self.projects, "-home-x-y", self.SID + ".jsonl"), records)

    def calibrate(self, *args, window=WINDOW, now=NOW):
        cmd = [
            sys.executable,
            "-I",
            SCRIPT,
            "--root",
            self.root,
            "--projects-dir",
            self.projects,
            "--now",
            now,
            "--calibrate",
            *window,
            *args,
        ]
        return subprocess.run(cmd, capture_output=True, text=True, check=False)

    def stored(self):
        return json.loads(read_text(self.settings))["cost_board"]["calibration"]

    def test_writes_the_documented_factor_for_the_window(self):
        proc = self.calibrate()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        # 9 dollars used 72 percent of the week, so a full week is 12.50 and $25 / 12.50 = 2.
        # The monthly price (100) is the one already stored.
        self.assertEqual(
            self.stored(),
            {
                "monthly_usd": 100,
                "weekly_usd": 25,
                "window_start": "2026-12-07T00:00:00Z",
                "window_end": "2026-12-09T12:00:00Z",
                "reading_percent": 72,
                "api_total_usd": 9,
                "factor": 2,
                "computed_on": "2026-12-09",
            },
        )
        self.assertNotIn(SECRET, proc.stdout + proc.stderr + read_text(self.settings))
        self.assertIn("$9.00", proc.stdout)
        self.assertIn("factor 2", proc.stdout)

    def test_every_other_setting_and_the_file_mode_are_kept(self):
        def extra(settings):
            settings["owner_name"] = "Zoë"
            settings["another_tool"] = {"keep": [1, 2.5, "three"]}

        workspace(self.root, extra)
        os.chmod(self.settings, 0o640)
        before = json.loads(read_text(self.settings))
        self.assertEqual(self.calibrate().returncode, 0)
        after = json.loads(read_text(self.settings))
        del before["cost_board"]["calibration"], after["cost_board"]["calibration"]
        self.assertEqual(after, before)
        self.assertIn("Zoë", read_text(self.settings))
        self.assertEqual(os.stat(self.settings).st_mode & 0o777, 0o640)
        self.assertEqual(os.listdir(os.path.dirname(self.settings)), ["marshal.json"])

    def test_the_settings_it_writes_are_the_ones_the_board_reads(self):
        self.assertEqual(self.calibrate().returncode, 0)
        out = os.path.join(self.tmp, "out")
        proc = run_board(
            out,
            "--since",
            "2026-12-06",
            "--until",
            "2026-12-09",
            projects=self.projects,
            root=self.root,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        board, _ = load(out)
        self.assertEqual(board["calibration"]["factor"], 2)
        self.assertEqual(
            [(r["date"], r["cost_usd"], r["plan_usd"]) for r in board["rows"]],
            [
                ("2026-12-06", 5.0, 10.0),
                ("2026-12-07", 3.0, 6.0),
                ("2026-12-09", 13.0, 26.0),
            ],
        )

    def test_the_first_calibration_needs_the_monthly_price(self):
        def none(settings):
            del settings["cost_board"]["calibration"]

        workspace(self.root, none)
        before = read_text(self.settings)
        proc = self.calibrate()
        self.assertEqual(proc.returncode, 2)
        self.assertIn("--monthly-usd", proc.stderr)
        self.assertEqual(read_text(self.settings), before)
        self.assertEqual(self.calibrate("--monthly-usd", "100").returncode, 0)
        self.assertEqual(self.stored()["factor"], 2)

    def test_a_damaged_calibration_can_be_recomputed(self):
        def damaged(settings):
            settings["cost_board"]["calibration"] = "broken"

        workspace(self.root, damaged)
        self.assertEqual(self.calibrate("--monthly-usd", "100").returncode, 0)
        self.assertEqual(self.stored()["factor"], 2)

    def test_other_price_and_computed_date_in_the_settings_time_zone(self):
        # 04:30Z on Dec 10 is still Dec 9 in New York; $400 a month is $100 a week: factor 8.
        proc = self.calibrate("--monthly-usd", "400", now="2026-12-10T04:30:00Z")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        cal = self.stored()
        self.assertEqual(
            (cal["monthly_usd"], cal["weekly_usd"], cal["factor"], cal["computed_on"]),
            (400, 100, 8, "2026-12-09"),
        )

    def test_factor_is_rounded_to_ten_places(self):
        # 9 dollars at 70 percent: full week 12.857142..., 25 / that = 1.9444444444...
        proc = self.calibrate(window=(*self.WINDOW[:2], "70"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.stored()["factor"], 1.9444444444)

    def refused(self, window=WINDOW, *args):
        before = read_text(self.settings)
        proc = self.calibrate(*args, window=window)
        self.assertEqual(proc.returncode, 2, window)
        self.assertNotIn("Traceback", proc.stderr, window)
        self.assertEqual(read_text(self.settings), before, window)
        return proc

    def test_bad_percent_or_times_are_refused(self):
        start, end, _ = self.WINDOW
        for window in (
            (start, end, "0"),
            (start, end, "100.5"),
            (start, end, "-3"),
            (start, end, "lots"),
            (start, end, "nan"),
            ("yesterday", end, "72"),
            (start, "tomorrow", "72"),
            (end, start, "72"),
            (start, start, "72"),
        ):
            self.refused(window)

    def test_bad_plan_price_is_refused(self):
        for price in ("0", "-200", "free"):
            self.refused(self.WINDOW, "--monthly-usd", price)

    def test_window_with_no_usage_is_refused(self):
        proc = self.refused(("2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z", "72"))
        self.assertIn("no usage", proc.stderr)

    def test_window_with_an_unpriced_model_is_refused(self):
        # The total would leave that model out and the factor would come out too high.
        sid = "34343434-3434-4343-8343-343434343434"
        jsonl(
            os.path.join(self.projects, "-home-x-y", sid + ".jsonl"),
            [assistant(sid, "2026-12-08T10:00:00Z", "mx", "claude-mystery-9", 1000)],
        )
        self.assertIn("claude-mystery-9", self.refused().stderr)

    def test_broken_settings_are_refused(self):
        write_text(self.settings, "{")
        self.refused()

    def test_missing_values_are_a_usage_error(self):
        cmd = [sys.executable, "-I", SCRIPT, "--calibrate", "2026-12-07T05:00:00Z"]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("--calibrate", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)


class ExampleSettingsTests(unittest.TestCase):
    """config/marshal.example.json: list prices with their source, and no Plan $ figure of anyone's."""

    @classmethod
    def setUpClass(cls):
        cls.example = json.loads(read_text(EXAMPLE))

    def test_prices_name_their_source_and_date_and_have_every_rate(self):
        prices = self.example["cost_board"]["prices"]
        self.assertTrue(prices["source_url"].startswith("https://"))
        self.assertRegex(prices["date_read"], r"^\d{4}-\d{2}-\d{2}$")
        self.assertTrue(prices["models"])
        for model, rates in prices["models"].items():
            for key in RATES:
                self.assertIsInstance(rates[key], (int, float), model + " " + key)
                self.assertGreater(rates[key], 0, model + " " + key)
            if "long_prompt" in rates:
                self.assertGreater(rates["long_prompt"]["threshold_tokens"], 0)
                for key in RATES:
                    self.assertGreater(
                        rates["long_prompt"][key], rates[key], model + " long " + key
                    )

    def test_it_ships_no_calibration_only_a_labelled_example_that_adds_up(self):
        section = self.example["cost_board"]
        self.assertNotIn("calibration", section)
        sample = section["_calibration_example"]
        self.assertTrue(sample["_about"].startswith("EXAMPLE ONLY"))
        self.assertEqual(sample["weekly_usd"], sample["monthly_usd"] / 4)
        self.assertAlmostEqual(
            sample["factor"],
            sample["weekly_usd"]
            * (sample["reading_percent"] / 100)
            / sample["api_total_usd"],
        )

    def test_the_board_runs_with_the_example_as_it_is(self):
        with (
            tempfile.TemporaryDirectory() as root,
            tempfile.TemporaryDirectory() as out,
        ):
            workspace(root, text=read_text(EXAMPLE))
            proc = run_board(out, root=root)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            board, _ = load(out)
            self.assertIsNone(board["calibration"])


if __name__ == "__main__":
    unittest.main()
