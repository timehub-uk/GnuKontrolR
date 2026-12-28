"""User management endpoints (admin+)."""

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from pydantic import BaseModel, EmailStr
from typing import Optional

from app.background import spawn
from app.database import get_db
from app.models.user import User, Role
from app.models.hosting_plan import HostingPlan
from app.auth import (
    get_current_user,
    hash_password_async,
    require_admin,
    revoke_user_sessions,
    validate_password_strength,
)

router = APIRouter(prefix="/api/users", tags=["users"])


class UserUpdate(BaseModel):
    email: Optional[EmailStr] = None
    full_name: Optional[str] = None
    role: Optional[Role] = None
    is_active: Optional[bool] = None
    is_suspended: Optional[bool] = None
    disk_quota_mb: Optional[int] = None
    bw_quota_mb: Optional[int] = None
    max_domains: Optional[int] = None
    password: Optional[str] = None


def _assert_can_manage(current: User, target: User) -> None:
    """Only a superadmin may change or delete a superadmin account."""
    if target.role == Role.superadmin and current.role != Role.superadmin:
        raise HTTPException(403, "Only a superadmin can manage a superadmin account")


class ProfileUpdate(BaseModel):
    preferred_name: Optional[str] = None
    full_name: Optional[str] = None
    phone: Optional[str] = None
    company: Optional[str] = None
    address_line1: Optional[str] = None
    address_line2: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    postcode: Optional[str] = None
    country: Optional[str] = None


@router.get("/me")
async def my_profile(current: User = Depends(get_current_user)):
    """Return the authenticated user's profile."""
    return {
        "id": current.id,
        "username": current.username,
        "email": current.email,
        "full_name": current.full_name,
        "preferred_name": current.preferred_name or "",
        "role": current.role,
        "is_active": current.is_active,
        "is_suspended": current.is_suspended,
        "disk_quota_mb": current.disk_quota_mb,
        "bw_quota_mb": current.bw_quota_mb,
        "max_domains": current.max_domains,
        "max_databases": current.max_databases,
        "max_emails": current.max_emails,
        "company": current.company,
        "phone": current.phone,
        "country": current.country,
        "created_at": current.created_at.isoformat() if current.created_at else None,
    }


@router.get("/")
async def list_users(
    limit: Optional[int] = Query(None, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
    _=Depends(require_admin),
):
    query = select(User).order_by(User.id)
    if limit is not None or offset:
        query = query.limit(limit if limit is not None else -1).offset(offset)
    users = (await db.execute(query)).scalars().all()
    # Bulk-load plans for all users
    plan_ids = {u.plan_id for u in users if u.plan_id is not None}
    plans = {}
    if plan_ids:
        p_result = await db.execute(select(HostingPlan).where(HostingPlan.id.in_(plan_ids)))
        plans = {p.id: p for p in p_result.scalars().all()}
    return [
        {
            "id": u.id,
            "username": u.username,
            "email": u.email,
            "full_name": u.full_name,
            "role": u.role,
            "is_active": u.is_active,
            "is_suspended": u.is_suspended,
            "created_at": u.created_at,
            "disk_quota_mb": u.disk_quota_mb,
            "max_domains": u.max_domains,
            "plan_id": u.plan_id,
            "plan_name": plans[u.plan_id].name if u.plan_id in plans else None,
        }
        for u in users
    ]


@router.get("/{user_id}")
async def get_user(user_id: int, db: AsyncSession = Depends(get_db), _=Depends(require_admin)):
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(404, "User not found")
    return {
        "id": user.id,
        "username": user.username,
        "email": user.email,
        "full_name": user.full_name,
        "role": user.role,
        "is_active": user.is_active,
        "is_suspended": user.is_suspended,
        "max_domains": user.max_domains,
        "disk_quota_mb": user.disk_quota_mb,
        "bw_quota_mb": user.bw_quota_mb,
        "max_databases": user.max_databases,
        "max_emails": user.max_emails,
        "plan_id": user.plan_id,
        "plan_name": user.plan.name if user.plan else None,
        "created_at": user.created_at,
        "updated_at": user.updated_at,
        "company": user.company,
        "phone": user.phone,
        "address_line1": user.address_line1,
        "address_line2": user.address_line2,
        "city": user.city,
        "state": user.state,
        "postcode": user.postcode,
        "country": user.country,
        "vat_number": user.vat_number,
        "notes": user.notes,
    }


@router.patch("/me")
async def update_my_profile(
    body: ProfileUpdate,
    current: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Update the currently logged-in user's personal/contact details."""
    result = await db.execute(select(User).where(User.id == current.id))
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(404, "User not found")
    for field, value in body.model_dump(exclude_none=True).items():
        setattr(user, field, value)
    await db.commit()
    return {"ok": True, "preferred_name": user.preferred_name or ""}


@router.patch("/{user_id}")
async def update_user(
    user_id: int, body: UserUpdate, db: AsyncSession = Depends(get_db), current=Depends(require_admin)
):
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(404, "User not found")
    _assert_can_manage(current, user)
    if body.password is not None:
        problem = validate_password_strength(body.password)
        if problem:
            raise HTTPException(400, problem)
    if user.id == current.id and (body.role not in (None, user.role) or body.is_active is False or body.is_suspended):
        raise HTTPException(400, "You cannot change your own role or disable your own account")
    email_changed = body.email is not None and body.email != user.email
    for field, val in body.model_dump(exclude_none=True).items():
        if field == "role":
            # Only superadmin can grant or revoke the superadmin role
            from app.models.user import Role as _Role

            if val == _Role.superadmin and current.role != _Role.superadmin:
                raise HTTPException(403, "Only a superadmin can change the superadmin role")
        if field == "password":
            user.hashed_password = await hash_password_async(val)
            user.password_changed_at = datetime.now(timezone.utc)
        else:
            setattr(user, field, val)
    await db.commit()
    if body.password is not None or body.is_active is False or body.is_suspended or body.role is not None:
        await revoke_user_sessions(user.id)
    # If a superadmin's email was changed, re-sync ACME_EMAIL in .env
    from app.models.user import Role as _Role

    if email_changed and user.role == _Role.superadmin:
        try:
            from app.main import _sync_acme_email

            spawn(_sync_acme_email())
        except Exception:
            pass
    return {"ok": True}


@router.delete("/{user_id}", status_code=204)
async def delete_user(user_id: int, db: AsyncSession = Depends(get_db), current=Depends(require_admin)):
    if user_id == current.id:
        raise HTTPException(400, "Cannot delete yourself")
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(404, "User not found")
    _assert_can_manage(current, user)
    await db.delete(user)
    await db.commit()
