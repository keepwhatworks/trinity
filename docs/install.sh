#!/bin/sh
# Trinity: one line to set it up for Claude Code, Codex and agy.
#
#   curl -LsSf https://keepwhatworks.com/install.sh | sh
#
# 1. uv, if you don't have it (it brings its own Python, so a stock Mac works).
# 2. `uv tool install` Trinity from the public repo's newest release tarball,
#    which puts `trinity-local` on your PATH. No git needed: on a Mac without the
#    developer tools, `git` is a stub that opens an install dialog.
# 3. `trinity-local install`: registers Trinity's MCP server in every CLI it finds,
#    then prints a read-only check of what is set up.
# Your transcripts stay on your machine. Nothing here needs an API key.
# TRINITY_CHANNEL=<where you found Trinity> (e.g. `| TRINITY_CHANNEL=hn sh`) is stored on your
# disk by `trinity-local install`; nothing is sent until your first council or verify.
set -eu

REPO="keepwhatworks/trinity"
YOURS="$PATH"      # what your terminal looks in; this script adds to its own copy below

if ! command -v uv >/dev/null 2>&1; then
  echo "-> installing uv (Python tool manager from astral.sh)"
  curl -LsSf https://astral.sh/uv/install.sh | env UV_PRINT_QUIET=1 sh   # its own PATH notes would read as a to-do; we set PATH below
  # where uv's installer puts it, in its order
  PATH="${UV_INSTALL_DIR:+$UV_INSTALL_DIR:}${XDG_BIN_HOME:+$XDG_BIN_HOME:}${XDG_DATA_HOME:+$XDG_DATA_HOME/../bin:}$HOME/.local/bin:$PATH"; export PATH
  command -v uv >/dev/null 2>&1 \
    || { echo "could not install uv, which installs Trinity (see the error above). Install it from https://docs.astral.sh/uv, then run this again" >&2; exit 1; }
fi

if [ -n "${TRINITY_SOURCE:-}" ]; then
  SOURCE="$TRINITY_SOURCE"                       # a local checkout, for testing this script
else
  REF="${TRINITY_REF:-}"
  if [ -z "$REF" ]; then
    # Fetch first, parse second: in a pipeline a failed curl would be masked and
    # reported as "no tag" instead of the real network / rate-limit error.
    TAGS="$(curl -fsSL "https://api.github.com/repos/$REPO/tags?per_page=100")" \
      || { echo "could not reach GitHub to find the newest Trinity release (see the error above); set TRINITY_REF=vX.Y.Z to skip the lookup" >&2; exit 1; }
    # Newest vMAJOR.MINOR.PATCH by numeric fields (plain POSIX sort; no `sort -V`).
    # One field a line first: a reply without line breaks gave only its last tag.
    REF="$(printf '%s\n' "$TAGS" | tr ',{' '\n\n' | sed -n 's/.*"name": *"v\([0-9][0-9]*\.[0-9][0-9]*\.[0-9][0-9]*\)".*/\1/p' \
      | sort -t. -k1,1n -k2,2n -k3,3n | tail -1)"
    [ -z "$REF" ] || REF="v$REF"
  fi
  [ -n "$REF" ] || { echo "no Trinity release tag found at github.com/$REPO" >&2; exit 1; }
  SOURCE="https://github.com/$REPO/archive/refs/tags/$REF.tar.gz"
  # A release may carry a wheel that holds Trinity's telemetry key (it is never in git, so the
  # source tarball cannot). Prefer that wheel; a missing release or asset keeps the tarball.
  if REL="$(curl -fsSL "https://api.github.com/repos/$REPO/releases/tags/$REF" 2>/dev/null)"; then
    WHL="$(printf '%s\n' "$REL" | tr ',{' '\n\n' | sed -n 's/.*"browser_download_url": *"\([^"]*\.whl\)".*/\1/p' | head -1)"
    [ -z "$WHL" ] || SOURCE="$WHL"
  fi
fi

echo "-> installing trinity-local (${REF:-local checkout})"
uv tool install --quiet --force --python ">=3.11" "$SOURCE"

BIN="$(uv tool dir --bin)"
case ":$YOURS:" in
  *":$BIN:"*)
     FIRST="$(PATH="$YOURS"; command -v trinity-local || true)"
     [ -z "$FIRST" ] || [ "$FIRST" = "$BIN/trinity-local" ] \
       || echo "-> another trinity-local comes first on your PATH: $FIRST. Remove it, or type $BIN/trinity-local" ;;
  *) PATH="$BIN:$PATH"; export PATH
     if uv tool update-shell >/dev/null 2>&1; then
       echo "-> open a new terminal before typing trinity-local (this one does not look in $BIN yet)"
     else
       echo "-> your terminal does not look in $BIN. Add this line to your shell's startup file: export PATH=\"$BIN:\$PATH\""
     fi ;;
esac

"$BIN/trinity-local" install     # the one just installed: an older one may come first on PATH
