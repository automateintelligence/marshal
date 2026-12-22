#!/usr/bin/env python3
"""Deny-only PreToolUse gate for the headless sweep; never approves a tool call.

The settings allow list still decides approval. This gate also covers commands Claude treats
as implicitly read-only, and rejects shell syntax and tmux's own command separators.
"""

import json
import os
from pathlib import Path
import re
import shlex
import sys


EXACT_COMMANDS = {
    ("date",), ("date", "-u"),
    ("git", "status"), ("git", "status", "-sb"),
    ("git", "log", "--oneline", "-20"), ("git", "diff", "--stat"),
    ("git", "pull", "--rebase", "github", "main"),
    ("tmux", "ls"), ("tmux", "list-sessions"),
    ("tmux", "list-windows", "-a"), ("tmux", "list-panes", "-a"),
}


def shell_command(command):
    if not isinstance(command, str):
        return False
    args = shlex.split(command)
    if not args:
        return False
    # Canonical single-quoted arguments are literal, including message text containing $ or ;.
    # Also accept ordinary double quotes when there is no expansion or shell syntax at all.
    if command != shlex.join(args) and re.search(r"[;&|<>()$`\n\r\\*?\[\]{}~]", command):
        return False
    if tuple(args) in EXACT_COMMANDS:
        return True
    if args[0] in ("scripts/marshal/commit-state.sh", "scripts/marshal/pending-message.sh"):
        return len(args) > 1  # each helper validates its own arguments
    if args[:2] == ["tmux", "capture-pane"]:
        # -p prints; without it capture-pane mutates the server's paste buffer.
        printed = False
        i = 2
        while i < len(args):
            flag = args[i]
            if flag in ("-p", "-e", "-J"):
                printed |= flag == "-p"
            elif flag in ("-t", "-S", "-E") and i + 1 < len(args):
                i += 1
                pattern = r"%[0-9]+" if flag == "-t" else r"-?[0-9]+"
                if not re.fullmatch(pattern, args[i]):
                    return False
            else:
                return False
            i += 1
        return printed
    if len(args) >= 3 and args[0] == "gh":
        allowed = {("pr", "list"), ("pr", "view"), ("pr", "checks"),
                   ("issue", "list"), ("issue", "view"), ("run", "list"), ("run", "view")}
        if tuple(args[1:3]) not in allowed:
            return False
        # gh's jq engine exposes os.Environ(), including the cron OAuth token. Do not allow
        # evaluators, browser flags, short-option clusters or future flags by default.
        valued = {"-R", "--repo", "--json", "--limit", "--state", "--author", "--assignee",
                  "--base", "--head", "--label", "--search", "--app", "--milestone",
                  "--mention", "--branch", "--user", "--workflow", "--event", "--status",
                  "--created", "--commit", "--attempt", "--job"}
        switches = {"--comments", "--draft", "--no-draft", "--required", "--log",
                    "--log-failed", "--verbose", "--exit-status", "--all"}
        i = 3
        while i < len(args):
            arg = args[i]
            if arg in valued:
                i += 1
                if i == len(args):
                    return False
            elif arg.startswith("-") and arg not in switches:
                return False
            i += 1
        return True
    return False


def file_allowed(tool, payload, root):
    home = Path.home()
    roots = (root, (home / ".claude/projects").resolve(), (home / ".claude/sessions").resolve())
    value = payload.get("file_path") if tool in ("Read", "Edit") else payload.get("path", str(root))
    if not isinstance(value, str) or not value:
        return False
    path = Path(value).expanduser()
    path = (root / path).resolve()
    secret_dirs = (".ssh", ".aws", ".gnupg", ".config/gh")
    if any(path.is_relative_to((home / name).resolve()) for name in secret_dirs):
        return False
    if path == (home / ".claude/.credentials.json").resolve():
        return False
    if any(p == ".env" or p.startswith(".env.") or p.endswith(".env") for p in path.parts):
        return False
    if tool == "Edit":
        return path == root / "state/loop-log.md"
    if tool == "Glob":
        pattern = payload.get("pattern")
        if not isinstance(pattern, str) or Path(pattern).is_absolute() or ".." in Path(pattern).parts:
            return False
    return any(path.is_relative_to(base) for base in roots)


def permitted(event):
    root = Path(os.environ["MARSHAL_SWEEP_ROOT"]).resolve()
    if Path(event["cwd"]).resolve() != root:
        return False
    tool, payload = event["tool_name"], event["tool_input"]
    if not isinstance(payload, dict):
        return False
    if tool == "Bash":
        return not payload.get("run_in_background") and shell_command(payload.get("command"))
    if tool in ("Read", "Edit", "Glob", "Grep"):
        return file_allowed(tool, payload, root)
    return tool in ("SendMessage", "ListAgents")


def main():
    try:
        accepted = permitted(json.load(sys.stdin))
    except (KeyError, TypeError, ValueError, OSError, RuntimeError):
        accepted = False
    if not accepted:
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "deny",
            "permissionDecisionReason": "Outside the sweep policy. Use a documented tool and one literal command; report unavailable actions to Marshal.",
        }}))


if __name__ == "__main__":
    main()
