#!/bin/sh
# Tests for scripts/init-workspace.sh (what /marshal:init runs). Throwaway HOME and folders, no network.
# Usage: sh test_init_workspace.sh   (exit 0 = all pass)

set -u

here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
root=$(CDPATH= cd -- "$here/.." && pwd)
init="$here/init-workspace.sh"

work=$(mktemp -d "${TMPDIR:-/tmp}/init-test.XXXXXX")
trap 'rm -rf "$work"' EXIT INT TERM
HOME="$work/home"; export HOME
mkdir -p "$HOME"
GIT_CONFIG_GLOBAL=/dev/null; export GIT_CONFIG_GLOBAL
GIT_CONFIG_SYSTEM=/dev/null; export GIT_CONFIG_SYSTEM
GIT_AUTHOR_NAME=t; GIT_AUTHOR_EMAIL=t@example.com; GIT_COMMITTER_NAME=t; GIT_COMMITTER_EMAIL=t@example.com
export GIT_AUTHOR_NAME GIT_AUTHOR_EMAIL GIT_COMMITTER_NAME GIT_COMMITTER_EMAIL

fails=0
pass() { echo "ok   $1"; }
fail() { echo "FAIL $1"; fails=$((fails + 1)); }
check() { if eval "$2"; then pass "$1"; else fail "$1"; fi; }

# 1. A new workspace, with ~ expanded.
sh "$init" '~/ws' > "$work/out" 2>&1; rc=$?
ws="$HOME/ws"
check "init exits 0" '[ "$rc" -eq 0 ]'
for f in CLAUDE.md GLOSSARY.md .gitignore docs/RESUME.md docs/decision-format.md docs/naming.md docs/worker-rules.md \
         state/sessions.md state/priorities.md state/checklist.md state/watch.md \
         scripts/git-hooks/pre-push scripts/git-hooks/state-templates.manifest scripts/install-git-hooks.sh scripts/install-worker-rules.sh; do
    check "copied $f" '[ -f "$ws/$f" ]'
done
check "state/ is byte-for-byte the shipped templates" 'diff -r "$root/state" "$ws/state" > /dev/null'
check "CLAUDE.md still has its {{placeholders}} for the owner to fill" 'grep -q "{{OWNER}}" "$ws/CLAUDE.md"'
for f in README.md ROADMAP.md LICENSE .claude-plugin hooks commands .github .claude scripts/usage scripts/bus docs/specs \
         scripts/marshal/suite-slot.sh scripts/init-workspace.sh scripts/test_git_guard.sh \
         docs/decision-board.html scripts/marshal config state/questions; do
    check "not copied: $f" '[ ! -e "$ws/$f" ]'
done

# 2. A fresh repository: no commits, no remote, nothing pointing at the public repo.
check "is a git repository" '[ -d "$ws/.git" ]'
check "no commits" '! git -C "$ws" rev-parse -q --verify HEAD > /dev/null'
check "no remote" '[ -z "$(git -C "$ws" remote)" ]'
check "git config does not mention the public repo" '! grep -qi "automateintelligence" "$ws/.git/config"'
check "branch is main" '[ "$(git -C "$ws" symbolic-ref --short HEAD)" = main ]'

# 3. The privacy guard is installed and works in the new workspace.
check "pre-push hook installed and executable" '[ -x "$ws/.git/hooks/pre-push" ] && cmp -s "$ws/.git/hooks/pre-push" "$ws/scripts/git-hooks/pre-push"'
mkdir -p "$ws/github.com/automateintelligence"
git init -q --bare "$ws/github.com/automateintelligence/marshal.git"
( cd "$ws" && git remote add public github.com/automateintelligence/marshal.git && git add CLAUDE.md state && git commit -q -m "workspace" && git push -q public main ) > "$work/out" 2>&1; rc=$?
check "a push to the public Marshal address from the new workspace is refused" '[ "$rc" -ne 0 ] && grep -q "PUSH REFUSED" "$work/out"'
rm -rf "$ws/github.com"
git -C "$ws" remote remove public

# 4. Running again never overwrites the owner's edits.
printf 'MY OWN EDIT\n' > "$ws/state/priorities.md"
sh "$init" "$ws" > "$work/out" 2>&1; rc=$?
check "second run exits 0" '[ "$rc" -eq 0 ]'
check "second run keeps the edited file" '[ "$(cat "$ws/state/priorities.md")" = "MY OWN EDIT" ]'
check "second run says it kept it" 'grep -q "kept   state/priorities.md" "$work/out"'
check "second run keeps the repository and its commit" 'git -C "$ws" rev-parse -q --verify HEAD > /dev/null'

# 5. Optional pieces only when asked.
sh "$init" "$work/ws-usage" --with-usage > "$work/out" 2>&1; rc=$?
check "--with-usage exits 0" '[ "$rc" -eq 0 ]'
check "--with-usage copies the recorder" '[ -f "$work/ws-usage/scripts/usage/statusline-sensor.sh" ] && [ -f "$work/ws-usage/scripts/usage/test_usage_recorder.py" ]'
check "--with-usage copies the time-limit helper and its tests" '[ -f "$work/ws-usage/scripts/usage/net_run.py" ] && [ -f "$work/ws-usage/scripts/usage/test_net_run.py" ]'
check "--with-usage does not copy the bus" '[ ! -e "$work/ws-usage/scripts/bus" ]'
check "--with-usage copies no compiled Python" '[ -z "$(find "$work/ws-usage" -name "*.pyc" -o -name __pycache__)" ]'
sh "$init" "$work/ws-bus" --with-bus > "$work/out" 2>&1; rc=$?
check "--with-bus exits 0" '[ "$rc" -eq 0 ]'
check "--with-bus copies the bus, its design and its hook settings" '[ -f "$work/ws-bus/scripts/bus/bus.py" ] && [ -f "$work/ws-bus/docs/specs/2026-10-26-marshal-bus.md" ] && [ -f "$work/ws-bus/.claude/settings.json" ]'
check "--with-bus does not copy the recorder" '[ ! -e "$work/ws-bus/scripts/usage" ]'
check "--with-bus does not copy the Decision Board or its spec" '[ ! -e "$work/ws-bus/docs/decision-board.html" ] && [ ! -e "$work/ws-bus/docs/specs/2026-12-09-decision-board.md" ] && [ ! -e "$work/ws-bus/scripts/marshal" ]'
sh "$init" "$work/ws-bus" --with-usage > "$work/out" 2>&1
check "adding a flag later keeps the earlier pieces and adds the new one" '[ -f "$work/ws-bus/scripts/bus/bus.py" ] && [ -f "$work/ws-bus/scripts/usage/statusline-sensor.sh" ]'

