#!/usr/bin/env python3
"""Marshal's sweep precheck: decide in seconds, with no model call, whether anything changed
since the last sweep, so scripts/marshal/sweep.sh can skip starting claude when nothing did.

    scripts/marshal/precheck.py [--dry-run]

Builds a snapshot of facts from the system's own records:
  - live sessions from ~/.claude/sessions/*.json (pid alive with a matching procStart in /proc;
    entries whose "kind" is set and is not "interactive" are left out): name, tmux pane, status,
    session id, cwd, GitHub repo;
  - per session, the transcript's modification time and the time, id and first 300 characters of
    its last assistant text message, and whether it is stalled (busy, with no transcript write
    for MARSHAL_PRECHECK_STALL seconds, default 45 minutes);
  - per session, its input box read with `tmux capture-pane -e -p` (scripts/sessions/input_box.py):
    empty, suggestion (dim), typed (someone's unsent text), missing (not on screen: a dialog, or
    scrolled) or unknown;
  - open pull requests with their unresolved review threads (id and last comment time), one
    `gh api graphql` call per repo, all repos in parallel under one time limit
    (MARSHAL_PRECHECK_PR_TIMEOUT seconds, default 30), one page of 100 PRs and 100 threads each;
  - the weekly usage percent from state/usage.md (only when its State is ok);
  - the repos to read: those of the live sessions, plus "watch_repos" from config/marshal.json.

A repo whose PRs could not be read in full (gh failed, was late, or GitHub has a second page)
fails the precheck: verdict "failed", the facts say what is missing, the sweep runs in full, and
the snapshot file is not rewritten.

Otherwise it compares a fingerprint of the snapshot with the one saved by the previous run. The
fingerprint leaves out noise: clock times (taken_at, transcript times), usage moves under 1 point
from the last reported value, dim suggestions in an input box (counted as empty), and Marshal's own
session row (a name starting "[MSL]"). What counts as a change:
  - a session appearing, going, renamed, moved to another pane, changing status or input box;
  - a new last assistant message, only when the session now waits (idle or shell) or its status
    changed: busy-to-busy progress does not count;
  - a busy session becoming stalled (once per stall);
  - a PR opened or closed, a thread opened, resolved or given a new or edited last comment;
  - usage moving 1 point or more;
  - the heartbeat: the last full sweep (a fire that found a change) is
    MARSHAL_PRECHECK_HEARTBEAT seconds old or more (default 1 hour, the checklist's cadence);
  - no previous snapshot, or an unreadable one.

Writes ~/.cache/claude/marshal-sweep/snapshot.json (the folder is MARSHAL_SWEEP_CACHE) unless
--dry-run, which writes nothing. Reads ~/.claude and the state/ files and config/marshal.json
(the owner's time zone, "timezone", and "watch_repos") of the checkout it runs from (the main
checkout under cron: the live files), or MARSHAL_PRECHECK_REPO. Prints on stdout:
  line 1: "changed <usage>", "unchanged <usage>" or "failed <usage>", usage = the weekly percent
  or "unknown";
  then, after line 1: the "Precheck facts" section that sweep.sh appends to the sweep prompt
  (what failed, if anything, the list of changes and the snapshot, as JSON).
Exit 0 when it printed a verdict; anything else means it crashed and the sweep must run in full.

Test settings: MARSHAL_PRECHECK_SESSIONS_DIR, _PROJECTS_DIR, _PROC_DIR, _REPO (the Marshal repo
holding state/), _TMUX, _GH, _GIT (programs), _NOW (UTC ISO time instead of the clock),
_PR_TIMEOUT, _STALL, _HEARTBEAT (seconds); MARSHAL_SWEEP_CACHE.
"""

# DISABLED-IN-PUBLIC: session restart. The public plugin ships the sweep without automatic session
# restart. In the private version the snapshot also held, and the diff also reported:
#   - the rows of state/compactions.md with Handoff due = yes, each marked restartable or not;
#   - a handoff-due row whose session id and process start match a live session that has no
#     restart reservation, is idle, runs nothing (restart_plan.restartable) and has no unsent
#     typing: on every fire, since the sweep handles it over two fires (checklist section 13);
#   - a handoff-due row whose lineage has a restart reservation (restart-session.sh's
#     <RESTART_STATE_DIR, default ~/.cache/claude/restart>/<lineage>.pending.json): once as
#     "restart-blocked", then quiet until that reservation is replaced or removed.
# Every block marked DISABLED-IN-PUBLIC: session restart below is that feature, commented out.

