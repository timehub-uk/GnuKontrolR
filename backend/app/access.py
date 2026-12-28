"""Shared access checks for per-domain resources."""

from fastapi import Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.database import get_db
from app.models.domain import Domain
from app.models.user import Role, User

ADMIN_ROLES = (Role.superadmin, Role.admin)


def is_admin(user: User) -> bool:
    return user.role in ADMIN_ROLES


async def get_domain_for_user(domain: str, user: User, db: AsyncSession) -> Domain:
    """Return the Domain row if *user* may manage it.

    404 when the domain does not exist, 403 when it belongs to someone else.
    Admins and superadmins may manage every domain.
    """
    row = (await db.execute(select(Domain).where(Domain.name == domain))).scalar_one_or_none()
    if row is None:
        raise HTTPException(404, "Domain not found")
    if not is_admin(user) and row.owner_id != user.id:
        raise HTTPException(403, "Access denied: domain not owned by you")
    return row


async def require_domain_access(
    domain: str,
    current: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Domain:
    """Dependency for routes that have a ``{domain}`` path parameter."""
    return await get_domain_for_user(domain, current, db)
