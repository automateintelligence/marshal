# Decision Board: one file per question, one sync, one relay

Status: built. Ported to the public Marshal plugin from the workspace it was built in (design of
2026-12-09, amended 2026-12-17 for version 2 of the page: section 13, which wins where it differs
from sections 3 and 11; sections 4 to 9 were rewritten the same day for the sync by file, see
section 14). Built in `scripts/marshal/board_sync.py` (sync), `scripts/marshal/remind.py` (cron
reminder) and `docs/decision-board.html` (the page). How Marshal runs it: the Decision Board section
of `state/checklist.md`, which `scripts/init-workspace.sh --with-board` adds.

The public plugin ships the board **without the rules feature** (proposed rules as Adopt/Reject
cards, and rule hints on question cards). Its parts are commented out, not deleted, each marked
`DISABLED-IN-PUBLIC: rules feature`, so `grep -rn "DISABLED-IN-PUBLIC: rules feature"` finds every
one of them in the page, the sync, the checklist section and this spec. `rules_update.py` and
`state/rules/` are not part of the plugin.

## 1. Purpose

Sessions ask the owner each question once. Marshal puts it on the Decision Board (a page published
as a Claude artifact with a database; its link is `board.artifact` in `config/marshal.json`, source
`docs/decision-board.html`). The owner answers there, in Marshal's chat, or in the session. The
answer reaches the asking session within about 15 minutes, once, and is never lost. The files in
`state/questions/` are the truth. The board shows them and takes the owner's answers.

**Settings.** The owner's name, time zone and projects come from the workspace settings,
`config/marshal.json` (read by `scripts/marshal/settings.py`; every key is described in
`config/marshal.example.json`): `owner_name`, `timezone`, `projects` (codes and names in priority
order), and under `board`: `artifact` (the page's link or id), `marshal_session` (how the live
Marshal session's name starts, for the reminder) and `last_sessions` (session lines that sort last
within their project). The sync publishes what the page needs of them as `board.json` beside the
page (section 4). Nothing in the page or the scripts names an owner, a time zone or a project.

## 2. What was checked (2026-12-09, Claude Code 2.1.341)

- **A plain script cannot reach the board's store.** No HTTP API for it is documented. The only
  ways in are the page itself in a signed-in browser and Claude's artifact database tools.
- **A headless `claude -p` run cannot either.** Test runs had no Artifact tools. The docs say
  artifacts are off by default with `-p`. No switch to turn them on was found.
- **Interactive sessions and their subagents have the tools.**
- **Reaching the live Marshal from cron** (the cron only reminds). Four ways were checked:
  - *The Marshal bus* (`scripts/bus`): its hook runs only when a prompt is sent or a session
    starts. An idle Marshal never sees a bus message, and a post at :28 would be read at :43 at
    the earliest. No use as a reminder.
  - *The session message socket* (`messagingSocketPath` in `~/.claude/sessions/<pid>.json`):
    its protocol is not documented, and using it from a script means reading the per-session key
    file next to it. Not used: it would break with any Claude Code update and goes around the
    permission check that the cross-session message tool respects.
  - *A file the Marshal loop reads*: read only at the loop's own pass, so it cannot add a
    pass.
  - *The cross-session message tool (`SendMessage`)*. A script cannot call it, but one very small
    headless run can: Haiku, only `SendMessage` and `ListAgents`, no settings files, no MCP servers.
    Measured where it was built: about 2 seconds and about 9,000 tokens (US$0.0011) per fire, so
    about 50 fires a day cost about US$0.05. **Chosen**, with a gate that skips the model call when
    no live Marshal session exists.
  Not verified: that a message wakes an idle Marshal and that it is not held for approval when the
  permission modes differ. The first fires show it in `~/.cache/claude/marshal-remind.log`.

So only the live Marshal, or a subagent it starts, touches the board. The cron job never does.
Everything else is a plain script: no network, no model.

