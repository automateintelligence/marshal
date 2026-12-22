#!/usr/bin/env python3
"""Owner settings of a Marshal workspace: config/marshal.json. Standard library only.

    scripts/marshal/settings.py get KEY     print one setting (a string as is, anything else as JSON)

From Python:

    from settings import load_settings, require
    settings = load_settings(root)          # dict; SettingsError when the file is missing or broken
    zone = require(settings, "timezone")    # SettingsError naming the key when it is not set

Keys (documented in config/marshal.example.json, which init copies):
  owner_name   how Marshal and its pages address the owner
  timezone     IANA time zone name, for example "Europe/Berlin"
  projects     list of {"code": "...", "name": "..."}
  watch_repos  optional: GitHub repos ("owner/name") whose open PRs the sweep precheck always reads,
               on top of the repos of the live sessions
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import subprocess
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

SETTINGS_REL = os.path.join("config", "marshal.json")
_REPO = re.compile(r"^[\w.-]+/[\w.-]+$")


class SettingsError(Exception):
    """config/marshal.json is missing, unreadable, or lacks a setting."""


def sweep_cache(root: str) -> str:
    """One cache per repository, shared by its linked worktrees."""
    override = os.environ.get("MARSHAL_SWEEP_CACHE")
    if override:
        return os.path.abspath(override)
    common = subprocess.check_output(
        ["git", "-C", root, "rev-parse", "--path-format=absolute", "--git-common-dir"],
        text=True,
    ).strip()
    key = hashlib.sha256(os.fsencode(os.path.realpath(common))).hexdigest()
    return os.path.expanduser(f"~/.cache/claude/marshal-sweep/{key}")


def settings_path(root: str) -> str:
    return os.path.join(root, SETTINGS_REL)


def load_settings(root: str) -> dict:
    """The settings of the workspace at root, as a dict."""
    path = settings_path(root)
    try:
        with open(path) as fh:
            data = json.load(fh)
    except FileNotFoundError:
        raise SettingsError(
            f"{path} is missing: copy config/marshal.example.json to {SETTINGS_REL} and fill it in"
        ) from None
    except (OSError, ValueError) as err:
        raise SettingsError(f"{path} could not be read: {err}") from None
    if not isinstance(data, dict):
        raise SettingsError(f"{path} must hold one JSON object")
    return data


def require(settings: dict, key: str) -> object:
    """One setting; SettingsError naming the key when it is missing or empty."""
    value = settings.get(key)
    if value is None or value == "" or value == []:
        raise SettingsError(f"setting '{key}' is missing from {SETTINGS_REL}")
    if key == "timezone":
        try:
            ZoneInfo(str(value))
        except (ZoneInfoNotFoundError, ValueError):
            raise SettingsError(
                f"setting 'timezone' in {SETTINGS_REL} is not a known IANA time zone: {value!r}"
            ) from None
    return value


def watch_repos(settings: dict) -> list[str]:
    """The optional watch_repos list ("owner/name" strings); SettingsError when malformed."""
    value = settings.get("watch_repos", [])
    if not isinstance(value, list) or not all(
        isinstance(r, str) and _REPO.match(r) for r in value
    ):
        raise SettingsError(
            f"setting 'watch_repos' in {SETTINGS_REL} must be a list of \"owner/name\" strings"
        )
    return sorted(set(value))


def main(argv: list[str]) -> int:
    if argv != ["cache"] and (len(argv) != 2 or argv[0] != "get"):
        print("usage: settings.py get KEY | cache", file=sys.stderr)
        return 2
    root = os.environ.get("MARSHAL_ROOT") or os.path.dirname(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    )
    if argv == ["cache"]:
        print(sweep_cache(root))
        return 0
    try:
        value = require(load_settings(root), argv[1])
    except SettingsError as err:
        print(f"settings: {err}", file=sys.stderr)
        return 1
    print(value if isinstance(value, str) else json.dumps(value))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
