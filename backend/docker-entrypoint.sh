#!/bin/bash
# ── GnuKontrolR Panel Entrypoint ──────────────────────────────────────────────
# Starts cron daemon, then drops to the panelapi user and execs the CMD.
set -e

echo "[entrypoint] Starting cron daemon..."
cron -f &

# Volumes from older images can belong to another user ID
chown -R panelapi:panelapi /app/data
chown -R panelapi /etc/opendkim/keys

echo "[entrypoint] Dropping to panelapi, executing: $*"
exec su -s /bin/bash -p panelapi -c "exec $*"
