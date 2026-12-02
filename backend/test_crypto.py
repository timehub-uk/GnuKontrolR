"""
Crypto tests — AES-256-GCM field encryption, blind index, legacy Fernet migration,
and post-quantum hybrid (ML-KEM-768 + X25519) key encapsulation.
"""

import base64
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

os.environ.setdefault("ENCRYPTION_KEY", "testonly")
os.environ.setdefault("ENCRYPTION_SALT", "test-salt-aabbccdd")
os.environ.setdefault("ENVIRONMENT", "dev")

from app.encrypt import (
    encrypt_field,
    decrypt_field,
    is_encrypted,
    blind_index,
    encrypt_dict,
    decrypt_dict,
)
from app import crypto_core


class TestAes256GcmEncryption(unittest.TestCase):
    def test_roundtrip(self):
        plaintext = "sensitive@example.com"
        token = encrypt_field(plaintext, context="users.email")
        self.assertTrue(token.startswith("enc2:"))
        self.assertEqual(plaintext, decrypt_field(token, context="users.email"))

    def test_empty_input(self):
        self.assertEqual("", encrypt_field(""))
        self.assertEqual("", decrypt_field(""))

    def test_pass_through(self):
        self.assertEqual("plain", decrypt_field("plain"))

    def test_context_binding(self):
        token = encrypt_field("value", context="users.email")
        # Wrong context must fail (AAD mismatch) → "[decryption error]"
        self.assertEqual(
            "[decryption error]", decrypt_field(token, context="users.full_name")
        )

    def test_tamper_detection(self):
        token = encrypt_field("secret", context="users.email")
        raw = bytearray(base64.urlsafe_b64decode(token[5:]))
        raw[-1] ^= 0xFF  # flip a bit in the tag
        tampered = "enc2:" + base64.urlsafe_b64encode(bytes(raw)).decode()
        self.assertEqual(
            "[decryption error]", decrypt_field(tampered, context="users.email")
        )

    def test_is_encrypted(self):
        self.assertTrue(is_encrypted("enc2:abc"))
        self.assertTrue(is_encrypted("enc:abc"))
        self.assertFalse(is_encrypted("plain"))
        self.assertFalse(is_encrypted(""))


class TestBlindIndex(unittest.TestCase):
    def test_deterministic(self):
        a = blind_index("alice@example.com", lowercase=True)
        b = blind_index("alice@example.com", lowercase=True)
        self.assertEqual(a, b)

    def test_distinct(self):
        self.assertNotEqual(
            blind_index("alice@example.com", lowercase=True),
            blind_index("bob@example.com", lowercase=True),
        )

    def test_lowercase_normalization(self):
        a = blind_index("Alice@Example.com", lowercase=True)
        b = blind_index("alice@example.com", lowercase=True)
        self.assertEqual(a, b)

    def test_exact_case_sensitive(self):
        self.assertNotEqual(
            blind_index("Alice", lowercase=False),
            blind_index("alice", lowercase=False),
        )

    def test_prefixed(self):
        self.assertTrue(blind_index("x").startswith("bidx:"))


class TestLegacyFernetMigration(unittest.TestCase):
    def test_legacy_enc_decrypts(self):
        # Reconstruct a legacy Fernet value (pre-migration format) and confirm
        # decrypt_field still reads it via the legacy path.
        from cryptography.fernet import Fernet
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

        legacy_salt = b"gnukontrolr-encryption-salt-v1"
        kdf = PBKDF2HMAC(
            algorithm=hashes.SHA256(), length=32, salt=legacy_salt, iterations=600000
        )
        legacy = Fernet(
            base64.urlsafe_b64encode(kdf.derive(os.environ["ENCRYPTION_KEY"].encode()))
        )
        legacy_value = "enc:" + legacy.encrypt(b"legacy-data").decode()
        self.assertEqual("legacy-data", decrypt_field(legacy_value))


class TestDictEncryption(unittest.TestCase):
    def test_dict_roundtrip(self):
        data = {"username": "u1", "email": "u1@example.com", "age": 30}
        fields = ["email"]
        enc = encrypt_dict(data, fields, context="users")
        self.assertTrue(is_encrypted(enc["email"]))
        self.assertEqual("u1", enc["username"])
        self.assertEqual(data, decrypt_dict(enc, fields, context="users"))


class TestPasswordBackup(unittest.TestCase):
    def test_roundtrip(self):
        secrets = {
            "SECRET_KEY": "a" * 40,
            "ENCRYPTION_KEY": "b" * 40,
            "ENCRYPTION_SALT": "c" * 40,
            "DB_ENCRYPTION_KEY": "d" * 40,
        }
        key = crypto_core.create_password_backup(
            secrets, "correct horse battery staple"
        )
        self.assertEqual(
            secrets,
            crypto_core.restore_password_backup(key, "correct horse battery staple"),
        )

    def test_wrong_password_rejected(self):
        key = crypto_core.create_password_backup({"k": "v" * 20}, "right password")
        with self.assertRaises(Exception):
            crypto_core.restore_password_backup(key, "wrong password")

    def test_tamper_detected(self):
        key = crypto_core.create_password_backup({"k": "v" * 20}, "pw123456")
        raw = bytearray(base64.b64decode(key))
        raw[-1] ^= 0xFF
        tampered = base64.b64encode(bytes(raw)).decode()
        with self.assertRaises(Exception):
            crypto_core.restore_password_backup(tampered, "pw123456")


class TestPostQuantumHybrid(unittest.TestCase):
    def test_seal_open_roundtrip(self):
        kp = crypto_core.generate_pq_keypair()
        sealed = crypto_core.pq_seal(kp, b"backup-v1", b"my-dek-32-bytes-secret")
        self.assertEqual(
            b"my-dek-32-bytes-secret", crypto_core.pq_open(kp, b"backup-v1", sealed)
        )

    def test_wrong_info_fails(self):
        kp = crypto_core.generate_pq_keypair()
        sealed = crypto_core.pq_seal(kp, b"backup-v1", b"secret")
        with self.assertRaises(Exception):
            crypto_core.pq_open(kp, b"wrong-info", sealed)

    def test_serialization_roundtrip(self):
        kp = crypto_core.generate_pq_keypair()
        blob = crypto_core.pq_serialize_private(kp)
        kp2 = crypto_core.pq_deserialize_private(blob)
        sealed = crypto_core.pq_seal(kp, b"i", b"data")
        self.assertEqual(b"data", crypto_core.pq_open(kp2, b"i", sealed))

    def test_derive_subkeys(self):
        fk, bk = crypto_core.derive_subkeys(b"secret", b"salt")
        self.assertEqual(32, len(fk))
        self.assertEqual(32, len(bk))
        self.assertNotEqual(fk, bk)


if __name__ == "__main__":
    unittest.main()
