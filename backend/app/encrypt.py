"""
At-rest encryption utility for sensitive PII fields.

Current cipher (new writes): AES-256-GCM via `crypto_core` (FIPS-approvable),
prefix `enc2:`, with optional per-field AAD context binding.

Legacy cipher (reads only): Fernet (AES-128-CBC + HMAC-SHA256), prefix `enc:`.
Kept solely to decrypt data written before the AES-256-GCM migration. New writes
never use Fernet.

Usage:
    from app.encrypt import encrypt_field, decrypt_field, blind_index

    # Store:  encrypted = encrypt_field("sensitive data", context="users.email")
    # Retrieve: plaintext = decrypt_field(encrypted, context="users.email")
"""

from __future__ import annotations

import base64
import logging
import os
from pathlib import Path

from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from app.crypto_core import (
    aead_decrypt,
    aead_encrypt,
    blind_index as _blind_index,
    derive_subkeys,
    is_weak_secret,
)

log = logging.getLogger("webpanel")

# ── Key material ──────────────────────────────────────────────────────────────
# H10: ENCRYPTION_KEY is the primary key material (separate from SECRET_KEY).
_ENCRYPTION_KEY = os.environ.get("ENCRYPTION_KEY", "") or os.environ.get(
    "SECRET_KEY", ""
)
if not _ENCRYPTION_KEY:
    log.critical("FATAL: Neither ENCRYPTION_KEY nor SECRET_KEY is set.")
    raise SystemExit("Refusing to start without an encryption key.")

_IS_PRODUCTION = os.environ.get("ENVIRONMENT", "").lower() == "production"

if _IS_PRODUCTION and is_weak_secret(_ENCRYPTION_KEY):
    log.critical(
        "FATAL: ENCRYPTION_KEY is a placeholder/weak value in production. "
        "Set a strong random ENCRYPTION_KEY (>=16 chars, not a template value)."
    )
    raise SystemExit("Refusing to start with a weak ENCRYPTION_KEY in production.")

# H12: ENCRYPTION_SALT is required — fail if not set (no hardcoded fallback).
_ENCRYPTION_SALT = os.environ.get("ENCRYPTION_SALT", "")
if not _ENCRYPTION_SALT:
    if _IS_PRODUCTION:
        log.critical(
            "FATAL: ENCRYPTION_SALT is not set in production. "
            "Set a random 32-char hex string in .env ."
        )
        raise SystemExit("Refusing to start without ENCRYPTION_SALT in production.")
    log.warning(
        "ENCRYPTION_SALT not set — generating ephemeral salt (keys will change on restart!)"
    )
    _SALT = _ENCRYPTION_KEY.encode()
else:
    if _IS_PRODUCTION and is_weak_secret(_ENCRYPTION_SALT):
        log.critical(
            "FATAL: ENCRYPTION_SALT is a placeholder/weak value in production. "
            "Set a strong random ENCRYPTION_SALT."
        )
        raise SystemExit("Refusing to start with a weak ENCRYPTION_SALT in production.")
    _SALT = _ENCRYPTION_SALT.encode()

# New (current) key material: AES-256-GCM field key + HMAC blind-index key.
_FIELD_ENC_KEY, _BLIND_KEY = derive_subkeys(_ENCRYPTION_KEY.encode(), _SALT)


# ── Current cipher: AES-256-GCM ───────────────────────────────────────────────
def encrypt_field(plaintext: str, context: str = "") -> str:
    """Encrypt a string field for at-rest storage (AES-256-GCM).

    Returns `enc2:<base64url(nonce||ciphertext||tag)>`. Empty input returns "".
    Never stores plaintext — raises on failure.
    """
    if not plaintext:
        return ""
    try:
        return "enc2:" + aead_encrypt(plaintext, _FIELD_ENC_KEY, aad=context)
    except Exception as e:  # noqa: BLE001
        log.error(
            "Encryption failed: %s — NOT storing plaintext (data leak prevented)", e
        )
        raise  # Never store plaintext — data leak prevention


