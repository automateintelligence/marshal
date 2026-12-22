"""Tests for settings.py: config/marshal.json of a workspace, read and checked.
The example file that init copies must load as it is. Made-up owner and projects.
Run: python3 -I scripts/marshal/test_settings.py   (pytest collects it too)
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from settings import SettingsError, load_settings, project_codes

EXAMPLE = Path(__file__).resolve().parents[2] / "config" / "marshal.example.json"
GOOD: dict[str, Any] = {
    "owner_name": "Alex",
    "timezone": "Europe/Berlin",
    "projects": [{"code": "AT", "name": "Atlas"}, {"code": "BC2", "name": "Beacon"}],
}


class SettingsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def write(self, data: object) -> None:
        path = self.root / "config" / "marshal.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(
            data if isinstance(data, str) else json.dumps(data), encoding="utf-8"
        )

    def refused(self, data: object) -> str:
        self.write(data)
        with self.assertRaises(SettingsError) as caught:
            load_settings(self.root)
        return str(caught.exception)

    def test_good_settings_load_and_keep_extra_keys(self) -> None:
        self.write({**GOOD, "board": {"artifact": ""}, "_note": "ignored"})
        got = load_settings(str(self.root))
        self.assertEqual(got["owner_name"], "Alex")
        self.assertEqual(got["board"], {"artifact": ""})
        self.assertEqual(project_codes(got), ("AT", "BC2"))

    def test_the_example_file_loads_as_shipped(self) -> None:
        self.write(EXAMPLE.read_text(encoding="utf-8"))
        got = load_settings(self.root)
        self.assertEqual(project_codes(got)[-1], "MSL")
        self.assertEqual(got["board"]["marshal_session"], "[MSL] OPS: Marshal")

    def test_a_missing_file_says_where_and_what_to_copy(self) -> None:
        with self.assertRaises(SettingsError) as caught:
            load_settings(self.root)
        self.assertIn(str(self.root / "config" / "marshal.json"), str(caught.exception))
        self.assertIn("marshal.example.json", str(caught.exception))

    def test_every_problem_names_its_key(self) -> None:
        for data, says in (
            ("{not json", "not valid JSON"),
            ([GOOD], "one JSON object"),
            (
                {k: v for k, v in GOOD.items() if k != "owner_name"},
                "missing key 'owner_name'",
            ),
            ({**GOOD, "owner_name": " "}, "'owner_name'"),
            (
                {k: v for k, v in GOOD.items() if k != "timezone"},
                "missing key 'timezone'",
            ),
            ({**GOOD, "timezone": "Atlantis/Capital"}, "'timezone'"),
            ({**GOOD, "timezone": "../etc"}, "'timezone'"),
            (
                {k: v for k, v in GOOD.items() if k != "projects"},
                "missing key 'projects'",
            ),
            ({**GOOD, "projects": []}, "'projects'"),
            ({**GOOD, "projects": ["AT"]}, "entry 0"),
            ({**GOOD, "projects": [{"code": "at", "name": "Atlas"}]}, "'code'"),
            ({**GOOD, "projects": [{"code": "1A", "name": "Atlas"}]}, "'code'"),
            ({**GOOD, "projects": [{"code": "AT", "name": ""}]}, "'name'"),
            (
                {
                    **GOOD,
                    "projects": [
                        {"code": "AT", "name": "A"},
                        {"code": "AT", "name": "B"},
                    ],
                },
                "twice",
            ),
        ):
            with self.subTest(says=says):
                self.assertIn(says, self.refused(data))


if __name__ == "__main__":
    unittest.main()
