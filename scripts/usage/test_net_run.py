"""Tests for net_run.py: a command in its own process group, under a time limit, whose group is
cleaned up and signalled only while the group's leader is still unreaped.

Run: python3 -I scripts/usage/test_net_run.py
"""

import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest

here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, here)
import net_run

NET_RUN = os.path.join(here, "net_run.py")


class FakeOps:
    """Records every OS call. The leader exits at `exits_at` (seconds of fake time) with
    `status`, or never; `members` is how many other processes stay in its group until a
    KILL reaches them (a TERM-ignoring helper), and they are gone `dying` seconds after it."""

    def __init__(
        self,
        exits_at=None,
        status=0,
        members=0,
        exits_on_term=False,
        signal_at=None,
        dying=0.0,
    ):
        self.t = 0.0
        self.signal_at = (
            signal_at  # fake time at which the supervisor itself gets SIGTERM
        )
        self.exits_at = exits_at
        self.status = status
        self.members_left = members
        self.dying = dying
        self.gone_at = None
        self.exits_on_term = exits_on_term
        self.events = []
        self.reaped = False

    def spawn(self, argv):
        self.events.append(("spawn", tuple(argv)))
        return 4242

    def exited(self, pid):
        assert not self.reaped, "peeked after the reap"
        return self.exits_at is not None and self.t >= self.exits_at

    def failed(self, pid):
        assert not self.reaped, "peeked after the reap"
        return self.status != 0

    def reap(self, pid):
        self.events.append(("reap", pid))
        self.reaped = True
        return self.status

    def killpg(self, pgid, sig):
        # The rule under test: a group is signalled only while its leader is unreaped.
        self.events.append(("killpg", pgid, sig, self.reaped))
        if sig == signal.SIGKILL:
            self.gone_at = self.t + self.dying
            if self.exits_at is None or self.t < self.exits_at:
                self.exits_at = self.t
                self.status = -signal.SIGKILL
        elif (
            sig == signal.SIGTERM
            and self.exits_on_term
            and (self.exits_at is None or self.t < self.exits_at)
        ):
            self.exits_at = self.t

    def members(self, pgid):
        if self.gone_at is not None and self.t >= self.gone_at:
            return 0
        return self.members_left

    def sleep(self, s):
        self.t += s
        if self.signal_at is not None and self.t >= self.signal_at:
            self.signal_at = None
            raise net_run.Interrupted(signal.SIGTERM)

    def now(self):
        return self.t


def run_fake(ops, limit=10):
    return net_run.run(["git", "pull"], limit, ops=ops)


