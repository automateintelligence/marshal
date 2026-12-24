"""Tests for Marshal's cron sweep: sweep.sh (one headless pass per fire) and sweep-cron.sh
(install, uninstall, status of its crontab line). No real crontab and no real claude: a fake
crontab program keeps the table in a file, and a fake claude records how it was called.
Run: python3 -I scripts/marshal/test_sweep.py
"""

import fcntl
import json
import os
import shutil
import shlex
import subprocess
import sys
import tempfile
import time
import unittest

here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, here)
from test_precheck import System

FILES = (
    "sweep.sh",
    "sweep-cron.sh",
    "sweep-prompt.md",
    "sweep-settings.json",
    "sweep-guard.py",
    "commit-state.sh",
    "precheck.py",
    "pending-message.sh",
    "settings.py",
)
SESSION_FILES = ("input_box.py", "session_records.py")  # the precheck imports them
SETTINGS = {
    "owner_name": "Alex",
    "timezone": "Europe/Berlin",
    "projects": [{"code": "AT", "name": "Atlas"}],
}
OWNER_PROMPT = (
    "Check all open sessions to see if they are awaiting feedback. Give them to me using your rules "
    "in project priority order, but don't interrupt me until I answer previous question. If they are not "
    "awaiting feedback, figure out if and why it is stuck and drive progress."
)

FAKE_CRONTAB = r"""#!/bin/sh
# crontab -l prints the table (or "no crontab for ..." and exit 1); crontab - replaces it.
table="$FAKE_CRONTAB_FILE"
if [ -n "$FAKE_CRONTAB_BROKEN" ]; then echo "crontab: cannot open the spool" >&2; exit 1; fi
case "$1" in
  -l) if [ -f "$table" ]; then cat "$table"; else echo "no crontab for tester" >&2; exit 1; fi
      # FAKE_CRONTAB_EDITOR: another program edits the table right after the first read.
      if [ -n "$FAKE_CRONTAB_EDITOR" ] && [ ! -f "$table.edited" ]; then
        echo "30 2 * * * /x/added-by-someone-else" >> "$table"; touch "$table.edited"
      fi ;;
  -) cat > "$table"; echo x >> "$table.writes" ;;
  *) echo "fake crontab: unexpected $*" >&2; exit 2 ;;
esac
"""

FAKE_CLAUDE = r"""#!/usr/bin/env python3
import json, os, subprocess, sys, time
if sys.argv[1:] == ["--version"]:
    print(os.environ.get("FAKE_CLAUDE_VERSION", "2.1.312 (Claude Code)"))
    sys.exit(0)
d = os.environ["FAKE_CLAUDE_DIR"]
with open(os.path.join(d, "calls.jsonl"), "a") as fh:
    fh.write(json.dumps({"argv": sys.argv[1:], "cwd": os.getcwd()}) + "\n")
if os.environ.get("FAKE_CLAUDE_POLICY_INPUT"):
    settings = json.load(open(sys.argv[sys.argv.index("--settings") + 1]))
    hook = settings["hooks"]["PreToolUse"][0]["hooks"][0]
    event = {"cwd": os.getcwd(), "tool_name": "Bash",
             "tool_input": {"command": os.environ["FAKE_CLAUDE_POLICY_INPUT"]}}
    checked = subprocess.run(["sh", "-c", hook["command"]], input=json.dumps(event),
                             capture_output=True, text=True, check=True)
    open(os.path.join(d, "policy.json"), "w").write(checked.stdout or "{}")
open(os.path.join(d, "started"), "w").close()
# FAKE_CLAUDE_WRITE: append that line to state/loop-log.md and commit it, as a real pass would
# (a failed commit is recorded, not fatal: the pass still exits 0). FAKE_CLAUDE_EDIT_ONLY: append
# it but never commit.
if os.environ.get("FAKE_CLAUDE_WRITE"):
    with open("state/loop-log.md", "a") as fh:
        fh.write(os.environ["FAKE_CLAUDE_WRITE"] + "\n")
    if not os.environ.get("FAKE_CLAUDE_EDIT_ONLY"):
        rc = subprocess.run(["scripts/marshal/commit-state.sh", "-m", "log",
                             "state/loop-log.md"]).returncode
        open(os.path.join(d, "commit-rc"), "w").write(str(rc))
# FAKE_CLAUDE_MESSAGE: deliver waiting messages, then send this one. With FAKE_SEND_FAILS every
# send fails, so the new message is saved as pending; otherwise each delivered message (the
# waiting ones' text, then the new one) is recorded in delivered.txt and its file removed.
if os.environ.get("FAKE_CLAUDE_MESSAGE"):
    tool = "scripts/marshal/pending-message.sh"
    waiting = subprocess.run([tool, "list"], capture_output=True, text=True, check=True).stdout
    names = [ln[4:] for ln in waiting.splitlines() if ln.startswith("=== ")]
    if os.environ.get("FAKE_SEND_FAILS"):
        subprocess.run([tool, "save", os.environ["FAKE_CLAUDE_MESSAGE"]], check=True)
    else:
        with open(os.path.join(d, "delivered.txt"), "a") as fh:
            fh.write(waiting + os.environ["FAKE_CLAUDE_MESSAGE"] + "\n")
        for name in names:
            subprocess.run([tool, "done", name], check=True)
time.sleep(float(os.environ.get("FAKE_CLAUDE_SLEEP", "0")))
sys.exit(int(os.environ.get("FAKE_CLAUDE_RC", "0")))
"""

FAKE_PRECHECK = r"""#!/bin/sh
# Prints $FAKE_PRECHECK_OUT (a file) and exits $FAKE_PRECHECK_RC, after $FAKE_PRECHECK_SLEEP seconds.
sleep "${FAKE_PRECHECK_SLEEP:-0}"
cat "$FAKE_PRECHECK_OUT"
exit "${FAKE_PRECHECK_RC:-0}"
"""
FACTS = '## Precheck facts\n\nChanges since the last sweep:\n\n```json\n{"kind": "new-message"}\n```'
PENDING_LINE = (
    r"^- \d{4}-\d\d-\d\d \d\d:\d\d CES?T sweep \(precheck\): no change, usage 21%$"
)


def sent_prompt(text):
    """The prompt file as sweep.sh sends it: without its DISABLED-IN-PUBLIC blocks."""
    out, skip = [], False
    for line in text.splitlines():
        if line.startswith("<!-- DISABLED-IN-PUBLIC"):
            skip = True
        if not skip:
            out.append(line)
        elif "-->" in line:
            skip = False
    return "\n".join(out).rstrip("\n")