from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone

UTC = timezone.utc  # datetime.UTC needs Python 3.11

_here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(_here), "sessions"))
from input_box import input_box
from session_records import (
    find_transcript,
    is_orchestrator,
    local_time,
    parse_time,
    pid_alive,
    read_json,
)

sys.path.insert(0, _here)
from settings import SettingsError, load_settings, require, watch_repos

# DISABLED-IN-PUBLIC: session restart
# from restart_plan import (
#     _reservation_path,
#     lineage_key,
#     load_allowed_children,
#     restartable,
# )

SCHEMA = 2
TEXT_CHARS = 300
USAGE_STEP = 1.0
MAX_FACTS = 100_000
HEARTBEAT_SECONDS = 3600  # state/checklist.md: a full pass at least hourly
STALL_SECONDS = 45 * 60
WAITING = ("idle", "shell")  # statuses in which a session waits for someone
_GITHUB = re.compile(
    r"github\.com[:/]+(?P<owner>[\w.-]+)/(?P<name>[\w.-]+?)(?:\.git)?/?$"
)
# One page of each (GitHub's maximum, 100). A second page fails the precheck instead of being read.
PR_QUERY = (
    "query($owner:String!,$name:String!){repository(owner:$owner,name:$name){"
    "pullRequests(states:OPEN,first:100){pageInfo{hasNextPage} "
    "nodes{number title headRefName isDraft reviewThreads(first:100){pageInfo{hasNextPage} "
    "nodes{id isResolved comments(last:1){nodes{updatedAt}}}}}}}}"
)


class Unavailable(Exception):
    """A required fact could not be read in full."""


