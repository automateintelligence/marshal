"""Tests for precheck.py: the no-model check that decides whether Marshal's sweep needs claude.
No real sessions, /proc, tmux, GitHub or clock: fixture folders, a fake tmux and a fake gh.
Run: python3 -I scripts/marshal/test_precheck.py
"""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone

UTC = timezone.utc  # datetime.UTC needs Python 3.11

here = os.path.dirname(os.path.abspath(__file__))
sessions_here = os.path.join(os.path.dirname(here), "sessions")
sys.path.insert(0, sessions_here)
from test_session_records import FakeHome, read, sid, write

PRECHECK = os.path.join(here, "precheck.py")
NOW = "2026-11-10T20:00:00Z"
REPO = "acme/widgets"
MARSHAL = "[MSL] OPS: Marshal -srv"
ZONE = "Europe/Berlin"
SETTINGS = {
    "owner_name": "Alex",
    "timezone": ZONE,
    "projects": [{"code": "AT", "name": "Atlas"}],
}


def at_time(text):
    """A UTC ISO time ending in Z as a datetime (Python 3.10's fromisoformat does not read Z)."""
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


FAKE_TMUX = r"""#!/bin/sh
# tmux capture-pane -e -p -t %N: prints $FAKE_TMUX_DIR/<pane>.txt, or fails when there is none.
for last; do :; done
f="$FAKE_TMUX_DIR/$last.txt"
[ "$1" = capture-pane ] && [ -f "$f" ] && exec cat "$f"
exit 1
"""

FAKE_GH = r"""#!/usr/bin/env python3
import os, sys, time
args = dict(a.split("=", 1) for a in sys.argv[1:] if a.startswith(("owner=", "name=")))
time.sleep(float(os.environ.get("FAKE_GH_SLEEP", "0")))
path = os.path.join(os.environ["FAKE_GH_DIR"], f"{args['owner']}_{args['name']}.json")
if not os.path.exists(path):
    sys.exit(1)
print(open(path).read())
"""

USAGE = """# Usage

## Weekly limit (all models)

State: {state}
Used: {used}%
Resets: Sun 2026-11-15 22:00 CET

## Five-hour limit

State: absent
"""


def box(kind):
    return read(os.path.join(sessions_here, "fixtures", f"input-box-{kind}.txt"))


