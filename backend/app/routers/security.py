"""
Security advisor — live domain/container security checks.
Exposes HTTP polling + WebSocket duplex endpoints.
Auto-fix actions for common misconfigurations.
"""

import asyncio
import ipaddress
import json
import re
import socket
import ssl
import time
from datetime import datetime, timezone

import httpx
from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel
from sqlalchemy import select

from app.access import get_domain_for_user, require_domain_access
from app.auth import authenticate_websocket, get_current_user, require_admin
from app.background import spawn
from app.database import AsyncSessionLocal, get_db
from app.docker_client import start_container, inspect_container
from app.models.domain import Domain
from app.models.user import User, Role
from app.routers.container_proxy import call_container, site_token
from app.site_container import site_container_name

router = APIRouter(prefix="/api/security", tags=["security"])


# ── Check definitions ─────────────────────────────────────────────────────────


def _check_ssl(domain: str) -> dict:
    """Verify SSL cert is valid and not expiring soon."""
    try:
        ctx = ssl.create_default_context()
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        with socket.create_connection((domain, 443), timeout=5) as sock:
            with ctx.wrap_socket(sock, server_hostname=domain) as conn:
                cert = conn.getpeercert()
        try:
            expires = datetime.strptime(cert["notAfter"], "%b %d %H:%M:%S %Y %Z").replace(tzinfo=timezone.utc)
        except ValueError:
            # Some certs use a slightly different format; treat as unknown expiry
            return {
                "id": "ssl_expiry",
                "severity": "warn",
                "title": "SSL Certificate Expiry Unknown",
                "message": "Could not parse certificate expiry date.",
                "auto_fixable": False,
            }
        days_left = (expires - datetime.now(timezone.utc)).days
        if days_left < 7:
            return {
                "id": "ssl_expiry",
                "severity": "critical",
                "title": "SSL Certificate Expiring",
                "message": f"Certificate expires in {days_left} days.",
                "auto_fixable": True,
                "remediation": "Request a new Let's Encrypt certificate via SSL / TLS page.",
            }
        if days_left < 30:
            return {
                "id": "ssl_expiry",
                "severity": "high",
                "title": "SSL Certificate Expiring Soon",
                "message": f"Certificate expires in {days_left} days.",
                "auto_fixable": True,
            }
        return {
            "id": "ssl_expiry",
            "severity": "pass",
            "title": "SSL Certificate Valid",
            "message": f"Certificate valid for {days_left} more days.",
        }
    except ssl.SSLError as e:
        return {
            "id": "ssl_valid",
            "severity": "critical",
            "title": "SSL Certificate Invalid",
            "message": str(e),
            "auto_fixable": True,
        }
    except Exception:
        return {
            "id": "ssl_reachable",
            "severity": "medium",
            "title": "SSL Check Skipped",
            "message": "Domain not publicly reachable for SSL check.",
            "details": ["This may be expected for local/dev domains."],
        }


async def _check_container_running(domain: str) -> dict:
    name = site_container_name(domain)
    try:
        info = await inspect_container(name)
        running = info.get("State", {}).get("Running", False)
        if running:
            return {
                "id": "container_running",
                "severity": "pass",
                "title": "Container Running",
                "message": "Domain container is active.",
            }
        return {
            "id": "container_running",
            "severity": "high",
            "title": "Container Stopped",
            "message": f"Container {name} is not running.",
            "auto_fixable": True,
            "remediation": f"docker start {name}",
        }
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 404:
            return {
                "id": "container_running",
                "severity": "critical",
                "title": "Container Not Found",
                "message": f"No container found for {domain}.",
                "auto_fixable": False,
                "remediation": "Create the domain container from the Containers page.",
            }
        return {"id": "container_running", "severity": "medium", "title": "Container Check Failed", "message": str(e)}
    except Exception as e:
        return {"id": "container_running", "severity": "medium", "title": "Container Check Failed", "message": str(e)}


_DOMAIN_RE = re.compile(
    r"^[a-zA-Z0-9]([a-zA-Z0-9\-]{0,61}[a-zA-Z0-9])?(\.[a-zA-Z0-9]([a-zA-Z0-9\-]{0,61}[a-zA-Z0-9])?)+$"
)


