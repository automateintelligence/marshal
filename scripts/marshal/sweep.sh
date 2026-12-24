#!/usr/bin/env bash
# Marshal's 30-minute sweep, run by the OS crontab (not by a /loop inside a session).
#
#   scripts/marshal/sweep.sh
#
# Installed with scripts/marshal/sweep-cron.sh install (crontab line at minutes 13, 28, 43 and 58, tagged
# "# marshal-sweep <repo root>"). Each fire runs one headless Claude Code pass in the sweep's own
# worktree (MARSHAL_SWEEP_WORKTREE, default ~/.cache/claude/marshal-sweep/<repo-id>/wt):
#   claude -p "<scripts/marshal/sweep-prompt.md>" --model sonnet --settings scripts/marshal/sweep-settings.json \
#     --setting-sources "" --permission-mode default --strict-mcp-config --disable-slash-commands
# Blocks of the prompt file that start with a line "<!-- DISABLED-IN-PUBLIC" and end with a line
# holding "-->" are left out of what claude receives (features the public plugin ships switched off).
# --setting-sources "" excludes ambient user/project/local permissions. A deny-only policy hook
# bounds all tool calls; --permission-mode default keeps normal permission checks enabled.
# MARSHAL_SWEEP_SETTING_SOURCES explicitly opts into ambient settings and can widen this boundary.
# The run's TZ is the owner's time zone ("timezone" in config/marshal.json), so `date` is local.
# The worktree is detached at github/main, made on first use from the shared .git, and before each
# pass or flush fetched and reset to github/main exactly (anything an earlier pass left there is
# dropped). When it makes the worktree it writes the marker marshal-sweep-worktree (the worktree's
# own path) into the worktree's private git folder; a checkout without that marker is never reset
# here or by commit-state.sh, whatever MARSHAL_SWEEP_WORKTREE says. Every commit of the sweep (its pass's and the pending-line flush) is made there through
# commit-state.sh and pushed to github main, rebasing over anyone else's pushes (state/loop-log.md
# merges by union, see .gitattributes; a failed push resets the worktree). The main checkout
# (the owner's and the live Marshal's working tree) is never written: only the precheck reads its live
# state/ files. No worktree at all (it cannot be made): fire-failed. A fetch that fails: the pass
# still runs at the last fetched github/main, and pending lines wait.
# Single writer: the sweep publishes nothing but lines appended to state/loop-log.md (the settings
# allow Edit on that file only, and commit-state.sh refuses any other file from this worktree).
# Everything else goes to the live "[MSL] OPS: Marshal" session by SendMessage; a message that
# cannot be delivered is saved with scripts/marshal/pending-message.sh in <cache>/pending-messages,
# and every fire starts claude while one waits, asking it to deliver those first. A message file is
# deleted only after delivery is confirmed.
# The settings file is the run's only extra permission: a scoped allow list of exact commands
# (edits of state/loop-log.md, git pull --rebase, commits only through
# scripts/marshal/commit-state.sh, pending-message.sh, gh read commands, tmux capture-pane,
# SendMessage and ListAgents). Never --dangerously-skip-permissions.
# DISABLED-IN-PUBLIC: session restart: the private version also allowed the restart script; to
# restore it, add "Bash(scripts/sessions/restart-session.sh *)" to the allow list of
# sweep-settings.json (JSON has no comments, so the rule is kept here).
#
# Stateless: everything a sweep needs is in the repo and ~/.claude. Fires never overlap, from any
# checkout of the repo (the lock is marshal-sweep.lock in the absolute shared .git): a fire that
# finds the previous one still running logs "fire-skipped" and exits 0. A fire is stopped
# after MARSHAL_SWEEP_TIMEOUT seconds (default 1500, under the 30-minute spacing). Every fire logs
# "fire-start" and "fire-end rc=<n>" with UTC times to ~/.cache/claude/marshal-sweep.log.
#
# Precheck first (scripts/marshal/precheck.py, no model call, seconds): it compares a snapshot of
# the sessions, open PRs and usage with the last one (in MARSHAL_SWEEP_CACHE, default
# ~/.cache/claude/marshal-sweep). (DISABLED-IN-PUBLIC: session restart: the private version also compared
# the handoff-due rows of state/compactions.md.)
#   - "unchanged": no claude (unless a message waits for delivery). One line "- <date> <time> <zone> sweep (precheck): no change, usage N%"
#     goes to the pending file <cache>/pending-loop-log.txt. Pending lines are appended to
#     state/loop-log.md and committed through commit-state.sh by this script (never by the AI),
#     at the next fire that starts claude, or at an unchanged fire once the oldest pending line
#     is MARSHAL_SWEEP_FLUSH_AFTER seconds old (default 3300, so about once an hour), whichever
#     comes first. A flush that cannot fetch, commit or push keeps the lines for the next try; one
#     whose commit or push fails also deletes the snapshot, so the next fire runs the full sweep.
#     A fire tries at most one flush, and a flush leaves out lines github/main already holds (a push
#     can land although it was reported as failed), so lines that landed are not published again.
#     The flush's publication (commit-state.sh, with its commit hooks and signing) gets
#     MARSHAL_SWEEP_PUBLISH_TIMEOUT seconds (default 300); past that it is stopped, whatever is
#     left of what it started gets SIGTERM, 2 seconds, then SIGKILL, and it counts as failed
#     ("pending-kept reason=publish-timed-out"), so a stalled commit never keeps the lock.
#   - "changed": claude runs with the precheck's facts (changes and snapshot) appended to the
#     prompt. The snapshot is deleted, so the next fire runs claude again, when claude fails, and
#     separately, whatever claude's exit code, when publishing failed: commit-state.sh's push
#     failed (it deletes it) or the pass left an edit under state/ or a commit unpushed.
#   - "failed" (a required fact, such as a repo's open PRs, could not be read in full): claude
#     runs with the facts the precheck could read and the list of what it could not.
#   - The precheck fails, times out (MARSHAL_PRECHECK_TIMEOUT, default 120) or prints anything
#     else: claude runs as before, told that there are no precheck facts. Never a silent skip.
#
# Test settings: MARSHAL_SWEEP_CLAUDE (the claude program), MARSHAL_SWEEP_PRECHECK (the precheck
# program), MARSHAL_SWEEP_LOG, MARSHAL_SWEEP_TIMEOUT, MARSHAL_SWEEP_CACHE,
# MARSHAL_SWEEP_WORKTREE, MARSHAL_SWEEP_FLUSH_AFTER, MARSHAL_PRECHECK_TIMEOUT,
# MARSHAL_SWEEP_PUBLISH_TIMEOUT. Setting:
# MARSHAL_SWEEP_SETTING_SOURCES (see above).
# Needs: Claude Code >=2.1.295, git, flock, timeout, Python >=3.10, and config/marshal.json with "timezone".
set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
log="${MARSHAL_SWEEP_LOG:-$HOME/.cache/claude/marshal-sweep.log}"
limit="${MARSHAL_SWEEP_TIMEOUT:-1500}"
export PATH="$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin:$PATH" # cron's PATH lacks ~/.local/bin
claude_bin="${MARSHAL_SWEEP_CLAUDE:-claude}"
prompt_file="$here/sweep-prompt.md"
settings="$here/sweep-settings.json"
cache="$(MARSHAL_ROOT="$repo" python3 -I "$here/settings.py" cache)" || exit 1
export MARSHAL_SWEEP_CACHE="$cache" # the precheck keeps its snapshot there too
pending="$cache/pending-loop-log.txt"
pending_since="$cache/pending-since"
messages="$cache/pending-messages" # written by scripts/marshal/pending-message.sh
wt="${MARSHAL_SWEEP_WORKTREE:-$cache/wt}"
flush_after="${MARSHAL_SWEEP_FLUSH_AFTER:-3300}"
precheck_limit="${MARSHAL_PRECHECK_TIMEOUT:-120}"
publish_limit="${MARSHAL_SWEEP_PUBLISH_TIMEOUT:-300}"
setting_sources="${MARSHAL_SWEEP_SETTING_SOURCES:-}"

