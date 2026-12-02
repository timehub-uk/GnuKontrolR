"""Integration tests for the PGP subsystem — per-user key provisioning,
superadmin endorsement, and PGP-signed backup round-trip."""

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
os.environ.setdefault("ENCRYPTION_KEY", "testonly")
os.environ.setdefault("ENCRYPTION_SALT", "test-salt-aabbccdd")
os.environ.setdefault("ENVIRONMENT", "dev")

from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from app.database import Base
from app.models.pgp_key import UserPgpKey
from app.models.user import Role, User
from app.pgp_service import ensure_user_pgp_key, get_superadmin_key, get_user_pgp_key
from app import pgp


class TestPgpLifecycle(unittest.TestCase):
    def _run(self, coro):
        return asyncio.run(coro)

    def _setup(self):
        tmp = tempfile.mkdtemp()
        engine = create_async_engine(f"sqlite+aiosqlite:///{Path(tmp) / 't.db'}")
        return engine, async_sessionmaker(engine, expire_on_commit=False)

    def test_superadmin_then_user_key_with_endorsement(self):
        async def run():
            engine, Session = self._setup()
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)

            async with Session() as db:
                # Superadmin (first user)
                sa = User(
                    username="root",
                    email="root@example.com",
                    hashed_password="x",
                    role=Role.superadmin,
                )
                db.add(sa)
                await db.commit()
                await db.refresh(sa)
                sa_key = await ensure_user_pgp_key(db, sa)
                self.assertIsNotNone(sa_key)
                self.assertEqual(len(sa_key.fingerprint), 40)
                self.assertTrue(
                    sa_key.public_key.startswith("-----BEGIN PGP PUBLIC KEY BLOCK-----")
                )
                self.assertTrue(
                    sa_key.private_key_enc.startswith(
                        "-----BEGIN PGP PRIVATE KEY BLOCK-----"
                    )
                )
                self.assertIsNone(sa_key.endorsement_sig)  # master key is not endorsed

                # Normal user — endorsed by superadmin
                alice = User(
                    username="alice",
                    email="alice@example.com",
                    hashed_password="x",
                    role=Role.user,
                )
                db.add(alice)
                await db.commit()
                await db.refresh(alice)
                alice_key = await ensure_user_pgp_key(db, alice)
                self.assertIsNotNone(alice_key)
                self.assertNotEqual(alice_key.fingerprint, sa_key.fingerprint)
                self.assertIsNotNone(alice_key.endorsement_sig)
                self.assertTrue(
                    alice_key.endorsement_sig.startswith(
                        "-----BEGIN PGP SIGNATURE-----"
                    )
                )
                self.assertEqual(alice_key.endorsed_by, sa.id)

                # Idempotent: second call returns the same record
                again = await ensure_user_pgp_key(db, alice)
                self.assertEqual(again.id, alice_key.id)

                # get_superadmin_key returns the master key
                fetched = await get_superadmin_key(db)
                self.assertEqual(fetched.id, sa_key.id)

            await engine.dispose()

        self._run(run())

    def test_backup_sign_and_encrypt_roundtrip(self):
        async def run():
            engine, Session = self._setup()
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)

            async with Session() as db:
                sa = User(
                    username="root",
                    email="root@example.com",
                    hashed_password="x",
                    role=Role.superadmin,
                )
                db.add(sa)
                await db.commit()
                await db.refresh(sa)
                sa_key = await ensure_user_pgp_key(db, sa)

                secrets = {"SECRET_KEY": "a" * 40, "DB_ENCRYPTION_KEY": "b" * 40}
                plaintext = json.dumps(secrets, sort_keys=True).encode("utf-8")

                # Sign + encrypt with the superadmin's key + a password.
                key_file = pgp.pgp_sign_and_encrypt(
                    plaintext, "backup password", sa_key.private_key_enc
                )
                self.assertTrue(key_file.startswith("-----BEGIN PGP MESSAGE-----"))

                # Decrypt back.
                restored = pgp.pgp_symmetric_decrypt(key_file, "backup password")
                self.assertEqual(json.loads(restored.decode("utf-8")), secrets)

                # Wrong password fails.
                with self.assertRaises(Exception):
                    pgp.pgp_symmetric_decrypt(key_file, "wrong password")

            await engine.dispose()

        self._run(run())


if __name__ == "__main__":
    unittest.main()
