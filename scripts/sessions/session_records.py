"""Reading Claude Code's own session records: ~/.claude/sessions/*.json, transcripts under
~/.claude/projects, and /proc. Standard library only. Used by scripts/marshal/precheck.py.

These helpers come from the private workspace's compaction tally (compaction_tally.py), which is
not part of the public plugin; only the functions the sweep precheck needs are here, unchanged
except that local times take a time zone argument instead of a fixed one and that times
ending in "Z" are read on Python 3.10 too.
"""

from __future__ import annotations

import glob
import json
import os
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

UTC = timezone.utc  # datetime.UTC needs Python 3.11

ORCHESTRATOR_PREFIX = "[MSL]"

# /proc/<pid>/stat states of a process that has exited but is not yet reaped by its parent.
EXITED_STATES = ("Z", "X")


def is_orchestrator(name: str) -> bool:
    """Marshal, the orchestrator session, is named "[MSL] ..." (docs/naming.md)."""
    return name.strip().startswith(ORCHESTRATOR_PREFIX)


def parse_time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    if value.endswith("Z"):  # Python 3.10's fromisoformat does not read "Z"
        value = value[:-1] + "+00:00"
    try:
        t = datetime.fromisoformat(value)
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def local_time(t: datetime, zone: str) -> str:
    """t in the owner's time zone (an IANA name), with the zone's abbreviation."""
    return t.astimezone(ZoneInfo(zone)).strftime("%Y-%m-%d %H:%M %Z")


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


def find_transcript(projects_dir: str, session_id: str) -> str | None:
    matches = sorted(
        glob.glob(os.path.join(glob.escape(projects_dir), "*", session_id + ".jsonl"))
    )
    return matches[0] if matches else None


def read_json(path: str) -> object:
    with open(path) as fh:
        return json.load(fh)
