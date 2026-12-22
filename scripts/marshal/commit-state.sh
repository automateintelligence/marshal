#!/usr/bin/env bash
# Commit and push named state/ files for the headless sweep. Its only way to write to git.
#
#   scripts/marshal/commit-state.sh -m "<subject>" [-m "<body>"] state/<file> [state/<file> ...]
#
# Commits exactly the files named, each one an existing regular file directly under the repo's
# state/ folder (no "..", no symbolic links, nothing outside state/), and nothing else, even when
# other files are modified. Runs only in a checkout on main or in the sweep's own worktree
# (~/.cache/claude/marshal-sweep/<repo-id>/wt), never on another branch or in any other detached
# checkout. The sweep's worktree is proved, never inferred from a detached HEAD: sweep.sh writes
# the file marshal-sweep-worktree, holding the worktree's own path, into that worktree's private
# git folder when it makes it, and only a detached linked worktree whose marker names its own path
# counts. There the only file it publishes is state/loop-log.md (the live Marshal is the single
# writer of every other state file). Then pushes HEAD to github main; when the push is refused it runs git pull --rebase
# and tries again, at most COMMIT_STATE_TRIES times (default 3). The append-only state/loop-log.md
# rebases with git's union merge (.gitattributes), so two writers' new lines both land. Network git
# commands get COMMIT_STATE_TIMEOUT seconds each (default 60) and never prompt. With nothing new
# to commit it still pushes earlier local commits. Exit 0 only when the push succeeded (github
# main has every local commit), else 1 with one line on stderr. When it fails on main, the commit
# stays local for the next try. When it fails in the sweep's worktree (and only there), the
# worktree is reset to github/main and cleaned, so no stranded commit reaches a later fire, and
# the precheck snapshot (MARSHAL_SWEEP_CACHE/snapshot.json) is deleted, so the next fire runs the
# full sweep; the caller makes the change again (sweep.sh keeps its pending lines until a push
# succeeds).
# The lock (file descriptor 8) is closed for every command it runs, so no git hook, credential
# helper or other child that outlives this script can keep holding it and block later commits.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
tries="${COMMIT_STATE_TRIES:-3}"
limit="${COMMIT_STATE_TIMEOUT:-60}"
export GIT_TERMINAL_PROMPT=0
sweep_wt=no # yes only once is_sweep_worktree proved it
fail() { echo "commit-state: $*" >&2; exit 1; }
give_up() { # fail; in the sweep's own worktree, first drop every local commit and edit
  git rebase --abort 2>/dev/null 8>&- || true
  if [ "$sweep_wt" = yes ]; then
    # Publishing failed: the next fire must run the full sweep, whatever claude's exit code.
    cache="$(MARSHAL_ROOT="$repo" python3 -I "$here/settings.py" cache 8>&-)"
    rm -f "$cache/snapshot.json"
    git reset -q --hard refs/remotes/github/main 8>&- && git clean -fdq 8>&-
    fail "$1; the sweep worktree was reset to github/main, so make the change again on a later fire"
  fi
  fail "$1; the commit stays local for the next try"
}

# The sweep's own worktree, proved positively (see the header): a linked worktree (its git
# folder is not the shared one) whose marker file names this very checkout.
is_sweep_worktree() {
  local gitdir top marker
  gitdir="$(git rev-parse --absolute-git-dir)" || return 1
  [ "$gitdir" != "$common" ] || return 1
  top="$(cd "$(git rev-parse --show-toplevel)" && pwd -P)" || return 1
  [ "$top" = "$(pwd -P)" ] || return 1
  marker="$gitdir/marshal-sweep-worktree"
  [ -f "$marker" ] && [ ! -L "$marker" ] || return 1
  [ "$(cat "$marker")" = "$top" ]
}

# Network git commands, as in scripts/usage/usage-push.sh: bounded in time, the lock closed for
# git. timeout puts git in a process group of its own (its id is timeout's pid) but returns as
# soon as git itself exits, so after a failure whatever is left of that group (a credential
# helper, ssh, a hook) gets SIGTERM, 2 seconds, then SIGKILL.
net_git() {
  local pid rc=0
  timeout -k 5 "$limit" git "$@" 8>&- &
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

msgs=() files=()
while [ $# -gt 0 ]; do
  case "$1" in
    -m) [ $# -ge 2 ] || fail "-m needs a message"; msgs+=(-m "$2"); shift 2 ;;
    -*) fail "unknown option $1" ;;
    *) files+=("$1"); shift ;;
  esac
done
[ "${#msgs[@]}" -gt 0 ] || fail "a commit message (-m) is required"
[ "${#files[@]}" -gt 0 ] || fail "name the state/ files to commit"

cd "$repo"
# Git's index lock protects individual commands, not this add/commit/rebase/push transaction.
# Serialize helpers across all worktrees; this lock is separate from sweep.sh's outer lock.
common="$(git rev-parse --path-format=absolute --git-common-dir)"
exec 8>"$common/marshal-commit-state.lock"
flock -w "${COMMIT_STATE_LOCK_WAIT:-300}" 8 || fail "another state commit is still running"
branch="$(git rev-parse --abbrev-ref HEAD 8>&-)"
[ "$branch" = main ] || [ "$branch" = HEAD ] \
  || fail "this checkout is on branch $branch, not main or a detached HEAD; nothing was committed"
if [ "$branch" = HEAD ]; then
  is_sweep_worktree 8>&- \
    || fail "this checkout is on a detached HEAD but is not the sweep's own worktree; nothing was committed"
  sweep_wt=yes
fi
for f in "${files[@]}"; do
  [[ "$f" =~ ^state/[A-Za-z0-9._-]+$ ]] && [[ "$f" != *..* ]] \
    || fail "$f is not a file directly under state/; nothing was committed"
  [ -f "$f" ] && [ ! -L "$f" ] || fail "$f is not a regular file; nothing was committed"
  # Single writer: the sweep appends to the loop log only; the live Marshal writes everything else.
  [ "$branch" = main ] || [ "$f" = state/loop-log.md ] \
    || fail "the sweep worktree may publish only state/loop-log.md, not $f; message Marshal instead"
done

git add -- "${files[@]}" 8>&-
if git diff --cached --quiet -- "${files[@]}" 8>&-; then
  # Nothing new, but an earlier commit may still be waiting: push it, never report success unpushed.
  echo "commit-state: nothing new to commit; pushing any earlier local commits"
else
  git commit -q "${msgs[@]}" -- "${files[@]}" 8>&-
fi

for ((i = 1; i <= tries; i++)); do
  if net_git push -q github HEAD:main; then
    echo "commit-state: pushed $(git rev-parse --short HEAD 8>&-) (attempt $i)"
    exit 0
  fi
  [ "$i" -lt "$tries" ] || break
  if ! net_git pull -q --rebase --autostash github main; then
    give_up "git pull --rebase failed"
  fi
done
give_up "the push was refused $tries times"
