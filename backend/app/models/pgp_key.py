"""User PGP key model — per-user OpenPGP keypairs stored encrypted at rest.

Every user (superadmin and ordinary users) gets an OpenPGP keypair generated at
account creation. The private key is stored encrypted at rest (AES-256-GCM via
the field-encryption layer). Non-superadmin keys carry an endorsement signature
from the superadmin's master key, binding the user's email to their fingerprint.

Every PGP action in the panel is tied to the actor's fingerprint via `user_id`
→ `UserPgpKey.fingerprint` for auditability.
"""

from datetime import datetime

from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, Text

from app.database import Base, EncryptedString, LargeEncryptedText


class UserPgpKey(Base):
    __tablename__ = "user_pgp_keys"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # Name + email are PII — encrypted at rest.
    name = Column(EncryptedString(128, context="pgp_key.name"), default="")
    email = Column(EncryptedString(128, context="pgp_key.email"), nullable=False)
    # 40-hex OpenPGP fingerprint — public identifier, used to attribute actions.
    fingerprint = Column(String(64), nullable=False, index=True)
    # Armored public key (not secret — public by design).
    public_key = Column(Text, nullable=False)
    # Armored secret key, encrypted at rest.
    private_key_enc = Column(
        LargeEncryptedText(context="pgp_key.private_key"), nullable=False
    )
    # Who endorsed (signed) this key — the superadmin's user id.
    endorsed_by = Column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    # Armored endorsement signature over {user_email, fingerprint}.
    endorsement_sig = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
