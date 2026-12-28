"""Authentication endpoints."""
import functools
import json
import os
import re
import time
from datetime import datetime, timezone
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from pydantic import BaseModel, EmailStr

from app.background import spawn
from app.database import get_db
from app.notify import push as notify_push
from app.models.user import User, Role
from app.models.mfa_device import MFADevice
from app.models.password_policy import PasswordHistory
from app.auth import (
    hash_password, hash_password_async, verify_password_async,
    create_access_token, create_refresh_token, create_mfa_token,
    validate_token, blacklist_token, revoke_user_sessions, mfa_required_for,
    get_current_user, validate_password_strength,
    set_tokens_in_cookies, clear_auth_cookies, get_token_from_cookie,
    ACCESS_COOKIE, REFRESH_COOKIE,
)
from app.cache import get_redis
import pyotp

router = APIRouter(prefix="/api/auth", tags=["auth"])

_BLOCK_TTL            = 900  # 15 minutes in seconds
_MAX_FAILS            = 5
_REFRESH_IDLE_TIMEOUT = int(os.environ.get("REFRESH_IDLE_TIMEOUT_SECONDS", "86400"))  # 24h default idle timeout


def _get_client_ip(request: Request) -> str:
    """Client address as resolved by the server.

    uvicorn runs with --proxy-headers and only trusts X-Forwarded-For from the
    proxy network, so the raw header (which a client can forge) is never read here.
    """
    return request.client.host if request.client else "unknown"


async def _count_failure(r, name: str) -> None:
    """Count one failed attempt for *name* and block it once the limit is reached."""
    if r is None:
        return
    try:
        count = await r.incr(f"auth:fails:{name}")
        await r.expire(f"auth:fails:{name}", _BLOCK_TTL)
        if count >= _MAX_FAILS:
            await r.setex(f"auth:blocked:{name}", _BLOCK_TTL, 1)
    except Exception:
        pass


async def _assert_not_blocked(r, *names: str) -> None:
    if r is None:
        return
    try:
        blocked = any([await r.get(f"auth:blocked:{n}") for n in names])
    except Exception:
        return
    if blocked:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed attempts. Try again in 15 minutes.",
        )


async def _clear_failures(r, *names: str) -> None:
    if r is None:
        return
    try:
        await r.delete(*[f"auth:{kind}:{n}" for n in names for kind in ("fails", "blocked")])
    except Exception:
        pass


class RegisterRequest(BaseModel):
    # Account
    username:  str
    email:     EmailStr
    password:  str
    full_name: str = ""

    # Customer profile
    company:       str = ""
    phone:         str = ""
    address_line1: str = ""
    address_line2: str = ""
    city:          str = ""
    state:         str = ""
    postcode:      str = ""
    country:       str = ""
    vat_number:    str = ""


class TokenResponse(BaseModel):
    access_token:  str
    refresh_token: str
    token_type:    str = "bearer"
    role:          str
    username:      str
    mfa_enrollment_required: bool = False


class MFARequiredResponse(BaseModel):
    mfa_required: bool = True
    mfa_token: str
    devices: list[dict]


class MFALoginRequest(BaseModel):
    mfa_token: str
    code: str


@functools.lru_cache(maxsize=1)
def _dummy_hash() -> str:
    return hash_password("no such user")


