"""Internal security auditor and debugger endpoints (admin-only)."""

import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Depends
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import require_admin
from app.database import get_db
from app.models.user import User, Role
from app.models.request_log import RequestLog
from app.cache import get_redis
from app.models.mfa_device import MFADevice

router = APIRouter(prefix="/api/internal", tags=["internal"])
log = logging.getLogger("webpanel.internal")


@router.get("/security-audit")
async def security_audit(
    current: User = Depends(require_admin), db: AsyncSession = Depends(get_db)
):
    findings = []
    res = await db.execute(
        select(User).where(User.role.in_([Role.admin, Role.superadmin]))
    )
    for u in res.scalars().all():
        r = await db.execute(
            select(MFADevice).where(
                MFADevice.user_id == u.id, MFADevice.is_active == True
            )
        )
        if not r.scalars().first():
            findings.append(
                {
                    "severity": "high",
                    "item": "Admin has no active MFA device: " + u.username,
                }
            )
    res = await db.execute(
        select(func.count()).select_from(User).where(User.is_active == False)
    )
    inactive = res.scalar() or 0
    if inactive:
        findings.append(
            {"severity": "low", "item": str(inactive) + " inactive user account(s)"}
        )
    r = await get_redis()
    if r:
        try:
            keys = [k async for k in r.scan_iter(match="ai:abuse:*", count=100)]
            if keys:
                findings.append(
                    {
                        "severity": "medium",
                        "item": str(len(keys)) + " AI abuse-blocked session(s)",
                    }
                )
        except Exception:
            pass
    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "findings": findings,
        "count": len(findings),
    }


@router.get("/debug")
async def debug_info(
    current: User = Depends(require_admin), db: AsyncSession = Depends(get_db)
):
    from app.routers.server import _collect_stats

    stats = _collect_stats()
    res = await db.execute(select(func.count()).select_from(RequestLog))
    log_count = res.scalar() or 0
    res = await db.execute(select(func.count()).select_from(User))
    user_count = res.scalar() or 0
    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "system": stats,
        "counts": {"users": user_count, "request_logs": log_count},
        "version": "1.0.0",
    }
