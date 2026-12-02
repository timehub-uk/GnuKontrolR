"""SQLite database setup with SQLAlchemy async."""

import logging
import os
import re
import sys

# At-rest encryption via SQLCipher (mandatory in production).
# Set DB_ENCRYPTION_KEY in .env to enable. Requires sqlcipher3 (pip install sqlcipher3).
# Production fails CLOSED: refuses to start with a plaintext database.
_DB_ENCRYPTION_KEY = os.environ.get("DB_ENCRYPTION_KEY", "").strip()
_IS_PRODUCTION = os.environ.get("ENVIRONMENT", "").lower() == "production"

if _DB_ENCRYPTION_KEY and _IS_PRODUCTION:
    from app.crypto_core import is_weak_secret

    if is_weak_secret(_DB_ENCRYPTION_KEY):
        raise SystemExit(
            "FATAL: DB_ENCRYPTION_KEY is a placeholder/weak value in production. "
            "Set a strong random DB_ENCRYPTION_KEY."
        )

_SQLCIPHER_AVAILABLE = False
if _DB_ENCRYPTION_KEY:
    try:
        import sqlcipher3  # noqa: F401

        # Monkey-patch sqlite3 so aiosqlite uses SQLCipher under the hood.
        sys.modules["sqlite3"] = sqlcipher3
        _SQLCIPHER_AVAILABLE = True
        log_msg = "Database at-rest encryption ENABLED (SQLCipher)."
    except ImportError:
        if _IS_PRODUCTION:
            raise SystemExit(
                "FATAL: DB_ENCRYPTION_KEY is set but sqlcipher3 is not installed. "
                "Refusing to start with a plaintext database in production."
            )
        log_msg = "DB_ENCRYPTION_KEY is set but sqlcipher3 is not installed. Falling back to plain SQLite (dev only)."
else:
    if _IS_PRODUCTION:
        raise SystemExit(
            "FATAL: DB_ENCRYPTION_KEY is not set in production. "
            "Refusing to start with a plaintext database."
        )
    log_msg = None

from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from sqlalchemy import event, text
from sqlalchemy.pool import NullPool
from pathlib import Path
import aiosqlite  # noqa: E402  (imported after optional sqlite3 patch)

log = logging.getLogger(__name__)
if log_msg:
    log.info(log_msg) if _SQLCIPHER_AVAILABLE else log.warning(log_msg)

DB_PATH = Path(__file__).parent.parent / "data" / "webpanel.db"
DB_PATH.parent.mkdir(exist_ok=True)

DATABASE_URL = f"sqlite+aiosqlite:///{DB_PATH}"

engine = create_async_engine(
    DATABASE_URL,
    echo=False,
    poolclass=NullPool,
    connect_args={"check_same_thread": False},
)

