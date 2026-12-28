"""
Admin domain content viewer.
Superadmin can browse domain file trees and view file contents,
but ONLY after verifying a personal 6-digit support PIN.

PIN is stored as a bcrypt hash on the superadmin's user record.
A successful verify returns a short-lived JWT scoped to content-viewing.
"""

import asyncio
import os
import secrets
import mimetypes
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Header
from pydantic import BaseModel, Field
from passlib.context import CryptContext
import jwt
from jwt.exceptions import PyJWTError as JWTError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import update

from app.auth import get_current_user, SECRET_KEY, ALGORITHM
from app.cache import get_redis
from app.database import get_db
from app.models.user import User, Role

router = APIRouter(prefix="/api/admin/content", tags=["admin-content"])

pwd_ctx = CryptContext(schemes=["bcrypt"], deprecated="auto")
SITES_ROOT = os.environ.get("SITES_ROOT", "/var/webpanel/sites")

# M14: PIN verification rate limiting
_PIN_BLOCK_TTL = 900
_PIN_MAX_FAILS = 5

PIN_TOKEN_EXPIRE_MINUTES = 15
PIN_TOKEN_SCOPE = "content_viewer"

ALLOWED_TEXT_EXTS = {
    ".php",
    ".html",
    ".htm",
    ".js",
    ".jsx",
    ".ts",
    ".tsx",
    ".css",
    ".scss",
    ".json",
    ".xml",
    ".yaml",
    ".yml",
    ".toml",
    ".env",
    ".ini",
    ".conf",
    ".txt",
    ".md",
    ".sh",
    ".py",
    ".rb",
    ".java",
    ".go",
    ".rs",
    ".sql",
    ".log",
    ".htaccess",
}
MAX_FILE_READ_BYTES = 512 * 1024  # 512 KB


# ────────────────────────────────────────────────────────────────────────────
# PIN helpers
# ────────────────────────────────────────────────────────────────────────────


def _hash_pin(pin: str) -> str:
    return pwd_ctx.hash(pin)


def _verify_pin(pin: str, hashed: str) -> bool:
    return pwd_ctx.verify(pin, hashed)


def _create_pin_token(user_id: int) -> str:
    payload = {
        "sub": str(user_id),
        "scope": PIN_TOKEN_SCOPE,
        "exp": datetime.now(timezone.utc) + timedelta(minutes=PIN_TOKEN_EXPIRE_MINUTES),
        "jti": secrets.token_hex(8),
    }
    return jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)


def _decode_pin_token(token: str) -> dict:
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        if payload.get("scope") != PIN_TOKEN_SCOPE:
            raise ValueError("wrong scope")
        return payload
    except (JWTError, ValueError):
        raise HTTPException(401, "PIN token invalid or expired. Please re-verify your PIN.")


# ────────────────────────────────────────────────────────────────────────────
# Path guard — never leave SITES_ROOT
# ────────────────────────────────────────────────────────────────────────────


def _safe_path(domain: str, rel: str = "") -> Path:
    import re

    if not re.match(r"^[a-zA-Z0-9.-]+$", domain):
        raise HTTPException(400, "Invalid domain name")
    if os.path.isabs(rel) or ".." in rel or rel.startswith("/"):
        raise HTTPException(400, "Path traversal or invalid path detected")
    # Validate each path component
    for part in rel.replace("\\", "/").split("/"):
        if part and not re.match(r"^[a-zA-Z0-9._-]+$", part):
            raise HTTPException(400, "Invalid path component")
    raw_root = Path(SITES_ROOT)
    root = raw_root.resolve()
    candidate = raw_root / domain / rel
    # L10: Reject symlinks in user-controlled path components
    root_part_count = len(raw_root.parts)
    for i in range(root_part_count, len(candidate.parts)):
        if Path(*candidate.parts[: i + 1]).is_symlink():
            raise HTTPException(400, "Symlinks are not allowed in site paths")
    target = candidate.resolve()
    try:
        common = os.path.commonpath([str(root), str(target)])
        if common != str(root):
            raise HTTPException(400, "Path traversal detected")
    except ValueError:
        raise HTTPException(400, "Path traversal detected")
    return target


# ────────────────────────────────────────────────────────────────────────────
# Models
# ────────────────────────────────────────────────────────────────────────────


class SetPinRequest(BaseModel):
    pin: str = Field(..., min_length=6, max_length=6, pattern=r"^\d{6}$")
    current_pin: str | None = None  # required if PIN already set


class VerifyPinRequest(BaseModel):
    pin: str = Field(..., min_length=6, max_length=6, pattern=r"^\d{6}$")


# ────────────────────────────────────────────────────────────────────────────
# Require superadmin
# ────────────────────────────────────────────────────────────────────────────


async def require_superadmin(user: User = Depends(get_current_user)) -> User:
    if user.role != Role.superadmin:
        raise HTTPException(403, "Superadmin only")
    return user


# ────────────────────────────────────────────────────────────────────────────
# Routes
# ────────────────────────────────────────────────────────────────────────────


