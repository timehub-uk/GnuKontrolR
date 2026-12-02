"""
Idempotent data migrations for at-rest encryption backfill.

Runs once at startup (from ``database.init_db``). Migrates pre-existing
plaintext PII columns to the new AES-256-GCM ``enc2:`` format and backfills the
keyed-HMAC blind-index columns so login/email-uniqueness keep working without
persisting plaintext.

Safe to run repeatedly: any row already encrypted (``enc2:``/``enc:``) or
already hashed is skipped. Hash backfill is independent of encryption state so
rows that are already encrypted but missing a hash still get one.
"""

from __future__ import annotations

import logging
import secrets

from sqlalchemy import text

from app.encrypt import blind_index, decrypt_field, encrypt_field

log = logging.getLogger("webpanel.migrate")

_ENC_PREFIXES = ("enc2:", "enc:")


def _is_encrypted(value: str | None) -> bool:
    return bool(value) and value.startswith(_ENC_PREFIXES)


def _plaintext(value: str | None, context: str) -> str | None:
    """Return the plaintext for a stored value (idempotent on plaintext)."""
    if not value:
        return None
    plain = decrypt_field(value, context=context)
    return None if plain == "[decryption error]" else plain


async def _backfill_column(conn, table: str, column: str, context: str) -> int:
    """Encrypt plaintext values in a single column. Returns rows migrated."""
    # Columns are known-safe identifiers (hardcoded below, not user input).
    res = await conn.execute(text(f'SELECT id, "{column}" FROM "{table}"'))
    migrated = 0
    for row in res.fetchall():
        row_id, value = row[0], row[1]
        if value and not _is_encrypted(value):
            await conn.execute(
                text(f'UPDATE "{table}" SET "{column}" = :v WHERE id = :id'),
                {"v": encrypt_field(value, context=context), "id": row_id},
            )
            migrated += 1
    return migrated


async def run_data_migrations(conn) -> dict:
    """Backfill encryption + blind indexes. Returns per-table migration counts."""
    counts: dict = {}

    # ── users: username/email → enc2: + blind-index hash ─────────────────────
    res = await conn.execute(
        text("SELECT id, username, email, username_hash, email_hash FROM users")
    )
    users_migrated = 0
    for uid, username, email, username_hash, email_hash in res.fetchall():
        sets: list[str] = []
        params: dict = {}

        # Encrypt plaintext values for storage.
        if username and not _is_encrypted(username):
            sets.append("username = :u")
            params["u"] = encrypt_field(username, context="users.username")
        if email and not _is_encrypted(email):
            sets.append("email = :e")
            params["e"] = encrypt_field(email, context="users.email")

        # Backfill hash whenever NULL — independent of encryption state — using
        # the decrypted plaintext so the hash maps the real value.
        plain_username = _plaintext(username, "users.username")
        plain_email = _plaintext(email, "users.email")
        if plain_username and not username_hash:
            sets.append("username_hash = :uh")
            params["uh"] = blind_index(plain_username)
        if plain_email and not email_hash:
            sets.append("email_hash = :eh")
            params["eh"] = blind_index(plain_email, lowercase=True)

        if sets:
            params["id"] = uid
            await conn.execute(
                text(f"UPDATE users SET {', '.join(sets)} WHERE id = :id"), params
            )
            users_migrated += 1
    counts["users"] = users_migrated

    # ── domains: acme_email + container_api_token → enc2: ────────────────────
    domains_migrated = 0
    res = await conn.execute(
        text("SELECT id, acme_email, container_api_token FROM domains")
    )
    for did, acme_email, api_token in res.fetchall():
        sets = []
        params = {}
        if acme_email and not _is_encrypted(acme_email):
            sets.append("acme_email = :e")
            params["e"] = encrypt_field(acme_email, context="domains.acme_email")
        if not api_token:
            # Legacy domain with no per-domain token: issue a random one so it
            # never falls back to the shared global CONTAINER_API_TOKEN.
            sets.append("container_api_token = :t")
            params["t"] = encrypt_field(
                secrets.token_urlsafe(32), context="domains.container_api_token"
            )
        elif not _is_encrypted(api_token):
            sets.append("container_api_token = :t")
            params["t"] = encrypt_field(
                api_token, context="domains.container_api_token"
            )
        if sets:
            params["id"] = did
            await conn.execute(
                text(f"UPDATE domains SET {', '.join(sets)} WHERE id = :id"), params
            )
            domains_migrated += 1
    counts["domains"] = domains_migrated

    # ── consent_records: ip_address + user_agent → enc2: ─────────────────────
    consent_migrated = 0
    res = await conn.execute(
        text("SELECT id, ip_address, user_agent FROM consent_records")
    )
    for cid, ip_address, user_agent in res.fetchall():
        sets = []
        params = {}
        if ip_address and not _is_encrypted(ip_address):
            sets.append("ip_address = :ip")
            params["ip"] = encrypt_field(ip_address, context="consent.ip_address")
        if user_agent and not _is_encrypted(user_agent):
            sets.append("user_agent = :ua")
            params["ua"] = encrypt_field(user_agent, context="consent.user_agent")
        if sets:
            params["id"] = cid
            await conn.execute(
                text(f"UPDATE consent_records SET {', '.join(sets)} WHERE id = :id"),
                params,
            )
            consent_migrated += 1
    counts["consent_records"] = consent_migrated

    # ── ai_activity_log: message → enc2: ─────────────────────────────────────
    ai_migrated = await _backfill_column(
        conn, "ai_activity_log", "message", "ai_activity_log.message"
    )
    counts["ai_activity_log"] = ai_migrated

    # ── Enforce uniqueness on the blind-index columns (existing DBs lack the
    #    ORM-level unique constraint when the columns were added dynamically).
    #    Failure is loud (ERROR) — a collision means duplicate identifiers
    #    survive, which an operator must resolve by hand. ────────────────────
    for name, col in (
        ("uq_users_username_hash", "username_hash"),
        ("uq_users_email_hash", "email_hash"),
    ):
        try:
            await conn.execute(
                text(f"CREATE UNIQUE INDEX IF NOT EXISTS {name} ON users({col})")
            )
        except Exception as exc:  # noqa: BLE001
            log.error(
                "Could not create unique index %s on users(%s): %s — "
                "duplicate %s values may exist; resolve manually.",
                name,
                col,
                exc,
                col,
            )

    if any(counts.values()):
        log.info("Data migration (at-rest encryption backfill) applied: %s", counts)
    return counts