mkdir -p "$(dirname "$log")" || exit 1
exec >>"$log" 2>&1
stamp() { date -u +%Y-%m-%dT%H:%M:%SZ; }
# Run a command for at most $1 seconds, without the sweep lock (fd 9). timeout puts it in a process
# group of its own (its id is timeout's pid) but returns as soon as the command itself exits, so
# after a failure whatever is left of that group (a hook or signing program that ignores SIGTERM)
# gets SIGTERM, 2 seconds, then SIGKILL. Exit 124 (or 137 after SIGKILL) means it timed out.
bounded() {
  local secs="$1" pid rc=0
  shift
  timeout -k 5 "$secs" "$@" 9>&- &
  pid=$!
  wait "$pid" || rc=$?
  if [ "$rc" -ne 0 ] && kill -TERM -- "-$pid" 2>/dev/null; then
    for _ in 1 2 3 4 5 6 7 8 9 10; do
      kill -0 -- "-$pid" 2>/dev/null || break
      sleep 0.2
    done
    kill -KILL -- "-$pid" 2>/dev/null || true
  fi
  return "$rc"
}

cd "$repo" || { echo "$(stamp) fire-failed reason=no-repo $repo"; exit 1; }
# One lock per repository (the absolute shared .git), so a fire from any worktree waits too.
common="$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null)" \
  || { echo "$(stamp) fire-failed reason=not-a-git-checkout $repo"; exit 1; }
