---
description: Create your Marshal workspace (a new private-repo-to-be holding Marshal's rules and state/)
argument-hint: "[folder]  (for example ~/marshal)"
allowed-tools: Bash(sh *init-workspace.sh*)
---

Set up a Marshal workspace: the owner's own folder and own git repository for the Marshal orchestrator session (CLAUDE.md, docs/, state/). The files come from this plugin's own copies. Do not fetch anything from the network and do not clone the public Marshal repo.

Requested folder: `$ARGUMENTS`

1. **Folder.** If the requested folder is empty, ask the owner where to put it and suggest `~/marshal`. If the folder text contains shell metacharacters (`;`, `|`, `&`, backticks, `$(`), refuse it and say why.

2. **Optional pieces.** Ask these questions in plain words, yes/no, recommended answer first, with the consequence of each:
   - Copy the budget recorder (`--with-usage`)? Recommend no for now: it needs `jq`, GNU `date`, `flock`, `python3` and a cron line to be useful (Linux or WSL). Without it Marshal asks the owner to paste `/usage` about once a day. Running this command again later with the flag adds it without touching files already there.
   - Copy the bus (`--with-bus`)? Recommend no unless the owner runs more than one Marshal.
   - Copy the test slots (`--with-test-slots`)? Recommend yes only if several sessions run full test suites on one machine (needs `bash` 4.1 and `flock`, so Linux or WSL). It copies one script and installs nothing: the end of the setup output gives the one command the owner runs to link it as `~/.local/bin/suite-slot`. Without it, each session just runs one full suite at a time.
   - Copy the Decision Board (`--with-board`)? A web page where the owner answers every open question from their sessions, with batch answers ("1a 2y"). Recommend no unless their Claude plan's artifacts can keep a database (the board saves answers there; the README, "Decision Board", says what it needs). It also needs `config/marshal.json` filled in (name, time zone, projects).
   - Copy the Cost Board (`--with-cost-board`)? Recommend yes if the owner wants to see which sessions use the weekly limit. It needs only Python 3.10 or newer, installs and schedules nothing, and makes `config/marshal.json` from the example when it is missing (step 4 fills it in). Without the budget recorder they must give it dates (`--since`, `--until`). No means no per-session report; it can be added later.
   - Copy the cron sweep (`--with-sweep`)? Recommend no for now: it runs a headless Claude Code pass from the owner's crontab every 15 minutes when something changed (a precheck with no model call decides), which costs weekly budget and needs a cron login token, `flock`, `timeout` and a filled-in `config/marshal.json` (name, time zone, projects). Without it the owner pastes the sweep `/loop` prompt into the Marshal session instead. The script copies the files and prints the crontab line; it never installs it. Do not run `sweep-cron.sh install` for the owner: tell them the command and let them run it.

3. **Create it.** Run, with the folder in quotes and the flags the owner chose:

   ```bash
   sh "${CLAUDE_PLUGIN_ROOT}/scripts/init-workspace.sh" "<folder>" [--with-usage] [--with-bus] [--with-test-slots] [--with-board] [--with-cost-board] [--with-sweep]
   ```

   The script copies the templates (never overwriting an existing file), runs `git init` (a fresh repository: no history, no remote), and installs a `pre-push` guard that refuses pushes to the public Marshal repo and to any public GitHub repo once `state/` is filled in or `config/marshal.json` is committed. If it exits non-zero, show its message to the owner and stop. Do not work around a refusal.

4. **Fill in the placeholders.** In the new folder, list them with `grep -rn '{{' CLAUDE.md state docs`. Interview the owner one question at a time (plain language, each answer a short a/b or a typed fact) and edit the files in the new folder. The ones that matter most are in `CLAUDE.md`: the owner's name, timezone, daily schedule, weekly-limit reset time and project ranking. Then: delete the EXAMPLE rows in every `state/` file, set the project codes in `docs/naming.md`, and delete the TEMPLATE comment at the top of `CLAUDE.md`. With the Decision Board, the Cost Board or the cron sweep: fill in `config/marshal.json` from the same answers (name, timezone, projects with the codes of `docs/naming.md`, in priority order). The Cost Board makes it from the example; without it, copy `config/marshal.example.json` there first. Leave `board.artifact` empty until Marshal first publishes the board. With the Cost Board, tell the owner its prices are examples with the date they were read, to check against the page named in `cost_board.prices.source_url`.

5. **Private repo.** Say this plainly: the workspace must live in the owner's own PRIVATE GitHub repo. Never fork the public Marshal repo for it (a fork of a public repo is public) and never push the filled-in `state/` to the public repo. Offer to create it (the owner must give their GitHub name; do not run this without a yes):

   ```bash
   cd "<folder>" && git init && git add -A && git commit -m "Marshal workspace" && gh repo create <you>/my-marshal --private --source . --remote github --push
   ```

6. **Start Marshal.** Tell the owner to start it in that folder with Remote Control, and paste the two loop prompts from `docs/RESUME.md` ("Standing schedule"):

   ```bash
   cd "<folder>" && claude --remote-control '[MSL] Marshal -<where>'
   ```

Report in plain words: the folder, what was copied, whether the guard was installed, and what is still open.
