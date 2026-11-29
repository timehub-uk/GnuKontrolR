"""SQLite database setup with SQLAlchemy async."""

import logging
import os
import re
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from sqlalchemy import event, text
from sqlalchemy.pool import NullPool
from pathlib import Path

log = logging.getLogger(__name__)

DB_PATH = Path(__file__).parent.parent / "data" / "webpanel.db"
DB_PATH.parent.mkdir(exist_ok=True)

# Optional at-rest encryption via SQLCipher.
# Set DB_ENCRYPTION_KEY in .env to enable. Requires sqlcipher3 (pip install sqlcipher3)
# and the system SQLCipher library. Falls back to plain SQLite with a warning if unavailable.
_DB_ENCRYPTION_KEY = os.environ.get("DB_ENCRYPTION_KEY", "").strip()

if _DB_ENCRYPTION_KEY:
    try:
        import sqlcipher3  # noqa: F401

        _SQLCIPHER_AVAILABLE = True
    except ImportError:
        _SQLCIPHER_AVAILABLE = False
        log.warning(
            "DB_ENCRYPTION_KEY is set but sqlcipher3 is not installed. "
            "Falling back to unencrypted SQLite. Install sqlcipher3 and the "
            "system SQLCipher library for at-rest encryption. "
            "Alternative: use LUKS/dm-crypt volume encryption."
        )
else:
    _SQLCIPHER_AVAILABLE = False

if _DB_ENCRYPTION_KEY and _SQLCIPHER_AVAILABLE:
    # SQLCipher URI: sqlite+sqlcipher:// with key pragma
    DATABASE_URL = f"sqlite+sqlcipher:///{DB_PATH}"
    log.info("Database at-rest encryption ENABLED (SQLCipher).")
else:
    DATABASE_URL = f"sqlite+aiosqlite:///{DB_PATH}"
    if _DB_ENCRYPTION_KEY:
        log.warning(
            "Database at-rest encryption requested but unavailable — using plain SQLite."
        )

engine = create_async_engine(
    DATABASE_URL,
    echo=False,
    poolclass=NullPool,
    connect_args={"check_same_thread": False},
)

# For SQLCipher, set the key on connect
if _DB_ENCRYPTION_KEY and _SQLCIPHER_AVAILABLE:

    @event.listens_for(engine.sync_engine, "connect")
    def _set_sqlcipher_key(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute(f"PRAGMA key = '{_DB_ENCRYPTION_KEY}'")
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

    async with engine.begin() as conn:
        await conn.execute(text("PRAGMA journal_mode=WAL"))
        await conn.execute(text("PRAGMA busy_timeout=5000"))
        await conn.run_sync(Base.metadata.create_all)
        await _run_column_migrations(conn)
