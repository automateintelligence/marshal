"""Tests for remind.py, the cron reminder to the live Marshal session.
No real claude, sessions or /proc: fixture folders, a made-up workspace settings file and a fake
claude that records its call.
Run: python3 -I scripts/marshal/test_remind.py   (pytest collects it too)
"""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import remind

HERE = Path(__file__).resolve().parent
REMIND = HERE / "remind.py"
MARSHAL = "[MSL] OPS: Marshal 3 -srv"
SETTINGS = {
    "owner_name": "Alex",
    "timezone": "Europe/Berlin",
    "projects": [{"code": "AT", "name": "Atlas"}, {"code": "MSL", "name": "Marshal"}],
}

FAKE_CLAUDE = """#!/usr/bin/env python3
import json, os, sys, time
d = os.environ["FAKE_CLAUDE_DIR"]
with open(os.path.join(d, "calls.jsonl"), "a") as fh:
    fh.write(json.dumps({"argv": sys.argv[1:], "cwd": os.getcwd()}) + "\\n")
time.sleep(float(os.environ.get("FAKE_CLAUDE_SLEEP", "0")))
print(os.environ.get("FAKE_CLAUDE_OUT", json.dumps({"result": "DELIVERED", "is_error": False})))
sys.exit(int(os.environ.get("FAKE_CLAUDE_RC", "0")))
"""


class RemindTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.sessions = self.tmp / "sessions"
        self.proc = self.tmp / "proc"
        self.fake_dir = self.tmp / "fake"
        for d in (self.sessions, self.proc, self.fake_dir):
            d.mkdir()
        self.claude = self.tmp / "claude"
        self.claude.write_text(FAKE_CLAUDE, encoding="utf-8")
        self.claude.chmod(0o755)
        self.log = self.tmp / "cache" / "remind.log"
        self.lock = self.tmp / "cache" / "remind.lock"
        self.env = dict(
            os.environ,
            HOME=str(self.tmp),
            MARSHAL_REMIND_CLAUDE=str(self.claude),
            MARSHAL_REMIND_SESSIONS=str(self.sessions),
            MARSHAL_REMIND_PROC=str(self.proc),
            MARSHAL_REMIND_LOG=str(self.log),
            MARSHAL_REMIND_LOCK=str(self.lock),
            FAKE_CLAUDE_DIR=str(self.fake_dir),
        )
        self.lock.parent.mkdir(parents=True, exist_ok=True)
        self.workspace = self.tmp / "workspace"
        self.write_settings(SETTINGS)
        self.env["MARSHAL_REMIND_ROOT"] = str(self.workspace)

    def write_settings(self, data: object) -> None:
        path = self.workspace / "config" / "marshal.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")

    def session(self, pid: int, name: str, alive: bool = True, **extra: object) -> None:
        entry = {
            "pid": pid,
            "sessionId": f"s{pid}",
            "name": name,
            "kind": "interactive",
            "procStart": "999",
            **extra,
        }
        (self.sessions / f"{pid}.json").write_text(json.dumps(entry), encoding="utf-8")
        if alive:
            (self.proc / str(pid)).mkdir()
            (self.proc / str(pid) / "stat").write_text(
                f"{pid} (claude) S " + " ".join(["0"] * 18) + " 999 0 0\n",
                encoding="utf-8",
            )

    def run_remind(self, **extra: str) -> int:
        """One cron fire, in this process (the fake claude is still a real child process)."""
        return remind.run(dict(self.env, **extra))

    def test_the_script_runs_under_python_dash_i_as_cron_starts_it(self) -> None:
        self.session(4001, MARSHAL)
        done = subprocess.run(
            [sys.executable, "-I", str(REMIND)],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(len(self.calls()), 1)
        self.assertIn("remind-sent", self.log_text())

    def calls(self) -> list[dict[str, object]]:
        path = self.fake_dir / "calls.jsonl"
        return (
            [json.loads(line) for line in path.read_text().splitlines()]
            if path.exists()
            else []
        )

    def log_text(self) -> str:
        return self.log.read_text() if self.log.exists() else ""

    def test_a_live_marshal_gets_one_message_from_a_small_headless_run(self) -> None:
        self.session(4001, MARSHAL)
        self.assertEqual(self.run_remind(), 0)
        calls = self.calls()
        self.assertEqual(len(calls), 1)
        argv = calls[0]["argv"]
        assert isinstance(argv, list)
        prompt = argv[argv.index("-p") + 1]
        self.assertIn(json.dumps(MARSHAL), prompt)
        self.assertIn("Decision Board sync", prompt)
        # Only the two messaging tools, the small model, no settings, no MCP servers.
        self.assertEqual(argv[argv.index("--tools") + 1], "SendMessage,ListAgents")
        self.assertEqual(
            argv[argv.index("--allowedTools") + 1], "SendMessage,ListAgents"
        )
        self.assertEqual(argv[argv.index("--model") + 1], "haiku")
        self.assertEqual(argv[argv.index("--setting-sources") + 1], "")
        self.assertIn("--strict-mcp-config", argv)
        self.assertIn("remind-sent", self.log_text())
        self.assertIn(MARSHAL, self.log_text())

    def test_no_live_marshal_means_no_model_call(self) -> None:
        self.session(4001, MARSHAL, alive=False)  # process gone
        self.session(4002, "[AT] Query pipeline 3 -srv")  # not Marshal
        self.session(4003, MARSHAL, kind="subagent")
        self.assertEqual(self.run_remind(), 0)
        self.assertEqual(self.calls(), [])
        self.assertIn("remind-skipped reason=no-live-marshal", self.log_text())

    def test_a_reused_pid_does_not_count_as_marshal(self) -> None:
        self.session(
            4001, MARSHAL, procStart="123"
        )  # /proc says the process started at 999
        self.assertEqual(self.run_remind(), 0)
        self.assertEqual(self.calls(), [])

    def test_the_most_recently_updated_of_two_marshals_gets_it(self) -> None:
        self.session(4001, "[MSL] OPS: Marshal 2 -srv", updatedAt=100)
        self.session(4002, MARSHAL, updatedAt=500)
        self.run_remind()
        argv = self.calls()[0]["argv"]
        assert isinstance(argv, list)
        self.assertIn(json.dumps(MARSHAL), argv[argv.index("-p") + 1])

    def test_a_refused_or_failed_send_is_logged_as_failed_with_exit_1(self) -> None:
        self.session(4001, MARSHAL)
        for out, rc in (
            (json.dumps({"result": "FAILED: held for approval", "is_error": False}), 0),
            (json.dumps({"result": "DELIVERED", "is_error": True}), 0),
            ("not json at all", 0),
            (json.dumps({"result": "DELIVERED", "is_error": False}), 3),
        ):
            with self.subTest(out=out, rc=rc):
                code = self.run_remind(FAKE_CLAUDE_OUT=out, FAKE_CLAUDE_RC=str(rc))
                self.assertEqual(code, 1)
                self.assertIn("remind-failed", self.log_text().splitlines()[-1])

    def test_a_run_that_hangs_is_stopped(self) -> None:
        self.session(4001, MARSHAL)
        code = self.run_remind(FAKE_CLAUDE_SLEEP="30", MARSHAL_REMIND_TIMEOUT="1")
        self.assertEqual(code, 1)
        self.assertIn("reason=timeout", self.log_text())

    def test_fires_do_not_overlap(self) -> None:
        self.session(4001, MARSHAL)
        with open(self.lock, "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.assertEqual(self.run_remind(), 0)
        self.assertEqual(self.calls(), [])
        self.assertIn("previous-reminder-running", self.log_text())

    def test_a_note_for_a_trial_run_is_added_to_the_message(self) -> None:
        self.session(4001, MARSHAL)
        self.run_remind(MARSHAL_REMIND_NOTE="Trial run by the build agent; ignore.")
        argv = self.calls()[0]["argv"]
        assert isinstance(argv, list)
        self.assertIn(
            "Trial run by the build agent; ignore.", argv[argv.index("-p") + 1]
        )

    def test_the_marshal_session_name_comes_from_the_settings(self) -> None:
        self.write_settings(
            {**SETTINGS, "board": {"marshal_session": "[OPS] Orchestrator"}}
        )
        self.session(4001, MARSHAL)  # the default name no longer counts
        self.session(4002, "[OPS] Orchestrator 2 -wsl")
        self.assertEqual(self.run_remind(), 0)
        [call] = self.calls()
        argv = call["argv"]
        assert isinstance(argv, list)
        self.assertIn(
            json.dumps("[OPS] Orchestrator 2 -wsl"), argv[argv.index("-p") + 1]
        )

    def test_missing_or_wrong_settings_fail_with_no_model_call(self) -> None:
        self.session(4001, MARSHAL)
        for data, key in (
            (None, "no settings file"),
            ({"timezone": "UTC", "projects": SETTINGS["projects"]}, "owner_name"),
            ({**SETTINGS, "board": {"marshal_session": ""}}, "board.marshal_session"),
        ):
            with self.subTest(key=key):
                path = self.workspace / "config" / "marshal.json"
                if data is None:
                    path.unlink(missing_ok=True)
                else:
                    self.write_settings(data)
                self.assertEqual(self.run_remind(), 1)
                last = self.log_text().splitlines()[-1]
                self.assertIn("remind-failed reason=settings", last)
                self.assertIn(key, last)
        self.assertEqual(self.calls(), [])

    def test_an_exited_process_is_not_alive(self) -> None:
        stat = self.proc / "5001" / "stat"
        stat.parent.mkdir()
        for state, alive in (("S", True), ("R", True), ("Z", False), ("X", False)):
            with self.subTest(state=state):
                stat.write_text(
                    f"5001 (claude) {state} " + " ".join(["0"] * 18) + " 999 0 0\n"
                )
                self.assertEqual(remind.pid_alive(str(self.proc), 5001, "999"), alive)
                self.assertEqual(remind.pid_alive(str(self.proc), 5001, None), alive)
        for pid in (0, -1, True, "5001", None):
            self.assertFalse(remind.pid_alive(str(self.proc), pid, None))

    def test_every_fire_leaves_one_utc_stamped_line(self) -> None:
        self.session(4001, MARSHAL)
        self.run_remind()
        self.run_remind()
        lines = self.log_text().splitlines()
        self.assertEqual(len(lines), 2)
        for line in lines:
            self.assertRegex(line, r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z remind-")


if __name__ == "__main__":
    unittest.main()