async def _resolves_to_public_address(domain: str) -> bool:
    """False when the name is internal or any of its addresses is not public.

    Keeps the checks below from being pointed at the panel's own network.
    """
    if not _DOMAIN_RE.match(domain) or domain.endswith((".local", ".internal", ".localhost")):
        return False
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(domain, 443)
    except OSError:
        return False
    return bool(infos) and all(ipaddress.ip_address(info[4][0]).is_global for info in infos)


async def _check_http_headers(domain: str) -> list[dict]:
    """Check for security HTTP headers."""
    checks = []
    try:
        # Redirects are not followed: they could point at an internal address
        async with httpx.AsyncClient(timeout=5, verify=False) as c:
            r = await c.get(f"https://{domain}")
            headers = {k.lower(): v for k, v in r.headers.items()}

        for header, detail in [
            ("x-frame-options", "Prevents clickjacking attacks"),
            ("x-content-type-options", "Prevents MIME-type sniffing"),
            ("referrer-policy", "Controls referrer information"),
            ("permissions-policy", "Restricts browser feature access"),
        ]:
            if header in headers:
                checks.append(
                    {"id": f"header_{header}", "severity": "pass", "title": f"Header: {header}", "message": detail}
                )
            else:
                checks.append(
                    {
                        "id": f"header_{header}",
                        "severity": "medium",
                        "title": f"Missing Header: {header}",
                        "message": detail,
                        "auto_fixable": True,
                        "remediation": f"Add to nginx config: add_header {header} ... always;",
                    }
                )

        # Content-Security-Policy is high severity if missing
        if "content-security-policy" not in headers:
            checks.append(
                {
                    "id": "header_csp",
                    "severity": "high",
                    "title": "Missing Content-Security-Policy",
                    "message": "CSP prevents XSS and data injection attacks.",
                    "auto_fixable": True,
                    "remediation": "add_header Content-Security-Policy \"default-src 'self'\" always;",
                }
            )
        else:
            checks.append(
                {"id": "header_csp", "severity": "pass", "title": "Content-Security-Policy Set", "message": ""}
            )

        # HSTS
        if "strict-transport-security" not in headers:
            checks.append(
                {
                    "id": "header_hsts",
                    "severity": "high",
                    "title": "Missing HSTS Header",
                    "message": "HTTP Strict Transport Security forces HTTPS.",
                    "auto_fixable": True,
                    "remediation": 'add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;',
                }
            )
        else:
            checks.append({"id": "header_hsts", "severity": "pass", "title": "HSTS Enabled", "message": ""})

    except Exception:
        checks.append(
            {
                "id": "headers_check",
                "severity": "low",
                "title": "HTTP Header Check Skipped",
                "message": "Domain not reachable for header inspection.",
            }
        )
    return checks


async def _check_open_ports(domain: str) -> list[dict]:
    """Warn about unexpected open ports (quick scan of common ones)."""
    risky_ports = {
        21: "FTP",
        23: "Telnet",
        3306: "MySQL",
        5432: "PostgreSQL",
        6379: "Redis",
        27017: "MongoDB",
        8080: "Alt HTTP",
    }
    checks = []

    async def probe(port):
        try:
            _, writer = await asyncio.wait_for(asyncio.open_connection(domain, port), timeout=3)
            writer.close()
            return True
        except (OSError, asyncio.TimeoutError):
            return False

    tasks = {port: asyncio.create_task(probe(port)) for port in risky_ports}
    for port, task in tasks.items():
        try:
            open_ = await task
            if open_:
                checks.append(
                    {
                        "id": f"port_{port}",
                        "severity": "high",
                        "title": f"Port {port} ({risky_ports[port]}) Open",
                        "message": f"{risky_ports[port]} is publicly accessible — should be restricted.",
                        "auto_fixable": False,
                        "remediation": f"Block port {port} in firewall: ufw deny {port}",
                    }
                )
        except Exception:
            pass
    return checks


async def run_all_checks(domain: str) -> list[dict]:
    if not await _resolves_to_public_address(domain):
        return [
            await _check_container_running(domain),
            {
                "id": "public_dns",
                "severity": "medium",
                "title": "Public Checks Skipped",
                "message": f"{domain} does not resolve to a public address, so its certificate, "
                "headers and ports could not be checked.",
            },
        ]
    ssl_check, container_check, header_checks, port_checks = await asyncio.gather(
        asyncio.to_thread(_check_ssl, domain),
        _check_container_running(domain),
        _check_http_headers(domain),
        _check_open_ports(domain),
    )
    return [ssl_check, container_check, *header_checks, *port_checks]


