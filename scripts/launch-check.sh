#!/usr/bin/env bash
# ───────────────────────────────────────────────────────────
#  Trinity Local — release check
#
#  Runs the three programmatic gates every release must pass. Single
#  command, green/red verdict per step, non-zero exit on any failure.
#  (Named for the 2026 launch, when it guarded the public-repo flip.)
#
#  Usage:
#    bash scripts/launch-check.sh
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

for arg in "$@"; do
    case "$arg" in
        -h|--help)
            sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'
            exit 0
            ;;
    esac
done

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

# Step 1: full pytest suite
run_step "Step 1/3: pytest (full suite)" \
    $PYTEST -q

# Step 2: every fact the docs quote (version, install command, tool counts) matches the code that owns it.
run_step "Step 2/3: render_docs --check (facts quoted in docs match the code)" \
    .venv/bin/python scripts/render_docs.py --check

# Step 3: the wheel a release ships, installed into an empty venv with an empty HOME. Every
# step above runs from a source checkout, so a command that fails only when installed passes
# all of them: v1.7.403 shipped three (council_a68965439ef6ad3e).
run_step "Step 3/3: clean-wheel smoke (install the wheel, run what a new user is shown)" \
    .venv/bin/python scripts/wheel_smoke.py

# Verdict
printf "${BOLD}═══════════════════════════════════════════════════════${NC}\n"
if [ ${#failed_steps[@]} -eq 0 ]; then
    printf "${GREEN}${BOLD}✓ All gates passed — ready to release.${NC}\n"
    printf "${DIM}Not covered: the browser tests of the site (pytest -m browser).${NC}\n"
    exit 0
else
    printf "${RED}${BOLD}✗ %d gate(s) failed:${NC}\n" "${#failed_steps[@]}"
    for step in "${failed_steps[@]}"; do
        printf "${RED}  - %s${NC}\n" "$step"
    done
    printf "${DIM}Fix before releasing.${NC}\n"
    exit 1
fi
