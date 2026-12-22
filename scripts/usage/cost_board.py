#!/usr/bin/env python3
"""Cost Board: per session and per day, how much model usage was spent and what it would cost at API prices.

    scripts/usage/cost_board.py [--since YYYY-MM-DD] [--until YYYY-MM-DD] [--out-dir state]
    scripts/usage/cost_board.py --calibrate START END PERCENT [--monthly-usd PRICE]

Writes state/cost-board.json (one row per session per day) and state/cost-board.md (a short
summary). Spec: docs/specs/2026-12-09-cost-board.md. Standard library only (Python 3.10 or newer),
no network, no git.

Reads only what Claude Code already writes: ~/.claude/projects/<project-dir>/<session-id>.jsonl and
the subagent files in ~/.claude/projects/<project-dir>/<session-id>/subagents/*.jsonl (their usage is
added to the parent session). The window defaults to the 7 days before `resets_at` in state/usage.md
(written by the budget recorder; without it, pass --since and --until).

Settings come from config/marshal.json (see config/marshal.example.json): `timezone` sets where a day
starts, `cost_board.prices` holds the price per model, and `cost_board.calibration`, when present,
turns the API list cost into Plan $: a full week of use equals a quarter of what the subscription
costs a month. The factor is read, never recomputed on a normal run: `--calibrate START END PERCENT`
(UTC times, percent of the weekly limit used in that window) works it out from the transcripts and
writes it into the settings. Without a calibration the board has no Plan $ column. Neither figure is
the bill: a subscription bills by weekly limit. A model with no price gets cost null.

Privacy: the outputs hold only counts and these strings: session title, session id, project dir, git
branch, model name (and the owner's name from the settings). Message text, tool input and output and
file contents are never copied.

Test settings: --root, --projects-dir, --state-dir, --out-dir and --now replace the real folders and
the clock.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import sys
import tempfile
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import TypeGuard
from zoneinfo import ZoneInfo

# scripts/marshal/ goes on the path itself: `marshal` is a built-in module, and `python3 -I` does
# not add the script's folder.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "marshal"))
from settings import (  # noqa: E402  # pyright: ignore[reportMissingImports]
    SettingsError,
    load_settings,
)

UTC = timezone.utc  # noqa: UP017  (datetime.UTC needs Python 3.11)
WEEK = timedelta(days=7)
SYNTHETIC_MODEL = "<synthetic>"
RATE_KEYS = ("input", "output", "cache_write_5m", "cache_write_1h", "cache_read")
TEXT_LIMIT = 200
PER_MILLION = Decimal(1_000_000)
MICRODOLLAR = Decimal("0.000001")
FACTOR_PLACES = Decimal("0.0000000001")
WEEKS_PER_MONTH = 4
CALIBRATION_KEYS = (
    "monthly_usd",
    "weekly_usd",
    "window_start",
    "window_end",
    "reading_percent",
    "api_total_usd",
    "factor",
    "computed_on",
)
TOP_SESSIONS = 30
TOP_SESSION_DAYS = 10
RESETS_AT = re.compile(r"resets_at \(UTC epoch seconds, the truth\):\s*(\d+)")
TABLE_ID = re.compile(
    r"`([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})`"
)
CONTROL = re.compile(r"[\x00-\x1f\x7f]+")
DATE_SUFFIX = re.compile(r"-\d{8}$")
HOME_PREFIX = re.compile(r"^-(?:home|Users)-[^-]+")
WORKTREE_MARK = "--claude-worktrees-"
WEEKLY_HEADING = "## Weekly limit"
REPO = Path(__file__).resolve().parents[2]
SETTINGS_REL = Path("config") / "marshal.json"
CALIBRATE_HINT = (
    "to make a new one run: cost_board.py --calibrate START END PERCENT "
    "(docs/specs/2026-12-09-cost-board.md, section 4.2)"
)


def clean_text(value: object, limit: int = TEXT_LIMIT) -> str | None:
    """A string safe to print in one table cell: control characters become spaces, length is limited."""
    if not isinstance(value, str):
        return None
    text = " ".join(CONTROL.sub(" ", value).split())
    return text[:limit] or None


def parse_time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    if value.endswith("Z"):  # fromisoformat reads "Z" only from Python 3.11
        value = value[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return (
        parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
    )


def utc_text(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def count(value: object) -> int:
    """A token count: a non-negative whole number, anything else is 0."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return max(int(value), 0)


# ---- window ---------------------------------------------------------------------------------------


def read_resets_at(state_dir: Path) -> int | None:
    """The weekly limit's reset. state/usage.md has the same line under the five-hour limit too, so
    only the text of the "Weekly limit" section is searched."""
    try:
        text = (state_dir / "usage.md").read_text(encoding="utf-8")
    except OSError:
        return None
    for section in re.split(r"^(?=## )", text, flags=re.MULTILINE):
        if section.startswith(WEEKLY_HEADING):
            found = RESETS_AT.search(section)
            return int(found.group(1)) if found else None
    return None