def _score(checks: list[dict]) -> int:
    return round(100 * sum(1 for c in checks if c["severity"] == "pass") / max(len(checks), 1))


# ── HTTP endpoint ─────────────────────────────────────────────────────────────


@router.get("/check/{domain}")
async def security_check(row: Domain = Depends(require_domain_access)):
    checks = await run_all_checks(row.name)
    return {
        "domain": row.name,
        "score": _score(checks),
        "checks": checks,
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }


# ── WebSocket duplex ──────────────────────────────────────────────────────────


@router.websocket("/ws/{domain}")
async def security_ws(websocket: WebSocket, domain: str):
    """
    Duplex WS: sends full check results on connect, then re-runs every 30s.
    Client can send {"action": "rescan"} to trigger immediate re-scan.
    """
    user = await authenticate_websocket(websocket)
    if user is None:
        await websocket.close(code=4001, reason="Unauthorized")
        return
    try:
        async with AsyncSessionLocal() as db:
            await get_domain_for_user(domain, user, db)
    except HTTPException:
        await websocket.close(code=4003, reason="Access denied")
        return
    await websocket.accept()
    try:

        async def send_checks():
            checks = await run_all_checks(domain)
            await websocket.send_json({"domain": domain, "score": _score(checks), "checks": checks})

        await send_checks()

        async def periodic():
            while True:
                await asyncio.sleep(30)
                await send_checks()

        recv_task = asyncio.create_task(_recv_commands(websocket, send_checks))
        periodic_task = asyncio.create_task(periodic())

        done, pending = await asyncio.wait(
            [recv_task, periodic_task],
            return_when=asyncio.FIRST_COMPLETED,
        )
        for t in pending:
            t.cancel()

    except WebSocketDisconnect:
        pass


async def _recv_commands(ws: WebSocket, rescan_fn):
    """Handle incoming commands from the client."""
    while True:
        try:
            msg = await ws.receive_text()
            data = json.loads(msg)
            if data.get("action") == "rescan":
                await rescan_fn()
        except (WebSocketDisconnect, RuntimeError):
            break
        except Exception:
            pass


# ── Auto-fix endpoint ─────────────────────────────────────────────────────────


class FixRequest(BaseModel):
    check_id: str


# All security headers applied together — idempotent, safe to rewrite every time.
_SECURITY_HEADERS_NGINX = """\
add_header X-Frame-Options "SAMEORIGIN" always;
add_header X-Content-Type-Options "nosniff" always;
add_header Referrer-Policy "strict-origin-when-cross-origin" always;
add_header Permissions-Policy "camera=(), microphone=(), geolocation=(), payment=()" always;
add_header Content-Security-Policy "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: https:; font-src 'self' data:; connect-src 'self'; frame-ancestors 'none';" always;
add_header Strict-Transport-Security "max-age=31536000; includeSubDomains; preload" always;
add_header Cross-Origin-Opener-Policy "same-origin" always;
add_header Cross-Origin-Resource-Policy "same-site" always;
"""

_HEADER_CHECK_IDS = {
    "header_x-frame-options",
    "header_x-content-type-options",
    "header_referrer-policy",
    "header_permissions-policy",
    "header_csp",
    "header_hsts",
}


@router.post("/fix/{domain}")
async def auto_fix(body: FixRequest, row: Domain = Depends(require_domain_access)):
    """Apply an auto-fix for a security check.  Domain owners can fix their own domains."""
    domain = row.name
    check_id = body.check_id

    # ── Any missing security header → apply the full hardened header set ──────
    if check_id in _HEADER_CHECK_IDS:
        await call_container(
            "POST",
            domain,
            "/secure/nginx",
            site_token(row),
            timeout=15,
            json={"name": "security_headers", "content": _SECURITY_HEADERS_NGINX},
        )
        return {
            "ok": True,
            "applied": list(_HEADER_CHECK_IDS),
            "message": (
                f"All security headers applied to {domain}.\n"
                "Headers: X-Frame-Options, X-Content-Type-Options, Referrer-Policy, "
                "Permissions-Policy, Content-Security-Policy, HSTS, COOP, CORP.\n"
                "Nginx reloaded inside container."
            ),
        }

    # ── Container not running ─────────────────────────────────────────────────
    if check_id == "container_running":
        name = site_container_name(domain)
        try:
            await start_container(name)
            return {"ok": True, "message": f"Container {name} started."}
        except httpx.HTTPStatusError as e:
            raise HTTPException(500, f"Docker start failed: {e.response.text}")
        except Exception as e:
            raise HTTPException(500, f"Failed to start container: {e}")

    raise HTTPException(400, f"No auto-fix available for check_id: {check_id!r}")


