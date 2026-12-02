"""OpenPGP helpers — key generation, signing, symmetric encryption.

Built on pysequoia (Rust Sequoia PGP bindings), which provides a complete,
maintainable OpenPGP implementation (unlike the unmaintained pgpy). This module
is the single entry point for all PGP operations in the panel.
"""

from __future__ import annotations

import json
from typing import Any

import pysequoia


def generate_pgp_keypair(name: str, email: str) -> dict[str, str]:
    """Generate an OpenPGP keypair with a name/email UID.

    Returns armored `fingerprint`, `public_key` and `private_key` strings.
    The private key is passphrase-less and MUST be stored encrypted at rest.
    """
    tsk = pysequoia.Tsk.generate(user_id=f"{name} <{email}>")
    cert = tsk.extract_certificate()
    return {
        "fingerprint": str(cert.fingerprint),
        "public_key": pysequoia.armor(bytes(cert), pysequoia.ArmorKind.PublicKey),
        "private_key": pysequoia.armor(bytes(tsk), pysequoia.ArmorKind.SecretKey),
    }


def _as_str(data) -> str:
    return data.decode("utf-8") if isinstance(data, (bytes, bytearray)) else str(data)


def pgp_sign_detached(message: bytes, private_key_armored: str) -> str:
    """Sign *message* with an armored secret key, returning an armored detached signature."""
    tsk = pysequoia.Tsk.from_bytes(private_key_armored.encode("utf-8"))
    sig = pysequoia.sign(
        tsk.signer(), message, mode=pysequoia.SignatureMode.DETACHED, armor=True
    )
    return _as_str(sig)


def pgp_sign_inline(message: bytes, private_key_armored: str) -> str:
    """Sign *message* inline (signature embedded in a PGP message)."""
    tsk = pysequoia.Tsk.from_bytes(private_key_armored.encode("utf-8"))
    signed = pysequoia.sign(tsk.signer(), message, armor=True)
    return _as_str(signed)


def pgp_endorse_key(
    super_admin_private_armored: str, user_email: str, user_fingerprint: str
) -> str:
    """Produce a signed endorsement (attestation) that a given PGP key belongs to *user_email*.

    Used in place of formal third-party key certification (which pysequoia's
    Python API does not yet expose): the super admin signs a structured statement
    binding the user's email to their key fingerprint.
    """
    statement = json.dumps(
        {
            "user_email": user_email,
            "fingerprint": user_fingerprint,
            "purpose": "key-endorsement",
        },
        sort_keys=True,
    ).encode("utf-8")
    return pgp_sign_detached(statement, super_admin_private_armored)


def pgp_symmetric_encrypt(message: bytes, password: str) -> str:
    """Encrypt *message* with a passphrase (OpenPGP symmetric, AES-256)."""
    enc = pysequoia.encrypt(message, passwords=[password], armor=True)
    return _as_str(enc)


def pgp_sign_and_encrypt(
    message: bytes, password: str, private_key_armored: str
) -> str:
    """Sign *message* with the secret key AND encrypt it with *password*.

    Produces a single armored PGP message that is both authenticated (signed)
    and confidential (password-encrypted) — the format of the panel `.key`.
    """
    tsk = pysequoia.Tsk.from_bytes(private_key_armored.encode("utf-8"))
    enc = pysequoia.encrypt(
        message, passwords=[password], signer=tsk.signer(), armor=True
    )
    return _as_str(enc)


def pgp_symmetric_decrypt(armored: str, password: str) -> bytes:
    """Decrypt an armored OpenPGP-symmetric message with *password*."""
    payload = armored.encode("utf-8") if isinstance(armored, str) else armored
    decrypted = pysequoia.decrypt(payload, passwords=[password])
    return decrypted.bytes


def fingerprint_from_public_key(public_key_armored: str) -> str:
    """Return the fingerprint of an armored public key."""
    cert = pysequoia.Cert.from_bytes(public_key_armored.encode("utf-8"))
    return str(cert.fingerprint)


def pgp_name_from_public_key(public_key_armored: str) -> str | None:
    """Return the primary user id of an armored public key (e.g. 'Name <email>')."""
    cert = pysequoia.Cert.from_bytes(public_key_armored.encode("utf-8"))
    uids = cert.user_ids
    if uids:
        return str(uids[0])
    return None
