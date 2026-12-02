"""Domain model."""

from datetime import datetime
from sqlalchemy import (
    Column,
    Integer,
    String,
    Boolean,
    DateTime,
    ForeignKey,
    Enum as SAEnum,
)
from sqlalchemy.orm import relationship
import enum
from app.database import Base, EncryptedString


class DomainType(str, enum.Enum):
    main = "main"
    addon = "addon"
    parked = "parked"
    subdomain = "subdomain"
    redirect = "redirect"


class DomainStatus(str, enum.Enum):
    active = "active"
    suspended = "suspended"
    pending = "pending"


class Domain(Base):
    __tablename__ = "domains"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(253), unique=True, nullable=False, index=True)
    owner_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    domain_type = Column(SAEnum(DomainType), default=DomainType.main)
    status = Column(SAEnum(DomainStatus), default=DomainStatus.active)
    doc_root = Column(String(512), default="")
    ssl_enabled = Column(Boolean, default=False)
    ssl_expires = Column(DateTime, nullable=True)
    php_version = Column(String(16), default="8.2")
    redirect_to = Column(String(512), nullable=True)
    acme_email = Column(
        EncryptedString(128, context="domains.acme_email"), nullable=True
    )  # domain owner's email — used as ACME/LE contact
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    container_api_token = Column(
        EncryptedString(128, context="domains.container_api_token"), nullable=True
    )  # H9: per-domain unique API token (read-to-use, never looked up by value)

    owner = relationship("User", back_populates="domains")
