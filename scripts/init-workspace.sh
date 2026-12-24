#!/bin/sh
# Create a new Marshal workspace: your own folder, and your own git repository, holding Marshal's
# rules (CLAUDE.md), docs/ and state/ templates. /marshal:init runs this.
#
# Usage: init-workspace.sh FOLDER [--with-usage] [--with-bus] [--with-test-slots] [--with-board] [--with-cost-board] [--with-sweep]
#   FOLDER         where the workspace goes (created if needed; a leading ~ is expanded)
#   --with-usage   also copy the budget recorder (scripts/usage/, without the Cost Board)
#   --with-bus     also copy the optional bus for several Marshals (scripts/bus/, docs/specs/, .claude/settings.json)
#   --with-test-slots  also copy the shared test slots (scripts/marshal/suite-slot.sh); installs nothing
#   --with-board   also copy the Decision Board (docs/decision-board.html, scripts/marshal/, its spec, the
#                  settings example config/marshal.example.json), add its section to state/checklist.md
#                  and make an empty state/questions/
#   --with-cost-board  also copy the Cost Board (usage and estimated cost per session per day), its spec,
#                  scripts/marshal/settings.py and config/marshal.example.json; config/marshal.json is made
#                  from the example only when it is missing
#   --with-sweep   also copy the cron sweep (its files in scripts/marshal/, scripts/sessions/, .gitattributes,
#                  config/marshal.example.json); prints the crontab line, never installs it
#
# What it does: copies the template files from this plugin (or checkout) into FOLDER, keeping
# existing files; --with-board, --with-cost-board and --with-sweep upgrade the known pre-board guard with
# backups, --with-sweep also upgrades the known pre-sweep scripts/marshal/settings.py with a backup,
# and --with-board adds .board/ to .gitignore. Runs git init when FOLDER is not a repository (no
# history, no remote); installs the privacy guard as .git/hooks/pre-push (scripts/install-git-hooks.sh).
# It never commits and never pushes. Run it again later with a flag to add an optional piece.
#
# Exit codes: 0 ok, 1 usage, 2 refused (FOLDER is inside this plugin, or is a repository whose remote
# is the public Marshal repo), 3 the privacy guard could not be installed.
set -eu

src_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)

folder=''
with_usage=0
with_bus=0
with_test_slots=0
with_board=0
with_cost_board=0
with_sweep=0
for arg in "$@"; do
    case "$arg" in
        --with-usage) with_usage=1 ;;
        --with-bus) with_bus=1 ;;
        --with-test-slots) with_test_slots=1 ;;
        --with-board) with_board=1 ;;
        --with-cost-board) with_cost_board=1 ;;
        --with-sweep) with_sweep=1 ;;
        -h|--help) sed -n '2,27p' "$0"; exit 0 ;;
        -*) echo "unknown argument: $arg" >&2; exit 1 ;;
        *) [ -z "$folder" ] || { echo "only one folder allowed" >&2; exit 1; }; folder=$arg ;;
    esac
done
[ -n "$folder" ] || { echo "usage: init-workspace.sh FOLDER [--with-usage] [--with-bus] [--with-test-slots] [--with-board] [--with-cost-board] [--with-sweep]" >&2; exit 1; }

case "$folder" in
    "~") folder=$HOME ;;
    "~/"*) folder="$HOME/${folder#"~/"}" ;;
esac

mkdir -p "$folder"
target=$(CDPATH= cd -- "$folder" && pwd -P)