def decrypt_field(ciphertext: str, context: str = "") -> str:
    """Decrypt a field encrypted with :func:`encrypt_field` or the legacy Fernet.

    Detects the prefix and dispatches:
      - `enc2:` → AES-256-GCM (current)
      - `enc:`  → legacy Fernet (migration)
      - none    → pass-through (not yet encrypted)
    On failure returns `[decryption error]` (matches historical behavior).
    """
    if not ciphertext:
        return ""
    if ciphertext.startswith("enc2:"):
        try:
            return aead_decrypt(ciphertext[5:], _FIELD_ENC_KEY, aad=context)
        except Exception as e:  # noqa: BLE001
            log.error("AES-256-GCM decryption failed (context=%s): %s", context, e)
            return "[decryption error]"
    if ciphertext.startswith("enc:"):
        return _legacy_decrypt(ciphertext)
    return ciphertext  # not encrypted yet (migration in progress)


def is_encrypted(value: str) -> bool:
    """Return True if *value* is encrypted (either current or legacy format)."""
    if not value:
        return False
    return value.startswith("enc2:") or value.startswith("enc:")


def blind_index(value: str, lowercase: bool = False) -> str:
    """Keyed-HMAC pseudonym of *value* (equality/lookup without plaintext)."""
    return _blind_index(value, _BLIND_KEY, lowercase=lowercase)


def encrypt_dict(data: dict, fields: list[str], context: str = "") -> dict:
    """Encrypt specified fields in a dictionary (for serialization)."""
    result = dict(data)
    for field in fields:
        if field in result and isinstance(result[field], str):
            result[field] = encrypt_field(
                result[field], context=f"{context}.{field}".strip(".")
            )
    return result


def decrypt_dict(data: dict, fields: list[str], context: str = "") -> dict:
    """Decrypt specified fields in a dictionary."""
    result = dict(data)
    for field in fields:
        if field in result and isinstance(result[field], str):
            result[field] = decrypt_field(
                result[field], context=f"{context}.{field}".strip(".")
            )
    return result


# ── Legacy Fernet (read-only, for migration) ──────────────────────────────────
# Legacy salt used before ENCRYPTION_SALT existed (commit 3eb59cb).
_LEGACY_SALT = b"gnukontrolr-encryption-salt-v1"


def _make_legacy_fernet(key: str, salt: bytes) -> Fernet:
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=600000,
    )
    return Fernet(base64.urlsafe_b64encode(kdf.derive(key.encode())))


# Current-key legacy cipher (pre-ENCRYPTION_SALT deployment, current key material).
_legacy_cipher = _make_legacy_fernet(_ENCRYPTION_KEY, _LEGACY_SALT)

# Try to read the vault secret key — the setup script may have generated a unique
# SECRET_KEY in /run/secrets/env/main.env differing from the .env value.
_VAULT_SECRET_KEY = None
try:
    _vault_env = Path("/run/secrets/env/main.env")
    if _vault_env.exists():
        for line in _vault_env.read_text().splitlines():
            if line.startswith("SECRET_KEY="):
                _VAULT_SECRET_KEY = line.split("=", 1)[1].strip()
                break
except Exception:  # noqa: BLE001
    pass

_legacy_ciphers = None


def _init_legacy_ciphers():
    """Build the ordered list of legacy Fernet ciphers to try on decrypt."""
    global _legacy_ciphers
    if _legacy_ciphers is not None:
        return
    keys_to_try = [_ENCRYPTION_KEY]
    if _VAULT_SECRET_KEY and _VAULT_SECRET_KEY != _ENCRYPTION_KEY:
        keys_to_try.append(_VAULT_SECRET_KEY)
    ciphers = []
    for key in keys_to_try:
        ciphers.append(_make_legacy_fernet(key, _LEGACY_SALT))
        if _ENCRYPTION_SALT:
            ciphers.append(_make_legacy_fernet(key, _ENCRYPTION_SALT.encode()))
        # Pre-ENCRYPTION_SALT dev deployments used ENCRYPTION_KEY itself as the salt.
        ciphers.append(_make_legacy_fernet(key, key.encode()))
    _legacy_ciphers = ciphers


def _legacy_decrypt(ciphertext: str) -> str:
    """Decrypt a legacy `enc:` Fernet value, trying all known keys/salts."""
    data = ciphertext[4:]  # strip 'enc:'
    # Fast path: current key + legacy hardcoded salt.
    try:
        return _legacy_cipher.decrypt(data.encode()).decode()
    except Exception:  # noqa: BLE001
        pass
    _init_legacy_ciphers()
    for c in _legacy_ciphers:
        try:
            return c.decrypt(data.encode()).decode()
        except Exception:  # noqa: BLE001
            continue
    log.error("Decryption failed — tried all known legacy keys")
    return "[decryption error]"
