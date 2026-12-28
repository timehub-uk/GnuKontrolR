"""JWT authentication and password hashing."""
import asyncio
import hashlib
import os
import re
import secrets
import time
from datetime import timedelta
from typing import Optional

import jwt
from jwt.exceptions import PyJWTError as JWTError
from passlib.context import CryptContext
from fastapi import Depends, HTTPException, Request, Response, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update

from app.database import AsyncSessionLocal, get_db
from app.models.user import User, Role
from app.cache import get_redis

_DEFAULT_KEY   = "change-me-in-production-use-32-char-secret"
SECRET_KEY     = os.environ.get("SECRET_KEY", _DEFAULT_KEY)
_IS_PRODUCTION = os.environ.get("ENVIRONMENT", "").lower() == "production"
import logging as _log
if SECRET_KEY == _DEFAULT_KEY:
    if _IS_PRODUCTION:
        _log.getLogger("webpanel").critical(
            "FATAL: SECRET_KEY is the default value in a production environment. "
            "Set a strong random SECRET_KEY before starting."
        )
        raise SystemExit("Refusing to start with default SECRET_KEY in production.")
    else:
        _log.getLogger("webpanel").warning(
            "SECURITY: SECRET_KEY is set to the default value. "
            "Set a strong random SECRET_KEY before deploying to production."
        )
ALGORITHM       = "HS256"
ACCESS_EXPIRE   = int(os.environ.get("ACCESS_TOKEN_EXPIRE_MINUTES", 15))
REFRESH_EXPIRE  = int(os.environ.get("REFRESH_TOKEN_EXPIRE_DAYS", 7))
COOKIE_DOMAIN   = os.environ.get("PANEL_DOMAIN", None)
COOKIE_SECURE   = _IS_PRODUCTION
ACCESS_COOKIE   = "access_token"
REFRESH_COOKIE  = "refresh_token"

pwd_context    = CryptContext(schemes=["bcrypt"], deprecated="auto")
oauth2_scheme  = OAuth2PasswordBearer(tokenUrl="/api/auth/token")


# ── Password helpers ──────────────────────────────────────────────

def hash_password(plain: str) -> str:
    return pwd_context.hash(plain)


def verify_password(plain: str, hashed: str) -> bool:
    try:
        return pwd_context.verify(plain, hashed)
    except ValueError:   # not a recognisable hash, e.g. an anonymised account
        return False


# bcrypt takes a few hundred milliseconds of CPU, so request handlers run it in
# a worker thread instead of blocking every other request on the event loop.
async def hash_password_async(plain: str) -> str:
    return await asyncio.to_thread(hash_password, plain)


async def verify_password_async(plain: str, hashed: str) -> bool:
    return await asyncio.to_thread(verify_password, plain, hashed)


def validate_password_strength(password: str) -> Optional[str]:
    """Validate password against security policy rules.
    Returns an error message if invalid, None if valid."""
    if len(password) < 12:
        return "Password must be at least 12 characters long"
    if not re.search(r'[A-Z]', password):
        return "Password must contain at least one uppercase letter"
    if not re.search(r'[a-z]', password):
        return "Password must contain at least one lowercase letter"
    if not re.search(r'[0-9]', password):
        return "Password must contain at least one digit"
    if not re.search(r'[!@#$%^&*()_+\-=\[\]{};:\'",.<>/?\\|`~]', password):
        return "Password must contain at least one special character"
    return None


# ── Token helpers ─────────────────────────────────────────────────

def create_token(data: dict, expires_delta: timedelta) -> str:
    now = time.time()
    payload = {**data, "iat": now, "jti": secrets.token_urlsafe(12),
               "exp": int(now + expires_delta.total_seconds())}
    return jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)


def create_access_token(user_id: int, role: str, mfa_verified: bool = False) -> str:
    return create_token(
        {"sub": str(user_id), "role": role, "type": "access", "mfa": mfa_verified},
        timedelta(minutes=ACCESS_EXPIRE),
    )