# ── Global threat intelligence (CISA KEV) ─────────────────────────────────────

_threats_cache: dict | None = None
_threats_cache_ts: float = 0
_THREATS_TTL = 300  # 5 minutes
_threats_fetching = False


async def _fetch_threats_bg():
    global _threats_cache, _threats_cache_ts, _threats_fetching
    if _threats_fetching:
        return
    _threats_fetching = True
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get("https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json")
            r.raise_for_status()
            data = r.json()
        vulns = data.get("vulnerabilities", [])
        vulns_sorted = sorted(vulns, key=lambda v: v.get("dateAdded", ""), reverse=True)[:20]
        threats = []
        for v in vulns_sorted:
            severity = "HIGH"
            product = v.get("product", "")
            vendor = v.get("vendorProject", "")
            if "critical" in v.get("shortDescription", "").lower():
                severity = "CRITICAL"
            elif any(x in v.get("shortDescription", "").lower() for x in ["remote code", "rce", "unauthenticated"]):
                severity = "CRITICAL"
            threats.append(
                {
                    "cve_id": v.get("cveID", ""),
                    "severity": severity,
                    "vendor": vendor,
                    "product": product,
                    "name": v.get("vulnerabilityName", ""),
                    "date_added": v.get("dateAdded", ""),
                    "due_date": v.get("dueDate", ""),
                    "notes": v.get("shortDescription", ""),
                    "ransomware": v.get("knownRansomwareCampaignUse", "Unknown"),
                    "nvd_url": f"https://nvd.nist.gov/vuln/detail/{v.get('cveID', '')}",
                }
            )
        result = {
            "threats": threats,
            "count": len(data.get("vulnerabilities", [])),
            "catalog_version": data.get("catalogVersion", ""),
            "fetched_at": datetime.now(timezone.utc).isoformat(),
        }
        _threats_cache = result
        _threats_cache_ts = time.time()
    except Exception:
        import logging

        logging.getLogger(__name__).exception("Failed to fetch CISA KEV catalog in background")
    finally:
        _threats_fetching = False


@router.get("/threats")
async def get_threats(_=Depends(get_current_user)):
    """
    Return recent CISA Known Exploited Vulnerabilities (KEV) catalog entries.
    Cached for 5 minutes to avoid hammering the CISA API. Fetched in a background task.
    """
    global _threats_cache, _threats_cache_ts
    now = time.time()
    if _threats_cache is None or (now - _threats_cache_ts) >= _THREATS_TTL:
        spawn(_fetch_threats_bg())

    if _threats_cache is None:
        return {"threats": [], "count": 0, "catalog_version": "", "fetched_at": datetime.now(timezone.utc).isoformat()}
    return _threats_cache


@router.delete("/threats/cache")
async def clear_threats_cache(_=Depends(require_admin)):
    """Force next call to re-fetch from CISA."""
    global _threats_cache, _threats_cache_ts
    _threats_cache = None
    _threats_cache_ts = 0
    return {"ok": True}


# ── Domain suggest autocomplete ───────────────────────────────────────────────


@router.get("/suggest/domains")
async def suggest_domains(
    q: str = "",
    db=Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Return domain name suggestions based on query (for SmartInput autocomplete)."""
    stmt = select(Domain.name)
    if user.role not in (Role.superadmin, Role.admin):
        stmt = stmt.where(Domain.owner_id == user.id)
    if q:
        stmt = stmt.where(Domain.name.ilike(f"%{q}%"))
    stmt = stmt.limit(10)
    result = await db.execute(stmt)
    return [row[0] for row in result.fetchall()]
