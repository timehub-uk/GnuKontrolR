#!/usr/bin/env bash
# ── GnuKontrolR — Plaintext SQLite → SQLCipher conversion ─────────────────────
# One-time migration for existing installs whose webpanel.db predates SQLCipher
# whole-database encryption. Converts the DB in place to an encrypted DB using
# the configured DB_ENCRYPTION_KEY, with a backup of the original.
#
# Usage (as root, panel stopped):
#   bash convert-db-to-sqlcipher.sh <db_path> <db_encryption_key>
#
# Requires the `sqlcipher` CLI (installed with sqlcipher3 or libsqlcipher).
# A backup is written to <db_path>.plaintext-backup before conversion.
#
# ──────────────────────────────────────────────────────────────────────────────
set -euo pipefail

DB_PATH="${1:?Usage: convert-db-to-sqlcipher.sh <db_path> <key>}"
DB_KEY="${2:?Usage: convert-db-to-sqlcipher.sh <db_path> <key>}"

if [[ ! -f "$DB_PATH" ]]; then
	echo "ERROR: database not found at $DB_PATH" >&2
	exit 1
fi

# Detect an already-encrypted DB: SQLCipher files do NOT start with the plaintext
# "SQLite format 3\0" magic.
MAGIC="$(head -c 16 "$DB_PATH" 2>/dev/null | tr -d '\0')"
if [[ "$MAGIC" != "SQLite format 3" ]]; then
	echo "Database is already encrypted (no plaintext SQLite magic header) — nothing to do."
	exit 0
fi

if ! command -v sqlcipher >/dev/null 2>&1; then
	echo "ERROR: 'sqlcipher' CLI not found. Install sqlcipher (e.g. 'apt-get install sqlcipher')." >&2
	exit 1
fi

BACKUP="${DB_PATH}.plaintext-backup.$(date +%s)"
cp -a "$DB_PATH" "$BACKUP"
echo "Backup written to $BACKUP"

TMP_ENC="${DB_PATH}.sqlcipher-tmp"
rm -f "$TMP_ENC"

# sqlcipher_export() copies schema + data into an encrypted database.
sqlcipher "$DB_PATH" <<SQL
PRAGMA key = '$DB_KEY';
ATTACH DATABASE '$TMP_ENC' AS encrypted KEY '$DB_KEY';
SELECT sqlcipher_export('encrypted');
DETACH DATABASE encrypted;
.quit
SQL

# Replace the original with the encrypted copy.
mv -f "$TMP_ENC" "$DB_PATH"
chmod 600 "$DB_PATH" 2>/dev/null || true

echo "Converted $DB_PATH to SQLCipher (key from DB_ENCRYPTION_KEY)."
echo "Keep the backup ($BACKUP) until you have verified startup."