lock="$common/marshal-sweep.lock"
exec 9>"$lock"
if ! flock -n 9; then
  echo "$(stamp) fire-skipped reason=previous-sweep-running"
  exit 0
fi
if [ ! -s "$prompt_file" ] || [ ! -s "$settings" ]; then
  echo "$(stamp) fire-failed reason=missing-prompt-or-settings"
  exit 1
fi
if [ -n "$setting_sources" ] && ! [[ "$setting_sources" =~ ^(user|project|local)(,(user|project|local))*$ ]]; then
  echo "$(stamp) fire-failed reason=bad-setting-sources MARSHAL_SWEEP_SETTING_SOURCES=$setting_sources"
  exit 1
fi
# The owner's time zone, from config/marshal.json; settings.py names what is missing.
if ! zone="$(MARSHAL_ROOT="$repo" python3 -I "$here/settings.py" get timezone 9>&-)"; then
  echo "$(stamp) fire-failed reason=no-timezone-setting"
  exit 1
fi

wt_state=none # none | stale (fetch failed: at the last fetched github/main) | ready
prepare_worktree() { # the sweep's own checkout, detached at github/main; never the main checkout
  [ "$wt_state" = none ] || return 0 # once per fire
  local fetched=yes
  GIT_TERMINAL_PROMPT=0 timeout -k 5 60 git fetch -q github main 9>&- || fetched=no
  if [ "$fetched" = no ]; then echo "$(stamp) worktree-fetch-failed; using the last fetched github/main"; fi
  if [ ! -e "$wt/.git" ]; then
    git worktree prune 9>&-
    if ! git worktree add -q --detach "$wt" refs/remotes/github/main 9>&-; then
      echo "$(stamp) worktree-add-failed $wt"
      return 0
    fi
    # The proof that this checkout is the sweep's own (see the header).
    if ! (cd "$wt" && pwd -P >"$(git rev-parse --absolute-git-dir)/marshal-sweep-worktree") 9>&-; then
      echo "$(stamp) worktree-mark-failed $wt"
      return 0
    fi
  fi
  # Never reset the main checkout, a branch, a checkout belonging to another repository, or any
  # checkout the sweep did not make itself.
  local wt_common wt_git wt_branch wt_path
  wt_common="$(git -C "$wt" rev-parse --path-format=absolute --git-common-dir 2>/dev/null)" || return 0
  wt_git="$(git -C "$wt" rev-parse --absolute-git-dir 2>/dev/null)" || return 0
  wt_branch="$(git -C "$wt" symbolic-ref -q HEAD 2>/dev/null)"
  if [ "$wt_common" != "$common" ] || [ "$wt_git" = "$common" ] || [ -n "$wt_branch" ]; then
    echo "$(stamp) worktree-refused reason=not-a-detached-linked-worktree $wt"
    return 0
  fi
  wt_path="$(cd "$wt" && pwd -P)" || return 0
  if [ ! -f "$wt_git/marshal-sweep-worktree" ] || [ -L "$wt_git/marshal-sweep-worktree" ] \
    || [ "$(cat "$wt_git/marshal-sweep-worktree")" != "$wt_path" ]; then
    echo "$(stamp) worktree-refused reason=not-made-by-the-sweep $wt"
    return 0
  fi
  # Start every use at github/main exactly: whatever an earlier pass left (a commit that never
  # pushed, a half-made edit, a stopped rebase) is dropped; pending lines live in the cache file.
  if ! (cd "$wt" && { git rebase --abort 2>/dev/null; git reset -q --hard refs/remotes/github/main \
    && git clean -fdq; } 9>&-); then
    echo "$(stamp) worktree-reset-failed $wt"
    return 0
  fi
  if [ "$fetched" = yes ]; then wt_state=ready; else wt_state=stale; fi
}

