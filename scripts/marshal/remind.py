#!/usr/bin/env python3
"""Cron reminder for the live Marshal session: sync the Decision Board and relay due answers.

    scripts/marshal/remind.py

Run by the OS crontab at minutes 28 and 58 (Marshal's own pass is at :13 and :43). It does not
sync, relay or read the board: it only sends Marshal one cross-session message
(SendMessage), so the session wakes without any keystroke typed into its
pane. A plain script cannot reach that channel, so one small headless run does it: Haiku, only
the SendMessage and ListAgents tools, no settings, no MCP servers, a few thousand tokens.

Gate, no model call unless it is needed: a live interactive session whose name starts with
board.marshal_session of the workspace settings (config/marshal.json; default "[MSL] OPS: Marshal")
must exist in ~/.claude/sessions (pid alive, procStart matching). When two exist (a restart
overlap) the most recently updated gets the message. Fires never overlap (a
fire that finds the last one still running logs "skipped" and exits 0).

Every fire logs one line with its UTC time to ~/.cache/claude/marshal-remind.log:
sent, skipped (and why) or failed (and what the run said, or which setting is wrong). Exit 0 for
sent and skipped, 1 failed.

Crontab line (the workspace path is yours):
    28,58 * * * * python3 -I /path/to/workspace/scripts/marshal/remind.py

Test settings: MARSHAL_REMIND_ROOT (the workspace whose config/marshal.json is read),
MARSHAL_REMIND_CLAUDE (the claude program), MARSHAL_REMIND_SESSIONS, MARSHAL_REMIND_PROC,
MARSHAL_REMIND_LOG, MARSHAL_REMIND_LOCK, MARSHAL_REMIND_TIMEOUT (seconds, default 120).
MARSHAL_REMIND_NOTE adds one line to the message (for a trial run).
"""

from __future__ import annotations

import fcntl
import glob
import json
import os
import subprocess
import sys
from collections.abc import Callable, Mapping
from datetime import datetime, timezone

_here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _here)
from settings import SettingsError, load_settings  # noqa: E402

# A process that has exited but is not reaped yet (zombie, dead) is not running.
EXITED_STATES = ("Z", "X", "x")