def write(path, text, mode=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write(text)
    if mode:
        os.chmod(path, mode)


def read(path):
    with open(path) as fh:
        return fh.read()


def process_alive(pid):
    """True while pid runs (a zombie, already dead and waiting to be reaped, counts as gone)."""
    try:
        with open(f"/proc/{pid}/stat") as fh:
            return fh.read().rsplit(")", 1)[1].split()[0] != "Z"
    except FileNotFoundError:
        return False


def mark_sweep_worktree(test, wt):
    """What sweep.sh writes when it makes its worktree: the path, in the worktree's git folder."""
    gitdir = test.git(wt, "rev-parse", "--absolute-git-dir")
    write(os.path.join(gitdir, "marshal-sweep-worktree"), os.path.realpath(wt) + "\n")


class Repo(unittest.TestCase):
    """A throwaway git checkout holding a copy of scripts/marshal."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.root = os.path.join(self.tmp, "marshal")
        self.env = dict(
            os.environ,
            HOME=self.tmp,
            GIT_CONFIG_GLOBAL="/dev/null",
            GIT_CONFIG_NOSYSTEM="1",
            GIT_AUTHOR_NAME="T",
            GIT_AUTHOR_EMAIL="t@example.com",
            GIT_COMMITTER_NAME="T",
            GIT_COMMITTER_EMAIL="t@example.com",
        )
        self.git(self.tmp, "init", "-q", "-b", "main", self.root)
        for name in FILES:
            dest = os.path.join(self.root, "scripts", "marshal", name)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.copy2(os.path.join(here, name), dest)
        for name in SESSION_FILES:
            dest = os.path.join(self.root, "scripts", "sessions", name)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.copy2(os.path.join(os.path.dirname(here), "sessions", name), dest)
        shutil.copy2(  # the repo's merge rules for the append-only state/ files
            os.path.join(os.path.dirname(os.path.dirname(here)), ".gitattributes"),
            os.path.join(self.root, ".gitattributes"),
        )
        write(os.path.join(self.root, "config", "marshal.json"), json.dumps(SETTINGS))
        self.git(self.root, "add", ".")
        self.git(self.root, "commit", "-q", "-m", "scripts")

    def tearDown(self):
        self._tmp.cleanup()

    def git(self, cwd, *args):
        r = subprocess.run(
            ["git", *args],
            cwd=cwd,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def script(self, name, root=None):
        return os.path.join(root or self.root, "scripts", "marshal", name)

    def add_remote(self):
        """A bare repository as remote "github", holding state/loop-log.md and state/watch.md."""
        self.remote = os.path.join(self.tmp, "remote.git")
        self.git(self.tmp, "init", "-q", "--bare", "-b", "main", self.remote)
        write(os.path.join(self.root, "state", "loop-log.md"), "# Log\n- earlier\n")
        write(os.path.join(self.root, "state", "watch.md"), "# Watch\n")
        self.git(self.root, "add", ".")
        self.git(self.root, "commit", "-q", "-m", "state")
        self.git(self.root, "remote", "add", "github", self.remote)
        self.git(self.root, "push", "-q", "github", "main")


class CronTests(Repo):
    def setUp(self):
        super().setUp()
        self.table = os.path.join(self.tmp, "crontab.txt")
        fake = os.path.join(self.tmp, "bin", "crontab")
        write(fake, FAKE_CRONTAB, 0o755)
        self.env.update(MARSHAL_CRONTAB=fake, FAKE_CRONTAB_FILE=self.table)
        # The live schedule is 13,28,43,58 (the install used to write 13,43 and would have undone it).
        self.line = f"13,28,43,58 * * * * {self.root}/scripts/marshal/sweep.sh # marshal-sweep {self.root}"

    def cron(self, action, root=None, **extra):
        return subprocess.run(
            [self.script("sweep-cron.sh", root), action],
            env=dict(self.env, **extra),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )

    def lines(self):
        return read(self.table).splitlines() if os.path.exists(self.table) else []

    def writes(self):
        path = self.table + ".writes"
        return len(read(path).splitlines()) if os.path.exists(path) else 0

    def test_install_on_an_empty_crontab_adds_one_tagged_line(self):
        r = self.cron("install")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.lines(), [self.line])

    def test_install_refuses_shell_metacharacters_in_the_workspace_path(self):
        for suffix in (";echo", "$(id)", "`id`", "&echo", "\\x"):
            with self.subTest(suffix=suffix):
                moved = self.root + suffix
                os.rename(self.root, moved)
                try:
                    r = self.cron("install", root=moved)
                    self.assertNotEqual(r.returncode, 0)
                    self.assertEqual(self.writes(), 0)
                finally:
                    os.rename(moved, self.root)

    def test_install_twice_keeps_one_line_and_other_lines_untouched(self):
        others = [
            'MAILTO=""',
            "",
            "0 * * * * /x/usage-push.sh >> /x/log 2>&1",
            f"13,43 * * * * {self.root}2/scripts/marshal/sweep.sh # marshal-sweep {self.root}2",
        ]
        write(self.table, "\n".join(others) + "\n")
        self.assertEqual(self.cron("install").returncode, 0)
        self.assertEqual(self.cron("install").returncode, 0)
        self.assertEqual(self.lines(), others + [self.line])
        self.assertEqual(self.writes(), 1)  # the second install changed nothing

    def test_reinstall_over_the_live_line_changes_nothing_and_keeps_the_login_prefix(
        self,
    ):
        # A line that logs in with a long-lived token before the sweep (README, "Sweep").
        prefix = ". /home/alex/.config/marshal/cron-login.env && export CLAUDE_CODE_OAUTH_TOKEN && "
        live = f"13,28,43,58 * * * * {prefix}{self.root}/scripts/marshal/sweep.sh # marshal-sweep {self.root}"
        write(self.table, f"CRON_TZ=Europe/Berlin\n{live}\n")
        r = self.cron("install")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.lines(), ["CRON_TZ=Europe/Berlin", live])
        self.assertEqual(self.writes(), 0)  # nothing to change, so nothing written

    def test_reinstall_brings_an_old_schedule_up_to_date_and_keeps_the_prefix(self):
        prefix = ". /x/login.env && "
        old = f"13,43 * * * * {prefix}{self.root}/scripts/marshal/sweep.sh # marshal-sweep {self.root}"
        write(self.table, old + "\n")
        self.assertEqual(self.cron("install").returncode, 0)
        self.assertEqual(
            self.lines(),
            [
                f"13,28,43,58 * * * * {prefix}{self.root}/scripts/marshal/sweep.sh # marshal-sweep {self.root}"
            ],
        )

    def test_the_schedule_can_be_set_and_must_be_a_minute_field(self):
        r = self.cron("install", MARSHAL_SWEEP_SCHEDULE="5,35")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(
            self.lines(),
            [
                f"5,35 * * * * {self.root}/scripts/marshal/sweep.sh # marshal-sweep {self.root}"
            ],
        )
        r = self.cron("install", MARSHAL_SWEEP_SCHEDULE="5 35; rm -rf /")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(
            self.lines(),
            [
                f"5,35 * * * * {self.root}/scripts/marshal/sweep.sh # marshal-sweep {self.root}"
            ],
        )

    def test_uninstall_removes_only_this_repos_line_and_is_idempotent(self):
        sibling = f"13,43 * * * * {self.root}2/scripts/marshal/sweep.sh # marshal-sweep {self.root}2"
        write(self.table, f"0 * * * * /x/job\n{sibling}\n")
        self.assertEqual(self.cron("install").returncode, 0)
        self.assertEqual(self.cron("uninstall").returncode, 0)
        self.assertEqual(self.lines(), ["0 * * * * /x/job", sibling])
        writes = self.writes()
        self.assertEqual(self.cron("uninstall").returncode, 0)
        self.assertEqual(self.writes(), writes)

    def test_status_reports_the_line_or_exits_1(self):
        r = self.cron("status")
        self.assertEqual(r.returncode, 1)
        self.cron("install")
        r = self.cron("status")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), self.line)
        self.cron("uninstall")
        self.assertEqual(self.cron("status").returncode, 1)

    def test_a_worktree_installs_the_main_checkouts_line(self):
        wt = os.path.join(self.tmp, "wt")
        self.git(self.root, "worktree", "add", "-q", "-b", "side", wt)
        r = self.cron("install", root=wt)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.lines(), [self.line])
        self.assertEqual(self.cron("uninstall", root=wt).returncode, 0)
        self.assertEqual(self.lines(), [])

    def test_install_refuses_before_the_sweep_is_in_the_main_checkout(self):
        wt = os.path.join(self.tmp, "wt")
        self.git(self.root, "worktree", "add", "-q", "-b", "side", wt)
        os.remove(self.script("sweep.sh"))
        r = self.cron("install", root=wt)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("merge", r.stderr)
        self.assertEqual(self.lines(), [])

    def test_an_unreadable_crontab_is_never_overwritten(self):
        write(self.table, "0 * * * * /x/job\n")
        for action in ("install", "uninstall"):
            with self.subTest(action=action):
                r = self.cron(action, FAKE_CRONTAB_BROKEN="1")
                self.assertNotEqual(r.returncode, 0)
                self.assertEqual(self.lines(), ["0 * * * * /x/job"])
                self.assertEqual(self.writes(), 0)

    def test_a_crontab_edited_by_someone_else_meanwhile_is_not_overwritten(self):
        write(self.table, "0 * * * * /x/job\n")
        r = self.cron("install", FAKE_CRONTAB_EDITOR="1")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("changed", r.stderr)
        self.assertEqual(
            self.lines(), ["0 * * * * /x/job", "30 2 * * * /x/added-by-someone-else"]
        )
        self.assertEqual(self.writes(), 0)
        self.assertEqual(
            self.cron("install").returncode, 0
        )  # a fresh run then goes through
        self.assertEqual(self.lines()[-1], self.line)

    def test_install_and_uninstall_wait_for_each_other(self):
        lock = os.path.join(self.tmp, ".cache", "claude", "marshal-sweep-cron.lock")
        os.makedirs(os.path.dirname(lock), exist_ok=True)
        with open(lock, "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            r = self.cron("install", MARSHAL_CRON_LOCK_WAIT="1")
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("another", r.stderr)
            self.assertEqual(self.writes(), 0)
        self.assertEqual(self.cron("install").returncode, 0)
        self.assertEqual(self.lines(), [self.line])


class FakeSweep(Repo):
    """sweep.sh with a fake claude and a fake precheck (it says "changed" unless told otherwise)."""

    def setUp(self):
        super().setUp()
        self.add_remote()
        self.fake_dir = os.path.join(self.tmp, "fake")
        os.makedirs(self.fake_dir)
        fake = os.path.join(self.tmp, "bin", "claude")
        write(fake, f"#!{sys.executable}\n" + FAKE_CLAUDE.split("\n", 1)[1], 0o755)
        self.log = os.path.join(self.tmp, "sweep.log")
        self.cache = os.path.join(self.tmp, "cache")
        self.wt = os.path.join(self.cache, "wt")
        self.pending = os.path.join(self.cache, "pending-loop-log.txt")
        precheck = os.path.join(self.tmp, "bin", "precheck")
        write(precheck, FAKE_PRECHECK, 0o755)
        self.precheck_out = os.path.join(self.tmp, "precheck.out")
        self.precheck_says("changed 21\n" + FACTS + "\n")
        self.env.update(
            MARSHAL_SWEEP_CLAUDE=fake,
            MARSHAL_SWEEP_LOG=self.log,
            MARSHAL_SWEEP_CACHE=self.cache,
            MARSHAL_SWEEP_PRECHECK=precheck,
            FAKE_CLAUDE_DIR=self.fake_dir,
            FAKE_PRECHECK_OUT=self.precheck_out,
        )

    def precheck_says(self, text):
        write(self.precheck_out, text)

    def sweep(self, **extra):
        return subprocess.run(
            [self.script("sweep.sh")],
            env=dict(self.env, **extra),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    def calls(self):
        path = os.path.join(self.fake_dir, "calls.jsonl")
        return (
            [json.loads(ln) for ln in read(path).splitlines()]
            if os.path.exists(path)
            else []
        )


class SweepTests(FakeSweep):
    def test_configured_hook_runs_with_the_actual_worktree_and_guard_path(self):
        self.assertEqual(self.sweep(FAKE_CLAUDE_POLICY_INPUT="date").returncode, 0, read(self.log))
        self.assertEqual(json.loads(read(os.path.join(self.fake_dir, "policy.json"))), {})
        self.assertEqual(self.sweep(FAKE_CLAUDE_POLICY_INPUT="cat .env").returncode, 0, read(self.log))
        decision = json.loads(read(os.path.join(self.fake_dir, "policy.json")))
        self.assertEqual(decision["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_old_claude_cannot_run_without_fail_closed_hook_support(self):
        r = self.sweep(FAKE_CLAUDE_VERSION="2.1.294 (Claude Code)")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.calls(), [])
        self.assertIn("unsupported-claude-version", read(self.log))

    def test_headless_run_excludes_ambient_permissions_and_extra_tools(self):
        r = self.sweep()
        self.assertEqual(r.returncode, 0, read(self.log))
        argv = self.calls()[0]["argv"]
        self.assertEqual(argv[argv.index("--setting-sources") + 1], "")
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "default")
        self.assertIn("--strict-mcp-config", argv)
        self.assertIn("--disable-slash-commands", argv)
        self.assertEqual(set(argv[argv.index("--tools") + 1].split(",")),
                         {"Read", "Glob", "Grep", "Edit", "Bash", "SendMessage", "ListAgents"})

    def test_default_cache_is_separate_for_independent_repositories(self):
        self.env.pop("MARSHAL_SWEEP_CACHE")
        other = os.path.join(self.tmp, "second")
        self.git(self.tmp, "clone", "-q", self.root, other)
        self.git(other, "remote", "add", "github", self.remote)
        self.assertEqual(self.sweep().returncode, 0, read(self.log))
        r = subprocess.run([self.script("sweep.sh", other)], env=self.env, timeout=60)
        self.assertEqual(r.returncode, 0, read(self.log))
        first, second = self.calls()
        self.assertNotEqual(first["cwd"], second["cwd"])
        for call, root in ((first, self.root), (second, other)):
            self.assertEqual(
                self.git(call["cwd"], "rev-parse", "--path-format=absolute", "--git-common-dir"),
                os.path.join(root, ".git"),
            )

    def test_worktree_override_cannot_reset_the_owners_checkout(self):
        path = os.path.join(self.root, "state", "watch.md")
        write(path, "owner's uncommitted work\n")
        r = self.sweep(MARSHAL_SWEEP_WORKTREE=self.root)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(read(path), "owner's uncommitted work\n")
        self.assertEqual(self.calls(), [])

    def test_a_detached_worktree_the_sweep_did_not_make_is_never_reset(self):
        owners = os.path.join(self.tmp, "owners-wt")
        self.git(self.root, "worktree", "add", "-q", "--detach", owners, "main")
        write(os.path.join(owners, "state", "watch.md"), "owner's uncommitted work\n")
        write(os.path.join(owners, "scratch.txt"), "untracked\n")
        status = self.git(owners, "status", "--porcelain")
        r = self.sweep(MARSHAL_SWEEP_WORKTREE=owners)
        self.assertEqual(r.returncode, 1, read(self.log))
        self.assertIn("worktree-refused", read(self.log))
        self.assertEqual(self.git(owners, "status", "--porcelain"), status)
        self.assertEqual(read(os.path.join(owners, "scratch.txt")), "untracked\n")
        self.assertEqual(self.calls(), [])

    def test_runs_one_headless_pass_with_the_prompt_file_and_scoped_settings(self):
        r = self.sweep()
        self.assertEqual(r.returncode, 0, read(self.log))
        [call] = self.calls()
        self.assertEqual(
            call["argv"],
            [
                "-p",
                sent_prompt(read(self.script("sweep-prompt.md"))) + "\n\n" + FACTS,
                "--model",
                "sonnet",
                "--settings",
                self.script("sweep-settings.json"),
                "--setting-sources",
                "",
                "--permission-mode",
                "default",
                "--strict-mcp-config",
                "--disable-slash-commands",
                "--tools",
                "Read,Glob,Grep,Edit,Bash,SendMessage,ListAgents",
            ],
        )
        self.assertEqual(call["cwd"], self.wt)  # the sweep's own worktree
        self.assertFalse(any("dangerously" in a for a in call["argv"]))
        log = read(self.log)
        self.assertIn("fire-start", log)
        self.assertIn("fire-end rc=0", log)
        self.assertEqual(r.stdout + r.stderr, "")  # everything goes to the log

    def test_an_edited_prompt_file_is_what_the_next_fire_sends(self):
        write(self.script("sweep-prompt.md"), "Different prompt for this test.\n")
        self.sweep()
        self.assertEqual(
            self.calls()[0]["argv"][1], "Different prompt for this test.\n\n" + FACTS
        )

    def test_fires_never_overlap(self):
        first = subprocess.Popen(
            [self.script("sweep.sh")], env=dict(self.env, FAKE_CLAUDE_SLEEP="3")
        )
        deadline = time.monotonic() + 15
        while (
            not os.path.exists(os.path.join(self.fake_dir, "started"))
            and time.monotonic() < deadline
        ):
            time.sleep(0.05)
        start = time.monotonic()
        second = self.sweep()
        self.assertLess(time.monotonic() - start, 2)
        self.assertEqual(second.returncode, 0)
        self.assertEqual(first.wait(timeout=30), 0)
        self.assertEqual(len(self.calls()), 1)
        self.assertIn("fire-skipped reason=previous-sweep-running", read(self.log))
        self.assertEqual(
            self.sweep().returncode, 0
        )  # the lock is free again afterwards
        self.assertEqual(len(self.calls()), 2)

    def test_a_hung_pass_is_stopped_at_the_time_limit(self):
        start = time.monotonic()
        r = self.sweep(FAKE_CLAUDE_SLEEP="60", MARSHAL_SWEEP_TIMEOUT="1")
        self.assertLess(time.monotonic() - start, 15)
        self.assertEqual(r.returncode, 124)
        self.assertIn("fire-end rc=124", read(self.log))

    def test_a_failing_pass_is_logged_with_its_exit_code(self):
        r = self.sweep(FAKE_CLAUDE_RC="3")
        self.assertEqual(r.returncode, 3)
        self.assertIn("fire-end rc=3", read(self.log))

    def test_missing_prompt_or_settings_runs_nothing(self):
        for name in ("sweep-prompt.md", "sweep-settings.json"):
            with self.subTest(name=name):
                saved = read(self.script(name))
                os.remove(self.script(name))
                r = self.sweep()
                self.assertNotEqual(r.returncode, 0)
                self.assertEqual(self.calls(), [])
                self.assertIn("fire-failed", read(self.log))
                write(self.script(name), saved)

    def test_the_disabled_session_restart_never_reaches_claude(self):
        self.assertIn(
            "DISABLED-IN-PUBLIC: session restart", read(self.script("sweep-prompt.md"))
        )
        self.assertEqual(self.sweep().returncode, 0, read(self.log))
        prompt = self.calls()[0]["argv"][1]
        for text in (
            "DISABLED-IN-PUBLIC",
            "restart",
            "compactions.md",
            "Handoff due",
            "<!--",
        ):
            self.assertNotIn(text, prompt)
        self.assertIn(
            "5. Something needs the owner", prompt
        )  # the steps around it stay
        self.assertIn("7. You have no permission", prompt)
        self.assertIn('A "heartbeat" change', prompt)

    def test_user_settings_load_only_when_asked_and_the_value_is_checked(self):
        r = self.sweep(MARSHAL_SWEEP_SETTING_SOURCES="user,project,local")
        self.assertEqual(r.returncode, 0, read(self.log))
        argv = self.calls()[0]["argv"]
        self.assertEqual(
            argv[argv.index("--setting-sources") + 1], "user,project,local"
        )
        for bad in ("", "user,,project", "user project", "all", "user;rm -rf /"):
            with self.subTest(value=bad):
                r = self.sweep(MARSHAL_SWEEP_SETTING_SOURCES=bad)
                if bad == "":  # empty means the default
                    self.assertEqual(r.returncode, 0, read(self.log))
                    argv = self.calls()[-1]["argv"]
                    self.assertEqual(
                        argv[argv.index("--setting-sources") + 1], ""
                    )
                    continue
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("fire-failed reason=bad-setting-sources", read(self.log))
        self.assertEqual(len(self.calls()), 2)

    def test_the_run_gets_the_owners_time_zone_and_no_settings_means_no_run(self):
        probe = os.path.join(self.tmp, "bin", "claude-tz")
        write(probe, '#!/bin/sh\nif [ "$1" = --version ]; then echo "2.1.312 (Claude Code)"; exit 0; fi\necho "$TZ" > "$FAKE_CLAUDE_DIR/tz"\n', 0o755)
        self.assertEqual(
            self.sweep(MARSHAL_SWEEP_CLAUDE=probe).returncode, 0, read(self.log)
        )
        self.assertEqual(
            read(os.path.join(self.fake_dir, "tz")).strip(), "Europe/Berlin"
        )
        os.remove(os.path.join(self.root, "config", "marshal.json"))
        r = self.sweep()
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.calls(), [])
        log = read(self.log)
        self.assertIn("no settings file", log)
        self.assertIn("config/marshal.json", log)
        self.assertIn("fire-failed reason=no-timezone-setting", log)

    def test_unchanged_starts_no_claude_and_queues_one_log_line(self):
        self.precheck_says("unchanged 21\n" + FACTS + "\n")
        head = self.git(self.root, "rev-parse", "HEAD")
        r = self.sweep()
        self.assertEqual(r.returncode, 0, read(self.log))
        self.assertEqual(self.calls(), [])
        [line] = read(self.pending).splitlines()
        self.assertRegex(line, PENDING_LINE)
        self.assertEqual(
            self.git(self.root, "rev-parse", "HEAD"), head
        )  # no commit yet
        self.assertIn("precheck=unchanged", read(self.log))
        self.precheck_says("unchanged unknown\n")
        self.sweep()
        self.assertEqual(self.calls(), [])
        self.assertTrue(
            read(self.pending).splitlines()[1].endswith("no change, usage unknown")
        )

    def test_changed_puts_the_facts_after_the_prompt(self):
        facts = (
            '## Precheck facts\n\n```json\n{"kind": "status", "session": "[SS] X"}\n```'
        )
        self.precheck_says("changed 22\n" + facts + "\n")
        self.sweep()
        [call] = self.calls()
        prompt = sent_prompt(read(self.script("sweep-prompt.md")))
        self.assertEqual(call["argv"][1], prompt + "\n\n" + facts)
        self.assertIn("precheck=changed", read(self.log))

    def test_a_failed_verdict_runs_claude_with_the_facts_it_could_read(self):
        facts = "## Precheck facts\n\nThe precheck failed: it could not read these facts\n\n- x"
        self.precheck_says("failed 21\n" + facts + "\n")
        self.sweep()
        [call] = self.calls()
        prompt = sent_prompt(read(self.script("sweep-prompt.md")))
        self.assertEqual(call["argv"][1], prompt + "\n\n" + facts)
        self.assertIn("precheck=failed", read(self.log))

    def test_a_failed_precheck_runs_the_full_sweep(self):
        cases = {
            "exit 1 even though it said unchanged": {
                "out": "unchanged 21\n",
                "FAKE_PRECHECK_RC": "1",
            },
            "no output": {"out": ""},
            "an unknown verdict": {"out": "maybe 21\n"},
            "changed without facts": {"out": "changed 21\n"},
            "too slow": {
                "out": "unchanged 21\n",
                "FAKE_PRECHECK_SLEEP": "30",
                "MARSHAL_PRECHECK_TIMEOUT": "1",
            },
        }
        for label, case in cases.items():
            with self.subTest(label):
                before = len(self.calls())
                self.precheck_says(case.pop("out"))
                start = time.monotonic()
                r = self.sweep(**case)
                self.assertLess(time.monotonic() - start, 20)
                self.assertEqual(r.returncode, 0, read(self.log))
                self.assertEqual(len(self.calls()), before + 1)
                prompt = self.calls()[-1]["argv"][1]
                self.assertIn("## Precheck facts", prompt)
                self.assertIn("The precheck failed this time", prompt)
                self.assertFalse(os.path.exists(self.pending))

    def test_no_sweep_worktree_means_no_pass_and_no_main_checkout_fallback(self):
        blocker = os.path.join(self.tmp, "a-file")
        write(blocker, "not a folder\n")
        snap = os.path.join(self.cache, "snapshot.json")
        write(snap, "{}")
        r = self.sweep(MARSHAL_SWEEP_WORKTREE=os.path.join(blocker, "wt"))
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.calls(), [])
        self.assertIn("fire-failed reason=no-sweep-worktree", read(self.log))
        self.assertFalse(os.path.exists(snap))

    def test_a_failed_pass_drops_the_snapshot_so_the_next_fire_runs_claude(self):
        snap = os.path.join(self.cache, "snapshot.json")
        write(snap, "{}")
        self.assertEqual(self.sweep().returncode, 0)
        self.assertTrue(os.path.exists(snap))
        self.assertEqual(self.sweep(FAKE_CLAUDE_RC="3").returncode, 3)
        self.assertFalse(os.path.exists(snap))


class SweepPendingTests(FakeSweep):
    """Pending no-change lines and the pass's commits reach github main from the sweep's own
    worktree, never from the main checkout."""

    def remote_log(self):
        return self.git(self.remote, "show", "main:state/loop-log.md").splitlines()

    def test_pending_lines_are_committed_when_the_next_claude_pass_runs(self):
        self.precheck_says("unchanged 21\n")
        self.sweep()
        self.sweep()
        self.assertEqual(self.remote_log(), ["# Log", "- earlier"])
        self.precheck_says("changed 21\n" + FACTS + "\n")
        r = self.sweep()
        self.assertEqual(r.returncode, 0, read(self.log))
        log = self.remote_log()
        self.assertEqual(log[:2], ["# Log", "- earlier"])
        self.assertEqual(len(log), 4)
        for line in log[2:]:
            self.assertRegex(line, PENDING_LINE)
        self.assertEqual(
            self.git(self.remote, "log", "-1", "--format=%s", "main"),
            "state/loop-log.md:3-4",
        )
        self.assertFalse(os.path.exists(self.pending))
        self.assertEqual(len(self.calls()), 1)

    def test_pending_lines_are_committed_once_the_oldest_is_an_hour_old(self):
        self.precheck_says("unchanged 21\n")
        self.sweep()
        self.assertEqual(len(self.remote_log()), 2)  # the first line waits
        write(os.path.join(self.cache, "pending-since"), str(int(time.time()) - 3600))
        r = self.sweep()
        self.assertEqual(r.returncode, 0, read(self.log))
        self.assertEqual(len(self.remote_log()), 4)
        self.assertFalse(os.path.exists(self.pending))
        self.sweep()  # a new batch starts its own hour
        self.assertEqual(len(self.remote_log()), 4)
        self.assertEqual(len(read(self.pending).splitlines()), 1)
        self.assertEqual(self.calls(), [])

    def test_lines_are_kept_when_the_pull_fails_and_claude_still_runs(self):
        self.precheck_says("unchanged 21\n")
        self.sweep()
        self.git(self.root, "remote", "set-url", "github", "/nonexistent/remote.git")
        self.precheck_says("changed 21\n" + FACTS + "\n")
        r = self.sweep()
        self.assertEqual(r.returncode, 0, read(self.log))
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(len(read(self.pending).splitlines()), 1)
        self.assertIn("pending-kept reason=fetch-failed", read(self.log))
        for checkout in (self.root, self.wt):
            self.assertEqual(
                read(os.path.join(checkout, "state", "loop-log.md")),
                "# Log\n- earlier\n",
            )

    def test_a_failed_flush_keeps_the_lines_pending_and_no_local_commit(self):
        self.precheck_says("unchanged 21\n")
        self.sweep()
        hook = os.path.join(self.remote, "hooks", "pre-receive")
        write(hook, "#!/bin/sh\nexit 1\n", 0o755)  # every push refused
        self.precheck_says("changed 21\n" + FACTS + "\n")
        snap = os.path.join(self.cache, "snapshot.json")
        write(snap, "{}")
        r = self.sweep(COMMIT_STATE_TRIES="1")
        self.assertEqual(r.returncode, 0, read(self.log))
        self.assertFalse(os.path.exists(snap))  # the next fire runs the full sweep
        self.assertEqual(len(read(self.pending).splitlines()), 1)
        self.assertEqual(
            self.git(self.wt, "rev-list", "refs/remotes/github/main..HEAD"), ""
        )
        self.assertEqual(self.git(self.wt, "status", "--porcelain"), "")
        os.remove(hook)
        r = self.sweep()
        self.assertEqual(r.returncode, 0, read(self.log))
        log = self.remote_log()
        self.assertEqual(len(log), 3)  # the line once, not twice
        self.assertRegex(log[2], PENDING_LINE)
        self.assertFalse(os.path.exists(self.pending))

    def test_a_stalled_flush_is_stopped_and_never_blocks_later_fires(self):
        """A commit hook (or signing step) that hangs and ignores SIGTERM: the flush is stopped at
        its time limit, what it started is killed, and the lines wait for the next fire."""
        pid_file = os.path.join(self.tmp, "hook.pid")
        hook = os.path.join(self.root, ".git", "hooks", "pre-commit")
        write(hook, f'#!/bin/sh\necho $$ > "{pid_file}"\ntrap "" TERM\nexec sleep 120\n', 0o755)
        snap = os.path.join(self.cache, "snapshot.json")
        self.precheck_says("unchanged 21\n")
        self.sweep()
        write(os.path.join(self.cache, "pending-since"), str(int(time.time()) - 3600))
        write(snap, "{}")
        try:
            started = time.monotonic()
            r = subprocess.run([self.script("sweep.sh")], timeout=40, check=False,
                               env=dict(self.env, MARSHAL_SWEEP_PUBLISH_TIMEOUT="2"))
            self.assertLess(time.monotonic() - started, 25)
            self.assertEqual(r.returncode, 0, read(self.log))
            self.assertIn("pending-kept reason=publish-timed-out", read(self.log))
            self.assertEqual(len(read(self.pending).splitlines()), 2)
            self.assertFalse(os.path.exists(snap))
            pid = int(read(pid_file))
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and process_alive(pid):
                time.sleep(0.05)
            self.assertFalse(process_alive(pid), "the stalled hook outlived the flush")
        finally:
            if os.path.exists(pid_file) and process_alive(int(read(pid_file))):
                os.kill(int(read(pid_file)), 9)
        os.remove(hook)
        r = self.sweep()
        self.assertEqual(r.returncode, 0, read(self.log))
        self.assertNotIn("fire-skipped", read(self.log))
        self.assertEqual(len(self.remote_log()), 5)
        self.assertFalse(os.path.exists(self.pending))

    def overdue_line_and_waiting_message(self):
        """One pending line over an hour old, and a message that makes an unchanged fire start claude."""
        self.precheck_says("unchanged 21\n")
        self.sweep()
        write(os.path.join(self.cache, "pending-since"), str(int(time.time()) - 3600))
        write(os.path.join(self.cache, "pending-messages", "note.md"), "hello\n")

    def first_publication(self, before, action):
        """The sweep's worktree runs a commit-state.sh that, the first time only, runs action just
        before the line that starts with before; every later time it is the real one."""
        path = self.script("commit-state.sh")
        done = os.path.join(self.tmp, "first-publication")
        text = read(path)
        self.assertEqual(text.count("\n" + before), 1)
        once = f'[ -e "{done}" ] || {{ touch "{done}"; {action}; }}'
        write(path, text.replace("\n" + before, f"\n{once}\n{before}"), 0o755)
        self.git(self.root, "commit", "-q", "-am", "commit tool")
        self.git(self.root, "push", "-q", "github", "main")

    def assert_the_two_lines_land_once(self):
        """After one more fire the two fires' two lines are on github main and nothing waits."""
        self.precheck_says("changed 21\n" + FACTS + "\n")
        self.assertEqual(self.sweep().returncode, 0, read(self.log))
        lines = [ln for ln in self.remote_log() if "(precheck)" in ln]
        self.assertEqual(len(lines), 2, self.remote_log())
        self.assertFalse(os.path.exists(self.pending))
        self.assertFalse(os.path.exists(os.path.join(self.cache, "pending-since")))

    def test_a_flush_that_failed_is_not_tried_again_in_the_same_fire(self):
        """The first try is stopped before it commits, so its lines are still in the worktree; a
        second try would add them again and publish them twice."""
        self.first_publication("git add --", "exec sleep 60")
        self.overdue_line_and_waiting_message()
        r = self.sweep(MARSHAL_SWEEP_PUBLISH_TIMEOUT="2")
        self.assertEqual(r.returncode, 0, read(self.log))
        self.assertEqual(read(self.log).count("pending-kept"), 1, read(self.log))
        self.assertEqual(len(self.calls()), 1)  # the message still went out
        self.assert_the_two_lines_land_once()

    def test_a_push_that_landed_but_reported_a_failure_is_not_published_again(self):
        self.first_publication("for ((i = 1;", "git push -q github HEAD:main; exit 1")
        self.overdue_line_and_waiting_message()
        self.assertEqual(self.sweep().returncode, 0, read(self.log))
        self.assertIn("pending-kept reason=commit-or-push-failed", read(self.log))
        self.assert_the_two_lines_land_once()

    def test_a_push_that_landed_before_the_flush_was_stopped_is_not_published_again(self):
        self.first_publication("for ((i = 1;", "git push -q github HEAD:main; exec sleep 60")
        self.overdue_line_and_waiting_message()
        r = self.sweep(MARSHAL_SWEEP_PUBLISH_TIMEOUT="5")
        self.assertEqual(r.returncode, 0, read(self.log))
        self.assertIn("pending-kept reason=publish-timed-out", read(self.log))
        self.assert_the_two_lines_land_once()

    def test_lines_the_pass_published_after_a_stopped_flush_are_not_published_again(self):
        """The pass commits state/loop-log.md with the lines the stopped flush left in it."""
        self.first_publication("git add --", "exec sleep 60")
        self.overdue_line_and_waiting_message()
        r = self.sweep(MARSHAL_SWEEP_PUBLISH_TIMEOUT="2", FAKE_CLAUDE_WRITE="- pass note")
        self.assertEqual(r.returncode, 0, read(self.log))
        self.assertEqual(self.remote_log().count("- pass note"), 1)
        self.assert_the_two_lines_land_once()

    def test_leftovers_in_the_worktree_never_reach_a_later_fire(self):
        self.sweep()  # makes the worktree
        write(
            os.path.join(self.wt, "state", "loop-log.md"), "# Log\n- half-done edit\n"
        )
        self.git(self.wt, "commit", "-q", "-am", "stranded local commit")
        r = self.sweep(FAKE_CLAUDE_WRITE="- next pass")
        self.assertEqual(r.returncode, 0, read(self.log))
        self.assertEqual(
            self.git(self.remote, "show", "main:state/loop-log.md"),
            "# Log\n- earlier\n- next pass",
        )

    def test_a_failed_commit_in_a_clean_pass_drops_the_snapshot(self):
        snap = os.path.join(self.cache, "snapshot.json")
        hook = os.path.join(self.remote, "hooks", "pre-receive")
        write(hook, "#!/bin/sh\nexit 1\n", 0o755)
        write(snap, "{}")
        r = self.sweep(FAKE_CLAUDE_WRITE="- note", COMMIT_STATE_TRIES="1")
        self.assertEqual(r.returncode, 0, read(self.log))  # claude itself exited 0
        self.assertNotEqual(read(os.path.join(self.fake_dir, "commit-rc")), "0")
        self.assertFalse(os.path.exists(snap))
        os.remove(hook)
        write(snap, "{}")
        r = self.sweep(
            FAKE_CLAUDE_WRITE="- edited, never committed", FAKE_CLAUDE_EDIT_ONLY="1"
        )
        self.assertEqual(r.returncode, 0, read(self.log))
        self.assertFalse(os.path.exists(snap))
        self.assertIn("publish-incomplete", read(self.log))

    def test_a_failed_message_waits_and_the_next_fire_delivers_it(self):
        snap = os.path.join(self.cache, "snapshot.json")
        write(snap, "{}")
        r = self.sweep(FAKE_CLAUDE_MESSAGE="PR 7 needs Alex", FAKE_SEND_FAILS="1")
        self.assertEqual(r.returncode, 0, read(self.log))
        box = os.path.join(self.cache, "pending-messages")
        [name] = os.listdir(box)
        self.assertRegex(name, r"^\d{8}T\d{6}Z-\w+\.md$")
        self.assertEqual(read(os.path.join(box, name)), "PR 7 needs Alex\n")
        self.assertFalse(os.path.exists(snap))
        # Next fire: the precheck finds nothing new, but a message waits, so claude runs.
        write(snap, "{}")
        self.precheck_says("unchanged 21\n")
        r = self.sweep(FAKE_CLAUDE_MESSAGE="new note")
        self.assertEqual(r.returncode, 0, read(self.log))
        self.assertEqual(len(self.calls()), 2)
        self.assertIn("## Pending messages", self.calls()[1]["argv"][1])
        delivered = read(os.path.join(self.fake_dir, "delivered.txt"))
        self.assertIn("PR 7 needs Alex", delivered)
        self.assertEqual(os.listdir(box), [])
        self.assertTrue(os.path.exists(snap))
        self.sweep()  # nothing waits any more: no claude
        self.assertEqual(len(self.calls()), 2)

    def test_the_sweep_never_touches_the_main_checkout(self):
        # The owner's checkout: another branch, a local commit, unsent edits and a new file.
        self.git(self.root, "switch", "-q", "-c", "feature")
        write(os.path.join(self.root, "notes.txt"), "mine\n")
        self.git(self.root, "add", "notes.txt")
        self.git(self.root, "commit", "-q", "-m", "local work")
        write(os.path.join(self.root, "state", "loop-log.md"), "# Log\n- unsent edit\n")
        write(os.path.join(self.root, "scratch.txt"), "untracked\n")
        head = self.git(self.root, "rev-parse", "HEAD")
        status = self.git(self.root, "status", "--porcelain")
        self.precheck_says("unchanged 21\n")
        self.sweep()
        self.precheck_says("changed 21\n" + FACTS + "\n")
        r = self.sweep(FAKE_CLAUDE_WRITE="- pass note")
        self.assertEqual(r.returncode, 0, read(self.log))
        [call] = self.calls()
        self.assertEqual(call["cwd"], self.wt)
        log = self.remote_log()
        self.assertEqual(len(log), 4)
        self.assertRegex(log[2], PENDING_LINE)
        self.assertEqual(log[3], "- pass note")
        self.assertEqual(
            self.git(self.root, "rev-parse", "--abbrev-ref", "HEAD"), "feature"
        )
        self.assertEqual(self.git(self.root, "rev-parse", "HEAD"), head)
        self.assertEqual(self.git(self.root, "status", "--porcelain"), status)
        self.assertEqual(
            read(os.path.join(self.root, "state", "loop-log.md")),
            "# Log\n- unsent edit\n",
        )
        self.assertEqual(self.git(self.wt, "rev-parse", "--abbrev-ref", "HEAD"), "HEAD")
        self.assertEqual(
            self.git(self.wt, "rev-parse", "HEAD"),
            self.git(self.remote, "rev-parse", "main"),
        )

    def test_a_push_by_someone_else_between_fires_is_kept(self):
        self.sweep(FAKE_CLAUDE_WRITE="- first pass")
        other = os.path.join(self.tmp, "other")
        self.git(self.tmp, "clone", "-q", self.remote, other)
        write(os.path.join(other, "state", "inbox.md"), "from the live Marshal\n")
        self.git(other, "add", ".")
        self.git(other, "commit", "-q", "-m", "inbox")
        self.git(other, "push", "-q", "origin", "main")
        r = self.sweep(FAKE_CLAUDE_WRITE="- second pass")
        self.assertEqual(r.returncode, 0, read(self.log))
        self.assertEqual(
            self.git(self.remote, "show", "main:state/inbox.md"),
            "from the live Marshal",
        )
        self.assertEqual(
            self.git(self.remote, "show", "main:state/loop-log.md"),
            "# Log\n- earlier\n- first pass\n- second pass",
        )


class SweepPrecheckTests(Repo):
    """sweep.sh with the real precheck.py on fixture folders (no fake precheck)."""

    def setUp(self):
        super().setUp()
        self.add_remote()
        self.system = System(os.path.join(self.tmp, "system"))
        self.system.session(1, name="[AT] BUILD: precheck e2e -srv")
        self.system.prs({5: 1})
        self.fake_dir = os.path.join(self.tmp, "fake")
        os.makedirs(self.fake_dir)
        fake = os.path.join(self.tmp, "bin", "claude")
        write(fake, f"#!{sys.executable}\n" + FAKE_CLAUDE.split("\n", 1)[1], 0o755)
        self.log = os.path.join(self.tmp, "sweep.log")
        self.env.update(
            {
                k: v
                for k, v in self.system.env().items()
                if k.startswith(("MARSHAL_PRECHECK_", "FAKE_"))
            }
        )
        self.env.update(
            MARSHAL_PRECHECK_REPO=self.root,
            MARSHAL_SWEEP_CLAUDE=fake,
            MARSHAL_SWEEP_LOG=self.log,
            FAKE_CLAUDE_DIR=self.fake_dir,
        )

    def sweep(self):
        r = subprocess.run(
            [self.script("sweep.sh")],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        self.assertEqual(r.returncode, 0, read(self.log))
        path = os.path.join(self.fake_dir, "calls.jsonl")
        return (
            [json.loads(ln) for ln in read(path).splitlines()]
            if os.path.exists(path)
            else []
        )

    def test_a_failed_commit_then_a_clean_exit_means_a_full_sweep_next_fire(self):
        self.assertEqual(len(self.sweep()), 1)  # first fire: no snapshot yet
        self.assertEqual(len(self.sweep()), 1)  # quiet
        hook = os.path.join(self.remote, "hooks", "pre-receive")
        write(hook, "#!/bin/sh\nexit 1\n", 0o755)
        self.system.say(1, "Which option, 1a or 1b?", uuid="e2e-3")
        self.env.update(FAKE_CLAUDE_WRITE="- note", COMMIT_STATE_TRIES="1")
        self.assertEqual(
            len(self.sweep()), 2
        )  # changed; its commit fails, claude exits 0
        os.remove(hook)
        del self.env["FAKE_CLAUDE_WRITE"]
        calls = self.sweep()  # nothing new, yet the failed publish forces a full sweep
        self.assertEqual(len(calls), 3)
        self.assertIn('{"kind": "no-previous-snapshot"}', calls[2]["argv"][1])

    def test_the_snapshot_and_changes_reach_claude_and_a_quiet_fire_skips_it(self):
        [first] = self.sweep()
        prompt = first["argv"][1]
        self.assertTrue(prompt.startswith(OWNER_PROMPT))
        self.assertIn('{"kind": "no-previous-snapshot"}', prompt)
        self.assertIn('"name": "[AT] BUILD: precheck e2e -srv"', prompt)
        self.assertIn('"unresolved_threads": 1', prompt)
        self.assertEqual(len(self.sweep()), 1)  # nothing changed: no second pass
        self.system.say(1, "Which option, 1a or 1b?", uuid="e2e-2")
        calls = self.sweep()
        self.assertEqual(len(calls), 2)
        prompt = calls[1]["argv"][1]
        self.assertIn(
            '"kind": "new-message", "session": "[AT] BUILD: precheck e2e -srv"',
            prompt,
        )
        self.assertIn('"last_assistant_text": "Which option, 1a or 1b?"', prompt)


class PendingMessageTests(Repo):
    """pending-message.sh: messages to the live Marshal that could not be delivered yet."""

    def setUp(self):
        super().setUp()
        self.cache = os.path.join(self.tmp, "cache")
        self.box = os.path.join(self.cache, "pending-messages")

    def tool(self, *args):
        return subprocess.run(
            [self.script("pending-message.sh"), *args],
            env=dict(self.env, MARSHAL_SWEEP_CACHE=self.cache),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )

    def test_save_list_done(self):
        snap = os.path.join(self.cache, "snapshot.json")
        write(snap, "{}")
        r = self.tool("save", "First: PR 7 needs Alex")
        self.assertEqual(r.returncode, 0, r.stderr)
        first = r.stdout.strip()
        self.assertFalse(os.path.exists(snap))  # the next fire runs the full sweep
        second = self.tool("save", "Second\nwith two lines").stdout.strip()
        self.assertNotEqual(first, second)
        listing = self.tool("list").stdout
        self.assertIn(f"=== {first}\nFirst: PR 7 needs Alex\n", listing)
        self.assertIn(f"=== {second}\nSecond\nwith two lines\n", listing)
        self.assertEqual(self.tool("done", first).returncode, 0)
        self.assertEqual(os.listdir(self.box), [second])

    def test_done_removes_only_a_pending_message_by_its_name(self):
        name = self.tool("save", "keep me").stdout.strip()
        outside = os.path.join(self.cache, "snapshot.json")
        write(outside, "{}")
        for bad in ("../snapshot.json", "snapshot.json", "", "x.md", name + "/x", "*"):
            with self.subTest(bad=bad):
                self.assertNotEqual(self.tool("done", bad).returncode, 0)
        self.assertTrue(os.path.exists(outside))
        self.assertEqual(os.listdir(self.box), [name])
        self.assertNotEqual(self.tool("save", "").returncode, 0)  # nothing to save
        self.assertNotEqual(self.tool("delete-all").returncode, 0)


class PromptAndSettingsTests(unittest.TestCase):
    def test_every_tool_call_has_a_deny_only_policy_guard(self):
        settings = json.loads(read(os.path.join(here, "sweep-settings.json")))
        hooks = settings.get("hooks", {}).get("PreToolUse", [])
        self.assertTrue(hooks, "an allow list does not restrict built-in read-only commands")
        self.assertEqual(hooks[0]["matcher"], "*")
        self.assertIn("MARSHAL_SWEEP_GUARD", hooks[0]["hooks"][0]["command"])
        self.assertEqual(hooks[0]["hooks"][0]["onFailure"], "block")

    def test_the_prompt_starts_with_the_readmes_sweep_prompt_word_for_word(self):
        self.assertTrue(
            read(os.path.join(here, "sweep-prompt.md")).startswith(OWNER_PROMPT + "\n")
        )

    def test_reads_outside_the_worktree_are_scoped_to_session_records(self):
        perms = json.loads(read(os.path.join(here, "sweep-settings.json")))[
            "permissions"
        ]
        reads = [a for a in perms["allow"] if a.startswith(("Read", "Glob", "Grep"))]
        self.assertEqual(
            reads, ["Read(~/.claude/projects/**)", "Read(~/.claude/sessions/**)"]
        )
        self.assertNotIn("WebFetch", perms["allow"])
        self.assertNotIn("mcp", " ".join(perms["allow"]).lower())

    def test_settings_are_scoped_and_never_bypass(self):
        text = read(os.path.join(here, "sweep-settings.json"))
        perms = json.loads(text)["permissions"]
        self.assertNotIn("dangerously", text)
        self.assertEqual(perms["defaultMode"], "default")
        self.assertEqual(perms["disableBypassPermissionsMode"], "disable")
        allow = perms["allow"]
        for broad in (
            "Bash",
            "Bash(*)",
            "Edit",
            "Write",
            "Bash(git *)",
            "Bash(gh *)",
            "Bash(tmux *)",
        ):
            self.assertNotIn(broad, allow)
        edits = [a for a in allow if a.startswith(("Edit", "Write"))]
        # Single writer: the sweep only appends to the loop log; all else goes to Marshal.
        self.assertEqual(edits, ["Edit(state/loop-log.md)"])
        # Claude Code matches file paths only through Edit(path) and Read(path) rules; a
        # Write(path), NotebookEdit(path), MultiEdit(path) or Glob(path) rule never matches.
        for rule in allow + perms["deny"]:
            with self.subTest(rule=rule):
                self.assertFalse(
                    rule.startswith(("Write(", "NotebookEdit(", "MultiEdit(", "Glob("))
                )
        for needed in (
            "SendMessage",
            "ListAgents",
            "Bash(scripts/marshal/commit-state.sh *)",
            "Bash(scripts/marshal/pending-message.sh *)",
            "Bash(tmux capture-pane *)",
            "Bash(git pull --rebase github main)",
        ):
            self.assertIn(needed, allow)
        # Git writes only through commit-state.sh; no argument-wide git or date rules.
        for rule in allow:
            with self.subTest(rule=rule):
                for banned in (
                    "git add",
                    "git commit",
                    "git push",
                    "git -C",
                    "git branch",
                    "date *",
                    "date -s",
                ):
                    self.assertNotIn(banned, rule)
                if rule.startswith("Bash(git"):
                    self.assertNotIn("*", rule)
        for denied in (
            "Read(~/.ssh/**)",
            "Read(~/.claude/.credentials.json)",
            "Bash(tmux send-keys *)",
            "Bash(git push *)",
            "Bash(date --set *)",
        ):
            self.assertIn(denied, perms["deny"])


class SweepGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, "worktree")
        self.home = os.path.join(self.tmp.name, "home")
        os.makedirs(self.root)
        os.makedirs(self.home)

    def allowed(self, tool, payload):
        guard = os.path.join(here, "sweep-guard.py")
        self.assertTrue(os.path.isfile(guard), "missing fail-closed tool guard")
        result = subprocess.run(
            [sys.executable, "-I", guard],
            input=json.dumps({"tool_name": tool, "tool_input": payload, "cwd": self.root}),
            env=dict(os.environ, HOME=self.home, MARSHAL_SWEEP_ROOT=self.root),
            capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout or "{}")
        decision = output.get("hookSpecificOutput", {}).get("permissionDecision")
        self.assertNotEqual(decision, "allow", "the guard must never grant permission")
        return decision != "deny"

    def test_allowed_operations_keep_the_normal_permission_check(self):
        for command in ("date", "date -u", "git status", "git pull --rebase github main",
                        "tmux capture-pane -e -p -t %1 -S -100", "tmux list-windows -a",
                        "gh pr view 4 --repo acme/widgets --json title,body",
                        shlex.join(["scripts/marshal/pending-message.sh", "save", "owner's text; $HOME"]),
                        "scripts/marshal/commit-state.sh -m heartbeat state/loop-log.md"):
            with self.subTest(command=command):
                self.assertTrue(self.allowed("Bash", {"command": command}))
        for tool, args in (("Read", {"file_path": "state/watch.md"}),
                           ("Read", {"file_path": self.home + "/.claude/projects/a/b.jsonl"}),
                           ("Edit", {"file_path": "state/loop-log.md"}),
                           ("Grep", {"pattern": "hello"}), ("Glob", {"pattern": "state/*.md"}),
                           ("ListAgents", {}), ("SendMessage", {"message": "hello"})):
            self.assertTrue(self.allowed(tool, args), (tool, args))

    def test_blocks_shell_and_tmux_command_chaining_and_unlisted_commands(self):
        for command in ("cat .env", "env", "git status; id", "date > state/watch.md",
                        "date $(id)", "tmux capture-pane -p -t %1 \\; kill-server",
                        "tmux capture-pane -t %1", "gh pr view 4 --web", "python3 -c pass"):
            with self.subTest(command=command):
                self.assertFalse(self.allowed("Bash", {"command": command}))
        self.assertFalse(self.allowed("Bash", {"command": "date", "run_in_background": True}))
        self.assertFalse(self.allowed("Agent", {"prompt": "edit another file"}))
        self.assertFalse(self.allowed("mcp__remote__anything", {}))

    def test_github_filters_cannot_read_the_cron_login_environment(self):
        for flags in ("--jq env", "--jq=env", "-q env", "-qenv", "-cqenv"):
            with self.subTest(flags=flags):
                command = "gh pr view 4 --json title " + flags
                self.assertFalse(self.allowed("Bash", {"command": command}))

    def test_blocks_secret_paths_escape_globs_and_symlinks(self):
        for path in (".env", "config/login.env", self.home + "/.ssh/key", "../outside"):
            with self.subTest(path=path):
                self.assertFalse(self.allowed("Read", {"file_path": path}))
        os.symlink(self.home, os.path.join(self.root, "outside"))
        self.assertFalse(self.allowed("Read", {"file_path": "outside/private.txt"}))
        self.assertFalse(self.allowed("Edit", {"file_path": "state/watch.md"}))
        self.assertFalse(self.allowed("Glob", {"pattern": "../**"}))
        self.assertFalse(self.allowed("Grep", {"path": self.home, "pattern": "secret"}))


class CommitStateTests(Repo):
    """commit-state.sh in a checkout whose remote "github" is a local bare repository."""

    def setUp(self):
        super().setUp()
        self.remote = os.path.join(self.tmp, "remote.git")
        self.git(self.tmp, "init", "-q", "--bare", "-b", "main", self.remote)
        write(os.path.join(self.root, "state", "watch.md"), "# Watch\n")
        write(os.path.join(self.root, "state", "loop-log.md"), "# Log\n")
        write(os.path.join(self.root, "CLAUDE.md"), "# Rules\n")
        self.git(self.root, "add", ".")
        self.git(self.root, "commit", "-q", "-m", "files")
        self.git(self.root, "remote", "add", "github", self.remote)
        self.git(self.root, "push", "-q", "github", "main")

    def commit(self, *args, **extra):
        return subprocess.run(
            [self.script("commit-state.sh"), *args],
            cwd=self.tmp,
            env=dict(self.env, **extra),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    def remote_files(self):
        return self.git(self.remote, "show", "--name-only", "--format=", "main").split(
            "\n"
        )

    def test_commits_and_pushes_only_the_named_state_files(self):
        write(os.path.join(self.root, "state", "watch.md"), "# Watch\nnew\n")
        write(os.path.join(self.root, "state", "loop-log.md"), "# Log\nline\n")
        write(os.path.join(self.root, "CLAUDE.md"), "# Rules\nedited\n")
        r = self.commit("-m", "state/watch.md:2", "-m", "- note", "state/watch.md")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.remote_files(), ["state/watch.md"])
        still_modified = self.git(self.root, "diff", "--name-only").split("\n")
        self.assertEqual(sorted(still_modified), ["CLAUDE.md", "state/loop-log.md"])

    def test_overlapping_commit_helpers_wait_for_the_first_transaction(self):
        entered = os.path.join(self.tmp, "entered")
        release = os.path.join(self.tmp, "release")
        write(os.path.join(self.root, ".git", "hooks", "pre-commit"),
              f'#!/bin/sh\ntouch "{entered}"\nwhile [ ! -e "{release}" ]; do sleep 0.05; done\n', 0o755)
        write(os.path.join(self.root, "state", "watch.md"), "first writer\n")
        write(os.path.join(self.root, "state", "loop-log.md"), "second writer\n")
        first = subprocess.Popen(
            [self.script("commit-state.sh"), "-m", "first", "state/watch.md"],
            env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        second = None
        try:
            deadline = time.monotonic() + 10
            while not os.path.exists(entered) and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(os.path.exists(entered))
            second = subprocess.Popen(
                [self.script("commit-state.sh"), "-m", "second", "state/loop-log.md"],
                env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            time.sleep(0.2)
        finally:
            write(release, "release\n")
            first_out = first.communicate(timeout=20)
            second_out = second.communicate(timeout=20) if second else None
        self.assertEqual(first.returncode, 0, first_out)
        self.assertIsNotNone(second)
        self.assertEqual(second.returncode, 0, second_out)
        self.assertEqual(self.git(self.remote, "show", "main:state/watch.md"), "first writer")
        self.assertEqual(self.git(self.remote, "show", "main:state/loop-log.md"), "second writer")

    def test_a_lingering_child_of_git_never_holds_the_commit_lock(self):
        """Hooks and helpers git starts (here a post-commit and a pre-push hook that leave a
        background process behind) must not inherit the lock, or every later commit would wait."""
        pids = os.path.join(self.tmp, "lingering.pids")
        for hook in ("post-commit", "pre-push"):
            write(os.path.join(self.root, ".git", "hooks", hook),
                  f'#!/bin/sh\nsleep 30 </dev/null >/dev/null 2>&1 &\necho $! >> "{pids}"\n', 0o755)
        write(os.path.join(self.root, "state", "watch.md"), "# Watch\nmine\n")
        try:
            r = self.commit("-m", "watch", "state/watch.md")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(len(read(pids).split()), 2)  # both children are still running
            with open(os.path.join(self.root, ".git", "marshal-commit-state.lock"), "a") as fh:
                try:
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    self.fail("a process git started still holds the commit lock")
        finally:
            for pid in read(pids).split() if os.path.exists(pids) else []:
                try:
                    os.kill(int(pid), 9)
                except ProcessLookupError:
                    pass

    def test_refuses_anything_outside_state_or_not_a_plain_file(self):
        os.symlink(
            os.path.join(self.root, "CLAUDE.md"),
            os.path.join(self.root, "state", "link.md"),
        )
        before = self.git(self.remote, "rev-parse", "main")
        for path in (
            "CLAUDE.md",
            "state/../CLAUDE.md",
            "../x",
            "state/missing.md",
            "state/link.md",
            "state/sub/x.md",
            "-a",
        ):
            with self.subTest(path=path):
                r = self.commit("-m", "x", path)
                self.assertNotEqual(r.returncode, 0)
                self.assertEqual(self.git(self.remote, "rev-parse", "main"), before)
        self.assertNotEqual(self.commit("state/watch.md").returncode, 0)  # no message

    def test_a_refused_push_is_retried_after_a_rebase(self):
        other = os.path.join(self.tmp, "other")
        self.git(self.tmp, "clone", "-q", self.remote, other)
        write(os.path.join(other, "state", "inbox.md"), "from another writer\n")
        self.git(other, "add", ".")
        self.git(other, "commit", "-q", "-m", "other")
        self.git(other, "push", "-q", "origin", "main")
        write(os.path.join(self.root, "state", "watch.md"), "# Watch\nmine\n")
        r = self.commit("-m", "watch", "state/watch.md")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("attempt 2", r.stdout)
        self.assertEqual(
            self.git(self.remote, "show", "main:state/watch.md"), "# Watch\nmine"
        )
        self.assertEqual(
            self.git(self.remote, "show", "main:state/inbox.md"), "from another writer"
        )

    def test_a_push_that_keeps_failing_stops_after_the_bounded_tries(self):
        hook = os.path.join(self.remote, "hooks", "pre-receive")
        counter = os.path.join(self.tmp, "pushes")
        write(hook, f"#!/bin/sh\necho x >> {counter}\nexit 1\n", 0o755)
        write(os.path.join(self.root, "state", "watch.md"), "# Watch\nmine\n")
        r = self.commit("-m", "watch", "state/watch.md", COMMIT_STATE_TRIES="3")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("3 times", r.stderr)
        self.assertEqual(len(read(counter).splitlines()), 3)
        self.assertIn(
            "mine", self.git(self.root, "show", "HEAD:state/watch.md")
        )  # kept locally

    def test_a_rerun_with_nothing_new_still_pushes_the_earlier_commit(self):
        hook = os.path.join(self.remote, "hooks", "pre-receive")
        write(hook, "#!/bin/sh\nexit 1\n", 0o755)
        write(os.path.join(self.root, "state", "watch.md"), "# Watch\nmine\n")
        self.assertNotEqual(
            self.commit(
                "-m", "watch", "state/watch.md", COMMIT_STATE_TRIES="1"
            ).returncode,
            0,
        )
        # Push still refused: the rerun has nothing new to commit but must not report success.
        r = self.commit("-m", "watch", "state/watch.md", COMMIT_STATE_TRIES="1")
        self.assertNotEqual(r.returncode, 0)
        os.remove(hook)
        r = self.commit("-m", "watch", "state/watch.md")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(
            self.git(self.remote, "show", "main:state/watch.md"), "# Watch\nmine"
        )
        self.assertEqual(
            self.git(self.remote, "rev-parse", "main"),
            self.git(self.root, "rev-parse", "HEAD"),
        )

    def other_writer(self, path, text):
        """Another clone (the live Marshal) commits text to path and pushes it to main."""
        other = os.path.join(self.tmp, "other")
        if not os.path.exists(other):
            self.git(self.tmp, "clone", "-q", self.remote, other)
        self.git(other, "pull", "-q", "origin", "main")
        write(os.path.join(other, path), text)
        self.git(other, "add", path)
        self.git(other, "commit", "-q", "-m", "other writer")
        self.git(other, "push", "-q", "origin", "main")

    def test_two_writers_appending_to_the_log_both_land(self):
        path = os.path.join("state", "loop-log.md")
        base = read(os.path.join(self.root, path))
        self.other_writer(path, base + "- from the live Marshal\n")
        write(os.path.join(self.root, path), base + "- from the sweep\n")
        r = self.commit("-m", "log", path)
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = self.git(self.remote, "show", f"main:{path}").splitlines()
        self.assertEqual(
            sorted(lines[-2:]), ["- from the live Marshal", "- from the sweep"]
        )
        self.assertEqual(
            self.git(self.root, "rev-parse", "HEAD"),
            self.git(self.remote, "rev-parse", "main"),
        )
        self.assertEqual(self.git(self.root, "status", "--porcelain"), "")

    def detached(self):
        """The sweep's worktree: a detached checkout of main, marked as sweep.sh marks the one it
        makes (a file in the worktree's own git folder naming the worktree's path)."""
        wt = os.path.join(self.tmp, "sweep-wt")
        self.git(self.root, "worktree", "add", "-q", "--detach", wt, "main")
        mark_sweep_worktree(self, wt)
        return wt

    def commit_in(self, checkout, *args, **extra):
        return subprocess.run(
            [self.script("commit-state.sh", checkout), *args],
            env=dict(self.env, **extra),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    def test_a_failed_push_resets_the_sweep_worktree_and_drops_the_snapshot(self):
        wt = self.detached()
        cache = os.path.join(self.tmp, "cache")
        snap = os.path.join(cache, "snapshot.json")
        write(snap, "{}")
        write(
            os.path.join(self.remote, "hooks", "pre-receive"),
            "#!/bin/sh\nexit 1\n",
            0o755,
        )
        write(os.path.join(wt, "state", "loop-log.md"), "# Log\n- from the sweep\n")
        r = self.commit_in(
            wt,
            "-m",
            "log",
            "state/loop-log.md",
            COMMIT_STATE_TRIES="2",
            MARSHAL_SWEEP_CACHE=cache,
        )
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("reset", r.stderr)
        self.assertEqual(
            self.git(wt, "rev-parse", "HEAD"),
            self.git(self.remote, "rev-parse", "main"),
        )
        self.assertEqual(self.git(wt, "status", "--porcelain"), "")
        self.assertFalse(
            os.path.exists(snap)
        )  # publish failed: the next fire runs in full

    def test_the_sweep_worktree_may_publish_only_the_loop_log(self):
        wt = self.detached()
        before = self.git(self.remote, "rev-parse", "main")
        for name in ("watch.md", "inbox.md"):
            with self.subTest(name=name):
                write(os.path.join(wt, "state", name), "# from the sweep\n")
                r = self.commit_in(wt, "-m", name, f"state/{name}")
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("loop-log", r.stderr)
                self.assertEqual(self.git(self.remote, "rev-parse", "main"), before)

    def test_a_failed_rebase_on_main_keeps_the_commit_local(self):
        write(os.path.join(self.root, "state", "sessions.md"), "status: one\n")
        self.git(self.root, "add", "state/sessions.md")
        self.git(self.root, "commit", "-q", "-m", "sessions")
        self.git(self.root, "push", "-q", "github", "main")
        self.other_writer("state/sessions.md", "status: theirs\n")
        write(os.path.join(self.root, "state", "sessions.md"), "status: mine\n")
        r = self.commit("-m", "s", "state/sessions.md")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(
            self.git(self.root, "show", "HEAD:state/sessions.md"), "status: mine"
        )
        self.assertEqual(
            self.git(self.root, "rev-parse", "--abbrev-ref", "HEAD"), "main"
        )

    def test_a_detached_worktree_commits_and_pushes_to_main(self):
        wt = self.detached()
        write(os.path.join(wt, "state", "loop-log.md"), "# Log\nfrom the sweep\n")
        r = self.commit_in(wt, "-m", "log", "state/loop-log.md")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(
            self.git(self.remote, "show", "main:state/loop-log.md"),
            "# Log\nfrom the sweep",
        )
        self.assertEqual(self.git(wt, "rev-parse", "--abbrev-ref", "HEAD"), "HEAD")

    def test_a_detached_checkout_that_is_not_the_sweeps_is_left_as_it_was(self):
        """A detached HEAD alone never proves the sweep's worktree: the owner's own detached
        checkouts (linked or main, unmarked or marked for another path) are never reset."""
        write(os.path.join(self.remote, "hooks", "pre-receive"), "#!/bin/sh\nexit 1\n", 0o755)
        sweep_wt = self.detached()
        owners = os.path.join(self.tmp, "owners-wt")
        self.git(self.root, "worktree", "add", "-q", "--detach", owners, "main")
        copied = os.path.join(self.tmp, "copied-wt")
        self.git(self.root, "worktree", "add", "-q", "--detach", copied, "main")
        marker = os.path.join(self.git(sweep_wt, "rev-parse", "--absolute-git-dir"),
                              "marshal-sweep-worktree")
        shutil.copy2(marker, os.path.join(
            self.git(copied, "rev-parse", "--absolute-git-dir"), "marshal-sweep-worktree"))
        cache = os.path.join(self.tmp, "cache")
        snap = os.path.join(cache, "snapshot.json")
        for name, checkout in (("unmarked linked", owners), ("marked for another path", copied),
                               ("main checkout", self.root)):
            with self.subTest(checkout=name):
                if checkout == self.root:
                    self.git(self.root, "checkout", "-q", "--detach")
                write(os.path.join(checkout, "notes.txt"), "owner's committed work\n")
                self.git(checkout, "add", "notes.txt")
                self.git(checkout, "commit", "-q", "-m", "owner's local commit")
                write(os.path.join(checkout, "scratch.txt"), "untracked\n")
                write(os.path.join(checkout, "state", "loop-log.md"), "# Log\n- owner's edit\n")
                head = self.git(checkout, "rev-parse", "HEAD")
                status = self.git(checkout, "status", "--porcelain")
                write(snap, "{}")
                r = self.commit_in(checkout, "-m", "log", "state/loop-log.md",
                                   COMMIT_STATE_TRIES="1", MARSHAL_SWEEP_CACHE=cache)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("not the sweep's own worktree", r.stderr)
                self.assertEqual(self.git(checkout, "rev-parse", "HEAD"), head)
                self.assertEqual(self.git(checkout, "status", "--porcelain"), status)
                self.assertEqual(read(os.path.join(checkout, "scratch.txt")), "untracked\n")
                self.assertTrue(os.path.exists(snap))

    def test_a_checkout_on_another_branch_is_refused(self):
        self.git(self.root, "switch", "-q", "-c", "feature")
        write(os.path.join(self.root, "state", "watch.md"), "# Watch\nmine\n")
        before = self.git(self.remote, "rev-parse", "main")
        r = self.commit("-m", "watch", "state/watch.md")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("feature", r.stderr)
        self.assertEqual(self.git(self.remote, "rev-parse", "main"), before)


class SweepLockTests(Repo):
    def test_a_fire_from_a_worktree_waits_for_one_from_the_main_checkout(self):
        self.add_remote()
        fake_dir = os.path.join(self.tmp, "fake")
        os.makedirs(fake_dir)
        fake = os.path.join(self.tmp, "bin", "claude")
        write(fake, f"#!{sys.executable}\n" + FAKE_CLAUDE.split("\n", 1)[1], 0o755)
        log = os.path.join(self.tmp, "sweep.log")
        env = dict(
            self.env,
            MARSHAL_SWEEP_CLAUDE=fake,
            MARSHAL_SWEEP_LOG=log,
            FAKE_CLAUDE_DIR=fake_dir,
        )
        wt = os.path.join(self.tmp, "wt")
        self.git(self.root, "worktree", "add", "-q", "-b", "side", wt)
        first = subprocess.Popen(
            [self.script("sweep.sh")], env=dict(env, FAKE_CLAUDE_SLEEP="3")
        )
        deadline = time.monotonic() + 15
        while (
            not os.path.exists(os.path.join(fake_dir, "started"))
            and time.monotonic() < deadline
        ):
            time.sleep(0.05)
        second = subprocess.run(
            [self.script("sweep.sh", wt)],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(second.returncode, 0)
        self.assertEqual(first.wait(timeout=30), 0)
        self.assertIn("fire-skipped reason=previous-sweep-running", read(log))
        self.assertEqual(
            len(read(os.path.join(fake_dir, "calls.jsonl")).splitlines()), 1
        )


if __name__ == "__main__":
    unittest.main()
