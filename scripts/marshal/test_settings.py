"""Tests for settings.py: config/marshal.json, read with the standard library only.
Run: python3 -I scripts/marshal/test_settings.py
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, here)
from settings import SettingsError, load_settings, require, watch_repos

EXAMPLE = os.path.join(
    os.path.dirname(os.path.dirname(here)), "config", "marshal.example.json"
)


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def put(self, text):
        os.makedirs(os.path.join(self.root, "config"), exist_ok=True)
        with open(os.path.join(self.root, "config", "marshal.json"), "w") as fh:
            fh.write(text)

    def test_the_example_file_is_valid_and_has_every_key(self):
        os.makedirs(os.path.join(self.root, "config"))
        shutil.copy(EXAMPLE, os.path.join(self.root, "config", "marshal.json"))
        s = load_settings(self.root)
        for key in ("owner_name", "timezone", "projects"):
            require(s, key)
        self.assertEqual(watch_repos(s), [])
        self.assertTrue(all({"code", "name"} <= set(p) for p in s["projects"]))

    def test_errors_name_the_file_or_the_key(self):
        with self.assertRaisesRegex(SettingsError, r"config/marshal\.json is missing"):
            load_settings(self.root)
        self.put("{not json")
        with self.assertRaisesRegex(SettingsError, "could not be read"):
            load_settings(self.root)
        self.put("[1, 2]")
        with self.assertRaisesRegex(SettingsError, "one JSON object"):
            load_settings(self.root)
        for value in (None, "", []):
            with (
                self.subTest(value=value),
                self.assertRaisesRegex(
                    SettingsError, "setting 'owner_name' is missing"
                ),
            ):
                require({"owner_name": value}, "owner_name")
        with self.assertRaisesRegex(SettingsError, "not a known IANA time zone"):
            require({"timezone": "Mars/Olympus"}, "timezone")

    def test_watch_repos_must_be_owner_name_strings(self):
        self.assertEqual(
            watch_repos({"watch_repos": ["b/x", "a/y", "b/x"]}), ["a/y", "b/x"]
        )
        for bad in ("a/b", ["a"], ["a/b/c"], [3], ["a b/c"]):
            with self.subTest(value=bad), self.assertRaises(SettingsError):
                watch_repos({"watch_repos": bad})

    def test_the_command_line_prints_one_setting(self):
        self.put(
            json.dumps(
                {
                    "timezone": "Asia/Tokyo",
                    "projects": [{"code": "AT", "name": "Atlas"}],
                }
            )
        )

        def get(key):
            return subprocess.run(
                [sys.executable, "-I", os.path.join(here, "settings.py"), "get", key],
                env=dict(os.environ, MARSHAL_ROOT=self.root),
                capture_output=True,
                text=True,
                check=False,
            )

        r = get("timezone")
        self.assertEqual((r.returncode, r.stdout), (0, "Asia/Tokyo\n"))
        r = get("projects")
        self.assertEqual(json.loads(r.stdout), [{"code": "AT", "name": "Atlas"}])
        r = get("owner_name")
        self.assertEqual(r.returncode, 1)
        self.assertIn("setting 'owner_name' is missing", r.stderr)


if __name__ == "__main__":
    unittest.main()