@router.post("/pin/set")
async def set_support_pin(
    body: SetPinRequest,
    user: User = Depends(require_superadmin),
    db: AsyncSession = Depends(get_db),
):
    """Set or change the 6-digit support PIN for the superadmin account."""
    # If PIN already set, require old PIN first
    if user.support_pin_hash:
        if not body.current_pin:
            raise HTTPException(400, "Current PIN required to change PIN")
        if not await asyncio.to_thread(_verify_pin, body.current_pin, user.support_pin_hash):
            raise HTTPException(403, "Current PIN incorrect")

    new_hash = await asyncio.to_thread(_hash_pin, body.pin)
    await db.execute(update(User).where(User.id == user.id).values(support_pin_hash=new_hash))
    await db.commit()
    return {"ok": True, "message": "Support PIN updated."}


@router.post("/pin/verify")
async def verify_support_pin(
    body: VerifyPinRequest,
    user: User = Depends(require_superadmin),
):
    """Verify the 6-digit PIN and receive a short-lived content-viewer token (15 min)."""
    if not user.support_pin_hash:
        raise HTTPException(400, "No support PIN set. Use /pin/set first.")

    # M14: PIN rate limiting — exponential backoff per user
    r = await get_redis()
    if r is not None:
        try:
            pin_fail_key = f"admin:pin:fails:{user.id}"
            pin_block_key = f"admin:pin:blocked:{user.id}"
            blocked = await r.get(pin_block_key)
            if blocked:
                ttl = await r.ttl(pin_block_key)
                raise HTTPException(
                    429,
                    f"Too many incorrect PIN attempts. Try again in {ttl} seconds.",
                )
        except HTTPException:
            raise
        except Exception:
            pass

    if not await asyncio.to_thread(_verify_pin, body.pin, user.support_pin_hash):
        # Record failure with exponential backoff
        if r is not None:
            try:
                pin_fail_key = f"admin:pin:fails:{user.id}"
                count = await r.incr(pin_fail_key)
                await r.expire(pin_fail_key, _PIN_BLOCK_TTL)
                if count >= _PIN_MAX_FAILS:
                    await r.setex(
                        f"admin:pin:blocked:{user.id}",
                        min(_PIN_BLOCK_TTL * (count - _PIN_MAX_FAILS + 1), 7200),
                        1,
                    )
            except Exception:
                pass
        raise HTTPException(403, "Incorrect PIN")

    # Clear PIN fail counters on success
    if r is not None:
        try:
            await r.delete(
                f"admin:pin:fails:{user.id}",
                f"admin:pin:blocked:{user.id}",
            )
        except Exception:
            pass

    token = _create_pin_token(user.id)
    return {
        "ok": True,
        "content_token": token,
        "expires_in": PIN_TOKEN_EXPIRE_MINUTES * 60,
    }


@router.get("/domains")
async def list_viewable_domains(
    x_content_token: str = Header(..., alias="X-Content-Token"),
    user: User = Depends(require_superadmin),
):
    """List all domain directories available for browsing."""
    _decode_pin_token(x_content_token)
    root = Path(SITES_ROOT)
    if not root.exists():
        return {"domains": []}
    domains = [d.name for d in sorted(root.iterdir()) if d.is_dir() and not d.name.startswith(".")]
    return {"domains": domains}


@router.get("/domains/{domain}/files")
async def list_files(
    domain: str,
    path: str = "",
    x_content_token: str = Header(..., alias="X-Content-Token"),
    user: User = Depends(require_superadmin),
):
    """List files/directories inside a domain's file tree."""
    _decode_pin_token(x_content_token)
    target = _safe_path(domain, path)
    target_str = str(target)
    root_resolved = str(Path(SITES_ROOT).resolve())
    if not (target_str == root_resolved or target_str.startswith(root_resolved + "/")):
        raise HTTPException(400, "Path traversal detected")
    if not target.exists():
        raise HTTPException(404, "Path not found")
    if not target.is_dir():
        raise HTTPException(400, "Not a directory")

    entries = []
    for item in sorted(target.iterdir()):
        stat = item.stat()
        entries.append(
            {
                "name": item.name,
                "type": "dir" if item.is_dir() else "file",
                "size": stat.st_size,
                "modified": datetime.fromtimestamp(stat.st_mtime).isoformat(),
                "ext": item.suffix.lower(),
                "readable": item.suffix.lower() in ALLOWED_TEXT_EXTS,
            }
        )
    return {
        "domain": domain,
        "path": path or "/",
        "entries": entries,
    }


@router.get("/domains/{domain}/read")
async def read_file(
    domain: str,
    path: str,
    x_content_token: str = Header(..., alias="X-Content-Token"),
    user: User = Depends(require_superadmin),
):
    """Read a text file from a domain's file tree."""
    _decode_pin_token(x_content_token)
    target = _safe_path(domain, path)
    target_str = str(target)
    root_resolved = str(Path(SITES_ROOT).resolve())
    if not (target_str == root_resolved or target_str.startswith(root_resolved + "/")):
        raise HTTPException(400, "Path traversal detected")
    if not target.exists():
        raise HTTPException(404, "File not found")
    if not target.is_file():
        raise HTTPException(400, "Not a file")
    if target.suffix.lower() not in ALLOWED_TEXT_EXTS:
        raise HTTPException(415, f"File type {target.suffix} not viewable")
    if target.stat().st_size > MAX_FILE_READ_BYTES:
        raise HTTPException(413, "File too large to view inline (>512 KB)")

    content = target.read_text(errors="replace")
    mime, _ = mimetypes.guess_type(str(target))
    return {
        "domain": domain,
        "path": path,
        "name": target.name,
        "content": content,
        "mime": mime or "text/plain",
        "size": target.stat().st_size,
    }
