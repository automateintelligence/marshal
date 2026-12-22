"""Settings of a Marshal workspace: config/marshal.json. Standard library only.

    from settings import load_settings      (with scripts/marshal/ on sys.path)
    settings = load_settings(workspace_folder)

Do not import this as `marshal.settings`: `marshal` is a built-in Python module.
config/marshal.example.json documents every key. Keys that start with `_` are notes.
"""

from __future__ import annotations

import json
from pathlib import Path

SETTINGS_PATH = "config/marshal.json"
REQUIRED_KEYS = ("owner_name", "timezone", "projects")


class SettingsError(ValueError):
    """config/marshal.json is missing or cannot be used; the message says what to fix."""


def load_settings(root: str | Path) -> dict:
    """The settings in <root>/config/marshal.json. Raises SettingsError, naming a missing key."""
    path = Path(root) / SETTINGS_PATH
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as err:
        raise SettingsError(
            f"cannot read {path}: {err.strerror or err} "
            f"(copy config/marshal.example.json to {SETTINGS_PATH} and fill it in)"
        ) from err
    except ValueError as err:
        raise SettingsError(f"{path} is not valid JSON ({err})") from err
    if not isinstance(data, dict):
        raise SettingsError(f"{path} is not a JSON object")
    for key in REQUIRED_KEYS:
        if key not in data:
            raise SettingsError(f"{path}: missing key '{key}'")
    return data
