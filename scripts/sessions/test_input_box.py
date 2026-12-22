"""Tests for input_box.py: what a session's input box holds, from a tmux capture with colours.
The fixtures are made-up screens that keep Claude Code's real layout and colour codes.
Run: python3 -I scripts/sessions/test_input_box.py
"""

import os
import sys
import unittest

here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, here)
from input_box import input_box


class InputBoxTests(unittest.TestCase):
    def test_input_box_reads_every_line_between_its_borders(self):
        cases = {
            "input-box-empty.txt": "empty",
            "input-box-suggestion.txt": "suggestion",
            "input-box-chip.txt": "suggestion",  # the file-context chip is not typing
            "input-box-typed.txt": "typed",
            "input-box-blank-first-line.txt": "typed",  # the draft starts on line two
            "input-box-multiline.txt": "typed",
            "input-box-no-box.txt": "missing",
            "input-box-no-bottom-rule.txt": "missing",
            # The real top border carries the session name after the rule.
            "input-box-named-rule-suggestion.txt": "suggestion",
            "input-box-named-rule-typed-line-two.txt": "typed",
        }
        for name, state in cases.items():
            with (
                self.subTest(name=name),
                open(os.path.join(here, "fixtures", name)) as fh,
            ):
                self.assertEqual(input_box(fh.read()), state)

    def test_input_box_dim_then_normal_text_is_typing(self):
        rule = "\x1b[38;5;244m" + "\u2500" * 30
        box = "\x1b[39m\u276f\u00a0"
        for inside, state in (
            (box + "\x1b[2mdim\x1b[0m and then typed", "typed"),
            (box + "\x1b[38;5;74m[\u29c9 In a.env] typed after the chip", "typed"),
            (
                box + "\x1b[2mfirst\x1b[0m\n\x1b[2m  second, also dim\x1b[0m",
                "suggestion",
            ),
        ):
            with self.subTest(inside=inside):
                self.assertEqual(input_box(f"{rule}\n{inside}\n{rule}\nstatus"), state)

    def test_a_palette_colour_numbered_2_is_not_dim(self):
        rule = "\u2500" * 12
        for colour in ("38;5;2", "48;5;2", "38;2;2;2;2"):
            with self.subTest(colour=colour):
                inside = f"\u276f \x1b[{colour}mtyped in colour"
                self.assertEqual(input_box(f"{rule}\n{inside}\n{rule}"), "typed")


if __name__ == "__main__":
    unittest.main()
