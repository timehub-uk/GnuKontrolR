#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
# GnuKontrolR — Installer
# Usage: curl -sSL https://raw.githubusercontent.com/timehub-uk/GnuKontrolR/master/get.sh | sudo bash
#   or:  sudo bash get.sh
# ─────────────────────────────────────────────────────────────────────────────

set -euo pipefail

INSTALL_DIR="${INSTALL_DIR:-/opt/gnukontrolr}"
REPO_URL="https://github.com/timehub-uk/GnuKontrolR.git"

# ─── Bootstrap: if not running from inside the install dir, clone first ──────
# When piped from curl, $0 is "bash" — not a path to a file in the repo.
if [[ "$0" != "$INSTALL_DIR/get.sh" ]]; then
  [[ $EUID -eq 0 ]] || { echo "Run as root: curl ... | sudo bash" >&2; exit 1; }
  command -v git  &>/dev/null || { apt-get update -qq && apt-get install -y -qq git; }
  command -v curl &>/dev/null || { apt-get update -qq && apt-get install -y -qq curl; }
  if [[ -d "$INSTALL_DIR/.git" ]]; then
    echo "Updating existing install at $INSTALL_DIR..."
    git -C "$INSTALL_DIR" pull --ff-only --autostash
  else
    echo "Cloning GnuKontrolR to $INSTALL_DIR..."
    mkdir -p "$(dirname "$INSTALL_DIR")"
    git clone "$REPO_URL" "$INSTALL_DIR"
  fi
  export INSTALL_DIR
  exec bash "$INSTALL_DIR/get.sh"
fi

# ─── Running from inside the repo — setup.sh does the installation ───────────
cd "$INSTALL_DIR"
if [[ -f .env ]]; then
  echo "Existing installation found — updating it."
  exec bash setup.sh update
fi
# When piped from curl, stdin is this script. The installer asks questions.
exec bash setup.sh install </dev/tty
