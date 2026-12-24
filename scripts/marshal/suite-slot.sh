#!/usr/bin/env bash
# Test slots: run a full test suite in one of N shared slots, waiting for a free one, so that several
# sessions on one machine do not all run their full suites at once.
#
# Usage: suite-slot.sh <command> [args...]
# Install for every session (once, by hand), then call it as ~/.local/bin/suite-slot:
#   mkdir -p ~/.local/bin && ln -s <workspace>/scripts/marshal/suite-slot.sh ~/.local/bin/suite-slot
#
# Slots: SUITE_SLOTS (default 4; set it to what your machine can carry, the same for every session).
# Lock files, shared by all sessions of one user: ~/.cache/marshal-suite-slot/.
# Queue: waiters line up on queue.lock, so only the head of the line polls the slots and jobs start
# roughly in arrival order. SUITE_PRIORITY=1 skips the line; use it only for a merge gate that other
# sessions are waiting on, with the orchestrator's agreement.
# The command runs while holding the slot; the slot frees when the command exits. Do not nest it: a
# job that calls suite-slot again takes a second slot, and waits for ever when there is only one.
#
# Needs bash 4.1 or newer and flock (util-linux). Exit status: the command's own; 64 for bad usage,
# 69 when flock is missing.
set -euo pipefail
[ $# -ge 1 ] || { echo "usage: suite-slot.sh <command> [args...]" >&2; exit 64; }
slots="${SUITE_SLOTS:-4}"
# A number below 1, or not a number, would leave no slot to try and wait for ever.
[[ "$slots" =~ ^[1-9][0-9]*$ ]] || { echo "suite-slot: SUITE_SLOTS must be 1 or more, not \"$slots\"" >&2; exit 64; }
command -v flock >/dev/null || { echo "suite-slot: flock is not installed (util-linux)" >&2; exit 69; }
dir="$HOME/.cache/marshal-suite-slot"
mkdir -p "$dir"
qfd=""
if [ "${SUITE_PRIORITY:-0}" != "1" ]; then
  exec {qfd}>>"$dir/queue.lock"
  echo "suite-slot: waiting in line" >&2
  flock "$qfd"
  poll=3
else
  echo "suite-slot: priority, skipping the line" >&2
  poll=1
fi
while :; do
  for n in $(seq 1 "$slots"); do
    exec {fd}>>"$dir/slot-$n.lock"
    if flock -n "$fd"; then
      # Leave the line so the next waiter can start polling; the command must not hold the queue lock.
      if [ -n "$qfd" ]; then flock -u "$qfd"; exec {qfd}>&-; fi
      echo "suite-slot: running in slot $n of $slots" >&2
      set +e
      "$@"
      rc=$?
      set -e
      flock -u "$fd"
      exit "$rc"
    fi
    exec {fd}>&-
  done
  sleep "$poll"
done
