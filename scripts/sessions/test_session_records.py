"""Tests for session_records.py, and the fake ~/.claude and /proc the precheck tests build on.
No real sessions, /proc or clock.
Run: python3 -I scripts/sessions/test_session_records.py
"""

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone

UTC = timezone.utc  # datetime.UTC needs Python 3.11

here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, here)
import session_records as records


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write(text)


def read(path):
    with open(path) as fh:
        return fh.read()


def sid(n):
    return f"{n:08d}-0000-4000-8000-000000000000"


class FakeHome:
    """Folders laid out like ~/.claude/sessions, ~/.claude/projects and /proc, filled by the test."""

    def __init__(self, root):
        self.root = root
        self.sessions = os.path.join(root, "claude", "sessions")
        self.projects = os.path.join(root, "claude", "projects")
        self.proc = os.path.join(root, "proc")
        for d in (self.sessions, self.projects, self.proc):
            os.makedirs(d, exist_ok=True)

    def add(
        self,
        n,
        name="[AT] PLAN: onboarding -srv",
        status="idle",
        alive=True,
        proc_start="5000",
        tmux=None,
        argv=("claude",),
        cwd="/home/example/repo",
        **extra,
    ):
        """A session entry as Claude Code writes it, with pid 1000 + n."""
        pid = 1000 + n
        entry = {
            "pid": pid,
            "sessionId": sid(n),
            "cwd": cwd,
            "procStart": "5000",
            "kind": "interactive",
            "tmux": f"main:@{n}.%{n}" if tmux is None else tmux,
            "status": status,
            "updatedAt": 1794200000000,
            "statusUpdatedAt": 1794200000000,
        }
        if name is not None:
            entry["name"] = name
        entry.update(extra)
        write(os.path.join(self.sessions, f"{pid}.json"), json.dumps(entry))
        if alive:
            self.set_alive(pid, proc_start, argv)
        return pid

    def set_alive(self, pid, proc_start="5000", argv=("claude",), state="S"):
        fields = [state] + ["0"] * 18 + [proc_start] + ["0"] * 10
        write(
            os.path.join(self.proc, str(pid), "stat"),
            f"{pid} (claude) {' '.join(fields)}\n",
        )
        write(os.path.join(self.proc, str(pid), "cmdline"), "\0".join(argv) + "\0")


class RecordTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = FakeHome(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_pid_alive_needs_a_running_process_with_the_recorded_start(self):
        alive = self.home.add(1)
        reused = self.home.add(2, proc_start="9999")
        dead = self.home.add(3, alive=False)
        zombie = self.home.add(4, alive=False)
        self.home.set_alive(zombie, "5000", state="Z")
        proc = self.home.proc
        self.assertTrue(records.pid_alive(proc, alive, "5000"))
        self.assertTrue(records.pid_alive(proc, alive, None))  # no procStart recorded
        self.assertFalse(records.pid_alive(proc, reused, "5000"))
        self.assertFalse(records.pid_alive(proc, dead, "5000"))
        self.assertFalse(records.pid_alive(proc, zombie, "5000"))
        for bad in (None, "1001", True, 0, -1):
            with self.subTest(pid=bad):
                self.assertFalse(records.pid_alive(proc, bad, "5000"))

    def test_find_transcript_looks_in_every_project_folder(self):
        path = os.path.join(self.home.projects, "-home-example-repo", f"{sid(1)}.jsonl")
        write(path, "{}\n")
        self.assertEqual(records.find_transcript(self.home.projects, sid(1)), path)
        self.assertIsNone(records.find_transcript(self.home.projects, sid(2)))

    def test_parse_time_reads_iso_times_and_assumes_utc(self):
        self.assertEqual(
            records.parse_time("2026-11-10T20:00:00Z"),
            datetime(2026, 11, 10, 20, tzinfo=UTC),
        )
        self.assertEqual(
            records.parse_time("2026-11-10T20:00:00"),
            datetime(2026, 11, 10, 20, tzinfo=UTC),
        )
        for bad in (None, 5, "yesterday"):
            with self.subTest(value=bad):
                self.assertIsNone(records.parse_time(bad))

    def test_local_time_uses_the_zone_given(self):
        t = datetime(2026, 11, 10, 20, tzinfo=UTC)
        self.assertEqual(records.local_time(t, "Europe/Berlin"), "2026-11-10 21:00 CET")
        self.assertEqual(records.local_time(t, "Asia/Tokyo"), "2026-11-11 05:00 JST")
        summer = datetime(2026, 7, 1, 12, tzinfo=UTC)
        self.assertEqual(
            records.local_time(summer, "Europe/Berlin"), "2026-07-01 14:00 CEST"
        )

    def test_marshal_is_the_session_named_msl(self):
        self.assertTrue(records.is_orchestrator("  [MSL] OPS: Marshal -srv"))
        self.assertFalse(records.is_orchestrator("[AT] BUILD: login -srv"))

    def test_read_json(self):
        path = os.path.join(self._tmp.name, "x.json")
        write(path, '{"a": 1}')
        self.assertEqual(records.read_json(path), {"a": 1})


if __name__ == "__main__":
    unittest.main()