flush_tried=no
flush_pending() { # append the pending no-change lines to state/loop-log.md, commit and push them
  [ -s "$pending" ] || return 0
  # Once per fire: after a failed try the worktree may still hold the lines (it is reset once per fire).
  [ "$flush_tried" = no ] || return 0
  flush_tried=yes
  local log_md="$wt/state/loop-log.md" lines start end rc=0
  if [ "$wt_state" != ready ]; then
    echo "$(stamp) pending-kept reason=fetch-failed"
    return 0
  fi
  [ -f "$log_md" ] || { echo "$(stamp) pending-kept reason=no-loop-log"; return 0; }
  # The worktree is github/main as fetched by this fire: a line already in its log landed earlier,
  # although that try was reported as failed or was stopped.
  lines="$(LC_ALL=C grep -vxF -f "$log_md" -- "$pending")" || rc=$?
  if [ "$rc" -gt 1 ]; then echo "$(stamp) pending-kept reason=compare-failed"; return 0; fi
  if [ -z "$lines" ]; then
    echo "$(stamp) pending-dropped reason=already-published"
    rm -f "$pending" "$pending_since"
    return 0
  fi
  rc=0
  if [ -s "$log_md" ] && [ -n "$(tail -c 1 "$log_md")" ]; then echo >>"$log_md"; fi
  start=$(($(wc -l <"$log_md") + 1))
  printf '%s\n' "$lines" >>"$log_md" || { echo "$(stamp) pending-kept reason=append-failed"; return 0; }
  end=$(wc -l <"$log_md")
  # The pending file stays the record until the push lands; a failed push leaves no local commit
  # (commit-state.sh resets the worktree), so the next flush adds the lines exactly once.
  # A run stopped at the time limit may leave a half-made commit: the next fire's prepare_worktree resets it.
  bounded "$publish_limit" "$wt/scripts/marshal/commit-state.sh" -m "state/loop-log.md:$start-$end" \
    -m "- precheck sweeps with no change, batched by scripts/marshal/sweep.sh" state/loop-log.md \
    || rc=$?
  if [ "$rc" -eq 0 ]; then
    rm -f "$pending" "$pending_since"
    return 0
  fi
  if [ "$rc" -eq 124 ] || [ "$rc" -eq 137 ]; then
    echo "$(stamp) pending-kept reason=publish-timed-out after=${publish_limit}s"
  else
    echo "$(stamp) pending-kept reason=commit-or-push-failed"
  fi
  rm -f "$cache/snapshot.json" # publishing failed: the next fire runs the full sweep
}