def create_refresh_token(user_id: int, mfa_verified: bool = False) -> str:
    return create_token(
        {"sub": str(user_id), "type": "refresh", "mfa": mfa_verified},
        timedelta(days=REFRESH_EXPIRE),
    )


def create_mfa_token(user_id: int) -> str:
    """Short-lived token for MFA verification step."""
    return create_token(
        {"sub": str(user_id), "type": "mfa_challenge"},
        timedelta(minutes=5),
    )


# ── Revocation ────────────────────────────────────────────────────

# A rotated refresh token stays usable for this long, so that two browser tabs
# refreshing at the same moment do not log each other out.
_ROTATION_GRACE = 10


def _blacklist_key(token: str) -> str:
    return "token:blacklisted:" + hashlib.sha256(token.encode()).hexdigest()


async def blacklist_token(token: str, rotated: bool = False) -> bool:
    """Revoke one token until it expires. Returns False when that was not possible."""
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
    except JWTError:
        return True   # expired or invalid: nothing left to revoke
    r = await get_redis()
    if r is None:
        return False
    ttl = max(1, int(payload["exp"] - time.time()) + 1)
    try:
        # nx: a logout is never softened into a rotation, and a rotation keeps its first time
        await r.set(_blacklist_key(token), str(time.time()) if rotated else "revoked",
                    ex=ttl, nx=rotated)
        return True
    except Exception:
        return False


async def _is_blacklisted(token: str) -> bool:
    r = await get_redis()
    if r is None:
        return False
    try:
        value = await r.get(_blacklist_key(token))
    except Exception:
        return False
    if not value:
        return False
    try:
        return time.time() - float(value) > _ROTATION_GRACE
    except ValueError:
        return True


async def revoke_user_sessions(user_id: int) -> None:
    """Invalidate every token issued to this user up to now. Works without Redis."""
    async with AsyncSessionLocal() as db:
        await db.execute(update(User).where(User.id == user_id).values(sessions_valid_after=time.time()))
        await db.commit()


# ── Token validation ──────────────────────────────────────────────

_MFA_REQUIRED_ROLES = {
    r.strip() for r in os.environ.get("MFA_REQUIRED_ROLES", "admin,superadmin").split(",") if r.strip()
}
# Reachable before MFA is completed: enrolment itself, and the account endpoints it needs.
_MFA_EXEMPT_PREFIXES = ("/api/mfa/", "/api/auth/")


def mfa_required_for(user: User) -> bool:
    return bool(user.mfa_enabled) or user.role.value in _MFA_REQUIRED_ROLES