def iso(t: datetime) -> str:
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def run(argv: list[str], timeout: float) -> str | None:
    """stdout of a command, or None when it fails, times out or cannot start."""
    try:
        r = subprocess.run(
            argv, capture_output=True, text=True, timeout=timeout, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 else None


# --- transcripts -------------------------------------------------------------------------------


def _assistant_text(line: object) -> dict | None:
    if not isinstance(line, dict) or line.get("type") != "assistant":
        return None
    if line.get("isSidechain"):
        return None
    content = (line.get("message") or {}).get("content")
    parts = content if isinstance(content, list) else []
    text = "\n".join(
        p["text"]
        for p in parts
        if isinstance(p, dict)
        and p.get("type") == "text"
        and isinstance(p.get("text"), str)
    ).strip()
    if not text:
        return None
    at = line.get("timestamp") if isinstance(line.get("timestamp"), str) else None
    ident = line.get("uuid") if isinstance(line.get("uuid"), str) else None
    if not ident:
        ident = hashlib.sha256(f"{at}\0{text}".encode()).hexdigest()[:16]
    return {"at": at, "id": ident, "text": text[:TEXT_CHARS]}


def last_assistant(path: str, window: int = 1 << 18) -> dict | None:
    """The last assistant text message of a transcript, read from the end (transcripts run to
    tens of megabytes). None when there is none. Raises OSError when unreadable."""
    size = os.path.getsize(path)
    with open(path, "rb") as fh:
        while True:
            start = max(0, size - window)
            fh.seek(start)
            lines = fh.read(size - start).split(b"\n")
            if start > 0:
                lines = lines[1:]  # the first piece may be the tail of a longer line
            for raw in reversed(lines):
                if b'"assistant"' not in raw:
                    continue
                try:
                    found = _assistant_text(json.loads(raw))
                except ValueError:
                    continue
                if found:
                    return found
            if start == 0:
                return None
            window *= 4


# --- sessions ----------------------------------------------------------------------------------


def repo_of(cwd: object, git: str) -> str | None:
    """owner/name of the GitHub repo a folder belongs to (remote "github", else "origin")."""
    if not isinstance(cwd, str) or not os.path.isdir(cwd):
        return None
    for remote in ("github", "origin"):
        url = run([git, "-C", cwd, "config", "--get", f"remote.{remote}.url"], 5)
        m = _GITHUB.search(url.strip()) if url else None
        if m:
            return f"{m['owner']}/{m['name']}"
    return None


def box_state(pane: str, tmux: str) -> str:
    if not pane:
        return "unknown"
    out = run([tmux, "capture-pane", "-e", "-p", "-t", pane], 5)
    return "unknown" if out is None else input_box(out)


def collect_sessions(
    sessions_dir: str,
    proc_dir: str,
    projects_dir: str,
    tmux: str,
    git: str,
    now: datetime,
    stall: float,
) -> tuple[list[dict], dict[str, dict], list[str]]:
    """Rows for the snapshot, the raw session entries by session id, and read errors."""
    rows: list[dict] = []
    entries: dict[str, dict] = {}
    errors: list[str] = []
    repos: dict[str, str | None] = {}
    for path in sorted(glob.glob(os.path.join(glob.escape(sessions_dir), "*.json"))):
        try:
            e = read_json(path)
        except (OSError, ValueError):
            errors.append(f"unreadable session file {os.path.basename(path)}")
            continue
        if not isinstance(e, dict) or not isinstance(e.get("sessionId"), str):
            errors.append(f"unreadable session file {os.path.basename(path)}")
            continue
        if e.get("kind") not in (None, "interactive"):
            continue
        if not pid_alive(proc_dir, e.get("pid"), e.get("procStart")):
            continue
        sid = e["sessionId"]
        name = e.get("name") if isinstance(e.get("name"), str) else ""
        tmux_target = e.get("tmux") if isinstance(e.get("tmux"), str) else ""
        pane = tmux_target.rsplit(".", 1)[-1] if tmux_target else ""
        cwd = e.get("cwd")
        if cwd not in repos:
            repos[cwd] = repo_of(cwd, git)
        row = {
            "name": name.strip() or "(unnamed)",
            "session_id": sid,
            "pid": e.get("pid"),
            "proc_start": str(e.get("procStart") or ""),
            "tmux": tmux_target,
            "pane": pane,
            "cwd": cwd,
            "repo": repos[cwd],
            "status": e.get("status")
            if isinstance(e.get("status"), str)
            else "unknown",
            "orchestrator": is_orchestrator(name),
            "transcript_mtime": None,
            "last_assistant_at": None,
            "last_assistant_id": "unknown",
            "last_assistant_text": None,
            "input_box": box_state(pane, tmux),
            "stalled": False,
        }
        entries[sid] = e
        if row["input_box"] == "unknown":
            errors.append(f"input box of {row['name']} could not be read")
        transcript = find_transcript(projects_dir, sid)
        if transcript:
            try:
                mtime = os.path.getmtime(transcript)
                row["transcript_mtime"] = iso(datetime.fromtimestamp(mtime, UTC))
                # Busy, yet nothing written to the transcript for a while: stuck work.
                row["stalled"] = (
                    row["status"] == "busy" and now.timestamp() - mtime >= stall
                )
                last = last_assistant(transcript)
                row["last_assistant_id"] = last["id"] if last else "none"
                if last:
                    row["last_assistant_at"] = last["at"]
                    row["last_assistant_text"] = last["text"]
            except OSError as err:
                errors.append(f"transcript of {row['name']} unreadable: {err}")
        else:
            errors.append(f"no transcript found for {row['name']}")
        rows.append(row)
    rows.sort(key=lambda r: (r["name"], r["pane"]))
    return rows, entries, errors


# --- pull requests ------------------------------------------------------------------------------


def _parse_prs(text: str) -> list[dict]:
    """Open PRs with their unresolved threads (id -> last comment time). Raises Unavailable
    when GitHub has more than one page of PRs or of a PR's threads, and ValueError, KeyError
    or TypeError when the answer is not the expected shape."""
    page = json.loads(text)["data"]["repository"]["pullRequests"]
    if page["pageInfo"]["hasNextPage"]:
        raise Unavailable("more open PRs than one page")
    out = []
    for n in page["nodes"]:
        threads = n["reviewThreads"]
        if threads["pageInfo"]["hasNextPage"]:
            raise Unavailable(f"more review threads than one page on PR {n['number']}")
        unresolved = {}
        for t in threads["nodes"]:
            if t["isResolved"]:
                continue
            last = t["comments"]["nodes"]
            unresolved[str(t["id"])] = last[-1]["updatedAt"] if last else None
        out.append(
            {
                "number": int(n["number"]),
                "title": str(n.get("title") or "")[:80],
                "branch": n.get("headRefName"),
                "draft": bool(n.get("isDraft")),
                "unresolved_threads": len(unresolved),
                "threads": unresolved,
            }
        )
    return sorted(out, key=lambda p: p["number"])


def collect_prs(repos: list[str], gh: str, limit: float) -> dict[str, dict]:
    """Open PRs per repo, all repos at once, under one total time limit. A repo that fails,
    is late or has a second page is {"state": "unknown", "error": ...}."""
    procs: dict[str, subprocess.Popen | None] = {}
    for repo in repos:
        owner, name = repo.split("/", 1)
        try:
            procs[repo] = subprocess.Popen(
                [gh, "api", "graphql", "-f", f"query={PR_QUERY}"]
                + ["-f", f"owner={owner}", "-f", f"name={name}"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                text=True,
            )
        except OSError:
            procs[repo] = None
    deadline = time.monotonic() + limit
    out: dict[str, dict] = {}
    for repo, proc in procs.items():
        if proc is None:
            out[repo] = {"state": "unknown", "error": "gh could not start"}
            continue
        try:
            stdout, _ = proc.communicate(timeout=max(0.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            out[repo] = {"state": "unknown", "error": f"no answer within {limit:g}s"}
            continue
        if proc.returncode != 0:
            out[repo] = {"state": "unknown", "error": f"gh exited {proc.returncode}"}
            continue
        try:
            out[repo] = {"state": "ok", "open": _parse_prs(stdout)}
        except Unavailable as err:
            out[repo] = {"state": "unknown", "error": str(err)}
        except (ValueError, KeyError, TypeError, IndexError) as err:
            out[repo] = {"state": "unknown", "error": f"unexpected gh output: {err!r}"}
    return out


# --- state files --------------------------------------------------------------------------------


def read_usage(path: str) -> dict:
    """The weekly percent from state/usage.md, only when the Weekly section's State is ok."""
    try:
        with open(path) as fh:
            text = fh.read()
    except OSError:
        return {"weekly_percent": None, "state": "missing"}
    m = re.search(
        r"^## Weekly limit[^\n]*\n(?P<body>.*?)(?=^## |\Z)",
        text,
        re.MULTILINE | re.DOTALL,
    )
    if not m:
        return {"weekly_percent": None, "state": "no weekly section"}
    body = m["body"]
    state = re.search(r"^State:\s*(\S+)", body, re.MULTILINE)
    used = re.search(r"^Used:\s*([0-9]+(?:\.[0-9]+)?)\s*%", body, re.MULTILINE)
    st = state.group(1) if state else "unknown"
    if st != "ok" or not used:
        return {"weekly_percent": None, "state": st}
    value = float(used.group(1))
    return {"weekly_percent": int(value) if value.is_integer() else value, "state": st}


# DISABLED-IN-PUBLIC: session restart
# def _cells(line: str) -> list[str]:
#     parts = re.split(r"(?<!\\)\|", line.strip())[1:-1]
#     return [p.replace("\\|", "|").strip() for p in parts]
#
#
# def read_handoff_due(path: str) -> list[dict]:
#     """Rows of state/compactions.md whose Handoff due cell is "yes"."""
#     try:
#         with open(path) as fh:
#             lines = [ln for ln in fh.read().splitlines() if ln.startswith("|")]
#     except OSError:
#         return []
#     if len(lines) < 3:
#         return []
#     header = _cells(lines[0])
#     out = []
#     for ln in lines[2:]:
#         row = dict(zip(header, _cells(ln)))
#         if row.get("Handoff due") == "yes":
#             out.append(
#                 {
#                     "session": row.get("Session", ""),
#                     "pane": row.get("tmux pane", ""),
#                     "session_id": row.get("Session ID", ""),
#                     "process_start": row.get("Process start", ""),
#                 }
#             )
#     return out
#
#
# def check_handoffs(
#     due: list[dict],
#     sessions: list[dict],
#     entries: dict[str, dict],
#     dirs: tuple[str, str, str],
#     allowed: list[str],
#     restart_dir: str,
# ) -> None:
#     """Mark each handoff-due row restartable (True/False, with why_not): its session id and
#     process start match a live session, no restart reservation exists for its lineage
#     (restart-session.sh's <restart_dir>/<lineage>.pending.json), and the session is idle with
#     nothing running (restart_plan's check: no busy child process, no pending background task)
#     and has no unsent typing. A reserved row also gets "reservation" (the file) and
#     "reservation_id" (its token, or its modification time when unreadable)."""
#     sessions_dir, proc_dir, projects_dir = dirs
#     boxes = {s["session_id"]: s["input_box"] for s in sessions}
#     for row in due:
#         entry = entries.get(row["session_id"])
#         reserved = None
#         if entry is not None:
#             name = entry.get("name") if isinstance(entry.get("name"), str) else ""
#             path = _reservation_path(restart_dir, lineage_key(name, row["session_id"]))
#             if os.path.exists(path):
#                 reserved = path
#                 try:
#                     data = read_json(path)
#                     token = data.get("token") if isinstance(data, dict) else None
#                 except (OSError, ValueError):
#                     token = None
#                 row["reservation"] = path
#                 row["reservation_id"] = str(token or os.path.getmtime(path))
#         if entry is None:
#             why = "no live session has that session id"
#         elif str(entry.get("procStart") or "") != row["process_start"]:
#             why = "another process holds that session now (process start differs)"
#         elif reserved:
#             why = f"restart blocked: reservation {reserved}"
#         elif boxes.get(row["session_id"]) not in ("empty", "suggestion"):
#             why = f"its input box is {boxes.get(row['session_id'])}, not empty"
#         else:
#             why = restartable(sessions_dir, proc_dir, projects_dir, allowed, entry)
#         row["restartable"] = why is None
#         row["why_not"] = why


# --- fingerprint and diff -----------------------------------------------------------------------


def _box(state: str) -> str:
    return "clear" if state in ("empty", "suggestion") else state


def fingerprint(snap: dict, prev: dict | None) -> dict:
    prev = prev or {}
    sessions = {
        s["session_id"]: {
            "name": s["name"],
            "pane": s["pane"],
            "status": s["status"],
            "last_message": s["last_assistant_id"],
            "input_box": _box(s["input_box"]),
            "stalled": s["stalled"],
        }
        for s in snap["sessions"]
        if not s["orchestrator"]
    }
    # Each open PR: its unresolved thread ids with their last comment time.
    prs = {
        repo: {str(p["number"]): p["threads"] for p in info["open"]}
        for repo, info in snap["prs"].items()
    }
    usage = snap["usage"]["weekly_percent"]
    base = prev.get("usage")
    if (
        isinstance(usage, (int, float))
        and isinstance(base, (int, float))
        and abs(usage - base) < USAGE_STEP
    ):
        usage = base  # under one point from the last reported value: noise
    return {
        "schema": SCHEMA,
        "sessions": sessions,
        "prs": prs,
        "usage": "unknown" if usage is None else usage,
        # DISABLED-IN-PUBLIC: session restart
        # # Restart reservations seen on handoff-due rows: reported once each, then quiet.
        # "reservations": {
        #     r["session_id"]: r["reservation_id"]
        #     for r in snap["handoff_due"]
        #     if r.get("reservation_id")
        # },
    }


def diff(
    prev: dict | None,
    cur: dict,
    snap: dict,
    last_full: datetime | None,
    now: datetime,
    heartbeat: float,
) -> list[dict]:
    changes: list[dict] = []
    # DISABLED-IN-PUBLIC: session restart
    # # A restartable handoff-due row counts on every fire: the sweep does a dry run on one fire
    # # and the restart on a later one (checklist section 13).
    # changes: list[dict] = [
    #     {"kind": "handoff-due", "session": r["session"], "pane": r["pane"]}
    #     for r in snap["handoff_due"]
    #     if r["restartable"]
    # ]
    if not prev or prev.get("schema") != SCHEMA:
        return [{"kind": "no-previous-snapshot"}, *changes]
    if last_full is None or (now - last_full).total_seconds() >= heartbeat:
        changes.append(
            {
                "kind": "heartbeat",
                "last_full_sweep": iso(last_full) if last_full else None,
            }
        )
    # DISABLED-IN-PUBLIC: session restart
    # old_res = prev.get("reservations") or {}
    # for r in snap["handoff_due"]:
    #     sid = r["session_id"]
    #     if sid in cur["reservations"] and old_res.get(sid) != cur["reservations"][sid]:
    #         changes.append(
    #             {
    #                 "kind": "restart-blocked",
    #                 "session": r["session"],
    #                 "pane": r["pane"],
    #                 "reservation": r["reservation"],
    #             }
    #         )
    old, new = prev.get("sessions") or {}, cur["sessions"]
    for sid in sorted(new.keys() - old.keys()):
        changes.append(
            {
                "kind": "session-added",
                "session": new[sid]["name"],
                "pane": new[sid]["pane"],
            }
        )
    for sid in sorted(old.keys() - new.keys()):
        changes.append(
            {
                "kind": "session-gone",
                "session": old[sid].get("name"),
                "pane": old[sid].get("pane"),
            }
        )
    for sid in sorted(new.keys() & old.keys()):
        a, b = old[sid], new[sid]
        for field, kind in (
            ("name", "renamed"),
            ("pane", "pane"),
            ("status", "status"),
            ("input_box", "input-box"),
        ):
            if a.get(field) != b[field]:
                changes.append(
                    {
                        "kind": kind,
                        "session": b["name"],
                        "pane": b["pane"],
                        "from": a.get(field),
                        "to": b[field],
                    }
                )
        # A new message counts when the session now waits (idle, shell) or its status changed;
        # busy-to-busy progress does not (a stall is caught below).
        if a.get("last_message") != b["last_message"] and (
            b["status"] in WAITING or a.get("status") != b["status"]
        ):
            changes.append(
                {"kind": "new-message", "session": b["name"], "pane": b["pane"]}
            )
        if b["stalled"] and not a.get("stalled"):
            changes.append({"kind": "stalled", "session": b["name"], "pane": b["pane"]})
    oldp, newp = prev.get("prs") or {}, cur["prs"]
    for repo in sorted(newp.keys() - oldp.keys()):
        changes.append(
            {
                "kind": "repo-added",
                "repo": repo,
                "open_prs": sorted(int(n) for n in newp[repo]),
            }
        )
    for repo in sorted(oldp.keys() - newp.keys()):
        changes.append({"kind": "repo-gone", "repo": repo})
    for repo in sorted(newp.keys() & oldp.keys()):
        a, b = oldp[repo], newp[repo]
        for n in sorted(b.keys() - a.keys(), key=int):
            changes.append(
                {
                    "kind": "pr-opened",
                    "repo": repo,
                    "pr": int(n),
                    "unresolved_threads": len(b[n]),
                }
            )
        for n in sorted(a.keys() - b.keys(), key=int):
            changes.append({"kind": "pr-closed", "repo": repo, "pr": int(n)})
        for n in sorted(a.keys() & b.keys(), key=int):
            old_t, new_t = a[n], b[n]
            if old_t != new_t:
                changes.append(
                    {
                        "kind": "pr-threads",
                        "repo": repo,
                        "pr": int(n),
                        "from": len(old_t),
                        "to": len(new_t),
                        "opened": sorted(new_t.keys() - old_t.keys()),
                        "resolved": sorted(old_t.keys() - new_t.keys()),
                        "updated": sorted(
                            t
                            for t in new_t.keys() & old_t.keys()
                            if old_t[t] != new_t[t]
                        ),
                    }
                )
    if prev.get("usage") != cur["usage"]:
        changes.append({"kind": "usage", "from": prev.get("usage"), "to": cur["usage"]})
    return changes


# --- output -------------------------------------------------------------------------------------


def facts(
    snap: dict, changes: list[dict], snapshot_path: str, failures: list[str]
) -> str:
    public = {k: v for k, v in snap.items() if k != "fingerprint"}
    failed = (
        "The precheck failed: it could not read these facts, so check them yourself; "
        "the rest of the snapshot is current, but there is no list of changes.\n\n"
        + "".join(f"- {f}\n" for f in failures)
        + "\n"
        if failures
        else ""
    )
    body = (
        "## Precheck facts\n\n"
        f"Written by scripts/marshal/precheck.py at {snap['taken_at']} ({snap['taken_at_local']}).\n\n"
        + failed
        + "Changes since the last sweep:\n\n```json\n"
        + "\n".join(json.dumps(c) for c in changes)
        + "\n```\n\nSnapshot:\n\n```json\n"
        + json.dumps(public, indent=1)
        + "\n```\n"
    )
    if len(body) > MAX_FACTS:
        body = (
            body.split("Snapshot:", 1)[0]
            + f"Snapshot: too large to include; read {snapshot_path}.\n"
        )
    return body


def write_atomic(path: str, data: dict) -> None:
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".snapshot.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as fh:
            json.dump(data, fh, indent=1)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def load_previous(path: str) -> tuple[dict | None, datetime | None]:
    """The previous snapshot's fingerprint and the time of the last full sweep it recorded."""
    try:
        data = read_json(path)
    except (OSError, ValueError):
        return None, None
    if not isinstance(data, dict) or not isinstance(data.get("fingerprint"), dict):
        return None, None
    return data["fingerprint"], parse_time(data.get("full_sweep_at"))


def main(argv: list[str] | None = None) -> int:
    env = os.environ.get
    home = os.path.expanduser("~")
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument(
        "--dry-run", action="store_true", help="compare and print; write nothing"
    )
    args = p.parse_args(argv)
    repo = env("MARSHAL_PRECHECK_REPO") or os.path.dirname(os.path.dirname(_here))
    cache = env("MARSHAL_SWEEP_CACHE") or os.path.join(
        home, ".cache", "claude", "marshal-sweep"
    )
    snapshot_path = os.path.join(cache, "snapshot.json")
    now = (
        parse_time(env("MARSHAL_PRECHECK_NOW")) if env("MARSHAL_PRECHECK_NOW") else None
    )
    now = now or datetime.now(UTC)
    try:
        settings = load_settings(repo)
        zone = str(require(settings, "timezone"))
        extra_repos = watch_repos(settings)
    except SettingsError as err:
        print(f"precheck: {err}", file=sys.stderr)
        return 2

    dirs = (
        env("MARSHAL_PRECHECK_SESSIONS_DIR")
        or os.path.join(home, ".claude", "sessions"),
        env("MARSHAL_PRECHECK_PROC_DIR") or "/proc",
        env("MARSHAL_PRECHECK_PROJECTS_DIR")
        or os.path.join(home, ".claude", "projects"),
    )
    sessions, entries, errors = collect_sessions(
        *dirs,
        env("MARSHAL_PRECHECK_TMUX") or "tmux",
        env("MARSHAL_PRECHECK_GIT") or "git",
        now,
        float(env("MARSHAL_PRECHECK_STALL") or STALL_SECONDS),
    )
    repos = sorted({s["repo"] for s in sessions if s["repo"]} | set(extra_repos))
    prs = collect_prs(
        repos,
        env("MARSHAL_PRECHECK_GH") or "gh",
        float(env("MARSHAL_PRECHECK_PR_TIMEOUT") or 30),
    )
    # DISABLED-IN-PUBLIC: session restart
    # due = read_handoff_due(os.path.join(repo, "state", "compactions.md"))
    # check_handoffs(
    #     due,
    #     sessions,
    #     entries,
    #     dirs,
    #     load_allowed_children(
    #         os.path.join(os.path.dirname(_here), "sessions", "idle-children.txt")
    #     ),
    #     env("RESTART_STATE_DIR") or os.path.join(home, ".cache", "claude", "restart"),
    # )
    snap = {
        "schema": SCHEMA,
        "taken_at": iso(now),
        "taken_at_local": local_time(now, zone),
        "sessions": sessions,
        "prs": prs,
        "usage": read_usage(os.path.join(repo, "state", "usage.md")),
        # "handoff_due": due,  # DISABLED-IN-PUBLIC: session restart
        "errors": errors,
    }
    usage = snap["usage"]["weekly_percent"]
    usage_text = "unknown" if usage is None else usage
    # A required fact that could not be read in full fails the precheck: the sweep then runs
    # in full, and the last good snapshot stays the baseline for the next fire.
    failures = errors + [
        f"open PRs of {r}: {info['error']}"
        for r, info in prs.items()
        if info["state"] != "ok"
    ]
    if failures:
        print(f"failed {usage_text}")
        print(facts(snap, [], snapshot_path, failures), end="")
        return 0
    prev, last_full = load_previous(snapshot_path)
    snap["fingerprint"] = fingerprint(snap, prev)
    changes = diff(
        prev,
        snap["fingerprint"],
        snap,
        last_full,
        now,
        float(env("MARSHAL_PRECHECK_HEARTBEAT") or HEARTBEAT_SECONDS),
    )
    # A change starts a full sweep; sweep.sh deletes this file when that sweep fails.
    snap["full_sweep_at"] = iso(now) if changes else (last_full and iso(last_full))
    if not args.dry_run:
        write_atomic(snapshot_path, snap)
    print(f"{'changed' if changes else 'unchanged'} {usage_text}")
    print(facts(snap, changes, snapshot_path, []), end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
