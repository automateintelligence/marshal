#!/bin/sh
# Tests for scripts/marshal/suite-slot.sh (the shared test slots). Runs against a throwaway HOME, so
# the lock files are never the real ones. A stand-in `sleep` on PATH notes each poll of the slots, and
# the jobs run until the test releases them, so every check waits on what happened, not on timing.
# Needs bash and flock. Usage: sh test_suite_slot.sh   (exit 0 = all pass)

set -u

here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
slot="$here/marshal/suite-slot.sh"

work=$(mktemp -d "${TMPDIR:-/tmp}/slot-test.XXXXXX")
HOME="$work/home"; export HOME
mkdir -p "$HOME" "$work/bin"
unset SUITE_SLOTS SUITE_PRIORITY
started_pids=''

cleanup() {
    for j in "$work"/started.*; do
        [ -e "$j" ] && : > "$work/release.${j##*.}"
    done
    for p in $started_pids; do kill "$p" 2> /dev/null; done
    rm -rf "$work"
}
trap cleanup EXIT INT TERM

fails=0
pass() { echo "ok   $1"; }
fail() { echo "FAIL $1"; fails=$((fails + 1)); }
check() { if eval "$2"; then pass "$1"; else fail "$1"; fi; }

real_sleep=$(command -v sleep)

# Stand-in for the wait between polls: note the interval asked for, then wait a very short time.
cat > "$work/bin/sleep" << EOF
#!/bin/sh
[ -n "\${POLL_LOG:-}" ] && echo "\$1" >> "\$POLL_LOG"
exec "$real_sleep" 0.05
EOF

# A job: note that it started, then run until the test releases it (at most 60 seconds).
cat > "$work/job" << EOF
#!/bin/sh
echo "\$1" >> "$work/order"
: > "$work/started.\$1"
i=0
while [ ! -e "$work/release.\$1" ] && [ "\$i" -lt 1200 ]; do "$real_sleep" 0.05; i=\$((i + 1)); done
EOF
chmod +x "$work/bin/sleep" "$work/job"

# start NAME SLOTS [PRIORITY]: run the job NAME through suite-slot in the background.
start() {
    POLL_LOG="$work/polls.$1" SUITE_SLOTS=$2 SUITE_PRIORITY=${3:-0} PATH="$work/bin:$PATH" \
        "$slot" "$work/job" "$1" > "$work/out.$1" 2> "$work/err.$1" 8>&- &
    eval "pid_$1=\$!"
    started_pids="$started_pids $!"
}
# wait_for CONDITION: up to 30 seconds.
wait_for() {
    i=0
    while ! eval "$1"; do
        i=$((i + 1))
        [ "$i" -gt 600 ] && return 1
        "$real_sleep" 0.05
    done
}
started() { [ -e "$work/started.$1" ]; }
polled() { [ -s "$work/polls.$1" ]; }
in_line() { grep -q 'waiting in line' "$work/err.$1" 2> /dev/null; }
# finish NAME: release the job and return suite-slot's exit status (124 if it never started).
finish() {
    : > "$work/release.$1"
    wait_for "started $1" || return 124
    eval "wait \$pid_$1"
}
reset() { rm -f "$work"/started.* "$work"/release.* "$work"/polls.* "$work"/out.* "$work"/err.* "$work/order"; }

check "the script is executable" '[ -x "$slot" ]'

# 1. Usage and settings errors.
timeout 30 "$slot" > "$work/out" 2> "$work/err"; rc=$?
check "no command: exit 64 with the usage line" '[ "$rc" -eq 64 ] && grep -q "^usage:" "$work/err"'
for bad in 0 00 -1 two 1.5; do
    SUITE_SLOTS=$bad timeout 30 "$slot" touch "$work/ran" > "$work/out" 2> "$work/err"; rc=$?
    check "SUITE_SLOTS=$bad is refused and the command does not run" '[ "$rc" -eq 64 ] && [ ! -e "$work/ran" ]'
done