@router.post("/token")
async def login(
    request: Request,
    response: Response,
    form_data: OAuth2PasswordRequestForm = Depends(),
    db: AsyncSession = Depends(get_db),
):
    """Step 1: Username/password login. Returns tokens or MFA challenge."""
    client_ip = _get_client_ip(request)

    keys = (f"ip:{client_ip}", f"user:{form_data.username}")
    r = await get_redis()
    await _assert_not_blocked(r, *keys)

    result = await db.execute(select(User).where(User.username == form_data.username))
    user = result.scalar_one_or_none()
    # Hash even when the user is unknown, so response time does not reveal valid usernames
    auth_ok = await verify_password_async(
        form_data.password, user.hashed_password if user else _dummy_hash()
    ) and user is not None

    if not auth_ok:
        for key in keys:
            await _count_failure(r, key)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")

    if not user.is_active:
        raise HTTPException(status_code=403, detail="Account disabled")
    if user.is_suspended:
        raise HTTPException(status_code=403, detail="Account suspended")

    await _clear_failures(r, *keys)

    # Check for active MFA devices
    mfa_result = await db.execute(
        select(MFADevice).where(
            MFADevice.user_id == user.id,
            MFADevice.is_active == True,
        )
    )
    mfa_devices = mfa_result.scalars().all()

    # MFA enrollment required for roles listed in MFA_REQUIRED_ROLES
    mfa_enrollment_required = (mfa_required_for(user) and not mfa_devices)

    if mfa_devices:
        # Return MFA challenge token instead of access token
        mfa_token = create_mfa_token(user.id)
        return {
            "mfa_required": True,
            "mfa_token": mfa_token,
            "devices": [
                {"id": d.id, "name": d.name, "type": "totp"}
                for d in mfa_devices
            ],
        }

    # Set httpOnly cookies for XSS-safe session persistence
    access_token  = create_access_token(user.id, user.role, mfa_verified=False)
    refresh_token = create_refresh_token(user.id)
    token_resp = TokenResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        role=user.role,
        username=user.username,
        mfa_enrollment_required=mfa_enrollment_required,
    )
    set_tokens_in_cookies(response, access_token, refresh_token)
    return token_resp


def totp_matches(device: MFADevice, code: str) -> bool:
    totp = pyotp.TOTP(device.secret, digest=device.algorithm, digits=device.digits, interval=device.period)
    return totp.verify(code, valid_window=1)


async def _use_recovery_code(user: User, code: str) -> bool:
    """Consume a one-time recovery code. The caller commits."""
    if not re.fullmatch(r"[0-9a-f]{16}", code.lower()):
        return False
    try:
        hashes = json.loads(user.recovery_codes_hash or "[]")
    except ValueError:
        return False
    for h in hashes:
        if await verify_password_async(code.lower(), h):
            user.recovery_codes_hash = json.dumps([x for x in hashes if x != h])
            return True
    return False


@router.post("/mfa-verify")
async def mfa_verify(
    body: MFALoginRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
):
    """Step 2: Verify MFA code with temporary token to complete login."""
    try:
        user, _ = await validate_token(body.mfa_token, db, token_type="mfa_challenge")
    except HTTPException:
        raise HTTPException(401, "Invalid or expired MFA token")

    key = f"mfa:{user.id}"
    r = await get_redis()
    await _assert_not_blocked(r, key)

    result = await db.execute(
        select(MFADevice).where(MFADevice.user_id == user.id, MFADevice.is_active == True)
    )
    devices = result.scalars().all()
    if not devices:
        raise HTTPException(400, "No active MFA devices found")

    code = body.code.strip().replace(" ", "")
    now = datetime.now(timezone.utc)
    verified = False
    for device in devices:
        if totp_matches(device, code):
            device.last_used = now
            verified = True
            break
    if not verified:
        verified = await _use_recovery_code(user, code)

    if not verified:
        await _count_failure(r, key)
        raise HTTPException(400, "Invalid MFA code")

    await db.commit()
    await _clear_failures(r, key)
    await blacklist_token(body.mfa_token)   # a challenge is good for one login

    # Set httpOnly cookies
    access_token  = create_access_token(user.id, user.role, mfa_verified=True)
    refresh_token = create_refresh_token(user.id, mfa_verified=True)
    token_resp = TokenResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        role=user.role,
        username=user.username,
    )
    set_tokens_in_cookies(response, access_token, refresh_token)
    return token_resp


