"""PGP key lifecycle — per-user key generation, endorsement, and storage.

Every user gets an OpenPGP keypair at account creation. The superadmin's key is
the panel master signing key; ordinary users' keys are endorsed (signed) by it.
All PGP actions are attributable to the actor's fingerprint via user_id →
UserPgpKey.fingerprint.
"""

from __future__ import annotations

import logging

from sqlalchemy import select

from app import pgp
from app.models.pgp_key import UserPgpKey
from app.models.user import Role, User

log = logging.getLogger("webpanel.pgp")

_PGP_UNAVAILABLE = False
try:
    import pysequoia  # noqa: F401
except Exception as exc:  # noqa: BLE001 — degrade gracefully if the wheel is absent
    _PGP_UNAVAILABLE = True
    log.warning("pysequoia unavailable — PGP key provisioning disabled: %s", exc)


async def get_superadmin_key(db) -> UserPgpKey | None:
    """Return the superadmin's PGP key (the panel master signing key)."""
    res = await db.execute(
        select(UserPgpKey)
        .join(User, UserPgpKey.user_id == User.id)
        .where(User.role == Role.superadmin)
        .order_by(UserPgpKey.id)
        .limit(1)
    )
    return res.scalar_one_or_none()


async def get_user_pgp_key(db, user_id: int) -> UserPgpKey | None:
    """Return a user's PGP key record, if any."""
    res = await db.execute(select(UserPgpKey).where(UserPgpKey.user_id == user_id))
    return res.scalar_one_or_none()


async def ensure_user_pgp_key(db, user: User) -> UserPgpKey | None:
    """Generate + store a PGP keypair for *user* if none exists yet.

    - The superadmin's key is the master (no endorsement).
    - Ordinary users' keys are endorsed (signed) by the superadmin's master key.

    Returns the record, or None if PGP is unavailable. Never raises: user
    creation must not fail because PGP provisioning is down.
    """
    if _PGP_UNAVAILABLE:
        return None
    existing = await get_user_pgp_key(db, user.id)
    if existing is not None:
        return existing

    name = user.full_name or user.username or "User"
    email = user.email or f"{user.username}@localhost"
    try:
        keypair = pgp.generate_pgp_keypair(name, email)
    except Exception as exc:  # noqa: BLE001
        log.error("PGP key generation failed for user %s: %s", user.id, exc)
        return None

    endorsement_sig = None
    endorsed_by = None
    if user.role != Role.superadmin:
        try:
            sa_key = await get_superadmin_key(db)
            if sa_key is not None and sa_key.private_key_enc:
                # private_key_enc decrypts on read (LargeEncryptedText).
                endorsement_sig = pgp.pgp_endorse_key(
                    sa_key.private_key_enc, email, keypair["fingerprint"]
                )
                endorsed_by = sa_key.user_id
        except Exception as exc:  # noqa: BLE001
            log.error("PGP endorsement failed for user %s: %s", user.id, exc)

    record = UserPgpKey(
        user_id=user.id,
        name=name,
        email=email,
        fingerprint=keypair["fingerprint"],
        public_key=keypair["public_key"],
        private_key_enc=keypair["private_key"],
        endorsed_by=endorsed_by,
        endorsement_sig=endorsement_sig,
    )
    db.add(record)
    try:
        await db.commit()
        await db.refresh(record)
    except Exception as exc:  # noqa: BLE001
        log.error("PGP key persist failed for user %s: %s", user.id, exc)
        await db.rollback()
        return None
    log.info(
        "Provisioned PGP key for user %s (fingerprint %s)", user.id, record.fingerprint
    )
    return record