# For SQLCipher, set the key on every new connection.
if _DB_ENCRYPTION_KEY and _SQLCIPHER_AVAILABLE:

    @event.listens_for(engine.sync_engine, "connect")
    def _set_sqlcipher_key(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        safe_key = _DB_ENCRYPTION_KEY.replace(chr(39), chr(39) * 2)
        cursor.execute("PRAGMA key = '" + safe_key + "'")
        cursor.close()


# Ensure every new connection gets WAL mode + busy_timeout.
@event.listens_for(engine.sync_engine, "connect")
def _set_sqlite_pragmas(dbapi_connection, connection_record):
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA busy_timeout=5000")
    cursor.execute("PRAGMA synchronous=NORMAL")
    cursor.close()


AsyncSessionLocal = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


from sqlalchemy.types import TypeDecorator, String, Text
from app.encrypt import encrypt_field, decrypt_field, blind_index


class EncryptedString(TypeDecorator):
    """Automatically encrypt string fields at rest using AES-256-GCM.

    *context* (optional) is an AAD binding tag (e.g. ``users.email``) that ties
    each ciphertext to its column, preventing cross-field ciphertext swapping.
    """

    impl = String
    cache_ok = True

    def __init__(self, *args, context: str = "", **kwargs):
        super().__init__(*args, **kwargs)
        self.context = context

    def process_bind_param(self, value, dialect):
        if value is not None:
            return encrypt_field(value, context=self.context)
        return value

    def process_result_value(self, value, dialect):
        if value is not None:
            return decrypt_field(value, context=self.context)
        return value


class LargeEncryptedText(TypeDecorator):
    """Like :class:`EncryptedString` but backed by TEXT for large payloads
    (e.g. AI activity log messages)."""

    impl = Text
    cache_ok = True

    def __init__(self, *args, context: str = "", **kwargs):
        super().__init__(*args, **kwargs)
        self.context = context

    def process_bind_param(self, value, dialect):
        if value is not None:
            return encrypt_field(value, context=self.context)
        return value

    def process_result_value(self, value, dialect):
        if value is not None:
            return decrypt_field(value, context=self.context)
        return value


class BlindIndexString(TypeDecorator):
    """Stores a keyed-HMAC pseudonym of the value for equality/lookup.

    One-way: the plaintext is never recoverable from the stored value. Use for
    columns that must be queried by exact value (login username, email
    uniqueness) without persisting the plaintext.
    """

    impl = String
    cache_ok = True

    def __init__(self, *args, lowercase: bool = False, **kwargs):
        super().__init__(*args, **kwargs)
        self.lowercase = lowercase

    def process_bind_param(self, value, dialect):
        if value is None or value == "":
            return None
        if isinstance(value, str) and value.startswith("bidx:"):
            return value  # already hashed
        return blind_index(value, lowercase=self.lowercase)

    def process_result_value(self, value, dialect):
        return value  # one-way hash; no reverse


async def get_db():
    async with AsyncSessionLocal() as session:
        yield session


_IDENTIFIER_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")


def _validate_id(name: str, label: str) -> None:
    if not _IDENTIFIER_RE.match(name):
        raise ValueError(f"Invalid {label}: {name!r}")


async def _run_column_migrations(conn) -> None:
    for table_name, table in Base.metadata.tables.items():
        _validate_id(table_name, "table name")
        table_check = await conn.execute(
            text("SELECT name FROM sqlite_master WHERE type='table' AND name = :name"),
            {"name": table_name},
        )
        if not table_check.fetchone():
            continue
        res = await conn.execute(text(f"PRAGMA table_info({table_name})"))
        existing_cols = {row[1] for row in res.fetchall()}
        for col_name, col in table.columns.items():
            if col_name not in existing_cols:
                _validate_id(col_name, "column name")
                t_str = str(col.type).upper()
                sql_type = "TEXT"
                if "INT" in t_str or "BOOL" in t_str:
                    sql_type = "INTEGER"
                elif "FLOAT" in t_str or "DECIMAL" in t_str or "REAL" in t_str:
                    sql_type = "REAL"
                default_clause = ""
                if col.default is not None:
                    if hasattr(col.default, "arg") and not callable(col.default.arg):
                        val = col.default.arg
                        if isinstance(val, bool):
                            val = 1 if val else 0
                        if isinstance(val, (int, float)):
                            default_clause = f" DEFAULT {val}"
                        else:
                            default_clause = f" DEFAULT '{val}'"
                    elif col.type.__class__.__name__ == "Boolean":
                        default_clause = " DEFAULT 0"
                ddl = f"ALTER TABLE {table_name} ADD COLUMN {col_name} {sql_type}{default_clause}"
                log.info("Applying dynamic DB migration: %s", ddl)
                await conn.execute(text(ddl))


async def init_db():
    from app.models import (
        user,
        domain,
        container_port,
        request_log,
        ai_provider,
        app_cache,
        installed_app,
        notification,
        fail2ban,
        domain_ip_rule,
        country_data,
        scanner,
        email_security,
        site_backup,
        ai_session,
        setup,
        mfa_device,
        consent,
        data_subject_request,
        breach_notification,
        data_processing,
        password_policy,
        secondary_service,
        secondary_service_blob,
        pgp_key,
    )  # noqa

    async with engine.begin() as conn:
        await conn.execute(text("PRAGMA journal_mode=WAL"))
        await conn.execute(text("PRAGMA busy_timeout=5000"))
        await conn.run_sync(Base.metadata.create_all)
        await _run_column_migrations(conn)

        # Backfill at-rest encryption + blind indexes for pre-existing rows.
        from app.migrations import run_data_migrations

        await run_data_migrations(conn)