@router.post("/register", status_code=201)
async def register(req: RegisterRequest, request: Request, db: AsyncSession = Depends(get_db)):
    # IP-based rate limiting (5 attempts per hour)
    client_ip = request.client.host if request.client else "unknown"
    if client_ip != "unknown":
        r = await get_redis()
        if r:
            reg_key = f"auth:register:{client_ip}"
            count = await r.incr(reg_key)
            if count == 1:
                await r.expire(reg_key, 3600)
            if count > 5:
                raise HTTPException(429, "Too many registration attempts. Try again in 1 hour.")

    # Validate password strength
    pw_error = validate_password_strength(req.password)
    if pw_error:
        raise HTTPException(400, pw_error)

    # First user becomes superadmin
    taken = await db.execute(
        select(User.id).where((User.username == req.username) | (User.email == req.email)).limit(1)
    )
    if taken.first():
        raise HTTPException(409, "Username or email is already in use")
    is_first = (await db.execute(select(User.id).limit(1))).first() is None
    user = User(
        username=req.username,
        email=req.email,
        hashed_password=await hash_password_async(req.password),
        full_name=req.full_name,
        role=Role.superadmin if is_first else Role.user,
        company=req.company,
        phone=req.phone,
        address_line1=req.address_line1,
        address_line2=req.address_line2,
        city=req.city,
        state=req.state,
        postcode=req.postcode,
        country=req.country,
        vat_number=req.vat_number,
    )
    db.add(user)
    await db.commit()
    await db.refresh(user)

    if not is_first:
        spawn(notify_push(
            type    = "user_registered",
            title   = f"New user registered: {user.username}",
            message = f"'{user.username}' ({user.email}) registered a new account.",
            details = {
                "Username": user.username,
                "Email":    user.email,
                "Role":     user.role,
                "Name":     user.full_name or "\u2014",
            },
        ))

    return {"id": user.id, "username": user.username, "role": user.role}


@router.get("/me")
async def me(current: User = Depends(get_current_user)):
    return {
        "id":             current.id,
        "username":       current.username,
        "email":          current.email,
        "full_name":      current.full_name,
        "preferred_name": current.preferred_name or "",
        "role":           current.role,
        "is_active":      current.is_active,
        "disk_quota_mb":  current.disk_quota_mb,
        "bw_quota_mb":    current.bw_quota_mb,
        "max_domains":    current.max_domains,
        "company":        current.company,
        "phone":          current.phone,
        "address_line1":  current.address_line1,
        "address_line2":  current.address_line2,
        "city":           current.city,
        "state":          current.state,
        "postcode":       current.postcode,
        "country":        current.country,
        "mfa_enabled":    current.mfa_enabled,
        "password_changed_at": current.password_changed_at.isoformat() if current.password_changed_at else None,
        "consent_version": current.consent_version,
        "marketing_opt_in": current.marketing_opt_in,
    }


# ── Pydantic models ──────────────────────────────────────────────────────────
class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str


