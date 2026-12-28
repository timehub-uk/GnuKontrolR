"""SQLite database setup with SQLAlchemy async."""

import fcntl
import logging
import os
import re
import sys
from contextlib import contextmanager

# Optional at-rest encryption via SQLCipher.
# Set DB_ENCRYPTION_KEY in .env to enable. Requires sqlcipher3 (pip install sqlcipher3).
# Falls back to plain SQLite with a warning if the key is unset or sqlcipher3 unavailable.
_DB_ENCRYPTION_KEY = os.environ.get("DB_ENCRYPTION_KEY", "").strip()

_SQLCIPHER_AVAILABLE = False
if _DB_ENCRYPTION_KEY:
    try:
        import sqlcipher3  # noqa: F401

        # Monkey-patch sqlite3 so aiosqlite uses SQLCipher under the hood.
        sys.modules["sqlite3"] = sqlcipher3
        _SQLCIPHER_AVAILABLE = True
        log_msg = "Database at-rest encryption ENABLED (SQLCipher)."
    except ImportError:
        log_msg = "DB_ENCRYPTION_KEY is set but sqlcipher3 is not installed. Falling back to plain SQLite."
else:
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

DB_PATH = Path(os.environ.get("PANEL_DB_PATH") or Path(__file__).parent.parent / "data" / "webpanel.db")
DB_PATH.parent.mkdir(parents=True, exist_ok=True)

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


from sqlalchemy.types import TypeDecorator, String
from app.encrypt import encrypt_field, decrypt_field


class EncryptedString(TypeDecorator):
    """Automatically encrypt string fields at rest using Fernet."""

    impl = String
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is not None:
            return encrypt_field(value)
        return value

    def process_result_value(self, value, dialect):
        if value is not None:
            return decrypt_field(value)
        return value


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


@contextmanager
def startup_lock():
    """Let one process at a time prepare the database. Both API workers start together."""
    with open(f"{DB_PATH}.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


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
    )  # noqa

    with startup_lock():
        await _create_schema()


async def _create_schema():
    async with engine.begin() as conn:
        await conn.execute(text("PRAGMA journal_mode=WAL"))
        await conn.execute(text("PRAGMA busy_timeout=5000"))
        await conn.run_sync(Base.metadata.create_all)
        await _run_column_migrations(conn)
        # create_all does not add indexes to a table that already exists
        await conn.execute(text("CREATE INDEX IF NOT EXISTS ix_domains_owner_id ON domains (owner_id)"))