# 5b. The Decision Board, only when asked.
check "without --with-board the checklist has no Decision Board section" '! grep -q "^## Decision Board" "$ws/state/checklist.md"'
wb="$work/ws-board"
sh "$init" "$wb" --with-board > "$work/out" 2>&1; rc=$?
check "--with-board exits 0" '[ "$rc" -eq 0 ]'
for f in docs/decision-board.html docs/specs/2026-12-09-decision-board.md config/marshal.example.json \
         scripts/marshal/settings.py scripts/marshal/board_sync.py scripts/marshal/remind.py \
         scripts/marshal/test_settings.py scripts/marshal/test_board_sync.py scripts/marshal/test_decision_board_page.py \
         scripts/marshal/test_remind.py; do
    check "--with-board copied $f" 'cmp -s "$root/$f" "$wb/$f"'
done
check "--with-board makes an empty state/questions/" '[ -d "$wb/state/questions" ] && [ -z "$(ls -A "$wb/state/questions")" ]'
check "--with-board does not write config/marshal.json (the owner fills it in)" '[ ! -e "$wb/config/marshal.json" ]'
check "--with-board says to fill in config/marshal.json" 'grep -q "config/marshal.json" "$work/out"'
check "--with-board does not copy the checklist snippet itself" '[ ! -e "$wb/scripts/marshal/checklist-board.md" ]'
check "--with-board does not copy the bus or the recorder" '[ ! -e "$wb/scripts/bus" ] && [ ! -e "$wb/scripts/usage" ] && [ ! -e "$wb/docs/specs/2026-10-26-marshal-bus.md" ]'
check "--with-board adds the Decision Board section to the end of state/checklist.md" '[ "$(grep -c "^## Decision Board$" "$wb/state/checklist.md")" -eq 1 ] && tail -n "$(wc -l < "$root/scripts/marshal/checklist-board.md")" "$wb/state/checklist.md" | cmp -s - "$root/scripts/marshal/checklist-board.md"'
check "the rest of state/checklist.md is the template" 'head -n "$(wc -l < "$root/state/checklist.md")" "$wb/state/checklist.md" | cmp -s - "$root/state/checklist.md"'
printf '{"note": "the owner'"'"'s question"}\n' > "$wb/state/questions/AT-Main-Q1.json"
cp "$wb/config/marshal.example.json" "$wb/config/marshal.json"
sh "$init" "$wb" --with-board > "$work/out" 2>&1; rc=$?
check "--with-board again exits 0" '[ "$rc" -eq 0 ]'
check "--with-board again adds the checklist section only once" '[ "$(grep -c "^## Decision Board$" "$wb/state/checklist.md")" -eq 1 ] && grep -q "already has the Decision Board section" "$work/out"'
check "--with-board again keeps the question files and the settings" '[ -f "$wb/state/questions/AT-Main-Q1.json" ] && grep -q "kept   state/questions/" "$work/out" && grep -q "kept   config/marshal.example.json" "$work/out"'
sh "$init" "$work/ws-usage" --with-board > "$work/out" 2>&1
check "adding --with-board later keeps the recorder" '[ -f "$work/ws-usage/scripts/usage/statusline-sensor.sh" ] && [ -f "$work/ws-usage/scripts/marshal/board_sync.py" ]'
rm -f "$wb/config/marshal.json"
( cd "$wb" && python3 -I scripts/marshal/test_board_sync.py && python3 -I scripts/marshal/test_settings.py ) > "$work/out" 2>&1; rc=$?
check "the copied board and settings tests pass inside the new workspace" '[ "$rc" -eq 0 ]'
( cd "$wb" && python3 -I scripts/marshal/board_sync.py validate ) > "$work/out" 2>&1; rc=$?
check "without config/marshal.json the sync stops and names the file (exit 2)" '[ "$rc" -eq 2 ] && grep -q "config/marshal.json" "$work/out"'

# 5c. Adding the board to a pre-board workspace upgrades its privacy boundary.
# Pinned shipped pre-board guard (blob 856f78a81e7b87408cdf2adcd7b5c32b049c3533):
# keep the fixture independent of git history, which plugin archives do not contain.
cat > "$work/legacy-pre-push" <<'LEGACY_GUARD'
#!/bin/sh
# Marshal privacy guard: a git pre-push hook for a Marshal workspace.
#
# Your workspace's state/ holds notes about your work. It must live in your own PRIVATE repo.
# This hook refuses a push when:
#   1. the remote is the public Marshal repo (github.com/automateintelligence/marshal, with or
#      without .git, https or ssh, any letter case), or
#   2. GitHub reports the remote repo as PUBLIC and state/ differs from the shipped templates
#      (checked on every commit being pushed that touches state/, and on the tip).
#      The templates are listed in scripts/git-hooks/state-templates.manifest (git blob ids).
#      Without the manifest, any state/ file counts as different (fails closed).
#
# The visibility check needs the GitHub CLI (gh). If gh is missing, or it cannot answer (not logged
# in, no network), only check 1 applies and the hook prints a warning. Remotes that are not on
# github.com (a local path, another host) are not checked against GitHub.
#
# Installed by scripts/install-git-hooks.sh into .git/hooks/pre-push. Git calls it as
#   pre-push <remote-name> <remote-url>   with lines "<local ref> <local sha> <remote ref> <remote sha>" on stdin.
# Also usable as:  pre-push --is-public-url URL   (exit 0 if URL is the public Marshal repo, else 1).
# MARSHAL_GH names the gh command (default: gh); tests use it.
# Exit codes: 0 push allowed, 1 push refused.