## 3. Question record

File `state/questions/<ID>.json`. The file name is the ID and the board document id. The board
document is the file, field for field.

**ID**: `PROJECT-Line-Qn`, such as `AT-Query-Q42`. PROJECT is a project code of the settings. Line
is the session line's short name, no restart number. No ID is ever renamed: PRs and messages cite
them.

**Numbers**: only `board_sync.py new` gives out an ID, and only the live Marshal runs it. Next
number: the highest in any file with that prefix, plus one. Files are never deleted, so no
number is used twice. Pass `--remote-ref <remote>/main` after a fetch and a name already taken
there is skipped. The file is pushed before the session hears the ID.

| Field | Rule |
|---|---|
| `project`, `session`, `title`, `why`, `blocks`, `link` | text, required (`link` may be `none`) |
| `asked`, `blocker` | date `YYYY-MM-DD`; true or false |
| `options`, `rec` | list of `{key, text, effect}`, keys unique, may be empty; `rec` is one of the keys, or empty (a recommendation with no options is invalid) |
| `status` | `open`, `answered`, `done`, `withdrawn` |
| `answer`, `answerNote` | the choice (`own answer` when the owner gave none); their note word for word |
| `answeredAt`, `answerSource` | when (UTC); where: `board`, `chat`, `session`, `marshal` |
| `answerKey` | optional board record ID (`ID~checksum`), retained to resolve equal-time answers across sync passes; cleared by a non-board answer |
| `relayedAt`, `relayedBy` | when the session got it; from `marshal`, `session` or `migration` |
| `doneNote` | what landed and where (required for `done`) |

Nothing else is allowed. Times are UTC, `2026-12-09T17:04:19Z`. **Every time is written by the script
from its own clock; none is typed by hand.** Files are written in one fixed form: keys in the order
of the table, options as key, text, effect, one space of indent, a final newline.

**Transitions** (anything else is refused):
- `open` to `answered`: needs `answer`, `answeredAt`, `answerSource`. A file the session
  already has (`relayedAt` set) may lack the last two: they predate the sync.
- `answered` to `answered`: a later answer from the owner. A Marshal's call replaces only an earlier
  Marshal's call: the owner's answers, and old answers whose source is unknown (files from before
  the sync have no `answerSource`), are protected.
- `open` or `answered` to `withdrawn`: moot or duplicate. `answerNote` says why.
- `answered` to `done`: the work it unblocked landed. Needs `doneNote`.
- `done` and `withdrawn` are final. To reopen, ask a new question that links the old ID.

## 4. What is on the board

- **`questions.json`**, a file published beside the page. `board_sync.py plan` builds it from all
  question files: a JSON array, one question per line, the ID and then the file field for field.
- **`board.json`**, a file published beside the page, built from the settings: `owner`, `timezone`,
  `projects` (in priority order) and `lastSessions`. The page shows nothing and saves nothing until
  it has loaded.
