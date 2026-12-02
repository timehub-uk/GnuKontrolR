"""Regression tests for blind-index maintenance + migration backfill.

Covers the two defects found in review:
  1. `before_update` must refresh the blind index on username/email rename
     (otherwise GDPR erasure leaves a live pseudonym and the old login name).
  2. The migration must backfill a hash for rows that are already encrypted
     but missing the hash (independent of encryption state).
"""

import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
os.environ.setdefault("ENCRYPTION_KEY", "testonly")
os.environ.setdefault("ENCRYPTION_SALT", "test-salt-aabbccdd")
os.environ.setdefault("ENVIRONMENT", "dev")

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from app.database import Base
from app.encrypt import blind_index, encrypt_field
from app.migrations import run_data_migrations
from app.models.user import Role, User


class TestBlindIndexMaintenance(unittest.TestCase):
    def _run(self, coro):
        return asyncio.run(coro)

    def _engine(self, tmp):
        return create_async_engine(f"sqlite+aiosqlite:///{Path(tmp) / 't.db'}")

    def test_rename_refreshes_hash(self):
        async def run():
            tmp = tempfile.mkdtemp()
            engine = self._engine(tmp)
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            Session = async_sessionmaker(engine, expire_on_commit=False)
            async with Session() as s:
                u = User(
                    username="Alice",
                    email="alice@example.com",
                    hashed_password="x",
                    role=Role.user,
                )
                s.add(u)
                await s.commit()
                uid = u.id
            async with engine.connect() as conn:
                h = (
                    await conn.execute(
                        text("SELECT username_hash FROM users WHERE id=:i"), {"i": uid}
                    )
                ).scalar_one()
                self.assertEqual(h, blind_index("Alice"))
            async with Session() as s:
                u = await s.get(User, uid)
                u.username = "Bob"  # rename (same path as erasure anonymization)
                await s.commit()
            async with engine.connect() as conn:
                h = (
                    await conn.execute(
                        text("SELECT username_hash FROM users WHERE id=:i"), {"i": uid}
                    )
                ).scalar_one()
                self.assertEqual(h, blind_index("Bob"))
                self.assertNotEqual(h, blind_index("Alice"))
            await engine.dispose()

        self._run(run())

    def test_migration_hashes_encrypted_but_unhashed_row(self):
        async def run():
            tmp = tempfile.mkdtemp()
            engine = self._engine(tmp)
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            # Seed a row that is already encrypted but missing the hash.
            async with engine.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO users (id, username, email, username_hash, email_hash, hashed_password, role) "
                        "VALUES (1, :u, :e, NULL, NULL, 'x', 'user')"
                    ),
                    {
                        "u": encrypt_field("Carol", context="users.username"),
                        "e": encrypt_field("carol@example.com", context="users.email"),
                    },
                )
            async with engine.begin() as conn:
                await run_data_migrations(conn)
            async with engine.connect() as conn:
                h = (
                    await conn.execute(
                        text("SELECT username_hash FROM users WHERE id=1")
                    )
                ).scalar_one()
                self.assertEqual(h, blind_index("Carol"))
            await engine.dispose()

        self._run(run())


if __name__ == "__main__":
    unittest.main()
