#!/usr/bin/env bash
###############################################################################
# install.sh — Install the web_fetch client from source.
#
# web_fetch fetches a URL and returns its content as Markdown using the
# cluster readerlm-litserve service.
#
# Requires: golang (go) on PATH. The install aborts if Go is not found.
#
# Usage (root, or passwordless sudo):
#   curl -fsSL https://raw.githubusercontent.com/geraldthewes/readerlm-litserve/main/tools/web_fetch/install.sh | bash
#
#   # If you are not root and have sudo:
#   curl -fsSL ... | sudo bash
#
#   # Install to a custom location (no root required):
#   PREFIX=$HOME/.local curl -fsSL ... | bash
###############################################################################
set -euo pipefail

REPO_OWNER="geraldthewes"
REPO_NAME="readerlm-litserve"
BRANCH="${BRANCH:-main}"
PREFIX="${PREFIX:-/usr/local}"
BINDIR="${PREFIX}/bin"

log()  { printf '[web_fetch install] %s\n' "$*" >&2; }
die()  { log "error: $*"; exit 1; }

# --- 1. Require golang -------------------------------------------------------
if ! command -v go >/dev/null 2>&1; then
    die "golang is required but 'go' was not found on PATH.
Install Go from https://go.dev/dl/ and re-run this script."
fi

log "Found $(go version)"

# --- 2. Pick an install directory we can write to ---------------------------
SUDO=""
if [ ! -w "$BINDIR" ] 2>/dev/null; then
    if command -v sudo >/dev/null 2>&1; then
        SUDO="sudo"
    elif [ "$(id -u)" -ne 0 ]; then
        die "Cannot write to $BINDIR and sudo is unavailable.
Run as root, grant write access to $BINDIR, or set PREFIX to a writable directory
(e.g. PREFIX=\$HOME/.local)."
    fi
fi

# --- 3. Download the repo source into a temp dir ----------------------------
WORKDIR="$(mktemp -d)"
trap 'rm -rf "$WORKDIR"' EXIT

log "Downloading source from github.com/$REPO_OWNER/$REPO_NAME ($BRANCH) ..."
curl -fsSL "https://codeload.github.com/$REPO_OWNER/$REPO_NAME/tar.gz/$BRANCH" \
    -o "$WORKDIR/source.tar.gz"

tar -xzf "$WORKDIR/source.tar.gz" -C "$WORKDIR"

# codeload tarballs extract to repo-name-branch/; handle both shapes.
SRC_DIR=""
for candidate in "$WORKDIR/${REPO_NAME}-${BRANCH#refs/heads/}/tools/web_fetch" \
                 "$WORKDIR/${REPO_NAME}-$BRANCH/tools/web_fetch"; do
    if [ -d "$candidate" ]; then
        SRC_DIR="$candidate"
        break
    fi
done
[ -n "$SRC_DIR" ] || die "Expected source directory not found in archive."

# --- 4. Build ----------------------------------------------------------------
log "Building web_fetch ..."
(
    cd "$SRC_DIR"
    go build -ldflags="-s -w" -o web_fetch .
)

# --- 5. Install --------------------------------------------------------------
log "Installing web_fetch to $BINDIR/web_fetch ..."
$SUDO mkdir -p "$BINDIR"
$SUDO install -m 755 "$SRC_DIR/web_fetch" "$BINDIR/web_fetch"

log "Done."
log "Run:   $BINDIR/web_fetch --version"
log "Example: $BINDIR/web_fetch https://example.com"
