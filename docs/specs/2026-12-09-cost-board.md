# Cost Board: which sessions spend the weekly budget

Code: `scripts/usage/cost_board.py`. Settings: `config/marshal.json`. Optional: `init-workspace.sh
<folder> --with-cost-board`.

## 1. Purpose

A subscription bills by weekly limit, and `state/usage.md` shows one percent for the whole account.
It does not say which session, PR or review loop used it. The Cost Board reads the transcripts
Claude Code already writes and shows, per session and per day, how much model usage was spent,
so the heavy sessions are visible. Nothing is installed into any session and no hook is added.

## 2. What it is not

- Not the billing truth. A subscription bills by weekly limit, not by token. "API list $" is an
  API-equivalent estimate at the list prices in the settings. "Plan $" is that figure scaled by a
  stored factor so that one week of full use is a quarter of the monthly price (section 4.2). Both
  are for comparing sessions with each other. Neither is an invoice, and neither will match the usage
  percent one to one.
- Not complete. Web search charges and any discount are not included. Fast mode and US-only
  inference carry a price premium; a record that used either is priced at the standard rate and
  counted in `nonstandard_records`, so the estimate is low for those.
- Not a live monitor. It is a report run on demand or from a loop.

## 3. Inputs

- Transcripts: `~/.claude/projects/<project-dir>/<session-id>.jsonl` and the subagent files in
  `~/.claude/projects/<project-dir>/<session-id>/subagents/*.jsonl`. Subagent usage is added to
  the parent session (the `sessionId` in those records is the parent's id). Only this machine's
  transcripts are read.
- Fields used (checked against real files in December 2026): per line `type`, `timestamp`,
  `sessionId`, `gitBranch`; for `assistant` lines `message.model`, `message.id`, `requestId` and
  `message.usage` (`input_tokens`, `output_tokens`, `cache_creation_input_tokens`,
  `cache_read_input_tokens`, `cache_creation.ephemeral_5m_input_tokens` and
  `ephemeral_1h_input_tokens`); for `custom-title` lines `customTitle`; for `agent-name` lines
  `agentName`. Claude Code does not promise this format.
- One model response is written as several `assistant` lines (one per content block), all with
  the same message id and the same usage, and a few are copied into more than one file. They are
  counted once, keyed by message id and request id. `<synthetic>` lines carry no usage and are
  skipped.
- `state/usage.md`, the line `resets_at (UTC epoch seconds, the truth)` in its "Weekly limit"
  section, written by the budget recorder. The window is the 7 days before it. If that reset is
  already past, the window moves forward by whole weeks. Without the recorder, pass `--since` and
  `--until`.
- `config/marshal.json` (read through `scripts/marshal/settings.py`; `config/marshal.example.json`
  documents it). `settings.py` also checks the shared keys every feature relies on (`owner_name`,
  `timezone`, `projects`) and stops with its own `SettingsError`, which the board reports as a
  settings problem (exit 2):
  - `timezone`: where a day starts, and the zone the times are shown in.
  - `owner_name`: whose subscription Plan $ is scaled to.
  - `cost_board.prices`: `source_url`, `date_read` and `models`, each model with `input`, `output`,
    `cache_write_5m`, `cache_write_1h`, `cache_read` in USD per million tokens, and optionally a
    `long_prompt` card with the same five and `threshold_tokens`. A model that is not there has cost
    `null` and is listed as "no price". A name ending in a release date (`-YYYYMMDD`) uses the price
    of the name without it unless it has its own. The example file holds Anthropic's public list
    prices with the page and date they were read: check them before you trust a figure.
  - `cost_board.calibration` (optional): the stored Plan $ factor (section 4.2). Absent or `null`
    means no Plan $. A malformed one is an error (exit 2, plain message, nothing written), never a
    silent 1.0.
- Session name: latest `customTitle`, else latest `agentName`, else the row for that id in
  `state/sessions.md`, else `(untitled) <first 8 characters of the id>`.

## 4. Outputs

- `state/cost-board.json`: one row per session per day (in the settings' time zone) in the window:
  session name and id, project dir, project label, git branches, models, turns (distinct model
  responses), input, output, cache write and cache read tokens, per-model slices, `cost_usd`
  (API list price) and `plan_usd` (`cost_usd` times the factor, on every row and every slice; `null`
  without a calibration). Also the window, the price source, the `calibration` block (a copy of the
  stored one, or `null`), the count of malformed lines skipped and the list of models with no price.
- `state/cost-board.md`: total by session for the window, top 10 session-days, total by project,
  and the "no price" list. With a calibration each table has "Plan $" first and "API list $"
  second, and one line under the introduction says how Plan $ is calibrated; without one there is no
  Plan $ column. Sorted by cost. A project is the folder name without `/home/<user>/` (or
  `/Users/<user>/`); worktree folders (`<project>--claude-worktrees-<name>`) count under their
  project. The file ends with a "Not added on top" section (see 4.1).
- Cache writes are priced at the 5-minute or 1-hour rate as the transcript says. A row's
  `cost_usd` is `null` when any model in it has no price; the other models' slices stay in
  `by_model` and in the Markdown totals.

### 4.1 Overlap with Conductor and Codex

- Headless `claude -p` runs (Conductor's, or a script's) write transcripts like any session, so the
  board already counts them. A tool's own token accounting of those runs (Conductor's `run.json`,
  for example) is a breakdown of the same spend, not extra: the board never adds it on top, and
  never reads it.
- Codex runs leave no Claude transcript, so they are not in the board.
- The Markdown footer says both, so nobody adds those numbers to the board's.

### 4.2 Plan $ calibration

A subscription has one monthly price, and API list prices come out far above it. Plan $ scales them
so that one full week of your use equals a quarter of that monthly price.

Method:

1. Pick a window that starts at your weekly reset and ends at a time when you know the percent of
   the weekly limit used (`state/usage.md` or `state/usage-log.md`, or `/usage`). The window is
   start inclusive, end exclusive, like every other window here.
2. API total: the API list price of all sessions in that window, with the board's own logic
   (same prices, same de-duplication, subagents added to the parent).
3. Full-week API equivalent = API total / (percent / 100). Factor = (monthly price / 4) /
   full-week API equivalent. Plan $ = API list $ times the factor.
4. The result is stored in `config/marshal.json` as `cost_board.calibration`: `monthly_usd`,
   `weekly_usd`, `window_start`, `window_end`, `reading_percent`, `api_total_usd`, `factor`
   (10 decimal places) and `computed_on` (a date in the settings' time zone). A normal run reads the
   stored factor and never recomputes it.
5. Compute it (reads the transcripts, rewrites the settings, writes no board):
   `python3 scripts/usage/cost_board.py --calibrate START END PERCENT --monthly-usd PRICE`, with
   START and END as UTC times (`2026-01-05T00:00:00Z`). `--monthly-usd` can be left out once a
   calibration stores it. Every other setting is kept; the file is rewritten as indented JSON. Exit
   2, file untouched, when the times or percent are invalid, the window has no usage, or a model in
   it has no price (the total would be too low and the factor too high).

Limits: the percent is a whole number for the whole account, so a short window or a low reading
makes a rough factor, and usage from other machines or from claude.ai raises the percent without
being in the transcripts here. The factor also assumes that the mix of models and cache use in that
window stands for a normal week. Recompute when the plan price changes or the mix of work shifts a
lot. Use Plan $ to rank sessions and to see the rough size of a week, not to predict the percent.

## 5. Privacy rule

Transcripts hold private text and sometimes secrets. The outputs contain only aggregates and
these strings: session title, session id, project dir, git branch, model name, dates, the owner's
name and the price source from the settings. Message text, tool input and output, and file contents
are never copied. Strings are length-limited and stripped of control characters. A test checks that
a fake secret placed inside a message never reaches either output file.

The outputs live in `state/`, and the settings in `config/marshal.json`: both are private. The
workspace's `pre-push` guard refuses to push either to a public GitHub repository, and to any
remote whose privacy it cannot confirm (it asks `gh`; without `gh` it refuses them too).

## 6. Running it

`python3 scripts/usage/cost_board.py` (standard library only, Python 3.10 or newer). Options:
`--since` / `--until` (dates in the settings' time zone) replace the default window, and a window
that ends before it starts is an error (exit 2); `--calibrate START END PERCENT` computes the Plan $
factor instead of writing the board (section 4.2); `--root`, `--projects-dir`, `--state-dir`,
`--out-dir` and `--now` exist for tests and unusual layouts. Tests:
`python3 -I scripts/usage/test_cost_board.py`.