set -u

PUBLIC_REPO='github.com/automateintelligence/marshal'
MANIFEST_REL='scripts/git-hooks/state-templates.manifest'

# host/owner/repo in lower case: no scheme, user info, port, "www.", trailing slash or ".git".
normalize_url() {
    printf '%s' "$1" | LC_ALL=C tr 'A-Z' 'a-z' | sed -E \
        -e 's#^[a-z][a-z0-9+.-]*://##' \
        -e 's#^[^/@]*@##' \
        -e 's#^([^/:]+):[0-9]+/#\1/#' \
        -e 's#^([^/:]+):#\1/#' \
        -e 's#^www\.##' \
        -e 's#/+$##' -e 's#\.git$##' -e 's#/+$##'
}

is_public_marshal() {
    [ "$(normalize_url "$1")" = "$PUBLIC_REPO" ]
}

if [ "${1:-}" = "--is-public-url" ]; then
    is_public_marshal "${2:-}"
    exit $?
fi

remote_name=${1:-}
url=${2:-}

if is_public_marshal "$url"; then
    {
        echo "PUSH REFUSED (Marshal privacy guard)."
        echo "The remote '$remote_name' is the PUBLIC Marshal repo ($PUBLIC_REPO)."
        echo "Your Marshal state/ holds notes about your work and must never go there."
        echo "Push to your own PRIVATE repo instead. To make one from this folder:"
        echo "  gh repo create <you>/my-marshal --private --source . --remote github --push"
    } >&2
    exit 1
fi

