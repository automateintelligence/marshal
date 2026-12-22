#!/usr/bin/env python3
"""Run a command in a process group of its own, under a time limit, and clean up that group.

    net_run.py SECONDS COMMAND [ARG ...]

Like `timeout -k 5 SECONDS COMMAND`, plus cleanup: when the time runs out, or the command fails
and leaves processes behind in its group (a credential helper or ssh that ignores SIGTERM),
the group gets SIGTERM, up to 2 seconds (5 after a timeout), then SIGKILL. net_run returns once
the killed processes are gone, or after 5 more seconds if the kernel cannot end one.

Every signal goes to the group while its leader (the command) is still unreaped: a pid, and so
the group id, is never reused while its zombie exists. So it can only ever signal the group it
started, never a later, unrelated group that was given the same id.

SECONDS reads like GNU timeout's duration (a number, optional s/m/h/d suffix; 0 = no limit).
TERM, INT or HUP sent to net_run itself is passed on the same way: the group is stopped, then
net_run exits 128+N.

Exit status: the command's (128+N if a signal N ended it), 124 when it ran past SECONDS, 125 for
bad arguments, 127 when it could not be started. Stdlib only.
"""

from __future__ import annotations

import math
import os
import signal
import sys
import time

POLL_S = 0.05
TERM_GRACE_AFTER_TIMEOUT_S = 5.0
TERM_GRACE_AFTER_FAILURE_S = 2.0
KILL_WAIT_S = 5.0


class Ops:
    """The OS calls, replaceable in tests."""

    def spawn(self, argv: list[str]) -> int:
        return os.posix_spawnp(argv[0], argv, os.environ, setsid=True)

    def exited(self, pid: int) -> bool:
        # WNOWAIT: report the exit but leave the zombie, so the pid stays reserved.
        info = os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        return info is not None

    def failed(self, pid: int) -> bool:
        """Whether the exited, unreaped leader ended other than with status 0."""
        info = os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        return info is None or not (
            info.si_code == os.CLD_EXITED and info.si_status == 0
        )

    def reap(self, pid: int) -> int:
        # waitstatus_to_exitcode was added in Python 3.9; keep the recorder usable on 3.8.
        _, status = os.waitpid(pid, 0)
        return -os.WTERMSIG(status) if os.WIFSIGNALED(status) else os.WEXITSTATUS(status)

    def killpg(self, pgid: int, sig: int) -> None:
        try:
            os.killpg(pgid, sig)
        except ProcessLookupError:
            pass

    def members(self, pgid: int) -> int:
        """Processes in the group other than its leader."""
        count = 0
        for name in os.listdir("/proc"):
            if not name.isdigit() or int(name) == pgid:
                continue
            try:
                # Bytes: a process name need not be valid text in any encoding.
                with open(f"/proc/{name}/stat", "rb") as fh:
                    fields = fh.read().rsplit(b")", 1)[1].split()
            except (OSError, IndexError):
                continue
            if fields[2] == str(pgid).encode() and fields[0] not in (b"Z", b"X"):
                count += 1
        return count

    def sleep(self, s: float) -> None:
        time.sleep(s)

    def now(self) -> float:
        return time.monotonic()


class Interrupted(BaseException):
    """The supervisor itself got TERM, INT or HUP: pass it on to the command's group."""

    def __init__(self, signum: int) -> None:
        super().__init__(signum)
        self.signum = signum


_FORWARDED = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)


def _raise_interrupted(signum: int, _frame: object) -> None:
    for sig in _FORWARDED:  # one is enough; the cleanup below is bounded
        signal.signal(sig, signal.SIG_IGN)
    raise Interrupted(signum)


def _wait_until(ops: Ops, done, seconds: float | None) -> bool:
    deadline = None if seconds is None else ops.now() + seconds
    while not done():
        if deadline is not None and ops.now() >= deadline:
            return False
        ops.sleep(POLL_S)
    return True


def run(argv: list[str], limit: float | None, ops: Ops | None = None) -> int:
    """Run ``argv``; ``limit`` None means no time limit."""
    ops = ops or Ops()
    try:
        pid = ops.spawn(argv)
    except OSError as exc:
        print(f"net_run: {argv[0]}: {exc.strerror or exc}", file=sys.stderr)
        return 127
    interrupted: Interrupted | None = None
    timed_out = False
    try:
        timed_out = not _wait_until(ops, lambda: ops.exited(pid), limit)
        if timed_out:
            _stop_group(ops, pid, TERM_GRACE_AFTER_TIMEOUT_S)
        elif ops.failed(pid) and ops.members(pid) > 0:
            # The leader has exited, unreaped; helpers it left behind are cleaned up.
            _stop_group(ops, pid, TERM_GRACE_AFTER_FAILURE_S)
    except Interrupted as stop:
        interrupted, timed_out = stop, False
        _stop_group(ops, pid, TERM_GRACE_AFTER_TIMEOUT_S)
    code = ops.reap(pid)
    if interrupted is not None:
        return 128 + interrupted.signum
    if timed_out:
        return 124
    return 128 - code if code < 0 else code


def _stop_group(ops: Ops, pid: int, grace: float) -> None:
    """TERM the group, wait up to ``grace`` for it to empty, then KILL it and wait until it is
    gone. Called only while the leader ``pid`` is unreaped (alive or a zombie), so the group id is
    still its own."""
    ops.killpg(pid, signal.SIGTERM)
    try:
        _wait_until(ops, lambda: ops.exited(pid) and ops.members(pid) == 0, grace)
    except Interrupted:
        pass  # a second signal only cuts the grace short
    ops.killpg(pid, signal.SIGKILL)
    _wait_until(ops, lambda: ops.members(pid) == 0, KILL_WAIT_S)


_UNITS = {"": 1.0, "s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}


def parse_limit(text: str) -> float | None:
    """A duration as GNU timeout reads it: a number with an optional s, m, h or d suffix. 0
    means no limit (None). Anything else, including nan, inf and negatives, is ValueError."""
    number, unit = (text[:-1], text[-1]) if text[-1:] in "smhd" and text else (text, "")
    value = float(number) * _UNITS[unit]
    if not math.isfinite(value) or value < 0:
        raise ValueError(f"bad time limit {text!r}")
    return None if value == 0 else value


def main(args: list[str]) -> int:
    if len(args) < 2:
        print("usage: net_run.py SECONDS COMMAND [ARG ...]", file=sys.stderr)
        return 125
    try:
        limit = parse_limit(args[0])
    except ValueError:
        print(f"net_run: bad time limit {args[0]!r}", file=sys.stderr)
        return 125
    for sig in _FORWARDED:
        signal.signal(sig, _raise_interrupted)
    return run(args[1:], limit)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
