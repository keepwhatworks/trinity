#!/usr/bin/env bash
# ───────────────────────────────────────────────────────────
#  Trinity Local — everything CI runs, with one command
#
#  Before a push to main and before a release: a verdict per step,
#  non-zero exit on any failure. (Named for the 2026 launch.)
#  It takes long: every step runs, also after one that failed.
#
#  Usage:
#    bash scripts/launch-check.sh            # everything
#    bash scripts/launch-check.sh --quick    # a few seconds: what .githooks/pre-push runs
# ───────────────────────────────────────────────────────────
set -uo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$REPO_ROOT"

# Colors
if [ -t 1 ]; then
    GREEN='\033[0;32m'
    RED='\033[0;31m'
    DIM='\033[2m'
    BOLD='\033[1m'
    NC='\033[0m'
else
    GREEN='' RED='' DIM='' BOLD='' NC=''
fi

quick=
for arg in "$@"; do
    case "$arg" in
        --quick) quick=1 ;;
        -h|--help)
            sed -n '2,14p' "$0" | sed 's/^# \{0,1\}//'
            exit 0
            ;;
        *) echo "launch-check.sh: what is $arg?" >&2; exit 2 ;;
    esac
done
[ -x .venv/bin/python ] || { echo "launch-check.sh: no .venv here: python -m venv .venv && .venv/bin/python -m pip install -e '.[test,lint]'" >&2; exit 2; }

# A home of its own: by hand and in CI this runs as a person who has a Trinity and transcripts. What the tools keep between
# runs stays where it is.
case "$(uname)" in Darwin) browsers="$HOME/Library/Caches/ms-playwright";; *) browsers="$HOME/.cache/ms-playwright";; esac
export PLAYWRIGHT_BROWSERS_PATH="${PLAYWRIGHT_BROWSERS_PATH:-$browsers}"
if command -v uv >/dev/null; then UV_CACHE_DIR="$(uv cache dir)"; export UV_CACHE_DIR; fi
scratch="$(mktemp -d)"
trap 'rm -rf "$scratch"' EXIT
mkdir -p "$scratch/home" "$scratch/trinity"
export HOME="$scratch/home" TRINITY_HOME="$scratch/trinity"
unset CODEX_HOME CLAUDE_CONFIG_DIR

# Test the tree this script lives in. The venv's editable install points at whichever checkout
# installed it, so from a worktree every gate imported the primary checkout's code: the 1.7.406
# release check compared one tree's version with the other's (coherence review 2026-10-16).
export PYTHONPATH="$REPO_ROOT/src${PYTHONPATH:+:$PYTHONPATH}"

PYTEST="${PYTEST:-.venv/bin/python -m pytest}"

failed_steps=()

run_step() {
    local label="$1"; shift
    printf "${BOLD}─── %s ───${NC}\n" "$label"
    if "$@"; then
        printf "${GREEN}✓${NC} %s\n\n" "$label"
    else
        printf "${RED}✗${NC} %s\n\n" "$label"
        failed_steps+=("$label")
    fi
}

# Types, common faults, shell: the cheapest step, and the one that names the most.
run_step "Step 1/7: scripts/lint.py (types, common faults, shell)" \
    .venv/bin/python scripts/lint.py

# Every fact the docs quote (version, install command, tool counts) matches the code that owns it.
run_step "Step 2/7: render_docs --check (facts quoted in docs match the code)" \
    .venv/bin/python scripts/render_docs.py --check

if [ -z "$quick" ]; then

# The update situations start from the last releases. Their tags are in the public repository, whatever this is a copy of.
git fetch -q https://github.com/keepwhatworks/trinity.git 'refs/tags/v*:refs/tags/v*' || echo "the release tags could not be fetched: the update situations use what is here"

run_step "Step 3/7: pytest (full suite)" \
    $PYTEST -q

# The suite plays one situation of each kind; this plays them all.
run_step "Step 4/7: the program in every situation, against stand-ins for the labs" \
    env TRINITY_EVERY_RUN=1 $PYTEST -q tests/test_every_run.py

# The wheel a release ships, installed into an empty venv with an empty HOME. Every
# step above runs from a source checkout, so a command that fails only when installed passes
# all of them: v1.7.403 shipped three (council_a68965439ef6ad3e).
run_step "Step 5/7: clean-wheel smoke (install the wheel, run what a new user is shown)" \
    .venv/bin/python scripts/wheel_smoke.py

# A fix without a check comes back. Last, because it is the slowest: about a minute for each changed piece of src/.
undo() {
    if git diff --quiet "$(git merge-base origin/main HEAD)" -- src; then
        echo "src/ is as it is on origin/main: nothing to take back"
    else
        .venv/bin/python scripts/undo_check.py
    fi
}
run_step "Step 6/7: scripts/undo_check.py (is each changed piece noticed when it is taken back?)" undo

# The site's pages in a real browser. A machine without Playwright says so at the end; CI has to have it. Each test skips
# where there is no browser, so one has to have passed.
in_a_browser() {
    local said code
    said="$($PYTEST tests/ -q -m browser 2>&1)"; code=$?
    printf '%s\n' "$said" | tail -15
    [ "$code" = 0 ] && printf '%s' "$said" | grep -q '[1-9][0-9]* passed'
}
if [ -n "${CI:-}" ] || .venv/bin/python -c 'import playwright' 2>/dev/null; then
    run_step "Step 7/7: the browser tests of the site" in_a_browser
    browser=1
fi

fi  # not quick

# Verdict
printf "${BOLD}═══════════════════════════════════════════════════════${NC}\n"
if [ ${#failed_steps[@]} -eq 0 ]; then
    printf "${GREEN}${BOLD}✓ All gates passed.${NC}\n"
    [ -z "$quick" ] || printf "${DIM}Only the quick part: types, common faults, shell and the facts in the docs.${NC}\n"
    [ -n "$quick" ] || [ -n "${browser:-}" ] || printf "${DIM}Not covered: the browser tests of the site: playwright is not installed here.${NC}\n"
    exit 0
else
    printf "${RED}${BOLD}✗ %d gate(s) failed:${NC}\n" "${#failed_steps[@]}"
    for step in "${failed_steps[@]}"; do
        printf "${RED}  - %s${NC}\n" "$step"
    done
    printf "${DIM}Fix before releasing.${NC}\n"
    exit 1
fi