@router.post("/change-password")
async def change_password(
    req: ChangePasswordRequest,
    response: Response,
    current: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Change the authenticated user's password with history check."""
    # 1. Verify current password
    if not await verify_password_async(req.current_password, current.hashed_password):
        raise HTTPException(status_code=400, detail="Current password is incorrect.")

    # 2. Validate new password strength
    strength_errors = validate_password_strength(req.new_password)
    if strength_errors:
        raise HTTPException(status_code=400, detail=strength_errors)

    # 3. Check password history (prevent reuse of last N passwords)
    history_result = await db.execute(
        select(PasswordHistory)
        .where(PasswordHistory.user_id == current.id)
        .order_by(PasswordHistory.created_at.desc())
    )
    recent = history_result.scalars().all()
    for hashed in [current.hashed_password, *(h.hashed_password for h in recent)]:
        if await verify_password_async(req.new_password, hashed):
            raise HTTPException(
                status_code=400,
                detail="You have used this password recently. Please choose a different password.",
            )

    # 4. Hash new password
    new_hash = await hash_password_async(req.new_password)
    old_hash = current.hashed_password
    current.hashed_password = new_hash
    current.password_changed_at = datetime.now(timezone.utc)

    # 5. Archive old password to history (keep last N)
    # Use PASSWORD_HISTORY from env or default to 5
    max_history = int(os.environ.get("PASSWORD_HISTORY", "5"))
    history = PasswordHistory(user_id=current.id, hashed_password=old_hash)
    db.add(history)

    # Keep the newest entries: the one added above plus max_history - 1 older ones
    for old in recent[max(max_history - 1, 0):]:
        await db.delete(old)

    # Sign out every other session. Only this browser gets a new one.
    current.sessions_valid_after = time.time()
    await db.commit()

    # current session passed MFA if it was needed, otherwise it would not have a token
    verified = bool(current.mfa_enabled)
    access_token = create_access_token(current.id, current.role, mfa_verified=verified)
    new_refresh = create_refresh_token(current.id, mfa_verified=verified)
    set_tokens_in_cookies(response, access_token, new_refresh)
    return {"ok": True, "message": "Password changed successfully.", "access_token": access_token}


async def _rotate_session(refresh_cookie: str, db: AsyncSession) -> tuple[User, str, str]:
    """Exchange a refresh token for a new pair, or raise 401."""
    user, claims = await validate_token(refresh_cookie, db, token_type="refresh")
    if time.time() - float(claims.get("iat") or 0) > _REFRESH_IDLE_TIMEOUT:
        raise HTTPException(401, "Session expired due to inactivity. Please log in again.")
    mfa = bool(claims.get("mfa"))
    access_token = create_access_token(user.id, user.role, mfa_verified=mfa)
    new_refresh = create_refresh_token(user.id, mfa_verified=mfa)
    await blacklist_token(refresh_cookie, rotated=True)
    return user, access_token, new_refresh


def _session_body(user: User, access_token: str) -> dict:
    return {
        "access_token": access_token,
        "token_type": "bearer",
        "role": user.role,
        "username": user.username,
        "id": user.id,
        "email": user.email,
    }


@router.get("/session")
async def get_session(
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Restore a session from the httpOnly refresh cookie (page reload).

    If a valid refresh_token cookie exists, returns a new access_token and user info.
    The frontend stores the access_token in memory and sends it as Bearer header.
    """
    access_cookie = get_token_from_cookie(request, ACCESS_COOKIE)
    if access_cookie:
        try:
            user, _ = await validate_token(access_cookie, db)
            return _session_body(user, access_cookie)
        except HTTPException:
            pass  # Fall through to refresh token

    refresh_cookie = get_token_from_cookie(request, REFRESH_COOKIE)
    if refresh_cookie:
        try:
            user, access_token, new_refresh = await _rotate_session(refresh_cookie, db)
            response = JSONResponse(_session_body(user, access_token))
            set_tokens_in_cookies(response, access_token, new_refresh)
            return response
        except HTTPException:
            pass

    # No valid session
    response = JSONResponse({"detail": "No active session"}, status_code=401)
    clear_auth_cookies(response)
    return response


@router.post("/refresh")
async def refresh_token(
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Exchange a refresh token (from httpOnly cookie) for new tokens."""
    refresh_cookie = get_token_from_cookie(request, REFRESH_COOKIE)
    if not refresh_cookie:
        raise HTTPException(401, "No refresh token")

    user, access_token, new_refresh = await _rotate_session(refresh_cookie, db)

    response = JSONResponse({
        "access_token": access_token,
        "refresh_token": new_refresh,
        "token_type": "bearer",
        "role": user.role,
        "username": user.username,
    })
    set_tokens_in_cookies(response, access_token, new_refresh)
    return response


@router.post("/logout", status_code=204)
async def logout(request: Request, db: AsyncSession = Depends(get_db)):
    """End this session: revoke both tokens and clear the cookies.

    Works with an expired access token too, so that the refresh token is always revoked.
    """
    header = request.headers.get("Authorization", "")
    tokens = {
        header[7:] if header.startswith("Bearer ") else "",
        get_token_from_cookie(request, ACCESS_COOKIE) or "",
        get_token_from_cookie(request, REFRESH_COOKIE) or "",
    } - {""}

    for token in tokens:
        if await blacklist_token(token):
            continue
        # No Redis to record a single token: sign the user out everywhere instead
        for kind in ("access", "refresh"):
            try:
                user, _ = await validate_token(token, db, token_type=kind)
            except HTTPException:
                continue
            await revoke_user_sessions(user.id)

    response = Response(status_code=204)
    clear_auth_cookies(response)
    return response
