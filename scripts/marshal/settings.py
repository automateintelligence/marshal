#!/usr/bin/env python3
"""Workspace settings: config/marshal.json in the Marshal workspace, read the same way by every script.

    from settings import load_settings
    settings = load_settings(root)   # root: the workspace folder

From a shell script (the cron sweep), for the workspace at MARSHAL_ROOT or else the one holding this file:

    scripts/marshal/settings.py get KEY   print one setting of the checked file (text as is, the rest as JSON)
    scripts/marshal/settings.py cache     print the cron sweep's cache folder; reads no settings file

The file names the owner, their time zone and their projects. config/marshal.example.json lists every
key, with what it is for; /marshal:init copies it. Standard library only. A missing or wrong key stops
with SettingsError, whose message names the key and the file.

Keys every feature may rely on:
  owner_name   how Marshal and its pages address the owner (text)
  timezone     the owner's IANA time zone, such as "Europe/Berlin": dates, "today" and times shown to them
  projects     list of {"code": "AT", "name": "Atlas"}, in the owner's priority order; codes are capital
               letters and digits, starting with a letter, and unique
A feature that needs more keeps them under its own name (the Decision Board under "board") and checks
them itself. The cron sweep's own key is optional:
  watch_repos  GitHub repos ("owner/name") whose open PRs the sweep's precheck always reads, on top of
               the repos of the live sessions; checked by watch_repos()
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

SETTINGS_PATH = Path("config") / "marshal.json"
_CODE = re.compile(r"^[A-Z][A-Z0-9]*$")
_REPO = re.compile(r"^[\w.-]+/[\w.-]+$")


class SettingsError(Exception):
    """The settings file is missing, unreadable, or a key is missing or wrong."""


def settings_file(root: Path | str) -> Path:
    return Path(root) / SETTINGS_PATH


def load_settings(root: Path | str) -> dict[str, Any]:
    """config/marshal.json of the workspace at root, checked. Raises SettingsError."""
    path = settings_file(root)
    return check_settings(read_file(path), path)


def read_file(path: Path) -> object:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise SettingsError(
            f"no settings file {path} ({exc.strerror or exc}); copy config/marshal.example.json "
            "there and fill it in"
        ) from exc
    try:
        return json.loads(text)
    except ValueError as exc:
        raise SettingsError(f"{path} is not valid JSON: {exc}") from exc


def check_settings(data: object, path: Path | str = SETTINGS_PATH) -> dict[str, Any]:
    """The settings, checked: the first problem found raises SettingsError naming the key."""
    if not isinstance(data, dict):
        raise SettingsError(f"{path} must hold one JSON object")

    def need(key: str) -> Any:
        if key not in data:
            raise SettingsError(f"{path}: missing key {key!r}")
        return data[key]

    owner = need("owner_name")
    if not isinstance(owner, str) or not owner.strip():
        raise SettingsError(f"{path}: 'owner_name' must be non-empty text")
    zone = need("timezone")
    if not isinstance(zone, str) or not zone.strip():
        raise SettingsError(f"{path}: 'timezone' must be an IANA time zone name")
    try:
        ZoneInfo(zone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise SettingsError(
            f"{path}: 'timezone' {zone!r} is not a known IANA time zone"
        ) from exc
    projects = need("projects")
    if not isinstance(projects, list) or not projects:
        raise SettingsError(f"{path}: 'projects' must be a non-empty list")
    seen: set[str] = set()
    for i, project in enumerate(projects):
        where = f"{path}: 'projects' entry {i}"
        if not isinstance(project, dict):
            raise SettingsError(f"{where} must be an object with 'code' and 'name'")
        code, name = project.get("code"), project.get("name")
        if not isinstance(code, str) or not _CODE.match(code):
            raise SettingsError(
                f"{where}: 'code' must be capital letters and digits, starting with a letter"
            )
        if not isinstance(name, str) or not name.strip():
            raise SettingsError(f"{where}: 'name' must be non-empty text")
        if code in seen:
            raise SettingsError(f"{where}: code {code!r} appears twice")
        seen.add(code)
    return data


def project_codes(settings: dict[str, Any]) -> tuple[str, ...]:
    """The project codes, in the owner's priority order."""
    return tuple(p["code"] for p in settings["projects"])


def watch_repos(settings: dict[str, Any]) -> list[str]:
    """The cron sweep's optional watch_repos list, sorted; SettingsError when it is malformed."""
    value = settings.get("watch_repos", [])
    if not isinstance(value, list) or not all(
        isinstance(repo, str) and _REPO.match(repo) for repo in value
    ):
        raise SettingsError(
            f"{SETTINGS_PATH}: 'watch_repos' must be a list of \"owner/name\" strings"
        )
    return sorted(set(value))


def sweep_cache(root: Path | str) -> str:
    """The cron sweep's cache folder: one per repository, shared by its linked worktrees."""
    override = os.environ.get("MARSHAL_SWEEP_CACHE")
    if override:
        return os.path.abspath(override)
    common = subprocess.check_output(
        ["git", "-C", str(root), "rev-parse", "--path-format=absolute"]
        + ["--git-common-dir"],
        text=True,
    ).strip()
    key = hashlib.sha256(os.fsencode(os.path.realpath(common))).hexdigest()
    return os.path.expanduser(f"~/.cache/claude/marshal-sweep/{key}")


def main(argv: list[str]) -> int:
    if argv != ["cache"] and (len(argv) != 2 or argv[0] != "get"):
        print("usage: settings.py get KEY | cache", file=sys.stderr)
        return 2
    root = os.environ.get("MARSHAL_ROOT") or Path(__file__).resolve().parents[2]
    if argv == ["cache"]:
        print(sweep_cache(root))
        return 0
    try:
        settings = load_settings(root)
        if argv[1] not in settings:
            raise SettingsError(f"{settings_file(root)}: missing key {argv[1]!r}")
    except SettingsError as exc:
        print(f"settings: {exc}", file=sys.stderr)
        return 1
    value = settings[argv[1]]
    print(value if isinstance(value, str) else json.dumps(value))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