class OrderingTests(unittest.TestCase):
    """Every group signal is sent before the leader is reaped, so the group id cannot have been
    handed to an unrelated process (a pid is not reused while its zombie is unreaped)."""

    def assert_signals_before_reap(self, ops):
        kinds = [e[0] for e in ops.events]
        self.assertEqual(kinds[-1], "reap")
        self.assertEqual(kinds.count("reap"), 1)
        for e in ops.events:
            if e[0] == "killpg":
                self.assertFalse(
                    e[3], f"signalled the group after the reap: {ops.events}"
                )
                self.assertEqual(e[1], 4242)

    def test_timeout_with_a_term_ignoring_member(self):
        ops = FakeOps(exits_at=None, members=1, exits_on_term=True)
        self.assertEqual(run_fake(ops, limit=2), 124)
        self.assert_signals_before_reap(ops)
        sigs = [e[2] for e in ops.events if e[0] == "killpg"]
        self.assertEqual(sigs[0], signal.SIGTERM)
        self.assertEqual(sigs[-1], signal.SIGKILL)

    def test_timeout_with_a_leader_that_ignores_term(self):
        ops = FakeOps(exits_at=None, members=0, exits_on_term=False)
        self.assertEqual(run_fake(ops, limit=2), 124)
        self.assert_signals_before_reap(ops)
        self.assertIn(signal.SIGKILL, [e[2] for e in ops.events if e[0] == "killpg"])

    def test_failure_leaving_a_member_cleans_the_group_before_the_reap(self):
        ops = FakeOps(exits_at=0.5, status=1, members=1)
        self.assertEqual(run_fake(ops), 1)
        self.assert_signals_before_reap(ops)
        self.assertEqual(
            [e[2] for e in ops.events if e[0] == "killpg"],
            [signal.SIGTERM, signal.SIGKILL],
        )

    def test_a_signal_to_the_supervisor_is_passed_on_before_the_reap(self):
        ops = FakeOps(exits_at=None, members=1, exits_on_term=True, signal_at=1.0)
        self.assertEqual(run_fake(ops, limit=60), 128 + signal.SIGTERM)
        self.assert_signals_before_reap(ops)
        sigs = [e[2] for e in ops.events if e[0] == "killpg"]
        self.assertEqual((sigs[0], sigs[-1]), (signal.SIGTERM, signal.SIGKILL))

    def test_it_returns_only_when_the_killed_group_is_gone(self):
        # SIGKILL only starts the end of a process; the kernel may need a while to take it down.
        for name, kwargs, limit, code in (
            ("timeout", {"exits_on_term": True}, 2, 124),
            ("failure", {"exits_at": 0.5, "status": 1}, 10, 1),
            ("signal", {"signal_at": 1.0}, 60, 128 + signal.SIGTERM),
        ):
            with self.subTest(name):
                ops = FakeOps(members=1, dying=0.5, **kwargs)
                self.assertEqual(run_fake(ops, limit=limit), code)
                self.assertEqual(ops.members(4242), 0)
                self.assert_signals_before_reap(ops)

    def test_a_member_that_cannot_die_does_not_hold_it_for_ever(self):
        # One stuck in the kernel (a dead disk or network mount) outlives SIGKILL.
        ops = FakeOps(exits_at=0.5, status=1, members=1, dying=float("inf"))
        self.assertEqual(run_fake(ops), 1)
        # Failed at 0.5, then 2 s for SIGTERM and 5 s for SIGKILL, in steps of 0.05.
        self.assertAlmostEqual(ops.t, 7.5, delta=0.2)

    def test_success_signals_nothing(self):
        ops = FakeOps(exits_at=0.5, status=0, members=0)
        self.assertEqual(run_fake(ops), 0)
        self.assertEqual([e[0] for e in ops.events], ["spawn", "reap"])


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:
        with open(f"/proc/{pid}/stat") as fh:
            return fh.read().rsplit(")", 1)[1].split()[0] not in ("Z", "X")
    except OSError:
        return False


class ProcessTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.pidfile = os.path.join(self.tmp, "member.pid")
        self.addCleanup(self._tmp.cleanup)
        self.addCleanup(self.kill_member)

    def kill_member(self):
        try:
            with open(self.pidfile) as fh:
                os.kill(int(fh.read()), signal.SIGKILL)
        except (OSError, ValueError):
            pass

    def net_run(self, limit, script):
        return subprocess.run(
            [sys.executable, "-I", NET_RUN, str(limit), "sh", "-c", script],
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def stubborn(self):
        return f"sh -c \"trap '' TERM; echo \\$\\$ > {self.pidfile}; exec sleep 30\" >/dev/null 2>&1 &"

    def wait_for_pidfile(self):
        deadline = time.monotonic() + 10
        while not os.path.exists(self.pidfile) and time.monotonic() < deadline:
            time.sleep(0.05)
        with open(self.pidfile) as fh:
            return int(fh.read())

    def test_passes_the_exit_status_and_output(self):
        r = self.net_run(10, "echo out; echo err >&2; exit 3")
        self.assertEqual((r.returncode, r.stdout, r.stderr), (3, "out\n", "err\n"))

    def test_exit_status_without_python39_waitstatus_helper(self):
        # Python 3.8 has waitpid and the W* status decoders, but no waitstatus_to_exitcode.
        bootstrap = (
            "import os, runpy, sys; "
            "os.__dict__.pop('waitstatus_to_exitcode', None); "
            "sys.argv = sys.argv[1:]; "
            "runpy.run_path(sys.argv[0], run_name='__main__')"
        )
        for script, code in (
            ("exit 0", 0),
            ("exit 3", 3),
            ("kill -TERM $$", 128 + signal.SIGTERM),
            ("kill -KILL $$", 128 + signal.SIGKILL),
        ):
            with self.subTest(script=script):
                r = subprocess.run(
                    [sys.executable, "-I", "-c", bootstrap, NET_RUN, "5", "sh", "-c", script],
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                self.assertEqual((r.returncode, r.stderr), (code, ""))

    def test_a_command_that_cannot_start_exits_127(self):
        r = subprocess.run(
            [sys.executable, "-I", NET_RUN, "5", os.path.join(self.tmp, "missing")],
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(r.returncode, 127)
        self.assertIn("net_run:", r.stderr)

    def test_a_timeout_exits_124_and_kills_a_term_ignoring_member(self):
        start = time.monotonic()
        r = self.net_run(1, self.stubborn() + " sleep 30")
        self.assertEqual(r.returncode, 124)
        self.assertLess(time.monotonic() - start, 15)
        self.assertFalse(alive(self.wait_for_pidfile()))

    def test_a_failure_leaving_a_term_ignoring_member_kills_it(self):
        r = self.net_run(
            30,
            self.stubborn()
            + f" while [ ! -s {self.pidfile} ]; do sleep 0.05; done; exit 1",
        )
        self.assertEqual(r.returncode, 1)
        self.assertFalse(alive(self.wait_for_pidfile()))

    def test_sigterm_to_the_supervisor_kills_the_command_group(self):
        script = self.stubborn() + " sleep 30"
        p = subprocess.Popen(
            [sys.executable, "-I", NET_RUN, "60", "sh", "-c", script],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        member = self.wait_for_pidfile()
        p.send_signal(signal.SIGTERM)
        self.assertEqual(p.wait(timeout=30), 128 + signal.SIGTERM)
        self.assertFalse(alive(member))


class MembersTests(unittest.TestCase):
    def test_a_member_whose_name_is_not_valid_text_is_counted(self):
        # A group whose leader is sh and whose one other member renames itself to bytes that
        # are not valid UTF-8, as any process on the machine may.
        member = (
            "import time; open('/proc/self/comm', 'wb').write(b'bad\\xff\\xfe');"
            " print('ready', flush=True); time.sleep(30)"
        )
        leader = subprocess.Popen(
            ["sh", "-c", f'{sys.executable} -c "{member}" & wait'],
            stdout=subprocess.PIPE,
            start_new_session=True,
        )
        self.addCleanup(leader.wait)
        self.addCleanup(os.killpg, leader.pid, signal.SIGKILL)
        assert leader.stdout is not None
        self.assertEqual(leader.stdout.readline().strip(), b"ready")
        self.assertEqual(net_run.Ops().members(leader.pid), 1)


class LimitTests(unittest.TestCase):
    def test_durations_read_like_gnu_timeout(self):
        for text, seconds in (
            ("60", 60.0),
            ("1.5", 1.5),
            ("2s", 2.0),
            ("1m", 60.0),
            ("1h", 3600.0),
            ("1d", 86400.0),
            ("0", None),
        ):
            with self.subTest(text=text):
                self.assertEqual(net_run.parse_limit(text), seconds)

    def test_bad_durations_are_refused(self):
        for text in ("nan", "inf", "-1", "", "1x", "m"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                net_run.parse_limit(text)

    def test_a_refused_duration_exits_125_and_runs_nothing(self):
        r = subprocess.run(
            [sys.executable, "-I", NET_RUN, "nan", "sh", "-c", "echo ran"],
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(r.returncode, 125)
        self.assertNotIn("ran", r.stdout)

    def test_zero_means_no_limit(self):
        r = subprocess.run(
            [sys.executable, "-I", NET_RUN, "0", "sh", "-c", "sleep 0.3; exit 4"],
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(r.returncode, 4)


if __name__ == "__main__":
    unittest.main()
