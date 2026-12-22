#!/usr/bin/env python3
"""Decision Board sync: the question files in state/questions/ are the truth; the board shows them.

Spec: docs/specs/2026-12-09-decision-board.md. This script never calls the board. The live Marshal
session does: it saves the new answers and locks from two small queries, runs this script, publishes
the one file of questions it builds, marks the answers taken, sends the relays and stamps them. No
question ever passes through a model. The page never changes an answer or lock it saved: each save is
a record of its own, "ID~checksum", so a wrongly copied one is refused and a mark fits only that one.

    board_sync.py validate                        check every question file
    board_sync.py new --project AT --line Query --draft draft.json [--remote-ref github/main]
    board_sync.py answer ID --choice a --note "..." --source chat|session|marshal
    board_sync.py plan --inbox DIR --count answers=N locks=N --out DIR [--live FILE=SHA256 ...]
    board_sync.py stamp --relays FILE ID [ID ...] record exactly the answers delivered from that plan
    board_sync.py migrate --format                fixed key order and final newline

Every time written to a file comes from this script's own clock (datetime.now(timezone.utc)).
The owner's name, time zone and project codes come from the workspace settings, config/marshal.json
(scripts/marshal/settings.py; --settings names another file).
Exit codes: 0 done, 1 refused (bad input to a command), 2 invalid files or inbox, settings or question folder.
"""

# DISABLED-IN-PUBLIC: rules feature. The public plugin ships the board without rules. Every disabled part is
# marked with that line, so `grep -rn "DISABLED-IN-PUBLIC: rules feature"` finds all of it. Docstring line:
#     board_sync.py rule ID --rule AT-R001 --predicts a   show a rule on an open card

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import re
import subprocess
import sys
import zlib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
from settings import SettingsError, project_codes, read_file, check_settings  # noqa: E402

Doc = dict[str, Any]

STATUSES = ("open", "answered", "done", "withdrawn")
SOURCES = ("board", "chat", "session", "marshal")
RELAYERS = ("marshal", "session", "migration")
ROOT = Path(__file__).resolve().parents[2]  # the workspace
PAGE = ROOT / "docs" / "decision-board.html"
SETTINGS_FILE = ROOT / "config" / "marshal.json"
# What the page writes, and the fields its checksum covers, in this order after the ID.
COLLECTIONS = {
    "answers": ("choice", "note", "at"),
    "locks": ("answer", "source", "answeredAt", "at"),
}
# The states of a review that is not a lock: set aside, or back on the list. The file keeps the last
# one with its key, "time~checksum" of the record, so that an older one coming again changes nothing.
REVIEWS = ("archived", "open")
REVIEW_ORDER = ("state", "key")
# DISABLED-IN-PUBLIC: rules feature
# # The owner's answer to a proposed rule, also a record in locks. It carries the wording seen.
# RULE_STATES = ("adopted", "rejected")
OWN_ANSWER = "own answer"
BATCH_SIZE = 50

# The one fixed order a question file is written in. Option entries: key, text, effect.
FIELD_ORDER = (
    "project",
    "session",
    "asked",
    "status",
    "blocker",
    "title",
    "why",
    "options",
    "rec",
    "blocks",
    "link",
    "answer",
    "answerNote",
    "answeredAt",
    "answerSource",
    "answerKey",
    "relayedAt",
    "relayedBy",
    "doneNote",
    "lockedAt",
    # DISABLED-IN-PUBLIC: rules feature
    # "ruleKey",
    # "noRuleAt",
    "review",
    # DISABLED-IN-PUBLIC: rules feature
    # "rule",
)
OPTION_ORDER = ("key", "text", "effect")
# DISABLED-IN-PUBLIC: rules feature
# RULE_ORDER = ("id", "predicts")
REQUIRED_TEXT = ("project", "session", "title", "why", "blocks", "link")

_NEW_ID = re.compile(
    r"^(?P<project>[A-Z][A-Z0-9]*)-(?P<line>[A-Za-z][A-Za-z0-9]*)-Q(?P<n>\d+)$"
)
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_STAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z$")
# DISABLED-IN-PUBLIC: rules feature
# _RULE_ID = re.compile(r"^(?P<project>[A-Z]+)-R\d{3,}$")
_LINE = re.compile(r"^[A-Za-z][A-Za-z0-9]*$")


class BoardError(Exception):
    """A command was refused; the message says why."""


class InvalidFiles(BoardError):
    """One or more question files, or the inbox, are not valid."""


def utcnow() -> datetime:
    """The script's clock. Tests replace this; nothing else supplies a time."""
    return datetime.now(timezone.utc)


