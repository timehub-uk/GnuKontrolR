"""
Proxy to individual container internal APIs (port 9000).
Allows the main panel to communicate with each domain container
over the internal webpanel_net Docker network.
"""

import re

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.background import BackgroundTask

from app.access import get_domain_for_user
from app.auth import get_current_user
from app.database import get_db
from app.http_client import CONTAINER_API_PORT, CONTAINER_API_TOKEN, panel_client
from app.models.domain import Domain
from app.models.user import User
from app.site_container import site_container_name

router = APIRouter(prefix="/api/container", tags=["container-proxy"])


def _container_api_url(domain: str, path: str) -> str:
    return f"https://{site_container_name(domain)}:{CONTAINER_API_PORT}{path}"


# Self-signed certs on container APIs — verify=False is intentional.
# Traffic is encrypted (TLS), authenticated with the site's own token and signed.
# The Docker internal bridge network is not reachable from the public internet.
_TLS_VERIFY = False

_MAX_UPLOAD = 100 * 1024 * 1024  # same limit as the container API


def site_token(row: Domain) -> str:
    """The site's own API token. Sites created before those existed use the shared one."""
    token = row.container_api_token or CONTAINER_API_TOKEN
    if not token:
        raise HTTPException(503, "This site has no API token yet. Recreate its container first.")
    return token


async def _assert_domain_access(domain: str, user: User, db: AsyncSession) -> str:
    """Check that *user* may manage *domain* and return the site's container API token."""
    return site_token(await get_domain_for_user(domain, user, db))


def _error_text(r: httpx.Response) -> str:
    """Readable reason from a container error answer."""
    try:
        data = r.json()
        return str(data.get("error") or data.get("detail") or "Container API error")[:300]
    except (ValueError, AttributeError):
        text = re.sub(r"<[^>]+>", " ", r.text)
        return re.sub(r"\s+", " ", text).strip()[:300] or f"Container API error {r.status_code}"


async def call_container(method: str, domain: str, path: str, token: str, *, timeout: float = 30, **kwargs) -> dict:
    """Call a site container's API and return its JSON answer.

    A refusal by the container (4xx) keeps its status, except 401 and 403: those mean the
    panel's token was wrong, not the user's session, so they become 502.
    """
    headers = {**kwargs.pop("headers", {}), "Authorization": f"Bearer {token}"}
    try:
        async with panel_client(timeout=timeout, verify=_TLS_VERIFY) as client:
            r = await client.request(method, _container_api_url(domain, path), headers=headers, **kwargs)
            r.raise_for_status()
            return r.json()
    except httpx.ConnectError:
        raise HTTPException(503, "Container not reachable (is it running?)")
    except httpx.TimeoutException:
        raise HTTPException(504, "Container API timed out")
    except httpx.HTTPStatusError as exc:
        code = exc.response.status_code
        if code in (401, 403) or exc.response.is_success:
            raise HTTPException(502, "The site container refused the panel's request. Recreate the container.")
        raise HTTPException(code, _error_text(exc.response))
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(502, f"Container API error: {exc}")