class System:
    """Everything the precheck reads, laid out in a temporary folder: ~/.claude/sessions,
    ~/.claude/projects, /proc, the Marshal repo's state/, a work repo with a github remote,
    a fake tmux and a fake gh."""

    def __init__(self, root):
        self.root = root
        self.home = FakeHome(os.path.join(root, "home"))
        self.marshal = os.path.join(root, "marshal")
        self.state = os.path.join(self.marshal, "state")
        self.cache = os.path.join(root, "cache")
        self.tmux_dir = os.path.join(root, "panes")
        self.gh_dir = os.path.join(root, "gh")
        self.work = os.path.join(root, "work")
        for d in (self.state, self.tmux_dir, self.gh_dir, self.work):
            os.makedirs(d, exist_ok=True)
        subprocess.run(["git", "init", "-q", self.work], check=True)
        subprocess.run(
            ["git", "-C", self.work, "remote", "add", "github"]
            + [f"git@github.com:{REPO}.git"],
            check=True,
        )
        self.tmux = os.path.join(root, "bin", "tmux")
        self.gh = os.path.join(root, "bin", "gh")
        write(self.tmux, FAKE_TMUX)
        write(self.gh, f"#!{sys.executable}\n" + FAKE_GH.split("\n", 1)[1])
        os.chmod(self.tmux, 0o755)
        os.chmod(self.gh, 0o755)
        self.usage(21)
        self.prs({})
        self.settings(SETTINGS)

    def settings(self, data):
        write(os.path.join(self.marshal, "config", "marshal.json"), json.dumps(data))

    def env(self, **extra):
        env = dict(
            os.environ,
            MARSHAL_PRECHECK_SESSIONS_DIR=self.home.sessions,
            MARSHAL_PRECHECK_PROJECTS_DIR=self.home.projects,
            MARSHAL_PRECHECK_PROC_DIR=self.home.proc,
            MARSHAL_PRECHECK_REPO=self.marshal,
            MARSHAL_PRECHECK_TMUX=self.tmux,
            MARSHAL_PRECHECK_GH=self.gh,
            MARSHAL_PRECHECK_NOW=NOW,
            MARSHAL_SWEEP_CACHE=self.cache,
            FAKE_TMUX_DIR=self.tmux_dir,
            FAKE_GH_DIR=self.gh_dir,
        )
        env.update(extra)
        return env

    def session(self, n, name=None, status="idle", input_box="empty", **extra):
        self.home.add(
            n,
            name=name or f"[AT] BUILD: thing {n} -srv",
            status=status,
            cwd=self.work,
            **extra,
        )
        self.screen(n, input_box)
        if not os.path.exists(self.transcript(n)):
            self.say(n, f"Session {n} started.", uuid=f"start-{n}")

    def screen(self, n, kind):
        write(os.path.join(self.tmux_dir, f"%{n}.txt"), box(kind))

    def transcript(self, n):
        return os.path.join(self.home.projects, "-work", f"{sid(n)}.jsonl")

    def say(self, n, text, uuid, at="2026-11-10T19:00:00Z"):
        """Append an assistant text message (after a thinking line and a user line)."""
        lines = [
            {"type": "user", "uuid": f"u-{uuid}", "message": {"content": "go on"}},
            {
                "type": "assistant",
                "uuid": f"t-{uuid}",
                "timestamp": at,
                "message": {"content": [{"type": "thinking", "thinking": "hmm"}]},
            },
            {
                "type": "assistant",
                "uuid": uuid,
                "timestamp": at,
                "message": {"content": [{"type": "text", "text": text}]},
            },
        ]
        path = self.transcript(n)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a") as fh:
            fh.writelines(json.dumps(line) + "\n" for line in lines)

    def set(self, n, **fields):
        path = os.path.join(self.home.sessions, f"{1000 + n}.json")
        entry = json.loads(read(path))
        entry.update(fields)
        write(path, json.dumps(entry))

    def usage(self, used, state="ok"):
        write(
            os.path.join(self.state, "usage.md"), USAGE.format(state=state, used=used)
        )

    def prs(self, threads, repo=REPO, more_prs=False, more_threads=()):
        """threads: {pr number: unresolved thread count, or {thread id: last comment time}}.
        Each PR also has one resolved thread. more_prs and more_threads (PR numbers) make
        GitHub report another page of PRs, or of those PRs' threads."""
        nodes = []
        for n, open_threads in threads.items():
            if isinstance(open_threads, int):
                open_threads = {
                    f"T{n}-{i}": "2026-11-10T10:00:00Z" for i in range(open_threads)
                }
            thread_nodes = [
                {
                    "id": tid,
                    "isResolved": False,
                    "comments": {"nodes": [{"updatedAt": at}]},
                }
                for tid, at in open_threads.items()
            ]
            thread_nodes.append(
                {
                    "id": f"R{n}",
                    "isResolved": True,
                    "comments": {"nodes": [{"updatedAt": "2026-11-01T00:00:00Z"}]},
                }
            )
            nodes.append(
                {
                    "number": n,
                    "title": f"PR {n}",
                    "headRefName": f"feat/{n}",
                    "isDraft": False,
                    "reviewThreads": {
                        "pageInfo": {"hasNextPage": n in more_threads},
                        "nodes": thread_nodes,
                    },
                }
            )
        owner, name = repo.split("/")
        page = {"pageInfo": {"hasNextPage": more_prs}, "nodes": nodes}
        write(
            os.path.join(self.gh_dir, f"{owner}_{name}.json"),
            json.dumps({"data": {"repository": {"pullRequests": page}}}),
        )

    def age_transcript(self, n, minutes):
        """Set the transcript's modification time to NOW minus minutes."""
        t = at_time(NOW).timestamp() - minutes * 60
        os.utime(self.transcript(n), (t, t))

    def run(self, *args, **extra):
        r = subprocess.run(
            [sys.executable, "-I", PRECHECK, *args],
            env=self.env(**extra),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        verdict, _, facts = r.stdout.partition("\n")
        return r, verdict, facts


def changes(facts):
    """The list of changes from the facts section."""
    block = facts.split("```json\n", 1)[1].split("\n```", 1)[0]
    return [json.loads(ln) for ln in block.splitlines() if ln.strip()]


def snapshot(facts):
    block = facts.split("Snapshot:\n\n```json\n", 1)[1].rsplit("\n```", 1)[0]
    return json.loads(block)


class PrecheckTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.sys = System(self._tmp.name)
        self.sys.session(1)
        self.sys.session(2, name=MARSHAL, status="busy")
        self.sys.prs({7: 0})

    def tearDown(self):
        self._tmp.cleanup()

    def settle(self):
        """Run until there is a previous snapshot; return the next run."""
        r, verdict, _ = self.sys.run()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(verdict.startswith("changed"))
        return self.sys.run()

    def assertChanged(self, kind, **fields):
        r, verdict, facts = self.sys.run()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(verdict.split()[0], "changed", facts)
        found = [c for c in changes(facts) if c["kind"] == kind]
        self.assertTrue(found, changes(facts))
        for key, value in fields.items():
            self.assertEqual(found[0][key], value)
        return facts

    def assertUnchanged(self, **extra):
        r, verdict, facts = self.sys.run(**extra)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(verdict, "unchanged 21", facts)
        self.assertEqual(changes(facts), [])
        return facts

    def assertFailed(self, why, **extra):
        """The precheck could not read a required fact: verdict "failed", the facts say why,
        and the last good snapshot stays the baseline."""
        path = os.path.join(self.sys.cache, "snapshot.json")
        before = read(path) if os.path.exists(path) else None
        r, verdict, facts = self.sys.run(**extra)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(verdict, "failed 21", facts)
        self.assertIn("The precheck failed", facts)
        self.assertIn(why, facts)
        self.assertEqual(read(path) if os.path.exists(path) else None, before)
        return facts

    def test_first_run_is_a_change_and_the_next_identical_run_is_not(self):
        r, verdict, facts = self.sys.run()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(verdict, "changed 21")
        self.assertEqual(changes(facts), [{"kind": "no-previous-snapshot"}])
        self.assertTrue(os.path.exists(os.path.join(self.sys.cache, "snapshot.json")))
        self.assertUnchanged()

    def test_snapshot_holds_the_facts_the_sweep_needs(self):
        self.sys.say(1, "Question for Alex: " + "x" * 400, uuid="m1")
        _, _, facts = self.sys.run()
        snap = snapshot(facts)
        [s1] = [s for s in snap["sessions"] if s["session_id"] == sid(1)]
        self.assertEqual(s1["name"], "[AT] BUILD: thing 1 -srv")
        self.assertEqual(s1["pane"], "%1")
        self.assertEqual(s1["status"], "idle")
        self.assertEqual(s1["repo"], REPO)
        self.assertEqual(s1["input_box"], "empty")
        self.assertEqual(s1["last_assistant_at"], "2026-11-10T19:00:00Z")
        self.assertEqual(len(s1["last_assistant_text"]), 300)
        self.assertTrue(s1["last_assistant_text"].startswith("Question for Alex: x"))
        self.assertRegex(s1["transcript_mtime"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(
            snap["prs"][REPO]["open"][0]["number"], 7
        )  # one PR, no open threads
        self.assertEqual(snap["prs"][REPO]["open"][0]["unresolved_threads"], 0)
        self.assertEqual(snap["usage"], {"weekly_percent": 21, "state": "ok"})
        self.assertEqual(snap["taken_at"], NOW)
        self.assertEqual(snap["taken_at_local"], "2026-11-10 21:00 CET")

    def test_clock_and_transcript_time_alone_are_not_a_change(self):
        self.settle()
        os.utime(self.sys.transcript(1), (time.time() + 600, time.time() + 600))
        r, verdict, _ = self.sys.run(MARSHAL_PRECHECK_NOW="2026-11-10T20:30:00Z")
        self.assertEqual(verdict, "unchanged 21", r.stderr)

    def test_a_new_assistant_message_is_a_change(self):
        self.settle()
        self.sys.say(1, "Shall I merge PR 7? 1a yes 1b no", uuid="m2")
        facts = self.assertChanged("new-message", session="[AT] BUILD: thing 1 -srv")
        [s1] = [s for s in snapshot(facts)["sessions"] if s["pane"] == "%1"]
        self.assertEqual(s1["last_assistant_text"], "Shall I merge PR 7? 1a yes 1b no")

    def test_a_session_appearing_or_going_is_a_change(self):
        self.settle()
        self.sys.session(3)
        self.assertChanged("session-added", session="[AT] BUILD: thing 3 -srv")
        os.remove(
            os.path.join(self.sys.home.proc, "1003", "stat")
        )  # its process exited
        self.assertChanged("session-gone", pane="%3")
        self.sys.home.set_alive(
            1001, proc_start="9999"
        )  # pid reused by another process
        self.assertChanged("session-gone", pane="%1")

    def test_a_status_flip_is_a_change(self):
        self.settle()
        self.sys.set(1, status="busy")
        self.assertChanged("status", **{"from": "idle", "to": "busy"})

    def test_typed_input_is_a_change_but_a_dim_suggestion_is_not(self):
        self.settle()
        self.sys.screen(1, "suggestion")
        self.assertUnchanged()
        self.sys.screen(1, "typed")
        self.assertChanged("input-box", **{"from": "clear", "to": "typed"})

    def test_an_opened_review_thread_or_pr_is_a_change(self):
        self.settle()
        self.sys.prs({7: 1})
        self.assertChanged("pr-threads", pr=7, **{"from": 0, "to": 1})
        self.sys.prs({7: 1, 8: 0})
        self.assertChanged("pr-opened", pr=8)
        self.sys.prs({8: 0})
        self.assertChanged("pr-closed", pr=7)

    def test_usage_counts_only_from_one_point_of_the_last_reported_value(self):
        self.settle()
        self.sys.usage(21.5)
        r, verdict, _ = self.sys.run()
        self.assertEqual(verdict, "unchanged 21.5", r.stderr)
        self.sys.usage(21.9)
        self.assertEqual(self.sys.run()[1], "unchanged 21.9")
        self.sys.usage(
            22
        )  # 21.5 then 21.9 then 22: one point from 21, the last reported
        self.assertChanged("usage", **{"from": 21, "to": 22})
        self.sys.usage(22, state="stale")
        self.assertChanged("usage", **{"from": 22, "to": "unknown"})

    def test_marshals_own_row_changing_is_not_a_change(self):
        self.settle()
        self.sys.set(2, status="idle")
        self.sys.say(2, "Marshal says something new", uuid="msl-1")
        self.sys.screen(2, "typed")
        self.assertUnchanged()

    def test_github_failing_or_hanging_fails_the_precheck(self):
        self.settle()
        os.remove(os.path.join(self.sys.gh_dir, "acme_widgets.json"))
        self.assertFailed(REPO)
        self.sys.prs({7: 0})
        start = time.monotonic()
        self.assertFailed(
            "no answer within 1s", FAKE_GH_SLEEP="30", MARSHAL_PRECHECK_PR_TIMEOUT="1"
        )
        self.assertLess(time.monotonic() - start, 15)
        self.assertUnchanged()  # back, and compared with the last good snapshot

    def test_a_partial_page_fails_the_precheck(self):
        self.settle()
        self.sys.prs({7: 0}, more_prs=True)
        self.assertFailed("more open PRs than one page")
        self.sys.prs({7: 0}, more_threads=(7,))
        self.assertFailed("more review threads than one page")

    def test_unreadable_session_facts_fail_without_advancing_the_baseline(self):
        self.settle()
        write(os.path.join(self.sys.home.sessions, "broken.json"), "{")
        self.assertFailed("unreadable session file broken.json")
        self.assertFailed("unreadable session file broken.json")

    def test_missing_transcript_fails_on_every_fire(self):
        self.settle()
        os.remove(self.sys.transcript(1))
        self.assertFailed("no transcript found")
        self.assertFailed("no transcript found")

    def test_unreadable_tmux_pane_fails_on_every_fire(self):
        self.settle()
        os.remove(os.path.join(self.sys.tmux_dir, "%1.txt"))
        self.assertFailed("input box")
        self.assertFailed("input box")

    def test_a_different_or_newly_answered_thread_is_a_change_at_the_same_count(self):
        self.sys.prs({7: {"A": "2026-11-10T10:00:00Z"}})
        self.settle()
        self.sys.prs({7: {"B": "2026-11-10T10:00:00Z"}})
        self.assertChanged("pr-threads", pr=7, opened=["B"], resolved=["A"])
        self.sys.prs({7: {"B": "2026-11-10T11:00:00Z"}})
        self.assertChanged("pr-threads", pr=7, updated=["B"], **{"from": 1, "to": 1})
        self.assertUnchanged()

    def test_busy_progress_is_not_a_change_but_finishing_is(self):
        self.sys.set(1, status="busy")
        self.settle()
        self.sys.say(1, "Working: step 2 of 5", uuid="w2")
        self.assertUnchanged()
        self.sys.say(1, "Done. Merge PR 7? 1a yes 1b no", uuid="w3")
        self.sys.set(1, status="idle")
        facts = self.assertChanged("new-message", session="[AT] BUILD: thing 1 -srv")
        self.assertIn("status", [c["kind"] for c in changes(facts)])
        self.sys.set(1, status="shell")
        self.sys.say(1, "Waiting on the build", uuid="w4")
        self.assertChanged("new-message")

    def test_a_busy_session_silent_for_45_minutes_is_a_change_once_per_stall(self):
        self.sys.set(1, status="busy")
        self.settle()
        self.sys.age_transcript(1, 44)
        self.assertUnchanged()
        self.sys.age_transcript(1, 46)
        self.assertChanged("stalled", session="[AT] BUILD: thing 1 -srv")
        self.assertUnchanged()  # the same stall
        self.sys.age_transcript(1, 1)  # it moved again
        self.assertUnchanged()
        self.sys.age_transcript(1, 50)  # and stalled again
        self.assertChanged("stalled")
        self.sys.set(1, status="idle")  # idle is waiting, not stalled
        self.assertChanged("status")
        self.assertUnchanged()

    def test_a_full_sweep_is_forced_an_hour_after_the_last_one(self):
        def at(minutes):
            t = at_time(NOW) + timedelta(minutes=minutes)
            return {"MARSHAL_PRECHECK_NOW": t.astimezone(UTC).isoformat()}

        self.settle()
        self.assertUnchanged(**at(59))
        r, verdict, facts = self.sys.run(**at(61))
        self.assertEqual(verdict, "changed 21", r.stderr)
        self.assertEqual([c["kind"] for c in changes(facts)], ["heartbeat"])
        self.assertUnchanged(**at(90))  # counted from that forced sweep
        self.assertEqual(self.sys.run(**at(122))[1], "changed 21")

    def test_dry_run_writes_nothing(self):
        r, verdict, _ = self.sys.run("--dry-run")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(verdict, "changed 21")
        self.assertFalse(os.path.exists(self.sys.cache))
        self.settle()
        before = read(os.path.join(self.sys.cache, "snapshot.json"))
        self.sys.say(1, "new", uuid="m3")
        _, verdict, _ = self.sys.run("--dry-run")
        self.assertEqual(verdict, "changed 21")
        self.assertEqual(read(os.path.join(self.sys.cache, "snapshot.json")), before)

    def test_session_restart_is_off_handoff_rows_and_reservations_are_ignored(self):
        # The private version restarted sessions named in state/compactions.md (Handoff due =
        # yes) and reported restart reservations. The public sweep ships with that switched off:
        # whatever those files say, the precheck never marks a row restartable, never reports
        # handoff-due or restart-blocked, and keeps no handoff rows in its snapshot.
        name = "[AT] BUILD: thing 1 -srv"
        write(
            os.path.join(self.sys.state, "compactions.md"),
            "| Session | tmux pane | Status | Handoff due | Session ID | Process start |\n"
            "|---|---|---|---|---|---|\n"
            f"| {name} | main:@1.%1 | idle | yes | {sid(1)} | 5000 |\n"
            f"| {MARSHAL} | main:@2.%2 | busy | yes | {sid(2)} | 5000 |\n",
        )
        restart_dir = os.path.join(self._tmp.name, "restart")
        write(
            os.path.join(restart_dir, "0123456789abcdef.pending.json"),
            json.dumps({"token": "token-a", "old": {}, "new": None}),
        )
        extra = {"RESTART_STATE_DIR": restart_dir}
        for _ in range(
            3
        ):  # the first fire, then fires that would have restarted or reported
            r, verdict, facts = self.sys.run(**extra)
            self.assertEqual(r.returncode, 0, r.stderr)
            kinds = {c["kind"] for c in changes(facts)}
            self.assertFalse(kinds & {"handoff-due", "restart-blocked"}, kinds)
            self.assertNotIn("handoff_due", snapshot(facts))
            self.assertNotIn("restartable", facts)
            self.assertNotIn("reservation", facts)
        self.assertEqual(verdict, "unchanged 21")
        self.assertNotIn(
            "reservations",
            json.loads(read(os.path.join(self.sys.cache, "snapshot.json")))[
                "fingerprint"
            ],
        )

    def test_watch_repos_from_the_settings_are_read_too(self):
        self.sys.settings({**SETTINGS, "watch_repos": ["acme/gadgets"]})
        self.sys.prs({3: 1}, repo="acme/gadgets")
        _, _, facts = self.sys.run()
        snap = snapshot(facts)
        self.assertEqual(sorted(snap["prs"]), ["acme/gadgets", REPO])
        self.assertEqual(
            snap["prs"]["acme/gadgets"]["open"][0]["unresolved_threads"], 1
        )
        self.sys.prs({3: 2}, repo="acme/gadgets")
        self.assertChanged("pr-threads", repo="acme/gadgets", pr=3)
        os.remove(os.path.join(self.sys.gh_dir, "acme_gadgets.json"))
        self.assertFailed("acme/gadgets")

    def test_missing_or_bad_settings_stop_the_precheck_with_a_clear_error(self):
        for data, why in (
            (None, "no settings file"),
            ({"owner_name": "Alex"}, "missing key 'timezone'"),
            ({**SETTINGS, "timezone": "Mars/Olympus"}, "not a known IANA time zone"),
            ({**SETTINGS, "watch_repos": ["not a repo"]}, "watch_repos"),
        ):
            with self.subTest(data=data):
                path = os.path.join(self.sys.marshal, "config", "marshal.json")
                if data is None:
                    os.remove(path)
                else:
                    self.sys.settings(data)
                r, verdict, _ = self.sys.run()
                self.assertNotEqual(r.returncode, 0)
                self.assertEqual(verdict, "")
                self.assertIn(why, r.stderr)
                self.assertFalse(
                    os.path.exists(os.path.join(self.sys.cache, "snapshot.json"))
                )

    def test_an_unreadable_previous_snapshot_is_a_change(self):
        self.settle()
        write(os.path.join(self.sys.cache, "snapshot.json"), "{not json")
        self.assertChanged("no-previous-snapshot")


if __name__ == "__main__":
    unittest.main()