def pid_alive(proc_dir: str, pid: object, proc_start: object) -> bool:
    """True when /proc/<pid> exists, its state is not Z or X (exited, not yet reaped) and, if
    the session recorded procStart, its start time (field 22 of /proc/<pid>/stat) still
    matches, so a reused pid does not count."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    try:
        with open(os.path.join(proc_dir, str(pid), "stat")) as fh:
            stat = fh.read()
    except OSError:
        return False
    fields = stat.rsplit(")", 1)[-1].split()
    if fields and fields[0] in EXITED_STATES:
        return False
    if proc_start is None:
        return True
    return len(fields) > 19 and fields[19] == str(proc_start)


DEFAULT_PREFIX = "[MSL] OPS: Marshal"
MESSAGE = (
    "Reminder from the OS cron (minutes 28 and 58): run the Decision Board sync and relay the "
    "answers that are due now (the Decision Board section of state/checklist.md). This is only "
    "a reminder with no new information; if you synced in the last few minutes, do nothing."
)
SYSTEM_PROMPT = (
    "You deliver one reminder to a Claude Code session with the tools you have."
)


def stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def marshal_prefix(env: Mapping[str, str]) -> str:
    """How the live Marshal session's name starts: board.marshal_session of the workspace settings
    (MARSHAL_REMIND_ROOT names another workspace)."""
    root = env.get("MARSHAL_REMIND_ROOT") or os.path.dirname(os.path.dirname(_here))
    board = load_settings(root).get("board", {})
    prefix = (
        board.get("marshal_session", DEFAULT_PREFIX)
        if isinstance(board, dict)
        else None
    )
    if not isinstance(prefix, str) or not prefix.strip():
        raise SettingsError("'board.marshal_session' must be non-empty text")
    return prefix.strip()


def live_marshal(
    sessions_dir: str, proc_dir: str, prefix: str = DEFAULT_PREFIX
) -> str | None:
    """The exact name of the live Marshal session, or None."""
    best: tuple[int, str] | None = None
    for path in sorted(glob.glob(os.path.join(glob.escape(sessions_dir), "*.json"))):
        try:
            with open(path, encoding="utf-8") as fh:
                entry = json.load(fh)
        except (OSError, ValueError):
            continue
        if not isinstance(entry, dict) or entry.get("kind") not in (
            None,
            "interactive",
        ):
            continue
        name = entry.get("name")
        if not isinstance(name, str) or not name.strip().startswith(prefix):
            continue
        if not pid_alive(proc_dir, entry.get("pid"), entry.get("procStart")):
            continue
        updated = entry.get("updatedAt")
        rank = (
            updated if isinstance(updated, int) and not isinstance(updated, bool) else 0
        )
        if best is None or rank >= best[0]:
            best = (rank, name.strip())
    return best[1] if best else None


def build_prompt(name: str, note: str) -> str:
    text = MESSAGE + (f" {note}" if note else "")
    return (
        f'Call SendMessage once with to={json.dumps(name)}, summary="Board sync reminder" and '
        f"message={json.dumps(text)}. If the tool says the message was delivered, reply with the "
        "single word DELIVERED. Otherwise reply FAILED: and what the tool said. Call no other "
        "tool except ListAgents when SendMessage asks you to."
    )


def _timeout(env: Mapping[str, str]) -> float:
    try:
        return float(env.get("MARSHAL_REMIND_TIMEOUT", "120"))
    except ValueError:
        return 120.0


def run(env: Mapping[str, str]) -> int:
    home = os.path.expanduser("~")
    log_path = env.get(
        "MARSHAL_REMIND_LOG",
        os.path.join(home, ".cache", "claude", "marshal-remind.log"),
    )
    os.makedirs(os.path.dirname(log_path), exist_ok=True)

    def log(line: str) -> None:
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(f"{stamp()} {line}\n")

    lock_path = env.get(
        "MARSHAL_REMIND_LOCK",
        os.path.join(home, ".cache", "claude", "marshal-remind.lock"),
    )
    lock = os.open(lock_path, os.O_CREAT | os.O_WRONLY, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(lock)
        log("remind-skipped reason=previous-reminder-running")
        return 0
    try:
        return _remind(env, home, log_path, log)
    finally:
        os.close(lock)  # releases the lock


def _remind(
    env: Mapping[str, str], home: str, log_path: str, log: Callable[[str], None]
) -> int:
    try:
        prefix = marshal_prefix(env)
    except SettingsError as exc:
        log(f"remind-failed reason=settings {' '.join(str(exc).split())[:200]!r}")
        return 1
    name = live_marshal(
        env.get("MARSHAL_REMIND_SESSIONS", os.path.join(home, ".claude", "sessions")),
        env.get("MARSHAL_REMIND_PROC", "/proc"),
        prefix,
    )
    if name is None:
        log("remind-skipped reason=no-live-marshal")
        return 0
    cmd = [
        env.get("MARSHAL_REMIND_CLAUDE", "claude"),
        "-p",
        build_prompt(name, env.get("MARSHAL_REMIND_NOTE", "").strip()),
        "--model", "haiku",
        "--tools", "SendMessage,ListAgents",
        "--allowedTools", "SendMessage,ListAgents",
        "--strict-mcp-config",
        "--disable-slash-commands",
        "--no-session-persistence",
        "--setting-sources", "",
        "--system-prompt", SYSTEM_PROMPT,
        "--output-format", "json",
    ]  # fmt: skip
    # cron's PATH lacks ~/.local/bin, where claude lives
    child_env = dict(env)
    child_env["PATH"] = os.pathsep.join(
        [
            os.path.join(home, ".local", "bin"),
            "/usr/local/bin",
            "/usr/bin",
            "/bin",
            env.get("PATH", ""),
        ]
    )
    try:
        done = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=_timeout(env),
            check=False,
            cwd=os.path.dirname(log_path),
            env=child_env,
        )
    except subprocess.TimeoutExpired:
        log(f'remind-failed to="{name}" reason=timeout')
        return 1
    except OSError as exc:
        log(f'remind-failed to="{name}" reason=cannot-start {exc}')
        return 1
    result = ""
    errored = True
    try:
        data = json.loads(done.stdout)
        result = str(data.get("result", "")).strip()
        errored = bool(data.get("is_error"))
    except (ValueError, AttributeError):
        result = done.stdout.strip()
    if done.returncode == 0 and not errored and result.startswith("DELIVERED"):
        log(f'remind-sent to="{name}"')
        return 0
    log(
        f'remind-failed to="{name}" rc={done.returncode} said={" ".join(result.split())[:200]!r}'
    )
    return 1


def main() -> int:
    return run(os.environ)


if __name__ == "__main__":
    sys.exit(main())