def fmt_time(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_time(text: str) -> datetime:
    if not _STAMP.match(text):
        raise ValueError(f"not a UTC time: {text!r}")
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def local_text(moment: datetime) -> str:
    """A time as the owner reads it, in the time zone of the settings."""
    return moment.astimezone(ZoneInfo(settings()["timezone"])).strftime(
        "%Y-%m-%d %H:%M %Z"
    )


# --- settings ----------------------------------------------------------------------------------

_loaded: dict[tuple[str, int, int], Doc] = {}


def settings() -> Doc:
    """config/marshal.json (SETTINGS_FILE), checked, with the board's own keys checked too. Read again
    when the file changes. Raises SettingsError naming the key that is missing or wrong."""
    path = Path(SETTINGS_FILE)
    try:
        info = path.stat()
        key = (str(path), info.st_mtime_ns, info.st_size)
    except OSError:
        key = (str(path), -1, -1)
    if key not in _loaded:
        data = check_settings(read_file(path), path)
        board = data.get("board", {})
        if not isinstance(board, dict):
            raise SettingsError(f"{path}: 'board' must be an object")
        for name, kind, default in (
            ("artifact", str, ""),
            ("marshal_session", str, "[MSL] OPS: Marshal"),
            ("last_sessions", list, []),
        ):
            value = board.get(name, default)
            if not isinstance(value, kind) or (
                kind is list and not all(isinstance(v, str) for v in value)
            ):
                raise SettingsError(
                    f"{path}: 'board.{name}' must be {'a list of text' if kind is list else 'text'}"
                )
        _loaded.clear()
        _loaded[key] = data
    return _loaded[key]


def projects() -> tuple[str, ...]:
    """The owner's project codes, in priority order."""
    return project_codes(settings())


def owner() -> str:
    return str(settings()["owner_name"]).strip()


# --- question files ----------------------------------------------------------------------------


def id_parts(qid: str) -> tuple[str, int] | None:
    """(project, number) of a valid ID; None when it does not fit. The project is a code of the
    settings."""
    m = _NEW_ID.match(qid)
    if m and m["project"] in projects():
        return m["project"], int(m["n"])
    return None


def canonical(doc: Doc) -> Doc:
    """The doc with its keys in the fixed order (unknown keys last, sorted) and option keys in order."""
    out: Doc = {}
    for name in FIELD_ORDER:
        if name in doc:
            out[name] = doc[name]
    for name in sorted(k for k in doc if k not in FIELD_ORDER):
        out[name] = doc[name]
    options = out.get("options")
    if isinstance(options, list):
        fixed: list[Any] = []
        for opt in options:
            if isinstance(opt, dict):
                ordered = {k: opt[k] for k in OPTION_ORDER if k in opt}
                ordered.update(
                    {k: opt[k] for k in sorted(opt) if k not in OPTION_ORDER}
                )
                fixed.append(ordered)
            else:
                fixed.append(opt)
        out["options"] = fixed
    # DISABLED-IN-PUBLIC: rules feature: was (("rule", RULE_ORDER), ("review", REVIEW_ORDER))
    for name, order in (("review", REVIEW_ORDER),):
        value = out.get(name)
        if isinstance(value, dict) and set(value) == set(order):
            out[name] = {k: value[k] for k in order}
    return out


def canonical_text(doc: Doc) -> str:
    return json.dumps(canonical(doc), indent=1, ensure_ascii=False) + "\n"


def _is_text(value: object) -> bool:
    return isinstance(value, str)


def validate_doc(qid: str, doc: object) -> list[str]:
    """Every problem with one question document; empty when valid."""
    if not isinstance(doc, dict):
        return [f"{qid}: not a JSON object"]
    errors: list[str] = []
    parts = id_parts(qid)
    if parts is None:
        errors.append(
            f"{qid}: not a valid ID (PROJECT-Line-Qn, PROJECT one of {', '.join(projects())})"
        )
    elif doc.get("project") != parts[0]:
        errors.append(f"{qid}: project {doc.get('project')!r} does not match the ID")
    for name in REQUIRED_TEXT:
        if not _is_text(doc.get(name)) or (name != "link" and not doc[name].strip()):
            errors.append(f"{qid}: {name} must be non-empty text")
    asked = doc.get("asked")
    if not isinstance(asked, str) or not _DATE.match(asked):
        errors.append(f"{qid}: asked must be a date YYYY-MM-DD")
    if not isinstance(doc.get("blocker"), bool):
        errors.append(f"{qid}: blocker must be true or false")
    status = doc.get("status")
    if status not in STATUSES:
        errors.append(f"{qid}: status must be one of {', '.join(STATUSES)}")
    keys = _validate_options(qid, doc, errors)
    rec = doc.get("rec")
    if not isinstance(rec, str):
        errors.append(f"{qid}: rec must be text (empty for none)")
    elif rec and rec not in keys:
        errors.append(f"{qid}: rec {rec!r} is not one of the option keys")
    # DISABLED-IN-PUBLIC: rules feature: a "rule" field is now an unknown field.
    # if "rule" in doc:
    #     errors.extend(_validate_rule(qid, doc, keys))
    for name in doc:
        if name not in FIELD_ORDER:
            errors.append(f"{qid}: unknown field {name!r}")
    errors.extend(_validate_state(qid, doc, status))
    return errors


def _validate_options(qid: str, doc: Doc, errors: list[str]) -> set[str]:
    options = doc.get("options")
    keys: set[str] = set()
    if not isinstance(options, list):
        errors.append(f"{qid}: options must be a list (may be empty)")
        return keys
    for i, opt in enumerate(options):
        if not isinstance(opt, dict) or set(opt) != set(OPTION_ORDER):
            errors.append(f"{qid}: option {i} must have exactly key, text, effect")
            continue
        if not all(_is_text(opt[k]) for k in OPTION_ORDER) or not opt["key"].strip():
            errors.append(f"{qid}: option {i} has an empty key or a non-text field")
            continue
        if opt["key"] in keys:
            errors.append(f"{qid}: duplicate option key {opt['key']!r}")
        keys.add(opt["key"])
    return keys


# DISABLED-IN-PUBLIC: rules feature
# def _validate_rule(qid: str, doc: Doc, keys: set[str]) -> list[str]:
#     """A rule is shown on the card, never applied: its ID and the option it predicts."""
#     rule = doc["rule"]
#     if (
#         not isinstance(rule, dict)
#         or set(rule) != set(RULE_ORDER)
#         or not all(_is_text(v) for v in rule.values())
#     ):
#         return [f"{qid}: rule must have exactly id and predicts, both text"]
#     errors: list[str] = []
#     m = _RULE_ID.match(rule["id"])
#     if not m or m["project"] != doc.get("project"):
#         errors.append(
#             f"{qid}: rule {rule['id']!r} is not a rule of {doc.get('project')} (like AT-R001)"
#         )
#     if rule["predicts"] not in keys:
#         errors.append(f"{qid}: rule predicts {rule['predicts']!r}, not an option key")
#     return errors


def _review_key(key: object) -> tuple[datetime, str] | None:
    """The order of reviews: by time, then by checksum. The page orders them the same way."""
    at, _, check = str(key).rpartition("~")
    if not _STAMP.match(at) or not re.fullmatch(r"[0-9a-f]{8}", check):
        return None
    return parse_time(at), check


def _validate_state(qid: str, doc: Doc, status: object) -> list[str]:
    errors: list[str] = []
    for name in ("answer", "answerNote", "doneNote"):
        if name in doc and not _is_text(doc[name]):
            errors.append(f"{qid}: {name} must be text")
    # DISABLED-IN-PUBLIC: rules feature: was ("answeredAt", "relayedAt", "lockedAt", "noRuleAt")
    for name in ("answeredAt", "relayedAt", "lockedAt"):
        if name in doc and not (_is_text(doc[name]) and _STAMP.match(doc[name])):
            errors.append(f"{qid}: {name} must be a UTC time like 2026-12-09T17:04:19Z")
    if "answerSource" in doc and doc["answerSource"] not in SOURCES:
        errors.append(f"{qid}: answerSource must be one of {', '.join(SOURCES)}")
    if "answerKey" in doc and (
        doc.get("answerSource") != "board"
        or not isinstance(doc["answerKey"], str)
        or re.fullmatch(re.escape(qid) + r"~[0-9a-f]{8}", doc["answerKey"]) is None
    ):
        errors.append(f"{qid}: answerKey must name the current board answer record")
    if "relayedBy" in doc and doc["relayedBy"] not in RELAYERS:
        errors.append(f"{qid}: relayedBy must be one of {', '.join(RELAYERS)}")
    if ("relayedAt" in doc) != ("relayedBy" in doc):
        errors.append(f"{qid}: relayedAt and relayedBy go together")
    if status == "open":
        for name in (
            "answer",
            "answerNote",
            "answeredAt",
            "answerSource",
            "answerKey",
            "relayedAt",
            "relayedBy",
            "doneNote",
        ):
            if name in doc:
                errors.append(f"{qid}: an open question has no {name}")
    if status == "answered":
        if not doc.get("answer"):
            errors.append(f"{qid}: answered needs an answer")
        if "relayedAt" not in doc and not (
            "answeredAt" in doc and "answerSource" in doc
        ):
            errors.append(f"{qid}: answered needs answeredAt and answerSource")
    if status in ("answered", "done", "withdrawn") and ("answeredAt" in doc) != (
        "answerSource" in doc
    ):
        errors.append(f"{qid}: answeredAt and answerSource go together")
    if status == "done" and not doc.get("doneNote"):
        errors.append(f"{qid}: done needs a doneNote")
    if status == "withdrawn" and not doc.get("answerNote"):
        errors.append(f"{qid}: withdrawn needs an answerNote saying why")
    for name in ("lockedAt", "review"):
        if status not in ("answered", "done") and name in doc:
            errors.append(f"{qid}: only an answered or done question has {name}")
    if "review" in doc:
        review = doc["review"]
        if (
            not isinstance(review, dict)
            or set(review) != set(REVIEW_ORDER)
            or review["state"] not in REVIEWS
            or _review_key(review["key"]) is None
        ):
            errors.append(f"{qid}: review must have a state and the key of its record")
        if "lockedAt" in doc:
            errors.append(f"{qid}: a locked answer has no other review")
    # DISABLED-IN-PUBLIC: rules feature
    # if "ruleKey" in doc and _review_key(doc["ruleKey"]) is None:
    #     errors.append(f"{qid}: ruleKey must be the key of a record")
    # if ("noRuleAt" in doc or "ruleKey" in doc) and "lockedAt" not in doc:
    #     errors.append(f"{qid}: only a locked answer has a decision on a rule")
    if status != "done" and "doneNote" in doc:
        errors.append(f"{qid}: only a done question has a doneNote")
    return errors


def _read_all(qdir: Path) -> tuple[dict[str, Doc], list[str]]:
    docs: dict[str, Doc] = {}
    errors: list[str] = []
    for path in sorted(qdir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            errors.append(f"{path.name}: unreadable ({exc})")
            continue
        if not isinstance(data, dict):
            errors.append(f"{path.name}: not a JSON object")
            continue
        docs[path.stem] = data
    return docs, errors


def load_questions(qdir: Path) -> dict[str, Doc]:
    """Every question file, parsed. Raises InvalidFiles for unreadable JSON."""
    docs, errors = _read_all(qdir)
    if errors:
        raise InvalidFiles("\n".join(errors))
    return docs


def validate_dir(qdir: Path) -> list[str]:
    docs, errors = _read_all(qdir)
    for qid in sorted(docs):
        errors.extend(validate_doc(qid, docs[qid]))
    return errors


def load_valid(qdir: Path) -> dict[str, Doc]:
    docs = load_questions(qdir)
    errors = [e for qid in sorted(docs) for e in validate_doc(qid, docs[qid])]
    if errors:
        raise InvalidFiles("\n".join(errors))
    return docs


def replace_file(path: Path, text: str) -> None:
    """Write the file in one step, so that it is whole wherever a pass stops."""
    new = path.with_suffix(".tmp")
    new.write_text(text, encoding="utf-8")
    os.replace(new, path)


def write_doc(qdir: Path, qid: str, doc: Doc) -> None:
    replace_file(qdir / f"{qid}.json", canonical_text(doc))


# --- new IDs -----------------------------------------------------------------------------------


def remote_names(ref: str, qdir_in_repo: str, cwd: Path) -> set[str]:
    """Question IDs in a git ref (such as github/main), so a name taken there is never reused."""
    out = subprocess.run(
        [
            "git",
            "ls-tree",
            "--full-tree",
            "--name-only",
            ref,
            f"{qdir_in_repo.rstrip('/')}/",
        ],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    if out.returncode != 0:
        raise BoardError(f"could not read {ref}: {out.stderr.strip()}")
    return {
        Path(line).stem for line in out.stdout.splitlines() if line.endswith(".json")
    }


def next_id(qdir: Path, project: str, line: str, taken: set[str] | None = None) -> str:
    if project not in projects():
        raise BoardError(
            f"unknown project {project!r}; the settings name {', '.join(projects())}"
        )
    if not _LINE.match(line):
        raise BoardError(
            f"session line {line!r} must be letters and digits, starting with a letter"
        )
    prefix = f"{project}-{line}-Q"
    names = {p.stem for p in qdir.glob("*.json")} | (taken or set())
    numbers = [
        int(n[len(prefix) :])
        for n in names
        if n.startswith(prefix) and n[len(prefix) :].isdigit()
    ]
    return f"{prefix}{max(numbers, default=0) + 1}"


def new_question(
    qdir: Path,
    project: str,
    line: str,
    draft: Doc,
    now: datetime,
    taken: set[str] | None = None,
) -> str:
    qid = next_id(qdir, project, line, taken)
    doc: Doc = {
        k: v for k, v in draft.items() if k not in ("project", "asked", "status")
    }
    doc.update(
        project=project,
        asked=now.astimezone(ZoneInfo(settings()["timezone"])).strftime("%Y-%m-%d"),
        status="open",
    )
    doc.setdefault("blocker", False)
    doc.setdefault("options", [])
    doc.setdefault("rec", "")
    doc.setdefault("link", "none")
    errors = validate_doc(qid, doc)
    if errors:
        raise BoardError("; ".join(errors))
    qdir.mkdir(parents=True, exist_ok=True)  # the first question of a new workspace
    write_doc(qdir, qid, doc)
    return qid


# --- answers and relays ------------------------------------------------------------------------


def base_time(doc: Doc) -> datetime | None:
    """When the file's current answer was given; for old files without it, when it was relayed."""
    for name in ("answeredAt", "relayedAt"):
        if name in doc:
            return parse_time(doc[name])
    return None


def is_due(doc: Doc) -> bool:
    """Answered, and the session has not got this answer (never relayed, or relayed before it)."""
    if doc.get("status") != "answered" or doc.get("answerSource") == "session":
        return False
    if "answeredAt" not in doc:
        return False
    if "relayedAt" not in doc:
        return True
    return parse_time(doc["relayedAt"]) < parse_time(doc["answeredAt"])


def record_answer(
    qdir: Path, qid: str, choice: str, note: str, source: str, now: datetime
) -> Doc:
    """Record an answer given outside the board (chat, a session pane, Marshal's own call)."""
    if source not in ("chat", "session", "marshal"):
        raise BoardError(
            "source must be chat, session or marshal (a board answer arrives through plan)"
        )
    docs = load_valid(qdir)
    if qid not in docs:
        raise BoardError(f"no question {qid}")
    doc = copy.deepcopy(docs[qid])
    if doc["status"] not in ("open", "answered"):
        raise BoardError(
            f"{qid} is {doc['status']}; a closed question cannot be answered"
        )
    if "lockedAt" in doc:
        raise BoardError(
            f"{qid} is locked; to change it, ask a new question that links it"
        )
    if (
        source == "marshal"
        and doc["status"] == "answered"
        and doc.get("answerSource") != "marshal"
    ):
        raise BoardError(
            f"{qid} already has {owner()}'s answer; a Marshal's call never replaces it"
        )
    keys = {o["key"] for o in doc["options"]}
    if choice and keys and choice not in keys:
        raise BoardError(
            f"{choice!r} is not an option of {qid} ({', '.join(sorted(keys))})"
        )
    if not choice and not note.strip():
        raise BoardError("give a choice, or a note with the owner's own answer")
    # Later than the answer it replaces, even one dated by a phone whose clock runs ahead: the page
    # shows the latest.
    stamp, before = fmt_time(now), base_time(doc)
    if before is not None and parse_time(stamp) <= before:
        stamp = fmt_time(_ceil_second(before + timedelta(microseconds=1)))
    doc.update(
        status="answered",
        answer=choice or OWN_ANSWER,
        answeredAt=stamp,
        answerSource=source,
    )
    if note.strip():
        doc["answerNote"] = note
    else:
        doc.pop("answerNote", None)
    for name in ("relayedAt", "relayedBy", "review", "answerKey"):
        doc.pop(name, None)
    if source == "session":
        doc.update(relayedAt=stamp, relayedBy="session")
    write_doc(qdir, qid, doc)
    return doc


# DISABLED-IN-PUBLIC: rules feature
# def set_rule(qdir: Path, qid: str, rule_id: str, predicts: str) -> None:
#     """Show a rule on an open card. Refused once answered: a prediction comes before the answer."""
#     docs = load_valid(qdir)
#     if qid not in docs:
#         raise BoardError(f"no question {qid}")
#     if docs[qid]["status"] != "open":
#         raise BoardError(f"{qid} is {docs[qid]['status']}; only an open card gets one")
#     doc = {**docs[qid], "rule": {"id": rule_id, "predicts": predicts}}
#     errors = validate_doc(qid, doc)
#     if errors:
#         raise BoardError("; ".join(errors))
#     path = qdir.parent / "rules" / f"{doc['project']}.md"
#     text = path.read_text(encoding="utf-8") if path.exists() else ""
#     if not any(line.startswith(f"- **{rule_id}** ") for line in text.splitlines()):
#         raise BoardError(f"{path} has no rule {rule_id}")
#     write_doc(qdir, qid, doc)


def _ceil_second(moment: datetime) -> datetime:
    """Round up to a whole second, so a formatted time is never before the moment it names."""
    if moment.microsecond:
        return moment.replace(microsecond=0) + timedelta(seconds=1)
    return moment


def relay_receipt(qid: str, doc: Doc) -> str:
    """Identify the exact answer and destination included in a relay, independent of bookkeeping."""
    fields = ("session", "title", "options", "answer", "answerNote", "answeredAt", "answerSource", "answerKey")
    text = json.dumps([qid, {key: doc.get(key) for key in fields}], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def stamp_relayed(
    qdir: Path, ids: list[str], now: datetime, by: str = "marshal", *, expected: dict[str, str]
) -> list[str]:
    """Record that these answers reached their sessions. All or none."""
    docs = load_valid(qdir)
    problems = [
        f"{i}: not due (no question, not answered, or already relayed)"
        for i in ids
        if i not in docs or not is_due(docs[i])
    ]
    problems.extend(
        f"{qid}: answer or destination changed since the delivered plan; not stamped"
        for qid in ids
        if qid in docs and expected.get(qid) != relay_receipt(qid, docs[qid])
    )
    if problems:
        raise BoardError("\n".join(problems))
    for qid in ids:
        doc = copy.deepcopy(docs[qid])
        # The answer time comes from the board user's clock; never stamp a relay before it.
        doc["relayedAt"] = fmt_time(
            _ceil_second(max(now, parse_time(doc["answeredAt"])))
        )
        doc["relayedBy"] = by
        write_doc(qdir, qid, doc)
    return list(ids)


# --- inbox: new answers and locks ----------------------------------------------------------------


@dataclass
class Record:
    """One saved answer or lock."""

    name: str  # "answers/AT-Query-Q1~1a2b3c4d", its document
    qid: str
    data: Doc
    version: int


@dataclass
class Inbox:
    answers: list[Record]
    locks: list[Record]


def checksum(collection: str, qid: str, data: Doc) -> str:
    """The page names the document with it. It catches a copying mistake, nothing more."""
    names = COLLECTIONS[collection]
    # "rule" stays covered although the rules feature is off: a stray record that carries one is then
    # reported as a bad lock and taken, not refused as miscopied.
    if collection == "locks":
        names = (*names, *(name for name in ("state", "rule", "answerKey") if name in data))
    parts = [qid, *(str(data.get(name)) for name in names)]
    return f"{zlib.crc32(chr(31).join(parts).encode('utf-8', 'replace')):08x}"


def read_inbox(path: Path, counts: dict[str, int]) -> Inbox:
    """answers.jsonl and locks.jsonl: the lines of the two query replies, copied as they are.
    counts: how many documents each reply said it holds, so that no line is missed."""
    found: dict[str, list[Record]] = {}
    for collection in COLLECTIONS:
        source = path / f"{collection}.jsonl"
        try:
            lines = source.read_text(encoding="utf-8").split("\n")
        except (OSError, ValueError) as exc:
            raise InvalidFiles(f"no usable inbox: {source} ({exc})") from exc
        records: dict[str, Record] = {}
        for n, line in enumerate(lines, 1):
            if not line.strip():
                continue
            wrong = InvalidFiles(
                f"{source} line {n} was not copied exactly; copy it again"
            )
            try:
                row = json.loads(line)
                doc_id, data, version = row["id"], row["data"], row["version"]
            except (ValueError, KeyError, TypeError) as exc:
                raise wrong from exc
            if (
                not isinstance(doc_id, str)
                or not isinstance(data, dict)
                or type(version) is not int
            ):
                raise wrong
            qid, _, check = doc_id.rpartition("~")
            name = f"{collection}/{doc_id}"
            if check != checksum(collection, qid, data) or name in records:
                raise wrong
            records[name] = Record(name, qid, data, version)
        if len(records) != counts.get(collection):
            raise InvalidFiles(
                f"{source} holds {len(records)} documents, the reply {counts.get(collection)}: "
                "copy it again"
            )
        # In the order they were saved, so the last one wins. Of two of the same moment the greater
        # name comes first and wins, as on the page.
        by_name = sorted(records.values(), key=lambda rec: rec.name, reverse=True)
        found[collection] = sorted(
            by_name, key=lambda rec: (rec.qid, str(rec.data.get("at")))
        )
    return Inbox(found["answers"], found["locks"])


# --- plan --------------------------------------------------------------------------------------


@dataclass
class Plan:
    docs: dict[str, Doc]  # the question files as they should be after this pass
    changed: list[str]  # IDs whose file differs from what is on disk now
    publish: list[str]  # the board's files that differ from the ones here
    text: str  # questions.json
    # DISABLED-IN-PUBLIC: rules feature
    # rules: dict[str, str]  # proposed rules the owner decided: question ID -> adopted, rejected
    taken: list[Doc]  # the writes that mark answers and locks as taken
    relays: list[Doc]
    reports: list[Doc]


def _report(kind: str, qid: str, detail: str) -> Doc:
    return {"kind": kind, "id": qid, "detail": detail}


def _answer_fields(a: Doc) -> tuple[str, str, str] | None:
    choice, note, at = a.get("choice"), a.get("note"), a.get("at")
    if not (
        isinstance(choice, str)
        and isinstance(note, str)
        and isinstance(at, str)
        and _STAMP.match(at)
    ):
        return None
    if not choice and not note.strip():
        return None
    return choice, note, at


def _replaces(q: Doc, at: str, answer_key: str = "") -> bool:
    """A board answer of this time takes the place of what the file holds. The page decides the
    same way (isPending)."""
    if q["status"] in ("done", "withdrawn"):
        return False
    base = base_time(q)
    return (
        q["status"] == "open"
        or q.get("answerSource") == "marshal"
        or base is None
        or parse_time(at) > base
        or (parse_time(at) == base and q.get("answerSource") == "board"
            and bool(q.get("answerKey")) and answer_key > q["answerKey"])
    )


def _pull_answers(
    docs: dict[str, Doc], box: Inbox, reports: list[Doc], left: set[str]
) -> None:
    for rec in box.answers:
        qid, q = rec.qid, docs.get(rec.qid)
        if q is None:
            detail = "an answer on the board has no question file"
            reports.append(_report("answer_without_question", qid, detail))
            left.add(rec.name)
            continue
        fields = _answer_fields(rec.data)
        if fields is None:
            detail = "the answer has no choice, note or time"
            reports.append(_report("bad_answer", qid, detail))
            continue
        choice, note, at = fields
        if q["status"] in ("done", "withdrawn"):
            base = base_time(q)
            if base is None or parse_time(at) > base:
                detail = f"answered {at} but the question is {q['status']}"
                reports.append(_report("answer_on_closed", qid, detail))
        elif not _replaces(q, at, rec.name.split("/", 1)[1]):
            continue
        elif "lockedAt" in q:
            detail = f"answered {at} but the answer was locked {q['lockedAt']}"
            reports.append(_report("answer_on_locked", qid, detail))
        else:
            for name in ("answerNote", "relayedAt", "relayedBy", "review"):
                q.pop(name, None)  # a new answer has not been relayed or reviewed
            q.update(
                status="answered",
                answer=choice or OWN_ANSWER,
                answeredAt=at,
                answerSource="board",
                answerKey=rec.name.split("/", 1)[1],
            )
            if note.strip():
                q["answerNote"] = note


def _waits(q: Doc, lock: Doc) -> bool:
    """The lock is on a board answer that would replace the file's: that answer is still to come."""
    at = lock.get("answeredAt")
    return (
        lock.get("source") == "board"
        and isinstance(at, str)
        and bool(_STAMP.match(at))
        and "lockedAt" not in q
        and _replaces(q, at, lock.get("answerKey", ""))
    )


def _pull_locks(
    docs: dict[str, Doc],
    box: Inbox,
    reports: list[Doc],
    left: set[str],
    now: datetime,
) -> set[str]:
    """Apply the owner's locks and archives, after their answers. Each names the answer its card showed and
    counts only for that answer. A lock is final; of the others the last one tapped counts.
    Returns the questions with a lock whose answer is still to come; nothing about those is settled
    in this pass."""
    # DISABLED-IN-PUBLIC: rules feature: was
    # locks = [rec for rec in box.locks if rec.data.get("state") not in RULE_STATES]
    # A record with a rule state is now an unknown state: reported as bad_lock.
    locks = list(box.locks)
    waiting = {
        rec.qid for rec in locks if rec.qid in docs and _waits(docs[rec.qid], rec.data)
    }
    for qid in sorted(waiting):
        detail = "the answer it locks has not come down yet"
        reports.append(_report("lock_waits", qid, detail))
    for rec in locks:
        qid, q = rec.qid, docs.get(rec.qid)
        if q is None:
            detail = "a lock on the board has no question file"
            reports.append(_report("lock_without_question", qid, detail))
            left.add(rec.name)
            continue
        if qid in waiting:
            left.add(rec.name)
            continue
        answer, _, answered_at, at = (
            rec.data.get(name) for name in COLLECTIONS["locks"]
        )
        state = rec.data.get("state")
        if not (
            isinstance(answer, str)
            and isinstance(answered_at, str)
            and isinstance(at, str)
            and _STAMP.match(at)
            and (state is None or state in REVIEWS)
        ):
            detail = "the lock has no answer or time, or an unknown state"
            reports.append(_report("bad_lock", qid, detail))
            continue
        if "lockedAt" in q:
            continue
        if (
            q["status"] in ("answered", "done")
            and q.get("answer") == answer
            and q.get("answeredAt", "") == answered_at
            and ("answerKey" not in rec.data or rec.data["answerKey"] == q.get("answerKey"))
        ):
            if state is None:
                q.pop("review", None)
                q["lockedAt"] = fmt_time(now)
                continue
            key = f"{at}~{rec.name.rpartition('~')[2]}"
            last = _review_key(q["review"]["key"]) if "review" in q else None
            this = _review_key(key)
            if this is not None and (last is None or this > last):
                q["review"] = {"state": state, "key": key}
            continue
        # The owner changed their own answer after locking the older one: nothing to tell them.
        if (
            q.get("answerSource") in ("board", "chat", "session")
            and "answeredAt" in q
            and parse_time(q["answeredAt"]) > parse_time(at)
        ):
            continue
        detail = f"{state or 'locked'} {at} for another answer than the file's ({q['status']}); not applied"
        reports.append(_report("lock_stale", qid, detail))
    return waiting


# DISABLED-IN-PUBLIC: rules feature
# def _pull_rules(
#     docs: dict[str, Doc],
#     box: Inbox,
#     proposals: dict[str, str],
#     adopted: set[str],
#     reports: list[Doc],
#     left: set[str],
#     now: datetime,
# ) -> dict[str, str]:
#     """The owner's yes or no to proposed rules. Of several the last counts, and only on the wording that is
#     proposed now. The file keeps its key, so that an older one coming again changes nothing."""
#     last: dict[str, tuple[tuple[datetime, str], str, Record]] = {}
#     for rec in box.locks:
#         qid = rec.qid
#         if rec.data.get("state") not in RULE_STATES:
#             continue
#         if qid not in docs:
#             detail = "a decision on a rule has no question file"
#             reports.append(_report("lock_without_question", qid, detail))
#             left.add(rec.name)
#             continue
#         text = f"{rec.data.get('at')}~{rec.name.rpartition('~')[2]}"
#         key = _review_key(text)
#         if key is None or "lockedAt" not in docs[qid]:
#             detail = "the decision on a rule has no time, or the answer is not locked"
#             reports.append(_report("bad_lock", qid, detail))
#         elif qid not in last or key > last[qid][0]:
#             last[qid] = (key, text, rec)
#     rules: dict[str, str] = {}
#     for qid, (key, text, rec) in sorted(last.items()):
#         q, state = docs[qid], rec.data["state"]
#         before = _review_key(q.get("ruleKey", ""))
#         if before is not None and key <= before:
#             continue
#         q["ruleKey"] = text
#         done = "rejected" if "noRuleAt" in q else "adopted" if qid in adopted else ""
#         if not done and proposals.get(qid) == rec.data.get("rule"):
#             rules[qid] = state
#             if state == "rejected":
#                 q["noRuleAt"] = fmt_time(now)
#         elif state != done:
#             now_is = f"already {done}" if done else "not proposed in this wording now"
#             detail = f"the owner said {state}, but the rule is {now_is}; nothing was done"
#             reports.append(_report("rule_stale", qid, detail))
#     return rules


def relay_message(q: Doc, qid: str, now: datetime) -> str:
    answered = parse_time(q["answeredAt"])
    option = next((o for o in q["options"] if o["key"] == q["answer"]), None)
    choice = f"{q['answer']} ({option['text']})" if option else q["answer"]
    where = {
        "board": "on the Decision Board",
        "chat": "in Marshal's chat",
        "marshal": "by Marshal",
    }[q["answerSource"]]
    name = owner()
    if q["answerSource"] == "marshal":
        head = f"Marshal's call ({name} has not answered this one; do not treat it as their word)"
    else:
        head = f"{name}'s answer"
    lines = [
        f"{head} on {qid}: {q['title']}",
        f"Choice: {choice}",
    ]
    if q.get("answerNote"):
        lines.append(f"Note, word for word: {q['answerNote']}")
    lines.append(f"Given {where} at {local_text(answered)} ({q['answeredAt']}).")
    lines.append(
        "If you already have an earlier answer to this question, this one replaces it."
    )
    lines.append(
        f"Relayed by Marshal at {local_text(now)} ({fmt_time(now)}). The board shows this answer."
    )
    return "\n".join(lines)


def published_text(docs: dict[str, Doc]) -> str:
    """questions.json, the file the page reads: every question file, one per line."""
    # DISABLED-IN-PUBLIC: rules feature: the signature was (docs, proposals), and each row also carried
    #     **({"proposal": proposals[qid]} if qid in proposals else {}),
    # the rule proposed from that answer, if any.
    rows = (
        json.dumps({"id": qid, **canonical(docs[qid])}, ensure_ascii=False)
        for qid in sorted(docs)
    )
    return "[\n" + ",\n".join(rows) + "\n]\n"


def page_mark() -> str:
    """page.json, published beside the page: which page that is. The page's own checksum on the board
    cannot tell, because a publishing tool may add its own text to index.html."""
    return json.dumps({"page": hashlib.sha256(PAGE.read_bytes()).hexdigest()}) + "\n"


def board_settings() -> str:
    """board.json, published beside the page: what the page needs from the settings. The owner's name,
    the time zone of "Today" and the flow line, the projects in priority order, and the session lines
    that sort last."""
    data = settings()
    return (
        json.dumps(
            {
                "owner": owner(),
                "timezone": data["timezone"],
                "projects": [
                    {"code": p["code"], "name": p["name"]} for p in data["projects"]
                ],
                "lastSessions": list(data.get("board", {}).get("last_sessions", [])),
            },
            ensure_ascii=False,
        )
        + "\n"
    )


def make_plan(
    files: dict[str, Doc],
    box: Inbox,
    now: datetime,
    live: dict[str, str],
) -> Plan:
    """live: the SHA-256 that the board lists for each of its files."""
    # DISABLED-IN-PUBLIC: rules feature: make_plan also took
    #     proposals: dict[str, str],  # question ID -> wording of the rule proposed from it
    #     adopted: set[str],  # the questions that already gave a rule
    docs = copy.deepcopy(files)
    reports: list[Doc] = []
    left: set[str] = set()
    _pull_answers(docs, box, reports, left)
    waiting = _pull_locks(docs, box, reports, left, now)
    # DISABLED-IN-PUBLIC: rules feature
    # rules = _pull_rules(docs, box, proposals, adopted, reports, left, now)
    # text = published_text(
    #     docs, {qid: rule for qid, rule in proposals.items() if qid not in rules}
    # )
    text = published_text(docs)
    publish = [
        name
        for name, data in (
            ("page.json", page_mark()),
            ("board.json", board_settings()),
            ("questions.json", text),
        )
        if hashlib.sha256(data.encode("utf-8")).hexdigest() != live.get(name)
    ]
    if "page.json" in publish:
        publish.insert(0, "index.html")
    taken = [
        {
            "op": "update",
            "path": rec.name,
            "data": {"taken": True},
            "ifVersion": rec.version,
        }
        for rec in (*box.answers, *box.locks)
        if rec.name not in left
    ]
    relays = [
        {
            "id": qid,
            "session": q["session"],
            "title": q["title"],
            "source": q["answerSource"],
            "answeredAt": q["answeredAt"],
            "receipt": relay_receipt(qid, q),
            "message": relay_message(q, qid, now),
        }
        for qid, q in sorted(docs.items())
        if is_due(q) and qid not in waiting
    ]
    changed = sorted(qid for qid in docs if docs[qid] != files[qid])
    # DISABLED-IN-PUBLIC: rules feature: Plan(docs, changed, publish, text, rules, taken, relays, reports)
    return Plan(docs, changed, publish, text, taken, relays, reports)


def plan_pass(
    qdir: Path, box: Inbox, now: datetime, live: dict[str, str], dry_run: bool = False
) -> Plan:
    """Plan one pass on the files of a state folder and, unless it is a dry run, write them. Each
    file is written in one step: wherever the pass stops, the next one finishes it."""
    # DISABLED-IN-PUBLIC: rules feature: adopted rules were written first, then the question files, then
    # the rejected proposals went.
    # import rules_update  # it imports this module
    #
    # state = qdir.parent
    files = load_valid(qdir)
    # proposals, bad = rules_update.proposals(state)
    # plan = make_plan(files, box, now, live, proposals, rules_update.adopted(state))
    # plan.reports += [_report("bad_proposal", qid, why) for qid, why in bad]
    plan = make_plan(files, box, now, live)
    if not dry_run:
        # for qid, decision in plan.rules.items():
        #     if decision == "adopted":
        #         rules_update.adopt(state, qid, proposals[qid])
        for qid in plan.changed:
            write_doc(qdir, qid, plan.docs[qid])
        # rules_update.drop_rejected(state)
    return plan


def write_plan(plan: Plan, out: Path, now: datetime) -> None:
    """questions.json, page.json, board.json, publish.json (the artifact and the files to send),
    taken.json (calls of at most 50 writes) and relays.json."""
    out.mkdir(parents=True, exist_ok=True)
    stamp = fmt_time(now)
    calls = [
        plan.taken[i : i + BATCH_SIZE] for i in range(0, len(plan.taken), BATCH_SIZE)
    ]
    (out / "questions.json").write_text(plan.text, encoding="utf-8")
    (out / "page.json").write_text(page_mark(), encoding="utf-8")
    (out / "board.json").write_text(board_settings(), encoding="utf-8")
    send = [
        {
            "as": name,
            "path": str(PAGE if name == "index.html" else (out / name).resolve()),
        }
        for name in plan.publish
    ]
    for name, content in (
        # artifact: the board's link or id from the settings; null before the first publish.
        (
            "publish.json",
            {
                "generated": stamp,
                "artifact": settings().get("board", {}).get("artifact") or None,
                "files": send,
            },
        ),
        ("taken.json", {"generated": stamp, "calls": calls}),
        ("relays.json", {"generated": stamp, "relays": plan.relays}),
    ):
        (out / name).write_text(
            json.dumps(content, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
        )


def summary(plan: Plan) -> Doc:
    return {
        "files_changed": plan.changed,
        # DISABLED-IN-PUBLIC: rules feature
        # "rules": plan.rules,
        "publish": plan.publish,
        "taken": len(plan.taken),
        "relays": [{"id": r["id"], "session": r["session"]} for r in plan.relays],
        "reports": plan.reports,
    }


# --- migration ---------------------------------------------------------------------------------


def migrate_format(qdir: Path) -> list[str]:
    """Final newline, fixed key order, and no recommendation when there are no options."""
    touched: list[str] = []
    for path in sorted(qdir.glob("*.json")):
        raw = path.read_text(encoding="utf-8")
        doc = json.loads(raw)
        if (
            isinstance(doc.get("options"), list)
            and not doc["options"]
            and doc.get("rec")
        ):
            doc["rec"] = ""
        text = canonical_text(doc)
        if text != raw:
            path.write_text(text, encoding="utf-8")
            touched.append(path.stem)
    return touched


# --- command line ------------------------------------------------------------------------------


def _default_qdir() -> Path:
    return Path(__file__).resolve().parents[2] / "state" / "questions"


def _print(data: object) -> None:
    print(json.dumps(data, indent=1, ensure_ascii=False))


def _cmd_plan(args: argparse.Namespace, qdir: Path) -> int:
    live = dict(item.partition("=")[::2] for item in args.live)
    try:
        counts = {k: int(v) for k, _, v in (item.partition("=") for item in args.count)}
    except ValueError as exc:
        raise BoardError("--count needs two numbers, like answers=3 locks=0") from exc
    box = read_inbox(Path(args.inbox), counts)
    now = utcnow()
    plan = plan_pass(qdir, box, now, live, args.dry_run)
    write_plan(plan, Path(args.out), now)
    _print(summary(plan))
    return 0


def _read_draft(path: str) -> Doc:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BoardError(f"cannot read the draft {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise BoardError("the draft must be a JSON object")
    return data


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="board_sync.py", description=(__doc__ or "").split("\n")[0]
    )
    parser.add_argument(
        "--questions",
        help="the question folder (default: state/questions of this repo)",
    )
    parser.add_argument(
        "--settings",
        help="the settings file (default: config/marshal.json of this repo)",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("validate")
    p = sub.add_parser("new")
    p.add_argument("--project", required=True)
    p.add_argument(
        "--line", required=True, help="the session line's short name, such as Query"
    )
    p.add_argument(
        "--draft",
        required=True,
        help="JSON file: session, title, why, blocks, options, rec, link, blocker",
    )
    p.add_argument(
        "--remote-ref",
        help="a git ref (github/main) whose question names are also taken",
    )
    p = sub.add_parser("answer")
    p.add_argument("id")
    p.add_argument("--choice", default="")
    p.add_argument("--note", default="")
    p.add_argument("--source", required=True, choices=["chat", "session", "marshal"])
    p = sub.add_parser("plan")
    p.add_argument("--inbox", required=True, help="answers.jsonl and locks.jsonl")
    p.add_argument(
        "--count",
        nargs=2,
        required=True,
        metavar=("answers=N", "locks=N"),
        help="how many documents each query reply holds",
    )
    p.add_argument("--out", required=True, help="a folder inside this repo")
    p.add_argument(
        "--live",
        nargs="*",
        default=[],
        metavar="FILE=SHA256",
        help="what list_files shows for page.json and questions.json",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="change no question file",
    )
    p = sub.add_parser("stamp")
    p.add_argument("--relays", required=True, help="relays.json from the plan whose messages were delivered")
    p.add_argument("ids", nargs="+")
    # DISABLED-IN-PUBLIC: rules feature
    # p = sub.add_parser("rule", help="show a rule on an open card; it never answers")
    # p.add_argument("id")
    # p.add_argument("--rule", required=True)
    # p.add_argument("--predicts", required=True)
    p = sub.add_parser("migrate")
    p.add_argument("--format", action="store_true")
    args = parser.parse_args(argv)
    qdir = Path(args.questions) if args.questions else _default_qdir()
    if args.settings:
        global SETTINGS_FILE
        SETTINGS_FILE = Path(args.settings)
    try:
        if args.cmd == "validate":
            errors = validate_dir(qdir)
            for line in errors:
                print(line)
            print(
                f"{len(errors)} problem(s)"
                if errors
                else "all question files are valid"
            )
            return 2 if errors else 0
        if args.cmd == "new":
            taken = None
            if args.remote_ref:
                repo_rel = qdir.resolve().relative_to(_repo_root(qdir))
                taken = remote_names(args.remote_ref, str(repo_rel), qdir)
            print(
                new_question(
                    qdir,
                    args.project,
                    args.line,
                    _read_draft(args.draft),
                    utcnow(),
                    taken,
                )
            )
            return 0
        if args.cmd == "answer":
            doc = record_answer(
                qdir, args.id, args.choice, args.note, args.source, utcnow()
            )
            _print(
                {
                    "id": args.id,
                    "status": doc["status"],
                    "answeredAt": doc["answeredAt"],
                    "answerSource": doc["answerSource"],
                }
            )
            return 0
        if args.cmd == "plan":
            return _cmd_plan(args, qdir)
        if args.cmd == "stamp":
            rows = _read_draft(args.relays).get("relays")
            if not isinstance(rows, list) or any(
                not isinstance(r, dict) or not isinstance(r.get("id"), str)
                or not isinstance(r.get("receipt"), str) for r in rows
            ):
                raise BoardError("--relays must name the delivered plan's relays.json")
            expected = {r["id"]: r["receipt"] for r in rows}
            if len(expected) != len(rows):
                raise BoardError("--relays has duplicate question IDs")
            print("\n".join(stamp_relayed(qdir, args.ids, utcnow(), expected=expected)))
            return 0
        # DISABLED-IN-PUBLIC: rules feature
        # if args.cmd == "rule":
        #     set_rule(qdir, args.id, args.rule, args.predicts)
        #     print(args.id)
        #     return 0
        if args.cmd == "migrate":
            if not args.format:
                raise BoardError("say what to migrate: --format")
            _print({"format": len(migrate_format(qdir))})
            return 0
    except InvalidFiles as exc:
        print(f"board_sync: invalid:\n{exc}", file=sys.stderr)
        return 2
    except SettingsError as exc:
        print(f"board_sync: settings: {exc}", file=sys.stderr)
        return 2
    except BoardError as exc:
        print(f"board_sync: {exc}", file=sys.stderr)
        return 1
    return 1


def _repo_root(path: Path) -> Path:
    out = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        cwd=path,
        capture_output=True,
        text=True,
        check=False,
    )
    if out.returncode != 0:
        raise BoardError(
            "--remote-ref needs the question folder to be inside a git checkout"
        )
    return Path(out.stdout.strip()).resolve()


if __name__ == "__main__":
    # DISABLED-IN-PUBLIC: rules feature: it ran as the module that rules_update imports, so that there is
    # one of each class:
    #     sys.path.insert(0, str(Path(__file__).resolve().parent))
    #     import board_sync
    #
    #     sys.exit(board_sync.main())
    sys.exit(main())
