#!/usr/bin/env bash
# Messages for the live Marshal session that the headless sweep could not deliver yet.
#
#   scripts/marshal/pending-message.sh save "<message>"   keep it; prints its name
#   scripts/marshal/pending-message.sh list               every waiting message: "=== <name>", then its text
#   scripts/marshal/pending-message.sh done <name>        delete it, only after delivery is confirmed
#
# Messages are files <cache>/pending-messages/<UTC time>-<6 random>.md, where cache is
# MARSHAL_SWEEP_CACHE (default ~/.cache/claude/marshal-sweep/<repo-id>). save also deletes
# <cache>/snapshot.json, so the next fire runs the full sweep; sweep.sh starts claude on every fire
# while a message waits and tells it to deliver the waiting ones first. done takes only a name of
# the form save makes, inside that folder, so it can delete nothing else.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cache="$(python3 -I "$here/settings.py" cache)"
box="$cache/pending-messages"
fail() { echo "pending-message: $*" >&2; exit 1; }

case "${1:-}" in
  save)
    [ $# -eq 2 ] && [ -n "$2" ] || fail 'usage: save "<message>" (one non-empty argument)'
    mkdir -p "$box"
    f="$(mktemp --suffix=.md "$box/$(date -u +%Y%m%dT%H%M%SZ)-XXXXXX")"
    printf '%s\n' "$2" >"$f"
    rm -f "$cache/snapshot.json"
    basename "$f"
    ;;
  list)
    [ $# -eq 1 ] || fail "usage: list"
    for f in "$box"/*.md; do
      [ -f "$f" ] || continue
      echo "=== $(basename "$f")"
      cat "$f"
    done
    ;;
  done)
    [ $# -eq 2 ] || fail "usage: done <name>"
    [[ "$2" =~ ^[0-9]{8}T[0-9]{6}Z-[A-Za-z0-9]{6}\.md$ ]] || fail "not a pending message name: $2"
    [ -f "$box/$2" ] || fail "no pending message $2"
    rm -f -- "$box/$2"
    ;;
  *) fail "usage: pending-message.sh save \"<message>\" | list | done <name>" ;;
esac
