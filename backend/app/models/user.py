"""User model."""

from datetime import datetime
from sqlalchemy import (
    Column,
    Integer,
    String,
    Boolean,
    DateTime,
    Enum as SAEnum,
    ForeignKey,
    Text,
)
from sqlalchemy.orm import relationship
import enum
from sqlalchemy import event
from app.database import Base, EncryptedString, BlindIndexString


class Role(str, enum.Enum):
    superadmin = "superadmin"
    admin = "admin"
    reseller = "reseller"
    user = "user"


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    # PII identifiers are stored encrypted; a keyed-HMAC blind index preserves
    # login lookup (username) and uniqueness (email) without persisting plaintext.
    username = Column(EncryptedString(64, context="users.username"), nullable=False)
    username_hash = Column(
        BlindIndexString(64, lowercase=False), unique=True, nullable=True, index=True
    )
    email = Column(EncryptedString(128, context="users.email"), nullable=False)
    email_hash = Column(
        BlindIndexString(64, lowercase=True), unique=True, nullable=True
    )
    hashed_password = Column(String(256), nullable=False)
    encrypted_password = Column(
        EncryptedString(256, context="users.encrypted_password"),
        nullable=True,
        default=None,
    )
    full_name = Column(EncryptedString(128, context="users.full_name"), default="")
    role = Column(SAEnum(Role), default=Role.user, nullable=False)
    is_active = Column(Boolean, default=True)
    is_suspended = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    # Extended customer profile
    preferred_name = Column(
        EncryptedString(64, context="users.preferred_name"), default=""
    )  # what the user wants to be called
    company = Column(EncryptedString(128, context="users.company"), default="")
    phone = Column(EncryptedString(32, context="users.phone"), default="")
    address_line1 = Column(
        EncryptedString(256, context="users.address_line1"), default=""
    )
    address_line2 = Column(
        EncryptedString(256, context="users.address_line2"), default=""
    )
    city = Column(EncryptedString(64, context="users.city"), default="")
    state = Column(EncryptedString(64, context="users.state"), default="")
    postcode = Column(EncryptedString(16, context="users.postcode"), default="")
    country = Column(EncryptedString(64, context="users.country"), default="")
    vat_number = Column(EncryptedString(64, context="users.vat_number"), default="")
    notes = Column(EncryptedString(1024, context="users.notes"), default="")

    # Quotas
    disk_quota_mb = Column(Integer, default=5120)  # 5 GB default
    bw_quota_mb = Column(Integer, default=51200)  # 50 GB default
    max_domains = Column(Integer, default=10)
    max_databases = Column(Integer, default=5)
    max_emails = Column(Integer, default=20)

    # Hosting plan
    plan_id = Column(
        Integer, ForeignKey("hosting_plans.id"), nullable=True, default=None
    )

    # Superadmin support PIN (bcrypt hash of 6-digit numeric PIN)
    support_pin_hash = Column(String(256), nullable=True, default=None)

    # Consent & GDPR fields
    consent_version = Column(
        String(16), nullable=True, default=None
    )  # Last accepted consent version
    data_exported_at = Column(DateTime, nullable=True)  # Last data export timestamp
    erasure_requested = Column(Boolean, default=False)  # Right to erasure flag
    erasure_scheduled = Column(DateTime, nullable=True)  # When erasure will be executed
    marketing_opt_in = Column(Boolean, default=False)  # Marketing consent
    cookie_preferences = Column(Text, nullable=True)  # JSON-encoded cookie preferences

    # Account security
    last_login_at = Column(DateTime, nullable=True)  # Last successful login
    last_login_ip = Column(
        String(64), nullable=True
    )  # Last login IP (keyed HMAC, see auth)
    password_changed_at = Column(DateTime, nullable=True)  # Last password change
    mfa_enabled = Column(Boolean, default=False)  # Whether MFA is active
    failed_logins = Column(Integer, default=0)  # Consecutive failed logins
    locked_until = Column(DateTime, nullable=True)  # Account lockout expiry
    recovery_codes_hash = Column(String(512), nullable=True)  # Hashed recovery codes

    domains = relationship(
        "Domain", back_populates="owner", cascade="all, delete-orphan"
    )
    plan = relationship("HostingPlan", foreign_keys=[plan_id])


# ── Blind-index auto-population ──────────────────────────────────────────────
# Keep username_hash / email_hash in sync with their plaintext source on every
# write, so login lookup and email uniqueness work without persisting plaintext.
# The BlindIndexString type decorator HMACs the value at bind time.
#
# The hash is recomputed unconditionally (not only when NULL): a rename or GDPR
# erasure changes username/email, and the blind index MUST track the new value —
# otherwise the old login name keeps resolving and the erased pseudonym survives.
@event.listens_for(User, "before_insert")
@event.listens_for(User, "before_update")
def _populate_blind_indexes(mapper, connection, target):
    if target.username is not None:
        target.username_hash = target.username
    if target.email is not None:
        target.email_hash = target.email