# 2. The command's arguments, output and exit status pass through; four slots by default.
timeout 30 "$slot" sh -c 'printf "%s|" "$@"; exit 7' _ "a b" c > "$work/out" 2> "$work/err"; rc=$?
check "exit status of the command is returned" '[ "$rc" -eq 7 ]'
check "arguments reach the command unchanged" '[ "$(cat "$work/out")" = "a b|c|" ]'
check "default is four slots" 'grep -qx "suite-slot: running in slot 1 of 4" "$work/err"'

# 3. One slot: the next job waits for it, and the one after waits in line without polling.
reset
start A 1
check "one slot: the first job starts" 'wait_for "started A"'
start B 1
check "one slot: the second job polls for the slot" 'wait_for "polled B"'
check "one slot: the second job has not started" '! started B'
start C 1
check "one slot: the third job waits in line" 'wait_for "in_line C"'
# Let the second job poll several more times, so a third job that did not queue would have polled too.
seen=$(wc -l < "$work/polls.B")
wait_for '[ "$(wc -l < "$work/polls.B")" -ge $((seen + 10)) ]'
check "one slot: a job behind in the line does not poll the slots" '! polled C && ! started C'
check "one slot: first job ends" 'finish A'
check "one slot: the second job gets the slot next" 'wait_for "started B" && ! started C'
check "one slot: second job ends" 'finish B'
check "one slot: third job ends" 'finish C'
check "one slot: jobs ran in arrival order" '[ "$(tr "\n" " " < "$work/order")" = "A B C " ]'
check "the wait between polls is 3 seconds" '[ "$(head -n 1 "$work/polls.B")" = 3 ]'

# 4. Two slots: two jobs run side by side, the third waits for one of them.
reset
start A 2
check "two slots: the first job starts" 'wait_for "started A"'
start B 2
check "two slots: the second job runs beside it" 'wait_for "started B"'
check "two slots: it took the second slot" 'grep -q "running in slot 2 of 2" "$work/err.B"'
start C 2
check "two slots: the third job waits" 'wait_for "polled C" && ! started C'
check "two slots: first job ends" 'finish A'
check "two slots: the third job takes the freed slot" 'wait_for "started C" && grep -q "running in slot 1 of 2" "$work/err.C"'
check "two slots: the others end" 'finish B && finish C'

# 5. SUITE_PRIORITY=1 skips the line. The test itself holds the head of the line here.
reset
exec 8>> "$HOME/.cache/marshal-suite-slot/queue.lock"
check "priority: the test can take the head of the line" 'flock -w 90 8'
start N 1
check "priority: a normal job waits while the line is held" 'wait_for "in_line N"'
start P 1 1
check "priority: a priority job runs although the line is held" 'wait_for "started P"'
check "priority: it says so" 'grep -q "priority, skipping the line" "$work/err.P"'
check "priority: the normal job is still waiting in line" '! polled N && ! started N'
start Q 1 1
check "priority: with no free slot, a priority job polls every second" 'wait_for "polled Q" && [ "$(head -n 1 "$work/polls.Q")" = 1 ] && ! started Q'
check "priority: first priority job ends" 'finish P'
check "priority: the waiting priority job gets the slot" 'wait_for "started Q" && finish Q'
flock -u 8
exec 8>&-
check "priority: the normal job runs once the line is free" 'wait_for "started N" && finish N'

# 6. A failed command frees its slot, even when it leaves a process behind.
SUITE_SLOTS=1 timeout 90 "$slot" sh -c '"$1" 60 > /dev/null 2>&1 & echo $! > "$2"; exit 3' _ "$real_sleep" "$work/left.pid" 2> "$work/err"; rc=$?
started_pids="$started_pids $(cat "$work/left.pid")"
check "a failing command returns its status" '[ "$rc" -eq 3 ]'
check "the process it left behind is still running" 'kill -0 "$(cat "$work/left.pid")" 2> /dev/null'
SUITE_SLOTS=1 timeout 20 "$slot" true 2> "$work/err"; rc=$?
check "the only slot is free again" '[ "$rc" -eq 0 ]'

echo
if [ "$fails" -eq 0 ]; then echo "all tests passed"; else echo "$fails test(s) failed"; exit 1; fi
