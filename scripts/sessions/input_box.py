"""What a Claude Code session's input box holds, read from `tmux capture-pane -e -p` (the -e keeps
the colour codes that tell a dim suggestion from typed text). Standard library only. Used by
scripts/marshal/precheck.py.

These functions come unchanged from the private workspace's restart_plan.py, whose session
restart feature is not part of the public plugin.
"""

from __future__ import annotations

import itertools
import re


def input_box(capture: str) -> str:
    """What the old session's input box holds, from `tmux capture-pane -e -p`: "empty",
    "suggestion" (dim text, ESC[2m, typed by nobody) or "typed" (normal-weight text on ANY line
    of the box: someone's unsent draft). The box is the last pair of rule lines (────) with the
    ❯ prompt between them; when they cannot be found the answer is "missing"."""
    lines = capture.splitlines()
    rules = [i for i, ln in enumerate(lines) if _RULE.match(_plain(ln))]
    box = None
    for top, bottom in itertools.pairwise(rules):
        inside = lines[top + 1 : bottom]
        if inside and "❯" in _plain(inside[0]):
            box = inside
    if box is None:
        return "missing"
    first = box[0].split("❯", 1)[1]
    # Claude Code's file-context chip ("[⧉ In some-file]") sits in the box but is not typing.
    first = re.sub(r"^((?:\x1b\[[0-9;]*m|[\s\xa0])*)\[⧉ [^\]\x1b]*\]", r"\1", first)
    seen_dim = False
    for line in [first, *box[1:]]:
        dim = False
        for token in re.split(r"(\x1b\[[0-9;]*m)", line):
            if token.startswith("\x1b["):
                dim = _dim_after(dim, token[2:-1])
                continue
            if _plain(token).replace("\xa0", " ").strip():
                if not dim:
                    return "typed"
                seen_dim = True
    return "suggestion" if seen_dim else "empty"


# A border line of the input box: at least ten ─, optionally followed by a label (the top border
# carries the session name, "──── [AT] REVIEW: ... -srv ─").
_RULE = re.compile(r"^\s*─{10,}")


def _plain(text: str) -> str:
    return re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", text)


def _dim_after(dim: bool, params: str) -> bool:
    """Whether text is dim after one SGR sequence (ESC[<params>m); colour arguments of 38 and
    48 (5;n or 2;r;g;b) are skipped so a palette number 2 is not read as "dim"."""
    codes = params.split(";") if params else ["0"]
    i = 0
    while i < len(codes):
        code = codes[i]
        if code in ("38", "48") and i + 1 < len(codes):
            i += 3 if codes[i + 1] == "5" else 5 if codes[i + 1] == "2" else 1
            continue
        if code == "2":
            dim = True
        elif code in ("0", "22", ""):
            dim = False
        i += 1
    return dim
