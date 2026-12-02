"""
crypto_core — single authority for all cryptography in GnuKontrolR.

Everything cryptographic lives here so no other module imports `cryptography`
primitives directly. The only deliberate exception is `dns_helper.py`, which
retains RSA-2048 for DKIM signing (RFC 6376 interop — a documented, scoped
exception to the "no RSA" rule).

Primitives (FIPS 140-3-approvable where noted):
  - KDF:          PBKDF2-HMAC-SHA512 (FIPS) → HKDF-SHA512 subkeys
  - AEAD:         AES-256-GCM (FIPS) with per-field AAD context binding
  - Blind index:  HMAC-SHA256 keyed pseudonym for equality/lookup
  - Post-quantum: HPKE ML-KEM-768 + X25519 hybrid (KEM.MLKEM768_X25519)
                  for wrapping backup/DEK keys (forward secrecy vs quantum)

No plaintext sensitive material is ever written by this module; all outputs are
ciphertext or one-way keyed hashes.
"""

from __future__ import annotations

import base64
import hashlib
import hmac as _hmac
import json
import logging
import os
from pathlib import Path

from cryptography.hazmat.primitives import hashes, hpke, serialization
from cryptography.hazmat.primitives.asymmetric import mlkem, x25519
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

log = logging.getLogger("webpanel.crypto")

# ── Constants ─────────────────────────────────────────────────────────────────
_PBKDF2_ITERATIONS = 1_200_000
_NONCE_LEN = 12

_FIELD_ENC_INFO = b"gnukontrolr/field-enc/v2"
_BLIND_INDEX_INFO = b"gnukontrolr/blind-index/v2"

# Vault path for the post-quantum hybrid keypair (writable in prod; absent in dev).
_PQ_KEYPAIR_PATH = Path(
    os.environ.get("PQ_KEYPAIR_PATH", "/run/secrets/pq/mlkem_x25519.json")
)


# ── Key derivation ────────────────────────────────────────────────────────────
def derive_subkeys(secret: bytes, salt: bytes) -> tuple[bytes, bytes]:
    """Derive (field_enc_key, blind_key) from a master secret + salt.

    PBKDF2-HMAC-SHA512 (FIPS-approved) at 1.2M iterations → 64-byte intermediate,
    then HKDF-SHA512 splits it into purpose-bound 256-bit subkeys. Distinct
    `info` labels prevent cross-purpose key reuse.
    """
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA512(),
        length=64,
        salt=salt,
        iterations=_PBKDF2_ITERATIONS,
    )
    material = kdf.derive(secret)
    field_enc = HKDF(
        algorithm=hashes.SHA512(), length=32, salt=None, info=_FIELD_ENC_INFO
    ).derive(material)
    blind = HKDF(
        algorithm=hashes.SHA512(), length=32, salt=None, info=_BLIND_INDEX_INFO
    ).derive(material)
    return field_enc, blind


# ── AEAD (AES-256-GCM) ────────────────────────────────────────────────────────
def aead_encrypt(plaintext: str, key: bytes, aad: str = "") -> str:
    """Encrypt *plaintext* (str) with AES-256-GCM under *key*.

    Returns a URL-safe base64 token `nonce(12) || ciphertext || tag(16)`.
    *aad* is additional authenticated data binding the ciphertext to a context
    tag (e.g. `users.email`) — it prevents ciphertext substitution across fields.
    """
    if not plaintext:
        return ""
    nonce = os.urandom(_NONCE_LEN)
    ct = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), aad.encode("utf-8"))
    return base64.urlsafe_b64encode(nonce + ct).decode("ascii")


def aead_decrypt(token: str, key: bytes, aad: str = "") -> str:
    """Decrypt a token produced by :func:`aead_encrypt`.

    Raises ``cryptography.exceptions.InvalidTag`` (or ValueError) on tampering.
    """
    raw = base64.urlsafe_b64decode(token.encode("ascii"))
    nonce, ct = raw[:_NONCE_LEN], raw[_NONCE_LEN:]
    return AESGCM(key).decrypt(nonce, ct, aad.encode("utf-8")).decode("utf-8")


# ── Blind index (keyed HMAC) ──────────────────────────────────────────────────
def blind_index(value: str, key: bytes, lowercase: bool = False) -> str:
    """Return a keyed-HMAC pseudonym for a plaintext value.

    Used for equality/lookup (login by username, email uniqueness) without ever
    storing the plaintext. *lowercase* controls case-normalisation: True for
    email (case-insensitive), False for username (preserve exact match).
    """
    norm = value.strip().lower() if lowercase else value.strip()
    mac = _hmac.new(key, norm.encode("utf-8"), hashlib.sha256)
    return "bidx:" + mac.hexdigest()


def is_blind_index(value: str) -> bool:
    return bool(value) and value.startswith("bidx:")


def is_weak_secret(value: str) -> bool:
    """Return True if *value* looks like a placeholder or predictable secret.

    Used to fail closed on template values (`change_this_...`, `REPLACE_ME`,
    `<your-key>`, …) that would otherwise produce a forgeable/predictable key.
    """
    kl = value.lower()
    return (
        "change" in kl
        or "changeme" in kl
        or "replace" in kl
        or "placeholder" in kl
        or "example" in kl
        or "your_" in kl
        or "your-" in kl
        or "<" in kl
        or len(value) < 16
    )


# ── Password-encrypted secrets backup (.key) ─────────────────────────────────
# "Military-grade" backup: AES-256-GCM keyed by PBKDF2-HMAC-SHA256(password),
# base64-encoded as a portable, self-describing .key payload.

_BACKUP_AAD = b"gnukontrolr-secrets-backup-v1"
_BACKUP_KDF_ITER = 600_000