norm=$(normalize_url "$url")
case "$norm" in
    github.com/*) ;;
    *) exit 0 ;;                       # not on github.com: nothing to ask GitHub
esac
owner_repo=${norm#github.com/}
case "$owner_repo" in
    */*/*|*/|/*|'') exit 0 ;;          # not a plain owner/repo address
esac

gh_bin=${MARSHAL_GH:-gh}
if ! command -v "$gh_bin" > /dev/null 2>&1; then
    echo "marshal pre-push: WARNING: the GitHub CLI (gh) is not installed, so I cannot check whether $norm is public." >&2
    echo "marshal pre-push: Only the public Marshal repo is blocked. Make sure $norm is PRIVATE." >&2
    exit 0
fi

if command -v timeout > /dev/null 2>&1; then
    visibility=$(timeout 20 "$gh_bin" repo view "github.com/$owner_repo" --json visibility --jq .visibility 2>/dev/null)
else
    visibility=$("$gh_bin" repo view "github.com/$owner_repo" --json visibility --jq .visibility 2>/dev/null)
fi
case "$visibility" in
    PUBLIC) ;;
    PRIVATE|INTERNAL) exit 0 ;;
    *)
        echo "marshal pre-push: WARNING: gh could not tell me whether $norm is public (not logged in, or no network)." >&2
        echo "marshal pre-push: Only the public Marshal repo is blocked. Make sure $norm is PRIVATE." >&2
        exit 0
        ;;
esac

# The remote is public. Allow the push only when state/ is still exactly the shipped templates.
top=$(git rev-parse --show-toplevel 2>/dev/null) || top=.
expected=''
if [ -r "$top/$MANIFEST_REL" ]; then
    expected=$(LC_ALL=C sort "$top/$MANIFEST_REL")
fi

differs=0
while read -r local_ref local_sha remote_ref remote_sha; do
    case "$local_sha" in *[!0]*) ;; *) continue ;; esac     # all zeros: a branch deletion
    range=$local_sha
    case "$remote_sha" in
        *[!0]*) git cat-file -e "$remote_sha^{commit}" 2>/dev/null && range="$remote_sha..$local_sha" ;;
    esac
    commits="$local_sha $(git rev-list --full-history "$range" -- state/ 2>/dev/null)"
    for c in $commits; do
        listing=$(git ls-tree -r "$c" -- state/ 2>/dev/null \
            | awk -F'\t' '{ split($1, a, " "); print a[3] "  " $2 }' | LC_ALL=C sort)
        [ -n "$listing" ] || continue                       # no state/ files in this commit
        if [ "$listing" != "$expected" ]; then
            differs=1
            break 2
        fi
    done
done

if [ "$differs" -eq 1 ]; then
    {
        echo "PUSH REFUSED (Marshal privacy guard)."
        echo "$norm is a PUBLIC repo on GitHub, and state/ here has been filled in"
        echo "(it differs from the shipped templates). state/ holds notes about your work."
        echo "Make that repo private on GitHub, or push to a different PRIVATE repo."
    } >&2
    exit 1
fi
exit 0
LEGACY_GUARD
upgrade="$work/upgrade"
sh "$init" "$upgrade" > "$work/out" 2>&1
cp "$work/legacy-pre-push" "$upgrade/scripts/git-hooks/pre-push"
cp "$work/legacy-pre-push" "$upgrade/.git/hooks/pre-push"
printf '__pycache__/\n*.pyc\ncustom-cache/' > "$upgrade/.gitignore"
( cd "$upgrade" && git add .gitignore state scripts/git-hooks && git commit -q -m "pre-board workspace" )
upgrade_base=$(git -C "$upgrade" rev-parse HEAD)
sh "$init" "$upgrade" --with-board > "$work/out" 2>&1; rc=$?
check "board upgrade succeeds for the shipped pre-board guard" '[ "$rc" -eq 0 ]'
check "board upgrade updates the guard source and installed hook" 'cmp -s "$upgrade/scripts/git-hooks/pre-push" "$root/scripts/git-hooks/pre-push" && cmp -s "$upgrade/.git/hooks/pre-push" "$root/scripts/git-hooks/pre-push"'
check "board upgrade saves the prior guard source and hook" 'cmp -s "$work/legacy-pre-push" "$upgrade/scripts/git-hooks/pre-push.bak" && cmp -s "$work/legacy-pre-push" "$upgrade/.git/hooks/pre-push.bak"'
check "board upgrade preserves existing ignore entries" 'grep -qxF "custom-cache/" "$upgrade/.gitignore"'
check "board upgrade ignores private inbox and outbox files" 'git -C "$upgrade" check-ignore -q .board/in/answers.jsonl && git -C "$upgrade" check-ignore -q .board/out/questions.json'
cp "$upgrade/config/marshal.example.json" "$upgrade/config/marshal.json"
( cd "$upgrade" && git add config/marshal.json && git commit -q -m "private board settings only" )
upgrade_head=$(git -C "$upgrade" rev-parse HEAD)
printf '#!/bin/sh\necho PUBLIC\n' > "$work/public-gh"
chmod +x "$work/public-gh"
( cd "$upgrade" && printf 'refs/heads/main %s refs/heads/main %s\n' "$upgrade_head" "$upgrade_base" | MARSHAL_GH="$work/public-gh" sh .git/hooks/pre-push origin https://github.com/example/public-workspace.git ) > "$work/out" 2>&1; rc=$?
check "upgraded hook refuses a config-only public push" '[ "$rc" -eq 1 ] && grep -q "config/marshal.json" "$work/out"'
sh "$init" "$upgrade" --with-board > "$work/out" 2>&1; rc=$?
check "board upgrade is repeatable and does not duplicate its ignore entry" '[ "$rc" -eq 0 ] && [ "$(grep -xcF ".board/" "$upgrade/.gitignore")" -eq 1 ]'
printf '\n# owner customization\n' >> "$upgrade/scripts/git-hooks/pre-push"
cp "$upgrade/scripts/git-hooks/pre-push" "$work/custom-guard"
sh "$init" "$upgrade" --with-board > "$work/out" 2>&1; rc=$?
check "board upgrade refuses a custom guard source without overwriting it" '[ "$rc" -eq 3 ] && cmp -s "$work/custom-guard" "$upgrade/scripts/git-hooks/pre-push"'
cp "$work/legacy-pre-push" "$upgrade/scripts/git-hooks/pre-push"
printf 'owner backup\n' > "$upgrade/scripts/git-hooks/pre-push.bak"
sh "$init" "$upgrade" --with-board > "$work/out" 2>&1; rc=$?
check "board upgrade preserves a conflicting source backup" '[ "$rc" -eq 3 ] && cmp -s "$work/legacy-pre-push" "$upgrade/scripts/git-hooks/pre-push" && grep -qxF "owner backup" "$upgrade/scripts/git-hooks/pre-push.bak"'
cp "$work/legacy-pre-push" "$upgrade/scripts/git-hooks/pre-push.bak"
cp "$work/legacy-pre-push" "$upgrade/.git/hooks/pre-push"
printf 'owner hook backup\n' > "$upgrade/.git/hooks/pre-push.bak"
sh "$init" "$upgrade" --with-board > "$work/out" 2>&1; rc=$?
check "board upgrade preserves a conflicting installed-hook backup" '[ "$rc" -eq 3 ] && cmp -s "$work/legacy-pre-push" "$upgrade/.git/hooks/pre-push" && grep -qxF "owner hook backup" "$upgrade/.git/hooks/pre-push.bak"'
cp "$work/legacy-pre-push" "$upgrade/.git/hooks/pre-push.bak"
printf '#!/bin/sh\necho owner-hook\n' > "$upgrade/.git/hooks/pre-push"
sh "$init" "$upgrade" --with-board > "$work/out" 2>&1; rc=$?
check "board upgrade refuses a foreign installed hook and leaves it alone" '[ "$rc" -eq 3 ] && grep -q "echo owner-hook" "$upgrade/.git/hooks/pre-push"'
sh "$init" "$work/ws-slots" --with-test-slots > "$work/out" 2>&1; rc=$?
check "--with-test-slots exits 0" '[ "$rc" -eq 0 ]'
check "--with-test-slots copies the script, still executable" '[ -x "$work/ws-slots/scripts/marshal/suite-slot.sh" ]'
check "--with-test-slots prints how to install it" 'grep -q "ln -s .*ws-slots/scripts/marshal/suite-slot.sh. ~/.local/bin/suite-slot" "$work/out"'
check "--with-test-slots installs nothing itself" '[ ! -e "$HOME/.local" ]'
check "--with-test-slots does not copy the recorder or the bus" '[ ! -e "$work/ws-slots/scripts/usage" ] && [ ! -e "$work/ws-slots/scripts/bus" ]'

# 5d. The Cost Board: its own flag, with the settings module and a settings file made from the example.
check "--with-usage does not copy the Cost Board" '[ -z "$(find "$work/ws-usage" -name "*cost?board*")" ]'
cost="$work/ws-cost"
sh "$init" "$cost" --with-cost-board > "$work/out" 2>&1; rc=$?
check "--with-cost-board exits 0" '[ "$rc" -eq 0 ]'
for f in scripts/usage/cost_board.py scripts/usage/test_cost_board.py scripts/usage/fixtures/cost-board/config/marshal.json \
         scripts/usage/fixtures/cost-board/state/usage.md scripts/marshal/settings.py config/marshal.example.json \
         config/marshal.json docs/specs/2026-12-09-cost-board.md; do
    check "--with-cost-board copied $f" '[ -f "$cost/$f" ]'
done
check "--with-cost-board does not copy the recorder or the bus" '[ ! -e "$cost/scripts/usage/usage-courier.sh" ] && [ ! -e "$cost/scripts/bus" ]'
check "--with-cost-board does not copy the Decision Board" '[ ! -e "$cost/docs/decision-board.html" ] && [ ! -e "$cost/scripts/marshal/board_sync.py" ] && [ ! -e "$cost/state/questions" ]'
check "--with-cost-board copies the plugin's settings module" 'cmp -s "$cost/scripts/marshal/settings.py" "$root/scripts/marshal/settings.py"'
check "--with-cost-board says the settings hold example values, as step 3" 'grep -q "^  3. Settings: config/marshal.json was made from config/marshal.example.json" "$work/out"'
check "config/marshal.json starts as the example" 'cmp -s "$cost/config/marshal.json" "$root/config/marshal.example.json"'
mkdir -p "$work/no-projects"
python3 -I "$cost/scripts/usage/cost_board.py" --projects-dir "$work/no-projects" --since 2026-01-01 --until 2026-01-07 > "$work/out" 2>&1; rc=$?
check "the copied Cost Board runs with the copied settings" '[ "$rc" -eq 0 ] && [ -f "$cost/state/cost-board.md" ]'
printf 'MY SETTINGS\n' > "$cost/config/marshal.json"
sh "$init" "$cost" --with-cost-board --with-usage > "$work/out" 2>&1; rc=$?
check "running again keeps the settings module and the example" 'grep -q "kept   scripts/marshal/settings.py" "$work/out" && grep -q "kept   config/marshal.example.json" "$work/out"'
check "running again keeps the owner's settings" '[ "$rc" -eq 0 ] && [ "$(cat "$cost/config/marshal.json")" = "MY SETTINGS" ] && grep -q "kept   config/marshal.json" "$work/out"'
check "it says the kept settings lack the cost_board section" 'grep -q "has no cost_board section" "$work/out"'
printf '{"cost_board": {}}\n' > "$cost/config/marshal.json"
sh "$init" "$cost" --with-cost-board > "$work/out" 2>&1
check "no such note when the section is there" '! grep -q "has no cost_board section" "$work/out"'
printf '{"owner_name": "old"}\n' > "$cost/config/marshal.example.json"
rm "$cost/config/marshal.json"
sh "$init" "$cost" --with-cost-board > "$work/out" 2>&1
check "new settings come from the plugin's example, not an older copy in the workspace" 'cmp -s "$cost/config/marshal.json" "$root/config/marshal.example.json"'
check "both flags give both pieces" '[ -f "$cost/scripts/usage/usage-courier.sh" ] && [ -f "$cost/scripts/usage/cost_board.py" ]'
check "--with-bus does not copy the Cost Board spec" '[ ! -e "$work/ws-bus/docs/specs/2026-12-09-cost-board.md" ]'
both="$work/ws-both"
sh "$init" "$both" --with-board --with-cost-board --with-test-slots > "$work/out" 2>&1; rc=$?
check "--with-board --with-cost-board --with-test-slots exits 0" '[ "$rc" -eq 0 ]'
check "both boards: one settings step, then the board, then the test slots, numbered in order" 'grep -q "^  3. Settings:" "$work/out" && grep -q "^  4. Decision Board: the Decision Board section" "$work/out" && grep -q "^  5. Test slots:" "$work/out"'
check "both boards: the settings module is the plugin's and the board tests pass with it" '( cd "$both" && rm config/marshal.json && python3 -I scripts/marshal/test_settings.py && python3 -I scripts/usage/test_cost_board.py ) > "$work/out" 2>&1'
# Adding the Cost Board to a pre-board workspace upgrades the guard too: it writes config/marshal.json.
cost_up="$work/cost-upgrade"
sh "$init" "$cost_up" > "$work/out" 2>&1
cp "$work/legacy-pre-push" "$cost_up/scripts/git-hooks/pre-push"
cp "$work/legacy-pre-push" "$cost_up/.git/hooks/pre-push"
( cd "$cost_up" && git add state scripts/git-hooks && git commit -q -m "pre-board workspace" )
cost_up_base=$(git -C "$cost_up" rev-parse HEAD)
sh "$init" "$cost_up" --with-cost-board > "$work/out" 2>&1; rc=$?
check "Cost Board upgrade succeeds for the shipped pre-board guard" '[ "$rc" -eq 0 ]'
check "Cost Board upgrade updates the guard source and installed hook, saving the old ones" 'cmp -s "$cost_up/scripts/git-hooks/pre-push" "$root/scripts/git-hooks/pre-push" && cmp -s "$cost_up/.git/hooks/pre-push" "$root/scripts/git-hooks/pre-push" && cmp -s "$work/legacy-pre-push" "$cost_up/scripts/git-hooks/pre-push.bak" && cmp -s "$work/legacy-pre-push" "$cost_up/.git/hooks/pre-push.bak"'
( cd "$cost_up" && git add config/marshal.json && git commit -q -m "cost board settings" )
cost_up_head=$(git -C "$cost_up" rev-parse HEAD)
( cd "$cost_up" && printf 'refs/heads/main %s refs/heads/main %s\n' "$cost_up_head" "$cost_up_base" | MARSHAL_GH="$work/public-gh" sh .git/hooks/pre-push origin https://github.com/example/public-workspace.git ) > "$work/out" 2>&1; rc=$?
check "after the Cost Board upgrade a public push of config/marshal.json is refused" '[ "$rc" -eq 1 ] && grep -q "config/marshal.json" "$work/out"'
printf '\n# owner customization\n' >> "$cost_up/scripts/git-hooks/pre-push"
cp "$cost_up/scripts/git-hooks/pre-push" "$work/custom-guard"
sh "$init" "$cost_up" --with-cost-board > "$work/out" 2>&1; rc=$?
check "Cost Board upgrade refuses a custom guard source without overwriting it" '[ "$rc" -eq 3 ] && cmp -s "$work/custom-guard" "$cost_up/scripts/git-hooks/pre-push"'

# 5e. The cron sweep: copied only with --with-sweep, and its crontab line is printed, never installed.
for f in scripts/marshal scripts/sessions .gitattributes config; do
    check "without --with-sweep: not copied: $f" '[ ! -e "$ws/$f" ]'
done
mkdir -p "$work/bin"
printf '#!/bin/sh\necho "$@" >> "%s/crontab-calls"\n' "$work" > "$work/bin/crontab"
chmod +x "$work/bin/crontab"
PATH="$work/bin:$PATH" sh "$init" "$work/ws-sweep" --with-sweep > "$work/out" 2>&1; rc=$?
wss="$work/ws-sweep"
check "--with-sweep exits 0" '[ "$rc" -eq 0 ]'
for f in scripts/marshal/precheck.py scripts/marshal/sweep.sh scripts/marshal/sweep-cron.sh scripts/marshal/sweep-prompt.md scripts/marshal/sweep-guard.py \
         scripts/marshal/sweep-settings.json scripts/marshal/commit-state.sh scripts/marshal/pending-message.sh \
         scripts/marshal/settings.py scripts/marshal/test_precheck.py scripts/marshal/test_sweep.py scripts/marshal/test_settings.py \
         scripts/sessions/input_box.py scripts/sessions/session_records.py scripts/sessions/test_input_box.py \
         scripts/sessions/test_session_records.py scripts/sessions/fixtures/input-box-typed.txt \
         .gitattributes config/marshal.example.json; do
    check "--with-sweep copied $f" '[ -f "$wss/$f" ]'
done
for f in scripts/marshal/sweep.sh scripts/marshal/sweep-cron.sh scripts/marshal/precheck.py scripts/marshal/commit-state.sh scripts/marshal/pending-message.sh; do
    check "--with-sweep keeps $f executable" '[ -x "$wss/$f" ]'
done
check "--with-sweep does not create config/marshal.json (the owner fills it in)" '[ ! -e "$wss/config/marshal.json" ]'
check "--with-sweep never runs crontab" '[ ! -e "$work/crontab-calls" ]'
check "--with-sweep prints the crontab line for this workspace" 'grep -qF "13,28,43,58 * * * * $wss/scripts/marshal/sweep.sh # marshal-sweep $wss" "$work/out"'
check "--with-sweep says how to install and remove it" 'grep -q "sweep-cron.sh install" "$work/out" && grep -q "sweep-cron.sh uninstall" "$work/out"'
check "--with-sweep copies no compiled Python" '[ -z "$(find "$wss" -name "*.pyc" -o -name __pycache__)" ]'
check "--with-sweep does not copy the recorder or the bus" '[ ! -e "$wss/scripts/usage" ] && [ ! -e "$wss/scripts/bus" ]'
check "the copied input-box and settings tests pass in the new workspace" \
    'python3 -I "$wss/scripts/sessions/test_input_box.py" > "$work/t.out" 2>&1 && python3 -I "$wss/scripts/marshal/test_settings.py" >> "$work/t.out" 2>&1'
sh "$init" "$work/ws-plain" > "$work/plain-out" 2>&1
check "without --with-sweep the crontab line is not printed" '! grep -q "marshal-sweep" "$work/plain-out"'
sh "$init" "$work/ws-bus" --with-sweep > "$work/out" 2>&1
check "adding --with-sweep later keeps the earlier pieces" '[ -f "$work/ws-bus/scripts/bus/bus.py" ] && [ -f "$work/ws-bus/scripts/marshal/sweep.sh" ]'
check "adding --with-sweep to a workspace that has the bus copies no board" '[ ! -e "$work/ws-bus/docs/decision-board.html" ] && [ ! -e "$work/ws-bus/scripts/usage/cost_board.py" ]'
check "alone, the sweep is step 3 and says to copy the example settings" 'sh "$init" "$work/ws-sweep" --with-sweep > "$work/out" 2>&1 && grep -q "^  3. Cron sweep: .*copy config/marshal.example.json to config/marshal.json" "$work/out"'
all="$work/ws-all"
sh "$init" "$all" --with-usage --with-bus --with-test-slots --with-board --with-cost-board --with-sweep > "$work/out" 2>&1; rc=$?
check "every flag together exits 0" '[ "$rc" -eq 0 ]'
check "every flag together: settings, board, test slots and sweep are steps 3 to 6, each once" '[ "$(grep -oE "^  [0-9]+\. (Settings|Decision Board|Test slots|Cron sweep):" "$work/out" | tr -d "\n")" = "  3. Settings:  4. Decision Board:  5. Test slots:  6. Cron sweep:" ]'
check "every flag together: the sweep step points at the settings step" 'grep -q "^  6. Cron sweep: .*fill in config/marshal.json (step 3)" "$work/out"'
check "every flag together copies every piece" '[ -f "$all/scripts/usage/usage-courier.sh" ] && [ -f "$all/scripts/usage/cost_board.py" ] && [ -f "$all/scripts/bus/bus.py" ] && [ -f "$all/scripts/marshal/suite-slot.sh" ] && [ -f "$all/scripts/marshal/board_sync.py" ] && [ -f "$all/scripts/marshal/sweep.sh" ]'
check "the copied sweep reads the time zone from the settings the Cost Board step made" '[ "$(MARSHAL_ROOT="$all" python3 -I "$all/scripts/marshal/settings.py" get timezone)" = "Europe/Berlin" ]'
sh "$init" "$work/ws-board-sweep" --with-board --with-sweep > "$work/out" 2>&1; rc=$?
check "board and sweep: the board step fills in the settings, the sweep step points at it" '[ "$rc" -eq 0 ] && grep -q "^  3. Decision Board: copy config/marshal.example.json" "$work/out" && grep -q "^  4. Cron sweep: .*(step 3)" "$work/out"'

# 5f. Adding the sweep to a pre-board workspace upgrades the guard too: its settings are config/marshal.json.
sweep_up="$work/sweep-upgrade"
sh "$init" "$sweep_up" > "$work/out" 2>&1
cp "$work/legacy-pre-push" "$sweep_up/scripts/git-hooks/pre-push"
cp "$work/legacy-pre-push" "$sweep_up/.git/hooks/pre-push"
( cd "$sweep_up" && git add state scripts/git-hooks && git commit -q -m "pre-board workspace" )
sweep_up_base=$(git -C "$sweep_up" rev-parse HEAD)
sh "$init" "$sweep_up" --with-sweep > "$work/out" 2>&1; rc=$?
check "sweep upgrade succeeds for the shipped pre-board guard" '[ "$rc" -eq 0 ]'
check "sweep upgrade updates the guard source and installed hook, saving the old ones" 'cmp -s "$sweep_up/scripts/git-hooks/pre-push" "$root/scripts/git-hooks/pre-push" && cmp -s "$sweep_up/.git/hooks/pre-push" "$root/scripts/git-hooks/pre-push" && cmp -s "$work/legacy-pre-push" "$sweep_up/scripts/git-hooks/pre-push.bak" && cmp -s "$work/legacy-pre-push" "$sweep_up/.git/hooks/pre-push.bak"'
cp "$sweep_up/config/marshal.example.json" "$sweep_up/config/marshal.json"
( cd "$sweep_up" && git add config/marshal.json && git commit -q -m "sweep settings" )
sweep_up_head=$(git -C "$sweep_up" rev-parse HEAD)
( cd "$sweep_up" && printf 'refs/heads/main %s refs/heads/main %s\n' "$sweep_up_head" "$sweep_up_base" | MARSHAL_GH="$work/public-gh" sh .git/hooks/pre-push origin https://github.com/example/public-workspace.git ) > "$work/out" 2>&1; rc=$?
check "after the sweep upgrade a public push of config/marshal.json is refused" '[ "$rc" -eq 1 ] && grep -q "config/marshal.json" "$work/out"'
printf '\n# owner customization\n' >> "$sweep_up/scripts/git-hooks/pre-push"
cp "$sweep_up/scripts/git-hooks/pre-push" "$work/custom-guard"
sh "$init" "$sweep_up" --with-sweep > "$work/out" 2>&1; rc=$?
check "sweep upgrade refuses a custom guard source without overwriting it" '[ "$rc" -eq 3 ] && cmp -s "$work/custom-guard" "$sweep_up/scripts/git-hooks/pre-push"'

# 5g. A board workspace made before the sweep holds a settings.py without the sweep's commands.
# Pinned shipped pre-sweep version (blob 07bd5bab486b09b7b60b592a6016486e7dd3e878), like the guard above.
old_settings="$work/presweep-settings.py"
cat > "$old_settings" <<'PRESWEEP_SETTINGS'
#!/usr/bin/env python3
"""Workspace settings: config/marshal.json in the Marshal workspace, read the same way by every script.

    from settings import load_settings
    settings = load_settings(root)   # root: the workspace folder

The file names the owner, their time zone and their projects. config/marshal.example.json lists every
key, with what it is for; /marshal:init copies it. Standard library only. A missing or wrong key stops
with SettingsError, whose message names the key and the file.

Keys every feature may rely on:
  owner_name   how Marshal and its pages address the owner (text)
  timezone     the owner's IANA time zone, such as "Europe/Berlin": dates, "today" and times shown to them
  projects     list of {"code": "AT", "name": "Atlas"}, in the owner's priority order; codes are capital
               letters and digits, starting with a letter, and unique
A feature that needs more keeps them under its own name (the Decision Board under "board") and checks
them itself.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

SETTINGS_PATH = Path("config") / "marshal.json"
_CODE = re.compile(r"^[A-Z][A-Z0-9]*$")


class SettingsError(Exception):
    """The settings file is missing, unreadable, or a key is missing or wrong."""


def settings_file(root: Path | str) -> Path:
    return Path(root) / SETTINGS_PATH


def load_settings(root: Path | str) -> dict[str, Any]:
    """config/marshal.json of the workspace at root, checked. Raises SettingsError."""
    path = settings_file(root)
    return check_settings(read_file(path), path)


def read_file(path: Path) -> object:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise SettingsError(
            f"no settings file {path} ({exc.strerror or exc}); copy config/marshal.example.json "
            "there and fill it in"
        ) from exc
    try:
        return json.loads(text)
    except ValueError as exc:
        raise SettingsError(f"{path} is not valid JSON: {exc}") from exc


def check_settings(data: object, path: Path | str = SETTINGS_PATH) -> dict[str, Any]:
    """The settings, checked: the first problem found raises SettingsError naming the key."""
    if not isinstance(data, dict):
        raise SettingsError(f"{path} must hold one JSON object")

    def need(key: str) -> Any:
        if key not in data:
            raise SettingsError(f"{path}: missing key {key!r}")
        return data[key]

    owner = need("owner_name")
    if not isinstance(owner, str) or not owner.strip():
        raise SettingsError(f"{path}: 'owner_name' must be non-empty text")
    zone = need("timezone")
    if not isinstance(zone, str) or not zone.strip():
        raise SettingsError(f"{path}: 'timezone' must be an IANA time zone name")
    try:
        ZoneInfo(zone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise SettingsError(
            f"{path}: 'timezone' {zone!r} is not a known IANA time zone"
        ) from exc
    projects = need("projects")
    if not isinstance(projects, list) or not projects:
        raise SettingsError(f"{path}: 'projects' must be a non-empty list")
    seen: set[str] = set()
    for i, project in enumerate(projects):
        where = f"{path}: 'projects' entry {i}"
        if not isinstance(project, dict):
            raise SettingsError(f"{where} must be an object with 'code' and 'name'")
        code, name = project.get("code"), project.get("name")
        if not isinstance(code, str) or not _CODE.match(code):
            raise SettingsError(
                f"{where}: 'code' must be capital letters and digits, starting with a letter"
            )
        if not isinstance(name, str) or not name.strip():
            raise SettingsError(f"{where}: 'name' must be non-empty text")
        if code in seen:
            raise SettingsError(f"{where}: code {code!r} appears twice")
        seen.add(code)
    return data


def project_codes(settings: dict[str, Any]) -> tuple[str, ...]:
    """The project codes, in the owner's priority order."""
    return tuple(p["code"] for p in settings["projects"])
PRESWEEP_SETTINGS
check "the pinned pre-sweep settings.py is the shipped one" '[ "$(git hash-object --no-filters "$old_settings")" = 07bd5bab486b09b7b60b592a6016486e7dd3e878 ]'
cp "$old_settings" "$wb/scripts/marshal/settings.py"
sh "$init" "$wb" --with-sweep > "$work/out" 2>&1; rc=$?
check "adding the sweep updates the shipped pre-sweep settings.py and keeps a copy" '[ "$rc" -eq 0 ] && cmp -s "$root/scripts/marshal/settings.py" "$wb/scripts/marshal/settings.py" && cmp -s "$old_settings" "$wb/scripts/marshal/settings.py.bak"'
printf '\n# owner customization\n' >> "$wb/scripts/marshal/settings.py"
cp "$wb/scripts/marshal/settings.py" "$work/custom-settings"
sh "$init" "$wb" --with-sweep > "$work/out" 2>&1; rc=$?
check "a customized settings.py is kept, with a note" '[ "$rc" -eq 0 ] && cmp -s "$work/custom-settings" "$wb/scripts/marshal/settings.py" && grep -q "^NOTE   scripts/marshal/settings.py differs" "$work/out"'

# 6. Refusals.
sh "$init" "$root/inside-the-plugin" > "$work/out" 2>&1; rc=$?
check "a folder inside the plugin is refused (exit 2)" '[ "$rc" -eq 2 ]'
rm -rf "$root/inside-the-plugin"
for url in https://github.com/automateintelligence/marshal.git git@github.com:automateintelligence/marshal.git; do
    rm -rf "$work/clone"
    git init -q -b main "$work/clone"
    git -C "$work/clone" remote add github "$url"
    sh "$init" "$work/clone" > "$work/out" 2>&1; rc=$?
    check "a repository whose remote is $url is refused (exit 2)" '[ "$rc" -eq 2 ] && grep -q "PUBLIC Marshal repo" "$work/out"'
    check "nothing was copied into it" '[ ! -e "$work/clone/CLAUDE.md" ]'
done
rm -rf "$work/own"
git init -q -b main "$work/own"
git -C "$work/own" remote add github https://github.com/jane/my-marshal.git
sh "$init" "$work/own" > "$work/out" 2>&1; rc=$?
check "a repository with a private remote of the owner's is accepted" '[ "$rc" -eq 0 ] && [ -f "$work/own/CLAUDE.md" ]'
check "its remote is untouched" '[ "$(git -C "$work/own" remote get-url github)" = "https://github.com/jane/my-marshal.git" ]'
sh "$init" > "$work/out" 2>&1; rc=$?
check "no folder: usage error (exit 1)" '[ "$rc" -eq 1 ]'
sh "$init" "$work/x" --nope > "$work/out" 2>&1; rc=$?
check "unknown flag: usage error (exit 1)" '[ "$rc" -eq 1 ] && [ ! -e "$work/x" ]'

# 7. A different pre-push hook already there: files are copied, the guard is not, exit 3.
rm -rf "$work/hooked"
git init -q -b main "$work/hooked"
mkdir -p "$work/hooked/.git/hooks"
printf '#!/bin/sh\necho mine\n' > "$work/hooked/.git/hooks/pre-push"
sh "$init" "$work/hooked" > "$work/out" 2>&1; rc=$?
check "foreign pre-push hook: exit 3 with a clear message" '[ "$rc" -eq 3 ] && grep -q "NOT installed" "$work/out"'
check "foreign pre-push hook is left alone" 'grep -q "echo mine" "$work/hooked/.git/hooks/pre-push"'

# 8. Existing folder with the owner's other files, and a folder name with spaces.
mkdir -p "$work/with space"
printf 'keep me\n' > "$work/with space/notes.txt"
sh "$init" "$work/with space" > "$work/out" 2>&1; rc=$?
check "folder with a space in its name works" '[ "$rc" -eq 0 ] && [ -f "$work/with space/CLAUDE.md" ]'
check "unrelated files are untouched" '[ "$(cat "$work/with space/notes.txt")" = "keep me" ]'

echo
if [ "$fails" -eq 0 ]; then echo "all tests passed"; else echo "$fails test(s) failed"; exit 1; fi