def _credentials_error() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or expired token",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def validate_token(token: str, db: AsyncSession, token_type: str = "access") -> tuple[User, dict]:
    """Return (user, claims) for a live token of the given type, or raise 401.

    Every way into the API goes through here, so expiry, logout, password
    changes and account suspension apply equally to headers, cookies, event
    streams and WebSockets.
    """
    if not token or await _is_blacklisted(token):
        raise _credentials_error()
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        if payload.get("type") != token_type:
            raise _credentials_error()
        user_id = int(payload["sub"])
    except (JWTError, KeyError, TypeError, ValueError):
        raise _credentials_error()

    user = (await db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
    if user is None or not user.is_active or user.is_suspended:
        raise _credentials_error()
    if float(payload.get("iat") or 0) < (user.sessions_valid_after or 0):
        raise _credentials_error()
    return user, payload


def enforce_mfa(user: User, claims: dict, path: str) -> None:
    """Refuse a password-only session where MFA is required."""
    if claims.get("mfa") or not mfa_required_for(user) or path.startswith(_MFA_EXEMPT_PREFIXES):
        return
    raise HTTPException(
        status_code=403,
        detail="Multi-factor authentication is required for this account",
        headers={"X-MFA-Required": "1"},
    )


# ── Current user dependency ───────────────────────────────────────

async def get_current_user(
    request: Request,
    token: str = Depends(oauth2_scheme),
    db: AsyncSession = Depends(get_db),
) -> User:
    user, claims = await validate_token(token, db)
    enforce_mfa(user, claims, request.url.path)
    return user


def require_role(*roles: Role):
    """Dependency factory: raise 403 if user lacks required role."""
    async def _check(current: User = Depends(get_current_user)) -> User:
        if current.role not in roles:
            raise HTTPException(status_code=403, detail="Insufficient permissions")
        return current
    return _check


require_superadmin = require_role(Role.superadmin)
require_admin      = require_role(Role.superadmin, Role.admin)
require_reseller   = require_role(Role.superadmin, Role.admin, Role.reseller)


async def get_current_user_query(
    request: Request,
    token: str = "",
    db: AsyncSession = Depends(get_db),
) -> User:
    """Like get_current_user but reads token from the ?token= query param.
    Used for SSE endpoints where headers cannot be set."""
    user, claims = await validate_token(token, db)
    enforce_mfa(user, claims, request.url.path)
    return user


async def authenticate_websocket(token: str, path: str = "/ws") -> Optional[User]:
    """Return the user for a WebSocket ?token=, or None when it must be refused."""
    async with AsyncSessionLocal() as db:
        try:
            user, claims = await validate_token(token, db)
            enforce_mfa(user, claims, path)
            return user
        except HTTPException:
            return None


def _decode_token(token: str) -> Optional[int]:
    """
    Lightweight token → user_id decode used by the request-logging middleware.
    Returns None on any error rather than raising — logging must never block a request.
    """
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        if payload.get("type") != "access":
            return None
        sub = payload.get("sub")
        return int(sub) if sub else None
    except Exception:
        return None


# ── httpOnly cookie helpers ─────────────────────────────────────────────

def set_tokens_in_cookies(response: Response, access_token: str, refresh_token: str) -> None:
    """Set httpOnly, SameSite=Strict cookies for access and refresh tokens.

    These cookies are invisible to JavaScript, preventing XSS-based token theft.
    The frontend uses the access_token from the Authorization header (set from
    the response body) while the httpOnly cookie serves as a secure fallback
    for page-load session recovery via GET /api/auth/session.
    """
    max_age_access  = ACCESS_EXPIRE * 60
    max_age_refresh = REFRESH_EXPIRE * 24 * 3600

    for name, token, max_age in (
        (ACCESS_COOKIE,  access_token,  max_age_access),
        (REFRESH_COOKIE, refresh_token, max_age_refresh),
    ):
        response.set_cookie(
            key=name,
            value=token,
            max_age=max_age,
            expires=max_age,
            path="/",
            domain=COOKIE_DOMAIN,
            secure=COOKIE_SECURE,
            httponly=True,
            samesite="strict",
        )


def clear_auth_cookies(response: Response) -> None:
    """Clear authentication cookies (logout)."""
    for name in (ACCESS_COOKIE, REFRESH_COOKIE):
        response.delete_cookie(
            key=name,
            path="/",
            domain=COOKIE_DOMAIN,
            secure=COOKIE_SECURE,
            httponly=True,
            samesite="strict",
        )


def get_token_from_cookie(request: Request, cookie_name: str = ACCESS_COOKIE) -> Optional[str]:
    """Extract a token from an httpOnly cookie (fallback if no Authorization header)."""
    return request.cookies.get(cookie_name)


async def get_current_user_from_cookie_or_header(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> User:
    """Like get_current_user but also checks the httpOnly cookie for the token.

    Priority: Authorization header > access_token cookie.
    This dual-source approach supports:
    - SPA: Bearer token in memory (from login response body), sent via Authorization header
    - Page reload: httpOnly access_token cookie set by login endpoint
    - SSE/WebSocket: token in query param
    """
    token = request.headers.get("Authorization", "")
    if token.startswith("Bearer "):
        token = token[7:]
    elif "token" in request.query_params:
        token = request.query_params["token"]
    else:
        token = get_token_from_cookie(request, ACCESS_COOKIE) or ""

    user, _claims = await validate_token(token, db)
    return user
