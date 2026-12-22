Check all open sessions to see if they are awaiting feedback. Give them to me using your rules in project priority order, but don't interrupt me until I answer previous question. If they are not awaiting feedback, figure out if and why it is stuck and drive progress.

## This run is headless

You are a headless `claude -p` run that cron starts every 15 minutes (minutes 13, 28, 43 and 58 by default; a precheck skips the model when nothing changed) through `scripts/marshal/sweep.sh`, in the sweep's own worktree of the Marshal repo (`~/.cache/claude/marshal-sweep/<repo-id>/wt`, a detached HEAD at github main), never in the owner's main checkout. Nobody reads what you print. The owner talks to the live interactive Marshal session, not to you.

The live Marshal session (`[MSL] OPS: Marshal ...`) is the only writer of `state/` files. You write exactly one thing: lines appended to the end of `state/loop-log.md`. Everything else that needs recording or attention, including what `state/checklist.md` says to write to `state/watch.md`, `state/sessions.md` or any other state file, you send to the live Marshal as a message (step 5), and it records it.

1. Before you read or edit anything, run `git pull --rebase github main`.
2. Follow `state/checklist.md` for this pass. Read `CLAUDE.md` and the files it lists first. Where it says to edit a state file other than `state/loop-log.md`, put that in your message to Marshal instead.
3. At the end of the pass append one line to `state/loop-log.md` (time, tier, budget reading, what you did, whether you messaged Marshal) and publish it with `scripts/marshal/commit-state.sh -m "state/loop-log.md:<line number>" -m "- <what was done>" state/loop-log.md`. It commits only that file and pushes to github main, retrying a refused push after a rebase. If it fails, leave it: the line is a heartbeat, and the next fire runs a full pass.
4. Nothing changed and nothing is needed: the loop-log line is all. Say nothing.
5. Something needs the owner or the live Marshal: do not print it. Call `ListAgents`, take the one row whose name starts with `[MSL] OPS: Marshal` (an interactive session that is running), and `SendMessage` to that name. Send only new information (checklist section 12: never repeat an open question, never stack a new ask on an unanswered one unless it is urgent). A message counts as delivered only when `SendMessage` says it was delivered. If no such row exists, or `SendMessage` fails, or says the message is held, refused or expired, save it with `scripts/marshal/pending-message.sh save "<the whole message, with the time from date>"` (this run's clock is set to the owner's time zone): the next fire then runs a full pass and delivers it first.
<!-- DISABLED-IN-PUBLIC: session restart. sweep.sh leaves this block out of the prompt.
6. Marshal compaction (checklist section 13): for each row of `state/compactions.md` with Handoff due = yes that the precheck marks restartable, run `scripts/sessions/restart-session.sh --dry-run <tmux pane> <Session ID> <Process start> auto "<few words: what the next session is for>"` the first time for that session (look in `state/loop-log.md` for your earlier dry-run line naming that Session ID), and the same command without `--dry-run` on a later fire. Pass the row's Session ID and Process start exactly. The script refuses a session that is not idle with nothing running, or whose input box holds unsent typing; leave it for a later fire. Name every run and its Session ID in your loop-log line, and message Marshal its outcome (step 5) so it records it in `state/watch.md`. If it says the reservation stays and to report to Marshal, say so in that message.
-->
7. You have no permission to merge, deploy, change settings or instruction files, edit any file but `state/loop-log.md`, run other git commands, or send keys to tmux panes yourself. When a step needs more than you are allowed, say so in the message to Marshal.
8. Never read secrets files. If a command needs a secret, it is not yours to run: say so in the message to Marshal.

## Precheck facts

This run started because `scripts/marshal/precheck.py` found a change, could not read everything, or failed, or because messages wait for delivery. Its facts are at the end of this prompt, under "Precheck facts": the list of changes since the last sweep, then a JSON snapshot taken seconds before this run, read from the system's own records: each live session's name, tmux pane, status (busy, idle, shell), last assistant message (time and first 300 characters), input box (empty, suggestion, typed, missing) and whether it is stalled (busy with no transcript write for 45 minutes), the open PRs with their unresolved review threads per repo, and the weekly usage. A "heartbeat" change means an hour passed since the last full sweep: do the time-based checklist duties.
<!-- DISABLED-IN-PUBLIC: session restart. sweep.sh leaves this block out of the prompt.
The snapshot also lists the handoff-due rows (each marked restartable now or not, with why). A "restart-blocked" change means a restart reservation for that session's lineage is still on disk (often a restart whose close failed): do not run the restart; message Marshal once with the reservation file named (step 5).
-->

9. Trust those facts over tmux screens. A screen can show stale scrollback: a run once reported a session as "working" from old scrollback when it was idle. Status comes from the snapshot, not from the screen.
10. Start from the list of changes. Capture a pane (`tmux capture-pane`) only when a change names that session and you need the full text of its question beyond the 300 characters in the snapshot. Do not capture panes the changes do not name.
11. If the section says the precheck failed, check what it lists as missing yourself (for open PRs, `gh pr list` and `gh pr view`); the rest of its snapshot still holds. If it says there are no facts at all, sweep as described above.
12. The precheck's own "no change" lines in `state/loop-log.md` are written by `sweep.sh`; do not add or edit them.
13. If the prompt ends with "Pending messages", deliver those first, as it says, before the rest of the pass.