- **`page.json`**, a file published beside the page: the page's checksum (section 5).
- **`answers/<ID>~<checksum>`**, written by the page: one record per save, never changed afterwards.
  `choice` (an option key, the exact wording of an old answer, or empty for the owner's own answer),
  `note`, `at` (UTC, the browser's clock) and `taken` (false). The checksum is CRC-32 of ID, choice,
  note and time. In the file: `answer` is `choice`, `answerNote` is `note` word for word,
  `answeredAt` is `at`, `answerSource` is `board`.
- **`locks/<ID>~<checksum>`**, the same for a lock or an archive (section 13.3).

The sync writes one thing to the store: `taken: true` on a record it read. Because a record never
changes, that mark cannot hide an answer nobody read, whatever goes wrong in between. The page does
not look at `taken`: it shows the latest record until the published file has it.

## 5. Procedure (the live Marshal; each pass, on the cron reminder, and when the owner types "relay")

Questions flow from git to the board, answers from the board to git. The script never calls the
board; Marshal does. No question passes through a model, and an answer passes only as a copied line
that a checksum protects.

1. `git pull --rebase`. `board_sync.py validate`. One invalid file stops the pass.
2. **Record answers given outside the board**, even when the board is down:
   `board_sync.py answer <ID> --choice <key> --note "<their words>" --source chat` (or `session`
   for a message they typed in that session, or `marshal` for a Marshal's call). Commit and push.
3. **Inbox**: in `.board/in` of the repo (empty it first; git ignores `.board`), write
   `locks.jsonl` and `answers.jsonl`: the document lines of `db_query` with `where {"taken": false}`
   and `limit` 1000, copied exactly, backslashes too. Query `locks` first, then `answers`, so that a
   lock's answer is there too. Note the `count` each reply states. No documents: an empty file, 0.
   Board unreachable: skip to step 8; nothing is relayed.
4. **Plan**: `list_files` gives the SHA-256 of the board's files. Then `board_sync.py plan --inbox
   .board/in --count answers=N locks=N --out .board/out --live page.json=<SHA-256>
   board.json=<SHA-256> questions.json=<SHA-256>` (leave out a file the board does not have). Exit 2
   names a line that was not copied exactly, a count that does not fit, or a missing or wrong
   setting: copy again (or fix the setting) and run it again. The plan applies answers and locks to
   the files at once and prints what it did.
   <!-- DISABLED-IN-PUBLIC: rules feature: "The plan applies answers, locks and rule decisions to the files at once" -->
5. Commit and push the files it changed in `state/questions`.
   <!-- DISABLED-IN-PUBLIC: rules feature: "... in `state/questions` and `state/rules`." -->
6. **Publish** the `files` of `.board/out/publish.json` with one `publish_files` call, in patch mode,
   on the live version of the artifact it names (`board.artifact`; `null` before the first publish:
   then publish with no slug, declare the database, and put the new link in the settings, as the
   checklist section says). An empty list means nothing to publish. If it fails, relay nothing this
   pass.
7. **Mark and relay**: one `db_write` per entry of `calls` in `.board/out/taken.json`, exactly as
   listed. A refused call is left: those records come again next pass and change nothing twice. Then
   `SendMessage` each `message` of `.board/out/relays.json` word for word to its `session`. Delivered:
   `board_sync.py stamp --relays .board/out/relays.json <ID> ...`, commit, push. Not delivered or held: no stamp; it goes out next
   pass. Due for over an hour: tell the owner once.
8. Report to the owner what is new: answered, relayed, withdrawn, and every report of the plan
   (section 6).

A changed page goes out by itself: `page.json`, published beside it, names the page by its checksum.
The checksum of `index.html` on the board cannot serve for that, because one of the publishing tools
wraps the page in its own document (seen 2026-12-17; the look does not change). A changed settings
file goes out the same way, as a new `board.json`. The page's "sent to session" label trails a relay
until the next publish.

## 6. Rules inside the plan

Its output depends only on the files, the inbox, the published checksums, the settings and the clock.

- **Due** is every question that is `answered`, has no `relayedAt` (or one older than
  `answeredAt`), and whose answer did not come from `session`. **Never filtered by time**:
  a time filter once hid two answers for 20 hours. The inbox is not filtered by time either:
  it is everything not yet marked taken, so a line that was missed comes again.
- **Board first** (the owner sees an answer on the board before any session hears it): nothing is
  relayed in a pass whose publish failed.
- **Answers**: an answer for an `open` question makes the file `answered`, source `board`. For an
  `answered` file: the owner's answer beats a Marshal's call whatever the times; between two of
  theirs, the later wins and the earlier relay mark is cleared, so it is relayed again. An answer
  recorded in chat is dated after the one it replaces, even when a phone's clock ran ahead. An answer
  for a `done` or `withdrawn` question is reported (`answer_on_closed`) and changes nothing.
- **Locks** come after answers (section 13.3). A lock on a board answer that would still replace the
  file's waits for it (`lock_waits`), and until then nothing of that question is locked or relayed. Any
  other lock that fits no answer is `lock_stale`.
- **Two answers of the same moment** (two devices): the greater record name counts, on the page too. `answerKey` preserves that order across separate passes. Legacy files without a key retain their existing equal-time answer until a newer answer arrives.
- **Taken**: everything handled, also what was only reported, so each report comes once. Left on the
  board: answers and locks with no question file (`answer_without_question`,
  `lock_without_question`), and waiting locks.
- **Checksum**: a line that does not match its name, or has none, is refused, and the pass stops
  before any file changes.
- **Stamp** never writes a relay time earlier than the answer's time (a phone's clock may run
  ahead of the server's), rounded up to a whole second, so a stamped answer is never due again.
- **Idempotent**: on a quiet board the next plan publishes, marks and relays nothing.

The relay message holds: ID and title; the choice with that option's text; the note word for
word; where and when the owner answered, in their time zone and in UTC; "replaces an earlier
answer" as a standing line; the relay time from the clock. A Marshal's call says so in its first
line and is never worded as the owner's.

## 7. Two schedules

- **Marshal's own pass** (`/loop`, for example :13 and :43). Sync, then relay.
- **:28 and :58** (optional): the OS cron runs `scripts/marshal/remind.py`, which sends Marshal one
  message: sync and relay now. It does not sync, relay or read the board. With no live Marshal
  session (a session whose name starts with `board.marshal_session`) it makes no model call and logs
  why. Missing or wrong settings: it logs `remind-failed reason=settings` and makes no model call.

`relayedAt` in the file is the guard. Stamp uses `--relays .board/out/relays.json` from the delivered
plan and checks each answer's receipt against its current content and destination before writing.
Keep that plan until delivery is stamped; a changed answer is refused and remains due for a new pass.
Only the live Marshal relays and stamps, so nothing
needs a lock. One hole is left: Marshal dies between delivery and stamp. The session then gets
the same ID and answer time again and treats it as a repeat.

## 8. Failures

- **Board unreachable** (remember the answer in chat and save it on the board as soon as it is back
  up): `answer` records it in the file (source `chat`) and it is committed and pushed at once. The
  plan after the board is back writes it to the board; the relay follows once that write landed.
  Nothing is relayed while the board is down. Twice in a row: tell the owner once.
- **Publish fails**: no relay this pass. The next plan sees the old checksum and publishes again.
- **A mark is refused**: the version was copied wrongly. The record comes again next pass.
- **A line is missed or miscopied**: the count or the checksum does not fit; nothing is changed.
- **Settings missing or wrong**: every command stops with exit 2 and names the key; nothing is
  changed.
- **Git push conflict**: rebase and retry, three times at most. The same question file changed
  on both sides: keep the remote's copy and plan again. Never force push.
- **Pass dies midway**: nothing to clean up. Every file is written in one step, and the next pass
  plans from the files and the board.
- **Reminder fails** (`remind-failed` in the log): Marshal's own pass still runs. Held for
  approval by the permission-mode rule: the owner sees it in Marshal's terminal.

## 9. Tests

`scripts/marshal/test_board_sync.py`, `test_decision_board_page.py`, `test_remind.py` and
`test_settings.py` (they run as `python3 -I`; pytest collects them too). A **fake board** follows the
rules checked on the real service (section 14) and a driver plays the Claude steps of section 5.
Tests assert on files, the board and the relays sent, never on source text. The page and the script
are tested to compute the same checksum. The owner, projects, sessions and questions in the tests
are made up. Tests prove that the sync and the page run with no rule data at all, refuse rule fields
in a question file, and show no rule anywhere.

The Claude steps cannot run in CI.

## 10. Reformatting files

`board_sync.py migrate --format` writes every question file in the fixed form of section 3 (final
newline, key order) and empties `rec` on a question that has a recommendation and no options. Text
is not changed otherwise. It is for files written by hand or by an older tool.

The page also carries over answers and locks saved by its first version (one document per question,
without checksum or mark): it saves them again as records, word for word, when the owner next opens
it. A new board has none.

## 11. What it is not

Not a database, and not a second truth beside the files. Not an HTTP client for claude.ai. It
does not answer for the owner: the delegation tiers stand. It deletes no question. The page cannot
reopen an answered card: the owner types the ID and their choice in Marshal's chat.

## 12. Decisions it rests on

- The files are the truth; one sync script moves questions to the board and the owner's answers
  back; relays at two times each half hour, 15 minutes apart.
- The OS cron only reminds Marshal to sync and relay (:28, :58); it does nothing else for the board.
- Answers given in chat while the board is down are remembered in the file and written to the
  board as soon as it is back; the relay waits for the board.

## 13. Version 2 (amendment, 2026-12-17)

Goal: the owner answers more questions per day with less reading. Built in
`docs/decision-board.html` and `scripts/marshal/board_sync.py`.

### 13.1 Decisions

1. Nothing locks by itself, new or old. An answer locks only when the owner locks it after their
   review.
2. No old answer counts as final. The owner's old answers and the old Marshal's calls both wait for
   review.
3. A lock means the answer is final. Nothing else follows from it.
   <!-- DISABLED-IN-PUBLIC: rules feature: "3. Rules: quality, not quantity. Only locked answers can feed a rule, and most will not become one." -->
4. "Today" fills by itself, 20 questions at most.
5. Project order: the order of `projects` in the settings. The rest last.
6. No live session status. Marshal must work for everyone from the GitHub repo, so nothing here
   reads files that exist on one machine only. Session rows and counts come from the question files.

### 13.2 New fields in the question record

| Field | Rule |
|---|---|
| `lockedAt` | when the owner locked the answer (UTC). Only on `answered` and `done`. Optional |
| `review` | `{state, key}`: the owner's last review that is not a lock. `state` is `archived` (reviewed, nothing more to do) or `open` (back on the list); `key` is the time and checksum of its record. Only on `answered` and `done`, never together with `lockedAt`. Optional |

<!-- DISABLED-IN-PUBLIC: rules feature. Rows of this table that come back with it:
| `ruleKey` | time and checksum of the last record in which the owner decided on a rule proposed from this answer. Only with `lockedAt`. Optional |
| `noRuleAt` | when the owner's no to the rule proposed from this answer was taken in (UTC). Only with `lockedAt`. No rule is proposed from it again. Optional |
| `rule` | `{id, predicts}`: a rule of the same project (`AT-R001` on an AT question) and the option key it predicts. Shown, never applied. Optional |
While the feature is off, these three are unknown fields and a file that holds one is invalid.
-->

Files without them stay valid. No question ID and no existing field changes.

**Transitions added**: `answered` or `done` gains `lockedAt`, once. A locked answer cannot be
replaced from any source; `answered` to `done` is still allowed. `withdrawn` cannot be locked.
A lock does not change who decided: a locked Marshal's call is still a Marshal's call. To make it
their own, the owner saves an answer with their reason, then locks that.

### 13.3 Lock record

Board document `locks/<ID>~<checksum>`, written only by the page: `answer`, `source` and `answeredAt`
as the card showed them (empty when the file has none), and `at`. It is a separate document so that a lock
never touches the three answer fields or causes a second relay. The sync never writes `locks`.
New reviews of a board record also carry its `answerKey`, covered last by the checksum (after any
`state`), so two records with the same answer time and choice but different notes cannot share a lock.

The plan applies board answers first, then locks. A lock counts only if `answer`, `answeredAt` and any `answerKey`
still match the file; otherwise it is reported as `lock_stale` and changes nothing, so the owner never
locks an answer they did not see. A board answer newer than a lock is reported as `answer_on_locked`.
`lockedAt` is the script's clock. The page is the only place to lock: a lock recorded from chat could
fix an answer the owner had already replaced on the board.

One case is silent: the owner locked their answer, then changed it themselves. Their newer answer
stands and is not locked. A lock with no question file (`lock_without_question`) or with a field
missing or a state the sync does not know (`bad_lock`) is reported. Sending an answer to its session
never waits for a lock.

**Archive** (without it, the review list only grows and there is no way to tell which answers were
already set aside). Reviewing an answer ends in a lock or an archive. An archive is a `locks` record
with one more field, `state`, which its checksum covers too: `archived`, or `open` to undo it. A
record without `state` is a lock. The last one tapped counts, also when an older one comes again: the
file keeps the key of the last one applied, and page and script order by time, then by checksum. A
lock is final and ends an archive. An archive counts only for the answer its card showed, and a new
answer ends it, so that answer comes up for review again. An archived answer is never locked.

<!-- DISABLED-IN-PUBLIC: rules feature
**Proposed rules** (each its own yes/no card). A line under "Proposed, waiting for the owner" in
`state/rules/<CODE>.md` is published as `proposal`, the rule with the owner's reason, on the question it
came from in `questions.json`; it is not in the question file. One that may not become a rule (answer not
locked, not the owner's, reason not their words) is reported as `bad_proposal` and not shown. The tap is a
`locks` record with `state` `adopted` or `rejected` and `rule`, the wording seen, all under the checksum. The
last one on the wording proposed now counts; one on other wording does nothing and is reported as
`rule_stale`. Adopt gives the rule its ID (`rules_update.py adopt`). Reject removes the proposal and sets
`noRuleAt`. The file keeps `ruleKey`, so an older tap coming again changes nothing. Adopted rules are written
first, then the question files, then rejected proposals are removed, each file in one step: a pass that stops
midway is finished by the next one. One answer gives at most one rule. A proposal counts only under its
heading, once, and in the wording seen; a decision that says the opposite of what was done is reported. When
the sync has taken the tap and the card is still there, it offers "Decide again" instead of the two buttons.
While the feature is off, a `locks` record with state `adopted` or `rejected` is reported as `bad_lock` and
taken; the checksum still covers `rule`, so such a record is not refused as miscopied.
-->

### 13.4 The page

Top to bottom:
1. **Summary line**: sessions waiting on the owner (those with an open question not answered yet),
   open questions, blockers, answers not yet sent.
2. **Flow line**: opened per day and answered per day over 7 days, median age of open questions in
   days, days of backlog (open divided by answered per day; "no answers in 7 days" when that is 0).
   Days are those of the owner's time zone (`board.json`). Answers without a recorded time (from
   before the sync) count in no day.
3. **Search box** (ID, word or session name; it also opens folded groups and finds closed
   questions), project filter, batch answer box with a visible label (stays at the top while scrolling).
4. **Today**: unanswered open questions, 20 at most: blockers first, then the project order, then
   oldest. A card in Today is not repeated below; its session row says how many are in Today.
   <!-- DISABLED-IN-PUBLIC: rules feature: "**Proposed rules** follow, only when there are any: the rule, the owner's reason in quotes, the answer it came from, Adopt and Reject. The owner can change their mind until the sync has taken it." -->
5. **Tree**: project, session, questions. A session is the line in the ID, labelled with the name on
   its newest question. Its header reads `<name> · AT-Search: 4 of 9 waiting`, then blockers,
   Marshal's calls and answered; waiting, calls and answered add up to the total. Sessions with no open
   question are hidden until a switch shows them. Within a project, the session lines in
   `lastSessions` sort last.
6. **To review**, two folded groups: "Marshal's calls" and "Your answers". Each card has Lock, Archive
   and Change answer; each group has "Lock all shown" and "Archive all shown", which name the count and
   ask once more.
   An old answer with no source goes in the first group when its text says Marshal gave it; otherwise
   it goes in the second, and its card says that who decided is not recorded.
7. **Archived**, behind a switch; each card has "Back to review". Then **Locked and closed**, behind
   another.

A second tab, "How it works", explains the card format, lock and archive. The page's title names the
owner (`board.json`).

**Batch answer**: visible open cards are numbered. The owner types `1a 2y 3n`; the page lists what each
entry means, then one Save writes the normal `answers/<ID>` documents. An entry whose number or key
does not exist is flagged and not saved. Numbers are frozen while the box has text: a question that
arrives meanwhile has no number until the box is empty. A card with a key that cannot be typed after
a number (such as `1a 2a 3a`), or with no options, has no number and says "answer on the card".

**Loading**: the store may first deliver a copy saved on the device at an earlier visit. The page says
so, and shows no counts and saves nothing until it has `board.json` and `questions.json` and the server
has answered for `answers` and `locks`. A `board.json` that does not load, or names an unknown time
zone, is said, and nothing can be saved.

**Saving**: every answer and lock is checked, just before it is written, against what the owner had in
front of them when they tapped. If anything on the card changed, or the page has lost its data, nothing is
written and the page says so. One save per question at a time; its form is closed meanwhile (for a
batch, every card in it), and a failed save keeps what was typed. An empty answer is never written.
Change answer starts from the current choice and the owner's own note. An old answer that is not an option
key (`a (finish)`) is offered as recorded, so `choice` may also hold that exact wording.

**Every status is a text label in a fixed place**, for owners who cannot tell colours apart. Colour
only repeats the text.

The project order comes from the settings. When the owner's priorities change, change `projects` in
`config/marshal.json`; the next plan publishes a new `board.json`.

Every answer is dated after all answers it replaces, even when the device's clock runs behind.

<!-- DISABLED-IN-PUBLIC: rules feature
**Rule on a card**: the asking session names it and Marshal enters it while the question is open:
`board_sync.py rule <ID> --rule AT-R001 --predicts a`. It is refused once there is an answer, so a
prediction always comes first, and unless the project's file `state/rules/<CODE>.md` holds that rule.
-->

### 13.5 Store access and tests

- The board's database: anyone who can open the page reads, only the owner writes (declared once with
  `declare_capabilities`, see the checklist section). The page writes answers and locks as the
  owner. The sync writes only the `taken` marks.
- `test_board_sync.py`: the fake store holds `locks`; every transition and report above.
- `test_decision_board_page.py`: the real page runs in a headless browser on a fake store. The tests
  tap and type as the owner would, then read what is visible and which documents were written. They
  need Chrome or Chromium (`npx playwright install chromium-headless-shell`) and fail without one.

## 14. Why the sync goes by file (2026-12-17)

The first design copied every question between the store and the files through Marshal's tools. On
Marshal's client the list tool returns documents only as text in the model's context, cut at about
215 documents, so an exact copy of 305 questions was not possible and the sync never ran there.
Answers waited unsent.

Checked on the real service with a private test page before building:
- `publish_files` sends a file from disk unchanged: a 292 KB file came back in `list_files` with the
  same SHA-256. The file must lie in a folder the session may read, such as this repo.
  The test page's `index.html` did too, but the tool Marshal published the board with wraps
  `index.html`, so only `questions.json`, `board.json` and `page.json` are compared by checksum.
- `db_query` with `taken == false` returns only those documents, one JSON line each, with their version.
  Documents without the field do not match.
- `db_write` pinned to an old version is refused and writes nothing.

Not checked there: that the page reads `questions.json` in the owner's browser (the service's
documentation says it can), and how open pages behave when a new version is published. The
documentation says they reload and lose typed text, so the page keeps notes and the batch box itself.
A batch number returns only to a card that has not changed. `board.json` was added in the public port
and has not been checked on the real service; it is fetched the same way as `questions.json`.