waiting_messages() { # messages for the live Marshal that an earlier pass could not deliver
  local n=0 f
  for f in "$messages"/*.md; do [ -f "$f" ] && n=$((n + 1)); done
  echo "$n"
}

echo "$(stamp) fire-start repo=$repo"
mkdir -p "$cache" || { echo "$(stamp) fire-failed reason=no-cache-dir $cache"; exit 1; }
if [ -n "${MARSHAL_SWEEP_PRECHECK:-}" ]; then
  pre_out="$(timeout -k 5 "$precheck_limit" "$MARSHAL_SWEEP_PRECHECK" </dev/null 9>&-)"
else
  pre_out="$(timeout -k 5 "$precheck_limit" python3 -I "$here/precheck.py" </dev/null 9>&-)"
fi
pre_rc=$?
read -r verdict usage _ <<<"${pre_out%%$'\n'*}"
facts=""
if [[ "$pre_out" == *$'\n'* ]]; then facts="${pre_out#*$'\n'}"; fi

if [ "$pre_rc" -eq 0 ] && [ "$verdict" = unchanged ]; then
  if [ -z "$usage" ] || [ "$usage" = unknown ]; then usage_text=unknown; else usage_text="$usage%"; fi
  echo "- $(TZ="$zone" date '+%Y-%m-%d %H:%M %Z') sweep (precheck): no change, usage $usage_text" \
    >>"$pending" || { echo "$(stamp) fire-failed reason=pending-file-unwritable"; exit 1; }
  [ -s "$pending_since" ] || date +%s >"$pending_since"
  since="$(cat "$pending_since" 2>/dev/null)"
  [[ "$since" =~ ^[0-9]+$ ]] || since=0
  if [ $(($(date +%s) - since)) -ge "$flush_after" ]; then
    prepare_worktree
    flush_pending
  fi
  if [ "$(waiting_messages)" -eq 0 ]; then
    echo "$(stamp) fire-end rc=0 precheck=unchanged"
    exit 0
  fi
  echo "$(stamp) precheck=unchanged; $(waiting_messages) pending message(s), so claude runs to deliver them"
elif [ "$pre_rc" -eq 0 ] && { [ "$verdict" = changed ] || [ "$verdict" = failed ]; } && [ -n "$facts" ]; then
  echo "$(stamp) precheck=$verdict"
else
  echo "$(stamp) precheck-failed rc=$pre_rc; running the full sweep"
  facts="## Precheck facts

The precheck failed this time (exit $pre_rc), so there are no facts from it: sweep as usual."
fi
prepare_worktree
if [ "$wt_state" = none ]; then
  echo "$(stamp) fire-failed reason=no-sweep-worktree $wt"
  rm -f "$cache/snapshot.json" # so the next fire runs claude again
  exit 1
fi
flush_pending
n="$(waiting_messages)"
if [ "$n" -gt 0 ]; then
  facts+="

## Pending messages

$n message(s) for the live Marshal could not be delivered on an earlier fire. Before anything else, run \`scripts/marshal/pending-message.sh list\`, send each one with SendMessage, and run \`scripts/marshal/pending-message.sh done <name>\` for a message only after SendMessage confirms it was delivered."
fi
# The policy hook must block on errors and timeouts (supported since Claude Code 2.1.295).
version="$(timeout -k 2 10 "$claude_bin" --version </dev/null 9>&-)"
if ! python3 -I - "$version" <<'PY'
import re
import sys
m = re.match(r"^(\d+)\.(\d+)\.(\d+)\b", sys.argv[1])
sys.exit(0 if m and tuple(map(int, m.groups())) >= (2, 1, 295) else 1)
PY
then
  echo "$(stamp) fire-failed reason=unsupported-claude-version need=2.1.295"
  rm -f "$cache/snapshot.json"
  exit 1
fi
# The prompt without its disabled blocks (see the header).
prompt="$(awk '/^<!-- DISABLED-IN-PUBLIC/ { skip = 1 } !skip { print } skip && /-->/ { skip = 0 }' "$prompt_file")"
export MARSHAL_SWEEP_ROOT="$wt" MARSHAL_SWEEP_GUARD="$here/sweep-guard.py"
(cd "$wt" && TZ="$zone" timeout -k 30 "$limit" "$claude_bin" -p "$prompt"$'\n\n'"$facts" \
  --model sonnet --settings "$settings" --setting-sources "$setting_sources" \
  --permission-mode default --strict-mcp-config --disable-slash-commands \
  --tools Read,Glob,Grep,Edit,Bash,SendMessage,ListAgents </dev/null 9>&-)
rc=$?
# A failed pass may not have handled the change: drop the snapshot so the next fire runs claude.
[ "$rc" -eq 0 ] || rm -f "$cache/snapshot.json"
# Publishing is checked on its own, whatever claude's exit code: an edit never committed or a
# commit never pushed (commit-state.sh drops the snapshot itself when its push fails).
if [ -n "$(cd "$wt" && git status --porcelain -- state 2>&1)" ] \
  || [ -n "$(cd "$wt" && git rev-list refs/remotes/github/main..HEAD 2>&1)" ]; then
  echo "$(stamp) publish-incomplete: the pass left unpublished work in $wt"
  rm -f "$cache/snapshot.json"
fi
echo "$(stamp) fire-end rc=$rc"
exit "$rc"