def week_window(resets_at: int, now: datetime) -> tuple[datetime, datetime]:
    """The 7 days before the reset. A reset already past moves the window forward by whole weeks."""
    end = datetime.fromtimestamp(resets_at, UTC)
    while end <= now:
        end += WEEK
    return end - WEEK, end


def local_midnight(day: str, zone: ZoneInfo, plus_days: int = 0) -> datetime:
    """Midnight in `zone` at the start of `day` (plus whole days), in UTC. Wall-clock days, so a day
    with a clock change is 23 or 25 hours long."""
    midnight = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=zone)
    return (midnight + timedelta(days=plus_days)).astimezone(UTC)


def from_utc_text(value: str) -> datetime:
    """Inverse of utc_text."""
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


# ---- settings and prices --------------------------------------------------------------------------


def as_decimal(value: object) -> Decimal | None:
    """A JSON number from the settings as an exact Decimal; None for anything that is not a number."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return Decimal(str(value))


def read_zone(settings: dict, where: Path) -> ZoneInfo:
    name = settings.get("timezone")
    try:
        if not isinstance(name, str):
            raise ValueError
        return ZoneInfo(name)
    except (KeyError, OSError, ValueError):
        raise ValueError(
            f"{where}: 'timezone' must be a time zone name like Europe/Berlin, not {name!r}"
        ) from None


def read_config(root: Path) -> tuple[dict, ZoneInfo, dict]:
    """(settings, time zone, the cost_board section). Raises SettingsError or ValueError saying
    what is wrong."""
    settings = load_settings(root)
    where = root / SETTINGS_REL
    zone = read_zone(settings, where)
    section = settings.get("cost_board")
    if not isinstance(section, dict):
        raise ValueError(
            f"{where}: missing key 'cost_board' (copy it from config/marshal.example.json)"
        )
    return settings, zone, section


def rate_card(rates: dict, where: str) -> dict:
    card = {key: as_decimal(rates.get(key)) for key in RATE_KEYS}
    missing = [
        key
        for key, value in card.items()
        if value is None or not value.is_finite() or value < 0
    ]
    if missing:
        raise ValueError(f"{where} lacks {', '.join(missing)}")
    return card


def check_prices(section: dict, where: Path) -> dict:
    """cost_board.prices with every rate as a Decimal. Raises ValueError saying what is wrong."""
    prices = section.get("prices")
    if not isinstance(prices, dict):
        raise ValueError(f"{where}: missing key 'cost_board.prices'")
    models = prices.get("models")
    if not isinstance(models, dict):
        raise ValueError(f"{where}: missing key 'cost_board.prices.models'")
    checked = {}
    for name, rates in models.items():
        if name.startswith("_"):  # a note, as everywhere in the settings
            continue
        label = f"{where}: model {name}"
        if not isinstance(rates, dict):
            raise ValueError(f"{label} is not an object of rates")
        card = rate_card(rates, label)
        long_card = rates.get("long_prompt")
        if long_card is not None:
            if not isinstance(long_card, dict):
                raise ValueError(f"{label} long_prompt is not an object")
            threshold = as_decimal(long_card.get("threshold_tokens"))
            if threshold is None or not threshold.is_finite() or threshold < 0:
                raise ValueError(f"{label} long_prompt lacks threshold_tokens")
            card["long_prompt"] = {
                **rate_card(long_card, f"{label} long_prompt"),
                "threshold_tokens": threshold,
            }
        checked[name] = card
    return {
        "source_url": clean_text(prices.get("source_url")),
        "date_read": clean_text(prices.get("date_read")),
        "models": checked,
    }


def rates_for(models: dict, name: str) -> dict | None:
    """The rates of a model. Transcripts name some models with a release date at the end
    (-YYYYMMDD); without a price of its own, such a name uses the price of the model without it."""
    return models.get(name) or models.get(DATE_SUFFIX.sub("", name))


def message_cost(rates: dict | None, tokens: dict) -> Decimal | None:
    if rates is None:
        return None
    card = rates
    long_card = rates.get("long_prompt")
    prompt = tokens["input"] + tokens["write_5m"] + tokens["write_1h"] + tokens["read"]
    if long_card and prompt > int(long_card["threshold_tokens"]):
        card = long_card
    total = (
        tokens["input"] * card["input"]
        + tokens["output"] * card["output"]
        + tokens["write_5m"] * card["cache_write_5m"]
        + tokens["write_1h"] * card["cache_write_1h"]
        + tokens["read"] * card["cache_read"]
    )
    return total / PER_MILLION


# ---- subscription calibration ---------------------------------------------------------------------


def is_positive(value: object) -> TypeGuard[Decimal]:
    return isinstance(value, Decimal) and value.is_finite() and value > 0


def strict_utc(value: object) -> datetime | None:
    """A time in exactly the form utc_text writes (2026-01-05T00:00:00Z), which is what the board
    prints back; None for anything else, including other valid ISO forms."""
    if not isinstance(value, str):
        return None
    try:
        return from_utc_text(value)
    except ValueError:
        return None


def to_decimal(text: str) -> Decimal:
    """The number in `text`, or NaN (which is_positive refuses) when it is not one."""
    try:
        return Decimal(text)
    except InvalidOperation:
        return Decimal("NaN")


def number(value: Decimal) -> int | float:
    """A Decimal as a JSON number: a whole number stays an integer."""
    return int(value) if value == value.to_integral_value() else float(value)


class CalibrationError(Exception):
    """The stored calibration cannot be used; the message says why in plain words."""


def check_calibration(data: object, where: str) -> dict:
    """The stored calibration, checked. Raises CalibrationError when it cannot be used."""
    if not isinstance(data, dict):
        raise CalibrationError(f"{where} is not a JSON object")
    checked = dict(data)
    for key in (
        "monthly_usd",
        "weekly_usd",
        "api_total_usd",
        "factor",
        "reading_percent",
    ):
        checked[key] = as_decimal(data.get(key))
    for key in ("monthly_usd", "weekly_usd", "api_total_usd", "factor"):
        if not is_positive(checked[key]):
            raise CalibrationError(f"{where}: '{key}' must be a number above 0")
    percent = checked["reading_percent"]
    if not (is_positive(percent) and percent <= 100):
        raise CalibrationError(
            f"{where}: 'reading_percent' must be above 0 and at most 100"
        )
    start, end = (
        strict_utc(data.get("window_start")),
        strict_utc(data.get("window_end")),
    )
    for key, moment in (("window_start", start), ("window_end", end)):
        if moment is None:
            raise CalibrationError(
                f"{where}: '{key}' must be a UTC time like 2026-01-05T00:00:00Z"
            )
    if start is None or end is None or start >= end:
        raise CalibrationError(f"{where}: 'window_start' must be before 'window_end'")
    computed_on = data.get("computed_on")
    try:
        date.fromisoformat(computed_on if isinstance(computed_on, str) else "")
    except ValueError:
        raise CalibrationError(
            f"{where}: 'computed_on' must be a date like 2026-12-09"
        ) from None
    return checked


def calibration_block(calibration: dict) -> dict:
    """The documented calibration keys as the board's JSON holds them (anything else stored with
    them is left out)."""
    return {
        key: number(value) if isinstance(value, Decimal) else value
        for key, value in calibration.items()
        if key in CALIBRATION_KEYS
    }


def store_calibration(path: Path, result: dict) -> None:
    """Put `result` into cost_board.calibration of the settings file. Every other key is kept."""
    target = path.resolve()
    data = json.loads(target.read_text(encoding="utf-8"))
    data["cost_board"]["calibration"] = result
    write_atomic(
        target,
        json.dumps(data, indent=2, ensure_ascii=False) + "\n",
        stat.S_IMODE(target.stat().st_mode),
    )


def calibrate(args: argparse.Namespace, now: datetime) -> int:
    """--calibrate: total the API list price of a window, scale it to a full week, store the factor."""
    root = Path(args.root)
    try:
        _, zone, section = read_config(root)
        prices = check_prices(section, root / SETTINGS_REL)
    except (SettingsError, ValueError) as err:
        print(f"cost_board: {err}", file=sys.stderr)
        return 2
    stored = section.get("calibration")
    monthly = None
    if args.monthly_usd is not None:
        monthly = to_decimal(args.monthly_usd)
    elif isinstance(stored, dict):
        monthly = as_decimal(stored.get("monthly_usd"))

    start_text, end_text, percent_text = args.calibrate
    start, end = parse_time(start_text), parse_time(end_text)
    percent = to_decimal(percent_text)
    problem = None
    if start is None or end is None or start >= end:
        problem = "START and END must be UTC times like 2026-01-05T00:00:00Z, START before END"
    elif not (is_positive(percent) and percent <= 100):
        problem = "PERCENT must be above 0 and at most 100"
    elif monthly is None:
        problem = (
            "pass --monthly-usd, what the subscription costs a month "
            "(there is no cost_board.calibration.monthly_usd to reuse)"
        )
    elif not is_positive(monthly):
        problem = "--monthly-usd must be a number above 0"
    if problem is not None or start is None or end is None or monthly is None:
        print(f"cost_board: --calibrate: {problem}", file=sys.stderr)
        return 2

    transcripts = Transcripts()
    transcripts.read(Path(args.projects_dir))
    board = build_board(transcripts, prices, {}, start, end, now, None, None, zone)
    if board["no_price_models"]:
        print(
            "cost_board: --calibrate: these models in the window have no price, so the total would be "
            f"too low and the factor too high: {', '.join(board['no_price_models'])}. "
            "Add them to cost_board.prices.models first.",
            file=sys.stderr,
        )
        return 2
    total, _ = priced_cost(board["rows"], "cost_usd")
    if total == 0:
        print(
            f"cost_board: --calibrate: no usage in the window {start_text} to {end_text}",
            file=sys.stderr,
        )
        return 2
    weekly = monthly / WEEKS_PER_MONTH
    full_week = total / (percent / 100)
    factor = (weekly / full_week).quantize(FACTOR_PLACES)
    result = {
        "monthly_usd": number(monthly),
        "weekly_usd": number(weekly),
        "window_start": utc_text(start),
        "window_end": utc_text(end),
        "reading_percent": number(percent),
        "api_total_usd": number(total),
        "factor": number(factor),
        "computed_on": now.astimezone(zone).date().isoformat(),
    }
    try:
        store_calibration(root / SETTINGS_REL, result)
    except (OSError, ValueError) as err:
        print(f"cost_board: cannot write the calibration: {err}", file=sys.stderr)
        return 2
    print(
        f"cost_board: {utc_text(start)} to {utc_text(end)}: API list ${total:,.2f} at {percent}% of the "
        f"weekly limit = ${full_week:,.2f} for a full week; ${weekly:,.2f} a week gives factor {factor:f}. "
        f"Written to cost_board.calibration in {root / SETTINGS_REL}"
    )
    return 0


# ---- reading transcripts --------------------------------------------------------------------------


def find_transcripts(projects_dir: Path) -> list[tuple[str, Path, str, bool]]:
    """(project dir, file, session id from the path, is subagent file), in a fixed order.

    Layout: <project>/<session>.jsonl and <project>/<session>/subagents/*.jsonl. Any other .jsonl
    under a project dir (memory notes, for example) is not a transcript.
    """
    found = []
    try:
        projects = sorted(p for p in projects_dir.iterdir() if p.is_dir())
    except OSError:
        return found
    for project in projects:
        for entry in sorted(project.iterdir()):
            if entry.is_file() and entry.suffix == ".jsonl":
                found.append((project.name, entry, entry.stem, False))
            elif entry.is_dir() and (entry / "subagents").is_dir():
                for sub in sorted((entry / "subagents").glob("*.jsonl")):
                    found.append((project.name, sub, entry.name, True))
    return found


class Stats:
    def __init__(self) -> None:
        self.files = 0
        self.malformed_lines = 0
        self.unusable_records = 0


def read_lines(path: Path, stats: Stats):
    """JSON objects of a transcript. A line that is not a JSON object is skipped and counted."""
    with open(path, "rb") as fh:
        for raw in fh:
            if not raw.strip():
                continue
            try:
                record = json.loads(raw)
            except ValueError:
                stats.malformed_lines += 1
                continue
            if isinstance(record, dict):
                yield record
            else:
                stats.malformed_lines += 1


def read_usage(usage: dict) -> dict:
    total_write = count(usage.get("cache_creation_input_tokens"))
    split = usage.get("cache_creation")
    write_5m = write_1h = 0
    if isinstance(split, dict):
        write_5m = count(split.get("ephemeral_5m_input_tokens"))
        write_1h = count(split.get("ephemeral_1h_input_tokens"))
    # Whatever the transcript does not split is priced as a 5-minute write (the default lifetime).
    total_write = max(total_write, write_5m + write_1h)
    write_5m += total_write - write_5m - write_1h
    return {
        "input": count(usage.get("input_tokens")),
        "output": count(usage.get("output_tokens")),
        "write_5m": write_5m,
        "write_1h": write_1h,
        "read": count(usage.get("cache_read_input_tokens")),
    }


def read_message(record: dict, stats: Stats) -> dict | None:
    """One model response from an assistant line, or None when it carries no usable usage."""
    message = record.get("message")
    if not isinstance(message, dict):
        stats.unusable_records += 1
        return None
    model = clean_text(message.get("model"), 100)
    if model == SYNTHETIC_MODEL:
        return None
    when = parse_time(record.get("timestamp"))
    usage = message.get("usage")
    if model is None or when is None or not isinstance(usage, dict):
        stats.unusable_records += 1
        return None
    speed, geo = usage.get("speed"), usage.get("inference_geo")
    return {
        "when": when,
        "model": model,
        "tokens": read_usage(usage),
        "branch": clean_text(record.get("gitBranch")),
        "nonstandard": speed not in (None, "standard") or geo not in (None, "global"),
    }


def message_key(record: dict) -> tuple | None:
    """One response is written as several lines (one per content block) and may be copied into
    several files; message id with request id names it. Without an id, the line's own uuid."""
    message = record["message"] if isinstance(record.get("message"), dict) else {}
    if isinstance(message.get("id"), str):
        return ("message", message["id"], record.get("requestId"))
    if isinstance(record.get("uuid"), str):
        return ("uuid", record["uuid"])
    return None


def merge_message(seen: dict, new: dict) -> None:
    seen["when"] = min(seen["when"], new["when"])
    for name, value in new["tokens"].items():
        seen["tokens"][name] = max(seen["tokens"][name], value)
    seen["nonstandard"] = seen["nonstandard"] or new["nonstandard"]
    seen["branch"] = seen["branch"] or new["branch"]


class Transcripts:
    """Everything the board needs from the transcript files, before any window or price is applied."""

    def __init__(self) -> None:
        self.stats = Stats()
        self.messages: dict[tuple, dict] = {}
        self.loose: list[dict] = []
        self.titles: dict[str, str] = {}
        self.agent_names: dict[str, str] = {}
        self.project_dirs: dict[str, set[str]] = defaultdict(set)

    def read(self, projects_dir: Path) -> None:
        for project, path, path_session, is_subagent in find_transcripts(projects_dir):
            self.stats.files += 1
            for record in read_lines(path, self.stats):
                session = clean_text(record.get("sessionId"), 100) or path_session
                kind = record.get("type")
                if kind == "assistant":
                    message = read_message(record, self.stats)
                    if message is None:
                        continue
                    message["session"] = session
                    self.project_dirs[session].add(project)
                    key = message_key(record)
                    if key is None:
                        self.loose.append(message)
                    elif key in self.messages:
                        merge_message(self.messages[key], message)
                    else:
                        self.messages[key] = message
                elif kind == "custom-title" and not is_subagent:
                    title = clean_text(record.get("customTitle"))
                    if title:
                        self.titles[session] = title
                elif kind == "agent-name" and not is_subagent:
                    name = clean_text(record.get("agentName"))
                    if name:
                        self.agent_names[session] = name

    def all_messages(self) -> list[dict]:
        return list(self.messages.values()) + self.loose


def read_sessions_table(state_dir: Path) -> dict[str, str]:
    """Session id -> name from the tables in state/sessions.md. The first row for an id wins."""
    names: dict[str, str] = {}
    try:
        text = (state_dir / "sessions.md").read_text(encoding="utf-8")
    except OSError:
        return names
    for line in text.splitlines():
        if not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        name = (
            clean_text(cells[0].replace("**", "").replace("`", "")) if cells else None
        )
        for session in TABLE_ID.findall(line):
            if name:
                names.setdefault(session, name)
    return names


# ---- the board ------------------------------------------------------------------------------------


def project_label(project_dir: str) -> str:
    """Worktree folders roll up into their project: the part before '--claude-worktrees-', minus
    '-home-<user>-' (or '-Users-<user>-'). Any other folder keeps its name (a '--' is how Claude
    Code writes '/.')."""
    base = project_dir.split(WORKTREE_MARK, 1)[0]
    stripped = HOME_PREFIX.sub("", base).lstrip("-")
    return stripped or project_dir


def money(value: Decimal | None) -> float | None:
    return None if value is None else float(value.quantize(MICRODOLLAR))


def empty_slice() -> dict:
    return {
        "turns": 0,
        "input": 0,
        "output": 0,
        "write": 0,
        "write_1h": 0,
        "read": 0,
        "cost": Decimal(0),
    }


def build_board(
    transcripts: Transcripts,
    prices: dict,
    names_from_table: dict[str, str],
    start: datetime,
    end: datetime,
    now: datetime,
    resets_at: int | None,
    calibration: dict | None,
    zone: ZoneInfo,
) -> dict:
    """Rows of per-session, per-day usage. calibration["factor"] turns API list $ into Plan $;
    without a calibration every plan_usd is null."""
    factor = calibration["factor"] if calibration else None

    def plan(cost: Decimal | None) -> float | None:
        return None if cost is None or factor is None else money(cost * factor)

    rates_by_model = prices["models"]
    cells: dict[tuple[str, str], dict] = {}
    unpriced: set[str] = set()
    nonstandard = 0
    for message in transcripts.all_messages():
        if not start <= message["when"] < end:
            continue
        day = message["when"].astimezone(zone).date().isoformat()
        cell = cells.setdefault(
            (message["session"], day), {"branches": set(), "models": {}}
        )
        if message["branch"]:
            cell["branches"].add(message["branch"])
        nonstandard += message["nonstandard"]
        tokens = message["tokens"]
        part = cell["models"].setdefault(message["model"], empty_slice())
        part["turns"] += 1
        part["input"] += tokens["input"]
        part["output"] += tokens["output"]
        part["write"] += tokens["write_5m"] + tokens["write_1h"]
        part["write_1h"] += tokens["write_1h"]
        part["read"] += tokens["read"]
        cost = message_cost(rates_for(rates_by_model, message["model"]), tokens)
        if cost is None:
            part["cost"] = None
            unpriced.add(message["model"])
        elif part["cost"] is not None:
            part["cost"] += cost

    rows = []
    for (session, day), cell in sorted(
        cells.items(), key=lambda item: (item[0][1], item[0][0])
    ):
        slices = cell["models"]
        project_dir = min(transcripts.project_dirs[session])
        costs = [part["cost"] for part in slices.values()]
        total = None if any(c is None for c in costs) else sum(costs, Decimal(0))
        row = {
            "date": day,
            "session_id": session,
            "session_name": transcripts.titles.get(session)
            or transcripts.agent_names.get(session)
            or names_from_table.get(session)
            or f"(untitled) {session[:8]}",
            "project_dir": project_dir,
            "project": project_label(project_dir),
            "git_branches": sorted(cell["branches"]),
            "models": sorted(slices),
            "turns": sum(part["turns"] for part in slices.values()),
            "input_tokens": sum(part["input"] for part in slices.values()),
            "output_tokens": sum(part["output"] for part in slices.values()),
            "cache_write_tokens": sum(part["write"] for part in slices.values()),
            "cache_write_1h_tokens": sum(part["write_1h"] for part in slices.values()),
            "cache_read_tokens": sum(part["read"] for part in slices.values()),
            "cost_usd": money(total),
            "plan_usd": plan(total),
            "by_model": {
                model: {
                    "turns": part["turns"],
                    "input_tokens": part["input"],
                    "output_tokens": part["output"],
                    "cache_write_tokens": part["write"],
                    "cache_write_1h_tokens": part["write_1h"],
                    "cache_read_tokens": part["read"],
                    "cost_usd": money(part["cost"]),
                    "plan_usd": plan(part["cost"]),
                }
                for model, part in sorted(slices.items())
            },
        }
        rows.append(row)

    return {
        "generated_at": utc_text(now),
        "window": {
            "start": utc_text(start),
            "end": utc_text(end),
            "timezone": zone.key,
            "resets_at_epoch": resets_at,
        },
        "prices": {
            "source_url": prices.get("source_url"),
            "date_read": prices.get("date_read"),
        },
        "calibration": calibration_block(calibration) if calibration else None,
        "files_read": transcripts.stats.files,
        "malformed_lines": transcripts.stats.malformed_lines,
        "unusable_records": transcripts.stats.unusable_records,
        "nonstandard_records": nonstandard,
        "no_price_models": sorted(unpriced),
        "rows": rows,
    }


# ---- the Markdown summary -------------------------------------------------------------------------


def cell_text(value: str) -> str:
    return value.replace(chr(0x2014), "-").replace(chr(0x2013), "-").replace("|", "\\|")


def compact(tokens: int) -> str:
    if tokens >= 1_000_000_000:
        return f"{tokens / 1e9:.1f}B"
    if tokens >= 1_000_000:
        return f"{tokens / 1e6:.1f}M"
    if tokens >= 1_000:
        return f"{tokens / 1e3:.1f}k"
    return str(tokens)


def priced_cost(rows: list[dict], field: str) -> tuple[Decimal, bool]:
    """Sum of `field` (cost_usd: API list, plan_usd: Plan $) over the priced model slices, and
    whether any slice had no price."""
    total, partial = Decimal(0), False
    for row in rows:
        for part in row["by_model"].values():
            if part[field] is None:
                partial = True
            else:
                total += Decimal(str(part[field]))
    return total, partial


def cost_text(rows: list[dict], field: str) -> str:
    total, partial = priced_cost(rows, field)
    if partial and total == 0:
        return "no price"
    return f"${total:,.2f}" + ("*" if partial else "")


def cost_cells(rows: list[dict], week_cost: Decimal, calibrated: bool) -> list[str]:
    """Plan $ (when calibrated), API list $ and the share of the window's cost for one table row."""
    cost, _ = priced_cost(rows, "cost_usd")
    share = f"{cost / week_cost * 100:.0f}%" if week_cost else "-"
    plan = [cost_text(rows, "plan_usd")] if calibrated else []
    return [*plan, cost_text(rows, "cost_usd"), share]


def table(header: list[str], body: list[list[str]]) -> list[str]:
    lines = [
        "| " + " | ".join(header) + " |",
        "|" + "|".join("---" for _ in header) + "|",
    ]
    return lines + ["| " + " | ".join(row) + " |" for row in body]


def sums(rows: list[dict]) -> list[str]:
    return [
        str(sum(r["turns"] for r in rows)),
        compact(sum(r["input_tokens"] for r in rows)),
        compact(sum(r["output_tokens"] for r in rows)),
        compact(sum(r["cache_write_tokens"] for r in rows)),
        compact(sum(r["cache_read_tokens"] for r in rows)),
    ]


def group(rows: list[dict], key: str) -> list[list[dict]]:
    grouped: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        grouped[row[key]].append(row)
    ordered = sorted(
        grouped.items(),
        key=lambda item: (-priced_cost(item[1], "cost_usd")[0], item[0]),
    )
    return [rows_ for _, rows_ in ordered]


def local_label(moment: datetime, zone: ZoneInfo) -> str:
    return moment.astimezone(zone).strftime("%a %Y-%m-%d %H:%M %Z")


def calibration_line(cal: dict, zone: ZoneInfo) -> str:
    """One line saying how Plan $ is calibrated."""
    return (
        f"Plan $ is calibrated so that ${cal['weekly_usd']:,} a week (${cal['monthly_usd']:,} a month) is a "
        f"full week of use: {local_label(from_utc_text(cal['window_start']), zone)} to "
        f"{local_label(from_utc_text(cal['window_end']), zone)} used {cal['reading_percent']}% of the weekly "
        f"limit and cost ${cal['api_total_usd']:,.2f} at API list prices, so Plan $ = API list $ x "
        f"{Decimal(str(cal['factor'])):f} (computed {cal['computed_on']})."
    )


def intro_lines(board: dict, owner: str, zone: ZoneInfo) -> list[str]:
    """What the dollar columns mean, and how Plan $ is (or is not) calibrated."""
    prices = (
        f"Prices read {board['prices']['date_read'] or 'on a date not recorded'} from "
        f"{board['prices']['source_url'] or 'a source not recorded'}."
    )
    bill = "a subscription bills by weekly limit."
    if board["calibration"]:
        return [
            f"Plan $ is an estimate scaled to {cell_text(owner)}'s subscription; API list $ is the "
            "same usage at the list prices in config/marshal.json. Both compare sessions with each "
            f"other. Neither is the bill: {bill} {prices}",
            "",
            calibration_line(board["calibration"], zone),
        ]
    return [
        "API list $ is an estimate of the usage at the list prices in config/marshal.json. It "
        f"compares sessions with each other. It is not the bill: {bill} {prices}",
        "",
        "There is no Plan $ column: config/marshal.json has no cost_board.calibration yet. "
        "`cost_board.py --calibrate START END PERCENT --monthly-usd PRICE` makes one.",
    ]


def render_markdown(board: dict, owner: str, zone: ZoneInfo) -> str:
    rows = board["rows"]
    calibrated = board["calibration"] is not None
    start = from_utc_text(board["window"]["start"])
    end = from_utc_text(board["window"]["end"])
    now = from_utc_text(board["generated_at"])
    week_api, partial = priced_cost(rows, "cost_usd")
    week_plan, _ = priced_cost(rows, "plan_usd") if calibrated else (None, False)
    total_text = (
        f"Plan ${week_plan:,.2f} (API list ${week_api:,.2f})"
        if calibrated
        else f"API list ${week_api:,.2f}"
    )
    out = [
        "# Cost Board",
        "",
        f"Window: {local_label(start, zone)} to {local_label(end, zone)} "
        f"(days are in {zone.key}). Generated {local_label(now, zone)}.",
        "",
        *intro_lines(board, owner, zone),
        "",
        f"Window total: {len(rows)} session-days in {len({r['session_id'] for r in rows})} sessions, "
        + ", ".join(
            f"{label} {value}"
            for label, value in zip(
                ["turns", "input", "output", "cache write", "cache read"],
                sums(rows),
                strict=True,
            )
        )
        + f", {total_text}"
        + (" without the models that have no price." if partial else "."),
        "",
    ]
    columns = [
        "Turns",
        "Input",
        "Output",
        "Cache write",
        "Cache read",
        *(["Plan $"] if calibrated else []),
        "API list $",
        "Share",
    ]

    sessions = group(rows, "session_id")
    body = [
        [
            cell_text(g[0]["session_name"]),
            cell_text(g[0]["project"]),
            *sums(g),
            *cost_cells(g, week_api, calibrated),
        ]
        for g in sessions[:TOP_SESSIONS]
    ]
    out += ["## Total by session", ""]
    if len(sessions) > TOP_SESSIONS:
        rest = [row for g in sessions[TOP_SESSIONS:] for row in g]
        out += [
            f"The {TOP_SESSIONS} most expensive of {len(sessions)} sessions. The rest are in the next line.",
            "",
        ]
        body.append(
            [
                f"{len(sessions) - TOP_SESSIONS} other sessions",
                "",
                *sums(rest),
                *cost_cells(rest, week_api, calibrated),
            ]
        )
    out += table(["Session", "Project", *columns], body) + [""]

    ranked = sorted(
        rows,
        key=lambda r: (-priced_cost([r], "cost_usd")[0], r["date"], r["session_id"]),
    )[:TOP_SESSION_DAYS]
    body = [
        [
            r["date"],
            cell_text(r["session_name"]),
            *sums([r]),
            *cost_cells([r], week_api, calibrated),
        ]
        for r in ranked
    ]
    out += (
        [f"## Top {TOP_SESSION_DAYS} session-days", ""]
        + table(["Date", "Session", *columns], body)
        + [""]
    )

    projects = group(rows, "project")
    body = [
        [
            cell_text(g[0]["project"]),
            str(len({r["session_id"] for r in g})),
            *sums(g),
            *cost_cells(g, week_api, calibrated),
        ]
        for g in projects
    ]
    out += (
        ["## Total by project", ""]
        + table(["Project", "Sessions", *columns], body)
        + [""]
    )

    if board["no_price_models"]:
        out += ["## No price", ""]
        out += [
            "These models have no price in cost_board.prices.models (config/marshal.json), so their "
            "cost is not estimated (shown as `*` above):",
            "",
        ]
        for model in board["no_price_models"]:
            turns = sum(
                r["by_model"][model]["turns"] for r in rows if model in r["by_model"]
            )
            out.append(f"- {cell_text(model)}: {turns} turns")
        out.append("")

    notes = []
    if board["malformed_lines"]:
        notes.append(
            f"{board['malformed_lines']} lines that were not JSON objects were skipped."
        )
    if board["unusable_records"]:
        notes.append(
            f"{board['unusable_records']} assistant lines had no usable usage and were skipped."
        )
    if board["nonstandard_records"]:
        notes.append(
            f"{board['nonstandard_records']} responses used fast mode or US-only inference; they are priced at the "
            "standard rate, so the estimate is low for them."
        )
    if notes:
        out += ["## Notes", ""] + [f"- {note}" for note in notes] + [""]
    out += [
        "## Not added on top",
        "",
        (
            "- Headless `claude -p` runs (Conductor's, or a script's) write transcripts like any "
            "session, so they are already in the totals above. A tool's own token accounting of those "
            "runs (Conductor's `run.json`, for example) is a breakdown of the same spend, not extra, "
            "and is not added."
        ),
        "- Codex runs leave no Claude transcript, so they are not in this board.",
        "- Web search charges and any discount are not in the estimate.",
        "",
    ]
    return "\n".join(out).rstrip("\n") + "\n"


# ---- command line ---------------------------------------------------------------------------------


def write_atomic(path: Path, text: str, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as fh:
            fh.write(text)
        if mode is not None:
            os.chmod(temp, mode)
        os.replace(temp, path)
    except BaseException:
        os.unlink(temp)
        raise


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Per-session, per-day usage and estimated cost from Claude Code transcripts."
    )
    parser.add_argument(
        "--since",
        help="first date, YYYY-MM-DD, in the settings' time zone (default: start of the usage week)",
    )
    parser.add_argument(
        "--until",
        help="last date, inclusive, YYYY-MM-DD (default: end of the usage week)",
    )
    parser.add_argument(
        "--root",
        default=str(REPO),
        help="the Marshal workspace holding config/marshal.json (default: the one this script is in)",
    )
    parser.add_argument(
        "--projects-dir", default=str(Path.home() / ".claude" / "projects")
    )
    parser.add_argument("--state-dir", default=None, help="default: <root>/state")
    parser.add_argument(
        "--calibrate",
        nargs=3,
        metavar=("START", "END", "PERCENT"),
        help="recompute the calibration instead of writing the board: START and END are UTC times "
        "like 2026-01-05T00:00:00Z, PERCENT the share of the weekly limit used in that window",
    )
    parser.add_argument(
        "--monthly-usd",
        default=None,
        help="with --calibrate: the subscription price per month; a week is a quarter of it "
        "(default: the one in the stored calibration)",
    )
    parser.add_argument(
        "--out-dir",
        default=None,
        help="where cost-board.json and cost-board.md go (default: --state-dir)",
    )
    parser.add_argument(
        "--now",
        default=None,
        help="the time to use instead of the clock, e.g. 2026-12-09T20:00:00Z",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    now = parse_time(args.now) if args.now else datetime.now(UTC)
    if now is None:
        print(f"cost_board: cannot read --now {args.now!r}", file=sys.stderr)
        return 2
    if args.calibrate:
        return calibrate(args, now)
    root = Path(args.root)
    state_dir = Path(args.state_dir) if args.state_dir else root / "state"
    try:
        settings, zone, section = read_config(root)
        prices = check_prices(section, root / SETTINGS_REL)
    except (SettingsError, ValueError) as err:
        print(f"cost_board: {err}", file=sys.stderr)
        return 2
    calibration = section.get("calibration")
    if calibration is not None:
        try:
            calibration = check_calibration(
                calibration, f"{root / SETTINGS_REL}: cost_board.calibration"
            )
        except CalibrationError as err:
            print(
                f"cost_board: bad calibration: {err}; {CALIBRATE_HINT}",
                file=sys.stderr,
            )
            return 2

    resets_at = read_resets_at(state_dir)
    try:
        if args.since and args.until:
            start = local_midnight(args.since, zone)
            end = local_midnight(args.until, zone, 1)
        elif resets_at is None:
            print(
                f"cost_board: no 'resets_at (UTC epoch seconds, the truth)' line in {state_dir / 'usage.md'} "
                "(the budget recorder writes it); pass --since and --until",
                file=sys.stderr,
            )
            return 2
        else:
            start, end = week_window(resets_at, now)
            if args.since:
                start = local_midnight(args.since, zone)
            if args.until:
                end = local_midnight(args.until, zone, 1)
    except ValueError as err:
        print(f"cost_board: dates must be YYYY-MM-DD ({err})", file=sys.stderr)
        return 2
    if start >= end:
        print(
            f"cost_board: the window is empty ({utc_text(start)} to {utc_text(end)}): "
            "--since must not be after --until",
            file=sys.stderr,
        )
        return 2

    transcripts = Transcripts()
    transcripts.read(Path(args.projects_dir))
    board = build_board(
        transcripts,
        prices,
        read_sessions_table(state_dir),
        start,
        end,
        now,
        resets_at,
        calibration,
        zone,
    )

    out_dir = Path(args.out_dir) if args.out_dir else state_dir
    owner = clean_text(settings.get("owner_name"), 60) or "the owner"
    write_atomic(out_dir / "cost-board.json", json.dumps(board, indent=2) + "\n")
    write_atomic(out_dir / "cost-board.md", render_markdown(board, owner, zone))
    return 0


if __name__ == "__main__":
    sys.exit(main())
