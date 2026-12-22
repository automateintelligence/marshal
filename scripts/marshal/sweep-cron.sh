#!/usr/bin/env bash
# Install, remove or show the crontab line that runs Marshal's sweep.
#
#   scripts/marshal/sweep-cron.sh install|uninstall|status
#
# The line is
#   13,28,43,58 * * * * <prefix><root>/scripts/marshal/sweep.sh # marshal-sweep <root>
# where <root> is the workspace repo's main checkout (the folder that holds the shared .git), the same from
# any worktree. The schedule is MARSHAL_SWEEP_SCHEDULE (the minute field; default 13,28,43,58: every
# 15 minutes). <prefix> is whatever this repo's existing line runs before the script (for example
# ". ~/.config/marshal/cron-login.env && export CLAUDE_CODE_OAUTH_TOKEN &&", which cron needs to log
# in: see README.md), so a re-install never drops it; a first install has none. install and uninstall share one marker and one fixed-string rule: a line belongs
# to this repo only when it ENDS with "# marshal-sweep <root>", so a sibling checkout's line or
# any other line is never touched. install replaces this repo's line (idempotent); uninstall
# removes it (with none present it changes nothing); status prints it and exits 0, or exits 1.
# No @reboot line: the sweep is stateless and the next fire picks up after a reboot.
# install refuses unless <root>/scripts/marshal/sweep.sh exists (merge to main first). If the
# current crontab cannot be read, nothing is written. install and uninstall hold a per-user flock
# (~/.cache/claude/marshal-sweep-cron.lock, waiting up to MARSHAL_CRON_LOCK_WAIT seconds, 30), and
# re-read the crontab right before writing: if another editor changed it since it was read, they
# write nothing and say so.
#
# Test setting: MARSHAL_CRONTAB (the crontab program).
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
crontab_cmd="${MARSHAL_CRONTAB:-crontab}"
fail() { echo "sweep-cron: $*" >&2; exit 1; }

root="$(dirname "$(git -C "$here" rev-parse --path-format=absolute --git-common-dir)")" \
  || fail "not inside a git checkout"
[[ "$root" =~ ^/[A-Za-z0-9_./-]+$ ]] || fail "the repo root '$root' has characters a crontab line cannot hold safely"
marker="# marshal-sweep $root"
script="$root/scripts/marshal/sweep.sh"
schedule="${MARSHAL_SWEEP_SCHEDULE:-13,28,43,58}"
[[ "$schedule" =~ ^[0-9,*/-]+$ ]] || fail "MARSHAL_SWEEP_SCHEDULE '$schedule' is not a crontab minute field"

current() { # the crontab, or empty when there is none; fail on any other error
  local out err rc=0
  err="$(mktemp)"
  out="$("$crontab_cmd" -l 2>"$err")" || rc=$?
  if [ "$rc" -ne 0 ]; then
    if grep -q "no crontab for" "$err"; then out=""; else
      cat "$err" >&2; rm -f "$err"; fail "could not read the crontab, so nothing was changed"
    fi
  fi
  rm -f "$err"
  printf '%s' "$out"
}
pick() { # keep|drop: the lines that end with the marker, or all the others
  if [ -z "$2" ]; then return 0; fi
  printf '%s\n' "$2" | awk -v m="$marker" -v want="$1" \
    '{ n = length($0); k = length(m); mine = (n >= k && substr($0, n - k + 1) == m)
       if ((want == "keep") == mine) print }'
}
write() { # old new: replace the crontab only when it changes, and only if nobody changed it since
  if [ "$2" = "$1" ]; then return 0; fi
  [ "$(current)" = "$1" ] || fail "the crontab changed while this ran (another editor?); nothing was written. Run it again"
  if [ -z "$2" ]; then printf '' | "$crontab_cmd" -; else printf '%s\n' "$2" | "$crontab_cmd" -; fi
}
prefix_of() { # the command text before the script in this repo's existing line (empty if none)
  local mine rest
  mine="$(pick keep "$1" | head -n 1)"
  [ -n "$mine" ] || return 0
  rest="$(printf '%s' "$mine" | sed -E 's/^([^[:space:]]+[[:space:]]+){5}//')"
  case "$rest" in *"$script"*) printf '%s' "${rest%%"$script"*}" ;; esac
}
lock() { # one install or uninstall at a time (per user, like the crontab itself)
  local path="$HOME/.cache/claude/marshal-sweep-cron.lock"
  mkdir -p "$(dirname "$path")"
  exec 7>"$path"
  flock -w "${MARSHAL_CRON_LOCK_WAIT:-30}" 7 || fail "another install or uninstall is running; nothing was changed"
}

case "${1:-}" in
  install)
    [ -x "$script" ] || fail "$script is not there (merge the sweep to main first); nothing was changed"
    lock
    old="$(current)"
    rest="$(pick drop "$old")"
    line="$schedule * * * * $(prefix_of "$old")$script $marker"
    write "$old" "${rest:+$rest$'\n'}$line"
    echo "sweep-cron: installed: $line"
    ;;
  uninstall)
    lock
    old="$(current)"
    write "$old" "$(pick drop "$old")"
    echo "sweep-cron: no marshal-sweep line for $root"
    ;;
  status)
    old="$(current)"
    found="$(pick keep "$old")"
    if [ -n "$found" ]; then printf '%s\n' "$found"; exit 0; fi
    echo "sweep-cron: not installed for $root"
    exit 1
    ;;
  *) fail "usage: sweep-cron.sh install|uninstall|status" ;;
esac