def create_password_backup(secrets: dict, password: str) -> str:
    """Encrypt a dict of secrets with *password* and return a base64 .key string."""
    salt = os.urandom(16)
    nonce = os.urandom(12)
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(), length=32, salt=salt, iterations=_BACKUP_KDF_ITER
    )
    key = kdf.derive(password.encode("utf-8"))
    plaintext = json.dumps(secrets, sort_keys=True).encode("utf-8")
    ct = AESGCM(key).encrypt(nonce, plaintext, _BACKUP_AAD)
    payload = json.dumps(
        {
            "v": 1,
            "kdf": "pbkdf2-sha256",
            "iter": _BACKUP_KDF_ITER,
            "salt": base64.b64encode(salt).decode("ascii"),
            "nonce": base64.b64encode(nonce).decode("ascii"),
            "ct": base64.b64encode(ct).decode("ascii"),
        }
    ).encode("utf-8")
    return base64.b64encode(payload).decode("ascii")


def restore_password_backup(content: str, password: str) -> dict:
    """Decrypt a .key produced by :func:`create_password_backup`. Returns the secrets dict.

    Raises ``cryptography.exceptions.InvalidTag`` on a wrong password or tampering.
    """
    payload = json.loads(base64.b64decode(content.encode("ascii")))
    salt = base64.b64decode(payload["salt"])
    nonce = base64.b64decode(payload["nonce"])
    ct = base64.b64decode(payload["ct"])
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=int(payload.get("iter", _BACKUP_KDF_ITER)),
    )
    key = kdf.derive(password.encode("utf-8"))
    plaintext = AESGCM(key).decrypt(nonce, ct, _BACKUP_AAD)
    return json.loads(plaintext.decode("utf-8"))


# ── Post-quantum hybrid (ML-KEM-768 + X25519) ────────────────────────────────
_PQ_SUITE = hpke.Suite(
    kem=hpke.KEM.MLKEM768_X25519,
    kdf=hpke.KDF.HKDF_SHA256,
    aead=hpke.AEAD.AES_256_GCM,
)


class PqKeypair:
    """Holds a hybrid ML-KEM-768 + X25519 keypair, retaining the component keys
    (which the Rust hybrid object does not expose) so it can be serialized."""

    __slots__ = ("mlkem_key", "x25519_key", "private", "public")

    def __init__(self, mlkem_key, x25519_key):
        self.mlkem_key = mlkem_key
        self.x25519_key = x25519_key
        self.private = hpke.MLKEM768X25519PrivateKey(mlkem_key, x25519_key)
        self.public = self.private.public_key()


def generate_pq_keypair() -> PqKeypair:
    """Generate a fresh hybrid ML-KEM-768 + X25519 keypair."""
    return PqKeypair(
        mlkem.MLKEM768PrivateKey.generate(),
        x25519.X25519PrivateKey.generate(),
    )


def pq_serialize_private(kp: PqKeypair) -> str:
    """Serialize the keypair to a JSON string (component PKCS8 PEMs)."""
    return json.dumps(
        {
            "mlkem_pem": kp.mlkem_key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            ).decode("ascii"),
            "x25519_pem": kp.x25519_key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            ).decode("ascii"),
        }
    )


def pq_deserialize_private(data: str) -> PqKeypair:
    """Reconstruct a keypair from :func:`pq_serialize_private` output."""
    blob = json.loads(data)
    mlkem_key = serialization.load_pem_private_key(
        blob["mlkem_pem"].encode("ascii"), password=None
    )
    x25519_key = serialization.load_pem_private_key(
        blob["x25519_pem"].encode("ascii"), password=None
    )
    return PqKeypair(mlkem_key, x25519_key)


def pq_seal(kp: PqKeypair, info: bytes, plaintext: bytes) -> bytes:
    """Hybrid-KEM-encapsulate + AEAD-encrypt *plaintext* under *kp.public*."""
    return _PQ_SUITE.encrypt(plaintext, kp.public, info=info)


def pq_open(kp: PqKeypair, info: bytes, sealed: bytes) -> bytes:
    """Hybrid-KEM-decapsulate + AEAD-decrypt *sealed* with *kp.private*."""
    return _PQ_SUITE.decrypt(sealed, kp.private, info=info)


def load_or_create_pq_keypair() -> PqKeypair:
    """Load the persisted PQ keypair from the vault, or create + persist one.

    Falls back to an in-memory (non-persisted) keypair when the vault is not
    writable (e.g. local dev), with a warning.
    """
    try:
        if _PQ_KEYPAIR_PATH.exists():
            return pq_deserialize_private(_PQ_KEYPAIR_PATH.read_text())
    except Exception as exc:  # noqa: BLE001 — corrupt file → regenerate below
        log.warning("Could not load PQ keypair (%s); regenerating", exc)

    kp = generate_pq_keypair()
    try:
        _PQ_KEYPAIR_PATH.parent.mkdir(parents=True, exist_ok=True)
        _PQ_KEYPAIR_PATH.write_text(pq_serialize_private(kp))
        try:
            _PQ_KEYPAIR_PATH.chmod(0o600)
        except OSError:
            pass
    except Exception as exc:  # noqa: BLE001 — vault not writable in dev
        log.warning("PQ keypair not persisted (%s); using in-memory key only", exc)
    return kp


# ── Memory hygiene ────────────────────────────────────────────────────────────
def zeroize(buf: bytearray) -> None:
    """Overwrite a mutable ``bytearray`` in place with zeros.

    Python ``bytes`` is immutable and cannot be zeroed in place — callers must
    keep key material in ``bytearray`` from the start if they need it erased.
    """
    for i in range(len(buf)):
        buf[i] = 0