case "$target/" in
    "$src_root"/*)
        echo "Refusing: $target is inside the Marshal plugin ($src_root). Pick a folder of your own, for example ~/marshal." >&2
        exit 2 ;;
esac

# An existing repository there must not point at the public Marshal repo.
if [ -e "$target/.git" ]; then
    git -C "$target" config --get-regexp '^remote\..*\.(push)?url$' 2>/dev/null | while read -r _key url; do
        if sh "$src_root/scripts/git-hooks/pre-push" --is-public-url "$url"; then
            echo "Refusing: $target is a git repository whose remote points at the PUBLIC Marshal repo ($url)." >&2
            echo "Your state/ would end up in a public repo. Use a new folder, or remove that remote first." >&2
            exit 1
        fi
    done || exit 2
fi

copy_file() {
    rel=$1
    if [ -e "$target/$rel" ]; then
        echo "kept   $rel (already there)"
        return 0
    fi
    mkdir -p "$target/$(dirname -- "$rel")"
    cp -p "$src_root/$rel" "$target/$rel"
    echo "copied $rel"
}

# copy_tree DIR [EXCLUDED ...]: every file under DIR, minus compiled Python and each excluded file or subfolder.
copy_tree() {
    dir=$1; shift
    (cd "$src_root" && find "$dir" -type f ! -name '*.pyc' ! -path '*/__pycache__/*' | LC_ALL=C sort) |
        while IFS= read -r rel; do
            skip=0
            for ex in "$@"; do
                case "$rel" in "$ex"|"$ex"/*) skip=1 ;; esac
            done
            [ "$skip" -eq 1 ] || copy_file "$rel"
        done
}

# The Decision Board's files, copied only with --with-board.
BOARD_PAGE=docs/decision-board.html
BOARD_SPEC=docs/specs/2026-12-09-decision-board.md
BOARD_CHECKLIST=scripts/marshal/checklist-board.md
BOARD_HEADING='## Decision Board'
# The Cost Board's files, copied only with --with-cost-board (they live beside the recorder's).
COST_BOARD_SCRIPT=scripts/usage/cost_board.py
COST_BOARD_TEST=scripts/usage/test_cost_board.py
COST_BOARD_FIXTURES=scripts/usage/fixtures/cost-board
COST_BOARD_SPEC=docs/specs/2026-12-09-cost-board.md

copy_file CLAUDE.md
copy_file GLOSSARY.md
copy_file .gitignore
copy_tree docs docs/specs "$BOARD_PAGE"
copy_tree state
# A board, Cost Board or cron sweep added to an older workspace needs the guard that protects its new settings file.
# Recognize the exact shipped pre-board version; a header alone would also match user edits.
legacy_guard=856f78a81e7b87408cdf2adcd7b5c32b049c3533
guard_source="$target/scripts/git-hooks/pre-push"
is_legacy_guard() {
    [ -f "$1" ] && [ "$(git hash-object --no-filters "$1")" = "$legacy_guard" ]
}
guard_backup_available() {
    if [ -e "$1.bak" ] && ! cmp -s "$1" "$1.bak"; then
        echo "Privacy guard NOT installed: preserve or move the existing backup $1.bak before upgrading." >&2
        exit 3
    fi
}
needs_settings_guard=0
if [ "$with_board" -eq 1 ] || [ "$with_cost_board" -eq 1 ] || [ "$with_sweep" -eq 1 ]; then needs_settings_guard=1; fi
if [ "$needs_settings_guard" -eq 1 ] && [ -e "$guard_source" ] &&
   ! cmp -s "$guard_source" "$src_root/scripts/git-hooks/pre-push"; then
    if ! is_legacy_guard "$guard_source"; then
        echo "Privacy guard NOT installed: $guard_source is customized or unknown; merge the current guard before adding the Decision Board, the Cost Board or the cron sweep." >&2
        exit 3
    fi
    guard_backup_available "$guard_source"
    cp -p "$guard_source" "$guard_source.bak"
    cp -p "$src_root/scripts/git-hooks/pre-push" "$guard_source"
    echo "updated scripts/git-hooks/pre-push (prior version saved as pre-push.bak)"
fi
copy_tree scripts/git-hooks
copy_file scripts/install-git-hooks.sh
copy_file scripts/install-worker-rules.sh
# The Cost Board lives in scripts/usage/ too, but has its own flag (it needs settings, not cron).
if [ "$with_usage" -eq 1 ]; then
    copy_tree scripts/usage "$COST_BOARD_SCRIPT" "$COST_BOARD_TEST" "$COST_BOARD_FIXTURES"
fi
if [ "$with_bus" -eq 1 ]; then
    copy_tree scripts/bus
    copy_tree docs/specs "$BOARD_SPEC" "$COST_BOARD_SPEC"
    copy_file .claude/settings.json
fi
if [ "$with_board" -eq 1 ]; then
    # Existing workspaces keep their .gitignore, including files with no final newline.
    if ! grep -qxF '.board/' "$target/.gitignore"; then
        printf '\n# Decision Board inbox and outbox contain private questions and answers.\n.board/\n' >> "$target/.gitignore"
    fi
    copy_file "$BOARD_PAGE"
    copy_file "$BOARD_SPEC"
    copy_file config/marshal.example.json
    for f in settings.py board_sync.py remind.py \
             test_settings.py test_board_sync.py test_decision_board_page.py test_remind.py; do
        copy_file "scripts/marshal/$f"
    done
    if [ -d "$target/state/questions" ]; then
        echo "kept   state/questions/ (already there)"
    else
        mkdir -p "$target/state/questions"
        echo "made   state/questions/ (empty: one file per question goes here)"
    fi
    # The checklist section, once: state/checklist.md is the owner's file by now, so it is appended to.
    if [ -f "$target/state/checklist.md" ] && grep -qxF "$BOARD_HEADING" "$target/state/checklist.md"; then
        echo "kept   state/checklist.md (it already has the Decision Board section)"
    else
        { printf '\n'; cat "$src_root/$BOARD_CHECKLIST"; } >> "$target/state/checklist.md"
        echo "added  the Decision Board section to state/checklist.md"
    fi
fi
if [ "$with_test_slots" -eq 1 ]; then copy_file scripts/marshal/suite-slot.sh; fi
made_settings=0
if [ "$with_cost_board" -eq 1 ]; then
    copy_file "$COST_BOARD_SCRIPT"
    copy_file "$COST_BOARD_TEST"
    copy_tree "$COST_BOARD_FIXTURES"
    copy_file scripts/marshal/settings.py
    copy_file config/marshal.example.json
    copy_file "$COST_BOARD_SPEC"
    if [ -e "$target/config/marshal.json" ]; then
        echo "kept   config/marshal.json (already there)"
        grep -q '"cost_board"' "$target/config/marshal.json" ||
            echo "NOTE   config/marshal.json has no cost_board section: add the one from $src_root/config/marshal.example.json"
    else
        cp "$src_root/config/marshal.example.json" "$target/config/marshal.json"
        made_settings=1
        echo "copied config/marshal.json (EXAMPLE values: set your name, time zone and projects)"
    fi
fi
if [ "$with_sweep" -eq 1 ]; then
    # A board or Cost Board workspace may hold the settings.py shipped before the sweep, which lacks the
    # commands sweep.sh calls. Replace that exact version; the current one does all it did.
    settings_py="$target/scripts/marshal/settings.py"
    presweep_settings=07bd5bab486b09b7b60b592a6016486e7dd3e878
    if [ -f "$settings_py" ] && ! cmp -s "$settings_py" "$src_root/scripts/marshal/settings.py"; then
        if [ "$(git hash-object --no-filters "$settings_py")" = "$presweep_settings" ] &&
           { [ ! -e "$settings_py.bak" ] || cmp -s "$settings_py" "$settings_py.bak"; }; then
            cp -p "$settings_py" "$settings_py.bak"
            cp -p "$src_root/scripts/marshal/settings.py" "$settings_py"
            echo "updated scripts/marshal/settings.py (prior version saved as settings.py.bak)"
        else
            echo "NOTE   scripts/marshal/settings.py differs from the plugin's: the sweep needs its get and cache commands, so merge $src_root/scripts/marshal/settings.py"
        fi
    fi
    for f in precheck.py sweep.sh sweep-cron.sh sweep-prompt.md sweep-settings.json sweep-guard.py commit-state.sh \
             pending-message.sh settings.py test_precheck.py test_sweep.py test_settings.py; do
        copy_file "scripts/marshal/$f"
    done
    copy_tree scripts/sessions
    copy_file .gitattributes
    copy_file config/marshal.example.json
fi

if [ ! -e "$target/.git" ]; then
    git init -q -b main "$target" 2> /dev/null || git init -q "$target"
    echo "git init: new repository in $target (no history, no remote)"
fi

guard_force=''
if [ "$needs_settings_guard" -eq 1 ]; then
    hooks_dir=$(git -C "$target" rev-parse --git-path hooks)
    case "$hooks_dir" in /*) ;; *) hooks_dir="$target/$hooks_dir" ;; esac
    if is_legacy_guard "$hooks_dir/pre-push"; then
        guard_backup_available "$hooks_dir/pre-push"
        guard_force=--force
    fi
fi
if ! (cd "$target" && sh scripts/install-git-hooks.sh ${guard_force:+"$guard_force"}); then
    echo "The workspace files are in place, but the privacy guard (pre-push hook) is NOT installed. Fix that before you add a remote." >&2
    exit 3
fi

cat <<MSG

Marshal workspace ready: $target
Next:
  1. Fill in the {{placeholders}}:  grep -rn '{{' CLAUDE.md state docs
  2. Put this folder in your OWN PRIVATE GitHub repo (see the README, "Install", step 5).
     Never fork the public Marshal repo for your workspace, and never push your state/ there.
MSG
step=3
if [ "$made_settings" -eq 1 ]; then
    cat <<MSG
  $step. Settings: config/marshal.json was made from config/marshal.example.json and holds EXAMPLE
     values. Set your name, time zone and projects, and check the Cost Board prices against the
     page named in its cost_board section.
MSG
    step=$((step + 1))
fi
if [ "$with_board" -eq 1 ] && [ "$made_settings" -eq 1 ]; then
    cat <<MSG
  $step. Decision Board: the Decision Board section of state/checklist.md says how Marshal
     publishes the board the first time.
MSG
    step=$((step + 1))
elif [ "$with_board" -eq 1 ] && [ ! -e "$target/config/marshal.json" ]; then
    cat <<MSG
  $step. Decision Board: copy config/marshal.example.json to config/marshal.json and fill it in
     (your name, time zone and projects). The Decision Board section of state/checklist.md says
     how Marshal publishes the board the first time.
MSG
    step=$((step + 1))
fi
if [ "$with_test_slots" -eq 1 ]; then
    cat <<MSG
  $step. Test slots: so every session on this machine can use them, run once:
     mkdir -p ~/.local/bin && ln -s "$target/scripts/marshal/suite-slot.sh" ~/.local/bin/suite-slot
MSG
    step=$((step + 1))
fi
if [ "$with_sweep" -eq 1 ]; then
    if [ "$made_settings" -eq 1 ] || { [ "$with_board" -eq 1 ] && [ ! -e "$target/config/marshal.json" ]; }; then
        sweep_settings='fill in config/marshal.json (step 3)'
    elif [ -e "$target/config/marshal.json" ]; then
        sweep_settings='check that config/marshal.json is filled in'
    else
        sweep_settings='copy config/marshal.example.json to config/marshal.json and fill it in'
    fi
    cat <<MSG
  $step. Cron sweep: copied but NOT installed. Before installing it: $sweep_settings
     (your name, time zone and projects), name the remote "github", and give cron a login
     (the plugin's README.md, "Cron sweep"). Install it with:   scripts/marshal/sweep-cron.sh install
     which adds this crontab line (remove it with: scripts/marshal/sweep-cron.sh uninstall):
       13,28,43,58 * * * * $target/scripts/marshal/sweep.sh # marshal-sweep $target
MSG
fi