@router.get("/{domain}/health")
async def container_health(domain: str, user=Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    token = await _assert_domain_access(domain, user, db)
    return await call_container("GET", domain, "/health", token)


@router.get("/{domain}/info")
async def container_info(domain: str, user=Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    token = await _assert_domain_access(domain, user, db)
    return await call_container("GET", domain, "/info", token)


@router.get("/{domain}/services")
async def container_services(domain: str, user=Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    token = await _assert_domain_access(domain, user, db)
    return await call_container("GET", domain, "/services", token)


class ServiceActionBody(BaseModel):
    action: str  # start | stop | restart | status


@router.post("/{domain}/services/{program}")
async def container_service_action(
    domain: str,
    program: str,
    body: ServiceActionBody,
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    token = await _assert_domain_access(domain, user, db)
    return await call_container("POST", domain, f"/services/{program}", token, json={"action": body.action})


@router.get("/{domain}/files")
async def container_files(
    domain: str,
    path: str = "",
    area: str = "public",  # public | uploads | private
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """List directory contents.  area=public → /var/www/html, uploads, private."""
    token = await _assert_domain_access(domain, user, db)
    area = area if area in ("public", "uploads", "private") else "public"
    return await call_container("GET", domain, f"/files/{area}", token, params={"path": path})


class FileWriteBody(BaseModel):
    path: str
    content: str


@router.get("/{domain}/files/read")
async def container_file_read(
    domain: str,
    path: str,
    area: str = "public",
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Read a text file's content (≤ 512 KB)."""
    token = await _assert_domain_access(domain, user, db)
    area = area if area in ("public", "uploads", "private") else "public"
    return await call_container("GET", domain, f"/files/{area}/read", token, params={"path": path})


@router.post("/{domain}/files/write")
async def container_file_write(
    domain: str,
    body: FileWriteBody,
    area: str = "public",
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Write / create a text file."""
    token = await _assert_domain_access(domain, user, db)
    area = area if area in ("public", "uploads", "private") else "public"
    return await call_container(
        "POST", domain, f"/files/{area}/write", token, json={"path": body.path, "content": body.content}
    )


@router.delete("/{domain}/files")
async def container_file_delete(
    domain: str,
    path: str,
    area: str = "public",
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Delete a file or directory."""
    token = await _assert_domain_access(domain, user, db)
    area = area if area in ("public", "uploads", "private") else "public"
    return await call_container("DELETE", domain, f"/files/{area}", token, params={"path": path})


class MkdirBody(BaseModel):
    path: str


@router.post("/{domain}/files/mkdir")
async def container_mkdir(
    domain: str,
    body: MkdirBody,
    area: str = "public",
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Create a directory (and parents)."""
    token = await _assert_domain_access(domain, user, db)
    area = area if area in ("public", "uploads", "private") else "public"
    return await call_container("POST", domain, f"/files/{area}/mkdir", token, json={"path": body.path})


@router.post("/{domain}/files/upload")
async def container_file_upload(
    domain: str,
    request: Request,
    area: str = "public",
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Forward a multipart file upload to the container (includes ClamAV scan)."""
    token = await _assert_domain_access(domain, user, db)
    if area not in ("public", "uploads", "private"):
        area = "public"
    return await _forward_upload(domain, f"/files/{area}/upload", token, request)


async def _forward_upload(domain: str, path: str, token: str, request: Request):
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > _MAX_UPLOAD:
            raise HTTPException(413, "File too large (limit 100 MB). Use SFTP for bigger files.")
        chunks.append(chunk)
    return await call_container(
        "POST",
        domain,
        path,
        token,
        timeout=180,  # includes the virus scan
        content=b"".join(chunks),
        headers={"Content-Type": request.headers.get("content-type", "multipart/form-data")},
    )


class ExecBody(BaseModel):
    command: str  # whitelisted command key


@router.post("/{domain}/exec")
async def container_exec(
    domain: str, body: ExecBody, user=Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    """Run a whitelisted command inside the container (admin only)."""
    token = await _assert_domain_access(domain, user, db)
    return await call_container("POST", domain, "/exec", token, timeout=130, json={"command": body.command})


# ── Config backup / restore proxy ─────────────────────────────────────────────


@router.get("/{domain}/backups/{area}")
async def container_list_backups(
    domain: str, area: str, user=Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    """List rolling config snapshots for a given area (nginx/php/env/ssl)."""
    token = await _assert_domain_access(domain, user, db)
    return await call_container("GET", domain, f"/backups/{area}", token)


class RestoreBody(BaseModel):
    filename: str
    ts: int


@router.post("/{domain}/restore/{area}")
async def container_restore_backup(
    domain: str,
    area: str,
    body: RestoreBody,
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Restore a config snapshot from the container's own history."""
    token = await _assert_domain_access(domain, user, db)
    return await call_container(
        "POST", domain, f"/restore/{area}", token, json={"filename": body.filename, "ts": body.ts}
    )


# ── SFTP key management proxy ──────────────────────────────────────────────────


@router.post("/{domain}/sftp/create")
async def sftp_create(domain: str, user=Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """
    Generate an Ed25519 key pair and create/reset the SFTP-only OS user.
    Returns the private key (PEM) — only returned this once.
    """
    token = await _assert_domain_access(domain, user, db)
    return await call_container("POST", domain, "/sftp/create", token, json={})


@router.get("/{domain}/sftp/info")
async def sftp_info(domain: str, user=Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """Return SFTP connection info for the domain (host, port, user)."""
    token = await _assert_domain_access(domain, user, db)
    return await call_container("GET", domain, "/sftp/info", token)


# ── SSL certificate upload proxy ──────────────────────────────────────────────


class SslUploadBody(BaseModel):
    cert: str = ""
    key: str = ""


@router.post("/{domain}/secure/ssl")
async def upload_ssl(
    domain: str, body: SslUploadBody, user=Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    """Upload a custom SSL certificate + private key to the domain container."""
    token = await _assert_domain_access(domain, user, db)
    return await call_container("POST", domain, "/secure/ssl", token, json={"cert": body.cert, "key": body.key})


# ── Site backup proxy ──────────────────────────────────────────────────────────


@router.get("/{domain}/site-backup/list")
async def list_site_backups(domain: str, user=Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """List available full-site backups for the domain container."""
    token = await _assert_domain_access(domain, user, db)
    return await call_container("GET", domain, "/site-backup/list", token)


class SiteBackupCreateBody(BaseModel):
    type: str = "website"  # website | files | db | full


@router.post("/{domain}/site-backup/create")
async def create_site_backup(
    domain: str,
    body: SiteBackupCreateBody = SiteBackupCreateBody(),
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Trigger a site backup in the domain container.  type: website|files|db|full.
    Records the backup in the DB with a unique ID, CSC verification token, and SHA-256 checksum.
    """
    token = await _assert_domain_access(domain, user, db)
    result = await call_container("POST", domain, "/site-backup/create", token, timeout=1800, json={"type": body.type})

    # Record in DB with unique_id + csc_token + checksum_sha256 for verification
    from app.models.site_backup import SiteBackup

    record = SiteBackup(
        domain=domain,
        filename=result.get("filename", ""),
        backup_type=body.type,
        size=result.get("size"),
        checksum_sha256=result.get("checksum_sha256"),  # H13: container-provided SHA-256
        created_by=user.id,
    )
    db.add(record)
    await db.commit()
    await db.refresh(record)

    return {
        **result,
        "unique_id": record.unique_id,
        "csc_token": record.csc_token,
        "checksum_sha256": record.checksum_sha256,
        "db_id": record.id,
    }


@router.post("/{domain}/site-backup/upload")
async def upload_site_backup(
    domain: str,
    request: Request,
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Add a backup file that was downloaded earlier, so that it can be restored."""
    token = await _assert_domain_access(domain, user, db)
    return await _forward_upload(domain, "/site-backup/upload", token, request)


@router.post("/{domain}/site-backup/restore/{filename}")
async def restore_site_backup(
    domain: str,
    filename: str,
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Replace the site's files and databases with those in a backup."""
    token = await _assert_domain_access(domain, user, db)
    _check_backup_name(filename)
    return await call_container("POST", domain, f"/site-backup/restore/{filename}", token, timeout=1800)


@router.delete("/{domain}/site-backup/{filename}")
async def delete_site_backup(
    domain: str, filename: str, user=Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    """Delete a named site backup file from the domain container."""
    token = await _assert_domain_access(domain, user, db)
    _check_backup_name(filename)
    return await call_container("DELETE", domain, f"/site-backup/{filename}", token)


def _check_backup_name(filename: str) -> None:
    if not re.fullmatch(r"site-backup-[\w-]+\.tar\.gz", filename):
        raise HTTPException(400, "Invalid backup name")


@router.get("/{domain}/site-backup/download/{filename}")
async def download_site_backup(
    domain: str, filename: str, user=Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    """Stream a site backup file from the domain container."""
    token = await _assert_domain_access(domain, user, db)
    _check_backup_name(filename)
    client = panel_client(timeout=120, verify=_TLS_VERIFY)
    request = client.build_request(
        "GET",
        _container_api_url(domain, f"/site-backup/download/{filename}"),
        headers={"Authorization": f"Bearer {token}"},
    )
    try:
        r = await client.send(request, stream=True)
    except httpx.HTTPError:
        await client.aclose()
        raise HTTPException(503, "Container not reachable")
    if r.status_code != 200:
        await r.aclose()
        await client.aclose()
        raise HTTPException(404 if r.status_code == 404 else 502, "Backup not available")

    async def _close():
        await r.aclose()
        await client.aclose()

    headers = {"Content-Disposition": f'attachment; filename="{filename}"'}
    if "content-length" in r.headers:
        headers["Content-Length"] = r.headers["content-length"]
    return StreamingResponse(
        r.aiter_raw(),
        media_type="application/gzip",
        headers=headers,
        background=BackgroundTask(_close),
    )


@router.delete("/{domain}/sftp/revoke")
async def sftp_revoke(domain: str, user=Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """Revoke SFTP access — removes OS user and keys."""
    token = await _assert_domain_access(domain, user, db)
    return await call_container("DELETE", domain, "/sftp/revoke", token)
