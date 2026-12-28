"""Docker container management — one isolated container per domain."""
import asyncio
import errno
import logging
import os
import random
import secrets
import re
import socket
import subprocess
import httpx
from app.access import get_domain_for_user, require_domain_access
from app.http_client import panel_client
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from typing import Literal, Optional
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.auth import require_admin, get_current_user
from app.database import get_db
from app.background import spawn
from app.dns_helper import deprovision_domain_dns, provision_domain_dns
from app.models.container_port import ContainerPort
from app.models.domain import Domain
from app.models.user import User, Role
from app.site_container import (
    ensure_db_credentials, persistent_mounts, site_container_name, site_env, site_volumes,
)
from app.docker_client import (
    list_images, list_containers as dc_list_containers,
    inspect_container, create_container, start_container,
    stop_container, restart_container, pause_container, unpause_container,
    kill_container, remove_container, container_logs as dc_container_logs,
    container_stats as dc_container_stats, all_containers_stats, exec_run,
)

log = logging.getLogger("webpanel")

# ── Panel SSH keypair ─────────────────────────────────────────────────────────
# The panel service has its own ECDSA keypair stored on the host.
# On first run it is auto-generated. The public key is injected into every
# domain container so the panel service can SSH in as gnukontrolr-admin.
_PANEL_KEY_DIR  = "/var/webpanel/panel_ssh"
_PANEL_KEY_FILE = f"{_PANEL_KEY_DIR}/id_ecdsa"
_PANEL_PUB_FILE = f"{_PANEL_KEY_DIR}/id_ecdsa.pub"


def _ensure_panel_ssh_key() -> str:
    """Generate the panel's ECDSA keypair on first call. Return the public key."""
    os.makedirs(_PANEL_KEY_DIR, mode=0o700, exist_ok=True)
    if not os.path.exists(_PANEL_KEY_FILE):
        subprocess.run(
            ["ssh-keygen", "-t", "ecdsa", "-b", "521",
             "-f", _PANEL_KEY_FILE, "-N", "", "-C", "gnukontrolr-panel"],
            check=True, capture_output=True,
        )
        os.chmod(_PANEL_KEY_FILE, 0o600)
    with open(_PANEL_PUB_FILE) as fh:
        return fh.read().strip()


async def _inject_panel_ssh_key(domain: str, token: str | None = None) -> bool:
    """Push the panel's public key into the domain container. Returns True on success.

    Args:
        domain: the domain name for the target container.
        token:  the per-domain container API token (from the domain record).
                If None, looked up from the database.
    """
    try:
        pub_key = _ensure_panel_ssh_key()
    except Exception:
        return False

    # Resolve token from DB if not provided
    if not token:
        from app.database import AsyncSessionLocal as _AsyncSessionLocal
        async with _AsyncSessionLocal() as _db:
            _result = await _db.execute(select(Domain).where(Domain.name == domain))
            _dom = _result.scalar_one_or_none()
            if _dom:
                token = _dom.container_api_token or ""

    url = _container_api_url_direct(domain, "/admin/ssh-key")
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    for attempt in range(6):  # container may still be initialising
        try:
            async with panel_client(timeout=10, verify=False) as client:
                r = await client.post(url, json={"public_key": pub_key}, headers=headers)
                if r.status_code == 200:
                    return True
        except Exception:
            pass
        await asyncio.sleep(5)
    return False


def _site_auth(row: Domain) -> dict[str, str]:
    """Authorization header for a site's container API (each site has its own token)."""
    if not row.container_api_token:
        raise HTTPException(503, "This site has no API token yet. Recreate its container first.")
    return {"Authorization": f"Bearer {row.container_api_token}"}


def _container_api_url_direct(domain: str, path: str) -> str:
    name = container_name(domain)
    return f"https://{name}:9000{path}"

router = APIRouter(prefix="/api/docker", tags=["docker"])

NETWORK_NAME      = "webpanel_net"
NGINX_PROXY       = "webpanel_proxy"
PHP_IMAGE_PREFIX  = "webpanel/php-site"
SUPPORTED_PHP     = {"8.1", "8.2", "8.3", "8.4"}
DEFAULT_PHP       = "8.2"

# Shared read-only marketplace app cache mounted into every site container.
# Panel downloads/manages this; containers read from it without needing internet.
APP_CACHE_HOST_DIR = "/var/webpanel/app-cache"

# ── Per-service port ranges (unique host ports, never shared across containers)
# Container API (port 9000) is INTERNAL ONLY — never mapped to the host.
PORT_RANGES = {
    "ssh":       (10200, 14999),   # SFTP / SSH access
    "node":      (15000, 19999),   # Node.js direct access (optional expose)
    "websocket": (20000, 24999),   # WebSocket direct (optional)
}


def _port_is_free(port: int) -> bool:
    """Say whether nothing listens on the port, on IPv4 or IPv6.

    The panel runs in a container of its own, so this cannot see programs on the
    server itself. Docker reports those when it starts the site.
    """
    for family, addr in (
        (socket.AF_INET,  "127.0.0.1"),
        (socket.AF_INET6, "::1"),
    ):
        try:
            with socket.socket(family, socket.SOCK_STREAM) as s:
                s.bind((addr, port))
        except OSError as exc:
            # Any other error means that this address family is switched off here
            if exc.errno == errno.EADDRINUSE:
                return False
    return True


def container_name(domain: str) -> str:
    return site_container_name(domain)


def resolve_container(name_or_domain: str) -> str:
    """Return the actual Docker container name.
    If the value already looks like a container name (contains no dots and
    starts with a known prefix, or was passed as a raw container name from
    the list endpoint) return it as-is.  Otherwise treat it as a domain."""
    if not re.fullmatch(r"[a-zA-Z0-9_.-]+", name_or_domain):
        raise HTTPException(400, "Invalid container name")
    # Raw container names passed from the list page have no dots and are not
    # domain-like (e.g. "webpanel_api", "site_example_com").
    if "." not in name_or_domain:
        return name_or_domain
    return container_name(name_or_domain)


async def _allocate_port(db, domain: str, service: str) -> int:
    """
    Allocate a globally unique host port for a (domain, service) pair.

    Guarantees:
      - No two customers ever share the same host port for any service.
      - Re-entrant: returns the existing port if already allocated.
      - Race-safe: retries up to 10 times on DB unique-constraint collision,
        re-querying taken ports each attempt so the candidate pool shrinks.
      - Durable: persisted to DB — survives panel restarts.
    """
    # Return existing assignment without touching the DB again
    result = await db.execute(
        select(ContainerPort).where(
            ContainerPort.domain  == domain,
            ContainerPort.service == service,
        )
    )
    existing = result.scalar_one_or_none()
    if existing:
        return existing.host_port

    lo, hi = PORT_RANGES[service]
    loop = asyncio.get_running_loop()

    for attempt in range(10):
        # Re-query DB taken ports on every attempt so concurrent allocations
        # that committed between retries are excluded from the candidate pool.
        taken_result = await db.execute(
            select(ContainerPort.host_port).where(
                ContainerPort.host_port >= lo,
                ContainerPort.host_port <= hi,
            )
        )
        db_taken = {row[0] for row in taken_result.fetchall()}

        # Build the candidate list: DB-free ports in range, shuffled so we
        # don't hammer the same ports on every retry.
        candidates = list(set(range(lo, hi + 1)) - db_taken)
        if not candidates:
            raise RuntimeError(
                f"Port pool exhausted for service '{service}' "
                f"(range {lo}-{hi}, all {hi - lo + 1} slots recorded in DB)"
            )
        random.shuffle(candidates)

        # Walk candidates until we find one that is also free at the OS level.
        # _port_is_free does a real bind() — catches ports used by Docker,
        # system daemons, or anything else running on the host, not just our DB.
        port = None
        for candidate in candidates:
            free = await loop.run_in_executor(None, _port_is_free, candidate)
            if free:
                port = candidate
                break

        if port is None:
            # Every DB-free candidate was OS-busy — extremely unlikely but handle it.
            raise RuntimeError(
                f"All available ports for service '{service}' are in use by the OS "
                f"(range {lo}-{hi}). Check for external processes binding these ports."
            )

        db.add(ContainerPort(domain=domain, service=service, host_port=port))
        try:
            await db.commit()
            return port   # port is now exclusively ours in both DB and OS
        except IntegrityError:
            # Another request won the race and took this port between our OS
            # check and our commit.  Roll back and re-query on the next attempt.
            await db.rollback()

    raise RuntimeError(
        f"Could not allocate unique port for {domain}/{service} after 10 attempts"
    )


async def _release_ports(db, domain: str):
    """Free all port allocations for a domain on container deletion."""
    result = await db.execute(
        select(ContainerPort).where(ContainerPort.domain == domain)
    )
    for row in result.scalars().all():
        await db.delete(row)
    await db.commit()


async def _get_ports(db, domain: str) -> dict:
    """Return all port assignments for a domain as {service: host_port}."""
    result = await db.execute(
        select(ContainerPort).where(ContainerPort.domain == domain)
    )
    return {row.service: row.host_port for row in result.scalars().all()}


_PHP_UPDATE_SCRIPT = os.path.join(
    os.path.dirname(__file__),
    "../../../../docker/site-template/check-php-updates.sh"
)


@router.get("/php-versions")
async def list_php_versions(_=Depends(require_admin)):
    """Return locally built PHP versions and the current SUPPORTED_PHP set."""
    try:
        images = await list_images("webpanel/php-site")
        local = sorted(set(
            tag for img in images
            for tag in img.get("RepoTags", [])
            if ":" in tag and tag.split(":")[1][0].isdigit()
        ))
    except Exception:
        local = []
    return {"built": local, "supported": sorted(SUPPORTED_PHP)}


@router.post("/php-versions/check-updates")
async def check_php_updates(dry_run: bool = False, _=Depends(require_admin)):
    """
    Detect new PHP FPM versions on Docker Hub and build images for any not yet built.
    Runs check-php-updates.sh in the background — returns immediately with a job token.
    Poll GET /api/docker/php-versions to see newly built versions appear.
    """
    script = os.path.realpath(_PHP_UPDATE_SCRIPT)
    if not os.path.isfile(script):
        raise HTTPException(500, f"Update script not found: {script}")
    args = ["/bin/bash", script]
    if dry_run:
        args.append("--dry-run")
    # Run detached — building can take many minutes
    proc = subprocess.Popen(
        args,
        stdout=open("/var/log/gnukontrolr-php-update.log", "a"),
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    return {
        "ok":    True,
        "pid":   proc.pid,
        "log":   "/var/log/gnukontrolr-php-update.log",
        "dry_run": dry_run,
        "note":  "Build running in background. Poll GET /api/docker/php-versions for results.",
    }


@router.post("/php-versions/build")
async def build_php_version(version: str, _=Depends(require_admin)):
    """Force-build a specific PHP version image (e.g. '8.4')."""
    import re
    if not re.fullmatch(r"\d{1,3}\.\d{1,3}", version):
        raise HTTPException(400, "Version must be in X.Y format (e.g. 8.4)")
    script = os.path.realpath(_PHP_UPDATE_SCRIPT)
    if not os.path.isfile(script):
        raise HTTPException(500, f"Update script not found: {script}")
    proc = subprocess.Popen(
        ["/bin/bash", script, "--force", version],
        stdout=open("/var/log/gnukontrolr-php-update.log", "a"),
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    return {
        "ok":     True,
        "pid":    proc.pid,
        "version": version,
        "log":    "/var/log/gnukontrolr-php-update.log",
        "note":   f"Building webpanel/php-site:{version} in background.",
    }


@router.get("/containers")
async def list_containers(db=Depends(get_db), _=Depends(require_admin)):
    """Containers of the panel, with the site that each one belongs to."""
    sites = {container_name(name): (id_, name) for id_, name in await db.execute(select(Domain.id, Domain.name))}
    try:
        containers = await dc_list_containers(all=True, filters={"network": [NETWORK_NAME]})
    except Exception as e:
        raise HTTPException(500, f"Docker error: {e}")
    for c in containers:
        c["name"] = c["Names"][0].lstrip("/")
        c["domain_id"], c["domain"] = sites.get(c["name"], (None, None))
    return containers


@router.get("/containers/{domain}")
async def get_container(domain: str, db=Depends(get_db), current: User = Depends(get_current_user)):
    if not re.match(r"^[a-zA-Z0-9.-]+$", domain):
        raise HTTPException(400, "Invalid domain name")
    if current.role not in (Role.superadmin, Role.admin):
        result = await db.execute(select(Domain).where(Domain.name == domain, Domain.owner_id == current.id))
        if not result.scalar_one_or_none():
            raise HTTPException(403, "Access denied")
    name = container_name(domain)
    try:
        info = await inspect_container(name)
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 404:
            raise HTTPException(404, f"Container not found: {name}")
        raise HTTPException(500, f"Docker error: {e}")
    except Exception as e:
        raise HTTPException(500, f"Docker error: {e}")
    ports = await _get_ports(db, domain)
    return {**info, "_port_assignments": ports}


async def launch_site_container(
    db,
    domain: str,
    php_version: str,
    *,
    owner_email: str = "",
    web_server: str = "nginx",
    memory_mb: int = 1024,
    cpus: float = 0.5,
    enable_node: bool = False,
    keep_volumes: dict[str, str] | None = None,
) -> dict:
    """Create and start the container for *domain*.

    The site gets its own database login and API token. Shared platform
    credentials are never passed to it. *keep_volumes* re-attaches the data
    volumes of the container being replaced.
    """
    name    = container_name(domain)
    php_ver = php_version if php_version in SUPPORTED_PHP else DEFAULT_PHP
    row     = await db.scalar(select(Domain).where(Domain.name == domain))
    if row is None:
        raise RuntimeError(f"Domain {domain} no longer exists")

    db_name, db_user, db_pass = await ensure_db_credentials(db, domain)
    await provision_site_database(db_name, db_user, db_pass)

    doc_root = f"/var/webpanel/sites/{domain}/public_html"
    await asyncio.to_thread(os.makedirs, doc_root, exist_ok=True)
    await asyncio.to_thread(os.makedirs, APP_CACHE_HOST_DIR, exist_ok=True)

    ssh_port  = await _allocate_port(db, domain, "ssh")
    node_port = await _allocate_port(db, domain, "node") if enable_node else None
    port_bindings = {"22/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(ssh_port)}]}
    exposed_ports = {"22/tcp": {}, "9000/tcp": {}}   # 9000 = container API, never published
    if node_port:
        port_bindings["3000/tcp"] = [{"HostIp": "127.0.0.1", "HostPort": str(node_port)}]
        exposed_ports["3000/tcp"] = {}

    token = secrets.token_urlsafe(32)
    await create_container(
        name=name,
        image=f"{PHP_IMAGE_PREFIX}:{php_ver}",
        network=NETWORK_NAME,
        env=site_env(domain, db_name, db_user, db_pass, token, web_server),
        # The database name has a random part. Row numbers can be used again after a site is
        # deleted, and a new owner of the name would then get the old volumes.
        volumes=site_volumes(f"site_{db_name}", doc_root, APP_CACHE_HOST_DIR, keep_volumes),
        labels={
            "traefik.enable": "true",
            f"traefik.http.routers.{name}.rule": f"Host(`{domain}`) || Host(`www.{domain}`)",
            f"traefik.http.routers.{name}.tls": "true",
            f"traefik.http.routers.{name}.tls.certresolver": "le",
            # Without this Traefik sends visitors to the lowest port, which is SSH
            f"traefik.http.services.{name}.loadbalancer.server.port": "80",
            "gnukontrolr.acme_email": owner_email or "unset",
        },
        port_bindings=port_bindings,
        exposed_ports=exposed_ports,
        mem_limit=f"{memory_mb}m",
        cpus=cpus,
        tmpfs={"/tmp": "rw,size=256m", "/var/run": "rw,size=16m"},
        host_config={"RestartPolicy": {"Name": "unless-stopped"}},
    )
    # Save the token only once the container that uses it exists.
    row.container_api_token = token
    await db.commit()
    await start_container(name)
    return {
        "container": name, "php": php_ver, "token": token, "ssh_port": ssh_port,
        "db_name": db_name, "db_user": db_user, "db_pass": db_pass,
    }


async def provision_site_database(db_name: str, db_user: str, db_pass: str) -> None:
    """Create the site's schema and a login limited to it on the shared MySQL server."""
    if not all(re.fullmatch(r"[A-Za-z0-9_]+", v) for v in (db_name, db_user)) \
            or not re.fullmatch(r"[A-Za-z0-9_-]+", db_pass):
        raise ValueError("Unexpected characters in database credentials")
    root_pw = os.environ.get("MYSQL_ROOT_PASSWORD", "")
    # "_" is a wildcard in GRANT, so escape it to keep the grant to this schema only.
    pattern = db_name.replace("_", "\\_")
    sql = (
        f"CREATE DATABASE IF NOT EXISTS `{db_name}`; "
        f"CREATE USER IF NOT EXISTS '{db_user}'@'%' IDENTIFIED BY '{db_pass}'; "
        f"ALTER USER '{db_user}'@'%' IDENTIFIED BY '{db_pass}'; "
        f"GRANT ALL PRIVILEGES ON `{pattern}`.* TO '{db_user}'@'%'; "
        "FLUSH PRIVILEGES;"
    )
    try:
        # MYSQL_PWD keeps the root password off the command line.
        rc, out = await exec_run(
            "webpanel_mysql", ["mysql", "-uroot", "-e", sql], env={"MYSQL_PWD": root_pw},
        )
        if rc != 0:
            log.warning("MySQL setup for %s exited with %s", db_name, rc)
    except Exception as exc:
        log.warning("Could not set up the MySQL database for %s: %s", db_name, exc)


async def remove_site_container(domain: str) -> dict[str, str]:
    """Stop and remove a site's container. Returns its data volumes, which are kept."""
    name = container_name(domain)
    try:
        keep = persistent_mounts(await inspect_container(name))
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            return {}
        raise
    try:
        await stop_container(name)
    except Exception as exc:
        log.info("Stopping %s failed (%s); removing it anyway", name, exc)
    await remove_container(name, force=True)
    return keep


class CreateContainerRequest(BaseModel):
    web_server:  Literal["nginx", "apache", "lighttpd"] = "nginx"
    memory_mb:   int             = Field(1024, ge=128, le=65536)
    cpus:        float           = Field(0.5, gt=0, le=64)
    enable_node: bool            = False     # expose Node.js on unique host port
    php_version: Optional[str]   = None      # override domain's php_version


@router.post("/containers/{domain}/create")
async def create_domain_container(
    domain: str,
    body:   CreateContainerRequest = CreateContainerRequest(),
    db=Depends(get_db),
    row:    Domain = Depends(require_domain_access),
    _=Depends(require_admin),
):
    """
    Spin up the isolated Docker container for a domain.
    Each service gets its own unique, persisted host port.
    Container API (port 9000) stays internal — never mapped to host.
    Uses the Docker HTTP API via docker-api-proxy (no docker.sock).
    """
    name = container_name(domain)
    try:
        await inspect_container(name)
    except httpx.HTTPStatusError as e:
        if e.response.status_code != 404:
            raise HTTPException(500, f"Docker error: {e}")
    except Exception as e:
        raise HTTPException(500, f"Docker error: {e}")
    else:
        raise HTTPException(409, f"Container {name} already exists. Remove it first.")

    try:
        site = await launch_site_container(
            db, domain, body.php_version or row.php_version or DEFAULT_PHP,
            owner_email=row.acme_email or "", web_server=body.web_server,
            memory_mb=body.memory_mb, cpus=body.cpus, enable_node=body.enable_node,
        )
    except Exception as e:
        await _release_ports(db, domain)
        raise HTTPException(500, f"Failed to create container: {e}")

    # Provision DNS: create zone + A records in PowerDNS.
    await provision_domain_dns(row)

    # Inject panel SSH key in background (container needs a few seconds to start up)
    spawn(_inject_panel_ssh_key(domain, token=site["token"]))

    ssh_port = site["ssh_port"]
    return {
        "ok":          True,
        "container":   name,
        "domain":      domain,
        "ports":       await _get_ports(db, domain),
        "ssh_command": f"ssh -p {ssh_port} www-data@YOUR_SERVER_IP",
        "admin_ssh":   f"ssh -p {ssh_port} -i {_PANEL_KEY_FILE} gnukontrolr-admin@YOUR_SERVER_IP",
        "db_name":     site["db_name"],
        "db_user":     site["db_user"],
        "db_pass":     site["db_pass"],
        "note": (
            "Container API (port 9000) is internal-only on webpanel_net — "
            "not mapped to host by design."
        ),
    }


@router.get("/panel-ssh-key")
async def get_panel_ssh_key(_=Depends(require_admin)):
    """Return the panel service's SSH public key (auto-generated on first call)."""
    try:
        pub = _ensure_panel_ssh_key()
    except Exception as exc:
        raise HTTPException(500, f"Failed to generate panel SSH key: {exc}")
    return {"public_key": pub, "key_file": _PANEL_KEY_FILE}


@router.post("/containers/{domain}/inject-panel-key")
async def inject_panel_key(domain: str, _=Depends(require_admin)):
    """
    Inject the panel's SSH public key into an existing domain container.
    Use this for containers created before panel key support was added.
    """
    ok = await _inject_panel_ssh_key(domain)
    if not ok:
        raise HTTPException(503, "Could not inject key — is the container running?")
    return {
        "ok": True,
        "domain": domain,
        "admin_ssh": f"ssh -i {_PANEL_KEY_FILE} gnukontrolr-admin@<server_ip> -p <ssh_port>",
        "tip": "Get the SSH port via GET /api/docker/containers/{domain}/ports",
    }


@router.get("/containers/{domain}/ssh-info")
async def container_ssh_info(domain: str, db=Depends(get_db), _=Depends(require_admin)):
    """Return SSH connection details for a domain container (both customer and admin)."""
    ports = await _get_ports(db, domain)
    ssh_port = ports.get("ssh")
    if not ssh_port:
        raise HTTPException(404, "No SSH port allocated for this container")
    return {
        "domain":       domain,
        "ssh_port":     ssh_port,
        "customer_ssh": f"ssh -p {ssh_port} webuser@YOUR_SERVER_IP",
        "customer_sftp":f"sftp -P {ssh_port} www-data@YOUR_SERVER_IP",
        "admin_ssh":    f"ssh -p {ssh_port} -i {_PANEL_KEY_FILE} gnukontrolr-admin@YOUR_SERVER_IP",
        "panel_key":    _PANEL_PUB_FILE,
        "note":         "webuser = domain customer (real shell). www-data = SFTP-only (chrooted). gnukontrolr-admin = superadmin.",
    }


class WebUserSshKeyRequest(BaseModel):
    public_key: str


@router.post("/containers/{domain}/webuser-ssh-key")
async def set_webuser_ssh_key(domain: str, body: WebUserSshKeyRequest, db=Depends(get_db), current: User = Depends(get_current_user)):
    """
    Set the customer's SSH public key for the domain container (webuser account).
    Domain owner or admin can call this.
    """
    row = await get_domain_for_user(domain, current, db)
    url = _container_api_url_direct(domain, "/webuser/ssh-key")
    headers = _site_auth(row)
    async with panel_client(timeout=15, verify=False) as client:
        try:
            r = await client.post(url, json={"public_key": body.public_key}, headers=headers)
            r.raise_for_status()
        except httpx.ConnectError:
            raise HTTPException(503, "Container unreachable — is it running?")
        except httpx.HTTPStatusError as exc:
            raise HTTPException(exc.response.status_code, exc.response.text)
        except Exception as exc:
            raise HTTPException(500, str(exc))
    ports = await _get_ports(db, domain)
    ssh_port = ports.get("ssh", "???")
    return {
        "ok": True,
        "domain": domain,
        "user": "webuser",
        "ssh_command": f"ssh -p {ssh_port} webuser@YOUR_SERVER_IP",
    }


@router.get("/containers/{domain}/ports")
async def get_domain_ports(domain: str, db=Depends(get_db), _=Depends(require_domain_access)):
    """Return all unique port assignments for a domain's container."""
    ports = await _get_ports(db, domain)
    if not ports:
        raise HTTPException(404, f"No port assignments found for {domain}")
    return {"domain": domain, "ports": ports}


class ContainerAction(BaseModel):
    action: str  # start | stop | restart | pause | unpause


@router.post("/containers/{domain}/action")
async def container_action(domain: str, body: ContainerAction, _=Depends(require_admin)):
    name = resolve_container(domain)
    action_map = {
        "start": start_container,
        "stop": stop_container,
        "restart": restart_container,
        "pause": pause_container,
        "unpause": unpause_container,
        "kill": kill_container,
    }
    action_fn = action_map.get(body.action)
    if not action_fn:
        raise HTTPException(400, "Invalid action")
    try:
        await action_fn(name)
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 404:
            raise HTTPException(404, f"Container not found: {name}")
        raise HTTPException(500, f"Docker error: {e}")
    except Exception as e:
        raise HTTPException(500, f"Docker error: {e}")
    return {"ok": True, "container": name, "action": body.action}


@router.delete("/containers/{domain}")
async def delete_domain_container(domain: str, db=Depends(get_db), _=Depends(require_admin)):
    if not re.match(r"^[a-zA-Z0-9.-]+$", domain):
        raise HTTPException(400, "Invalid domain name")
    name = container_name(domain)
    try:
        await stop_container(name)
    except Exception:
        pass  # may already be stopped
    try:
        await remove_container(name, force=True)
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 404:
            raise HTTPException(404, f"Container not found: {name}")
        raise HTTPException(500, f"Docker error: {e}")
    except Exception as e:
        raise HTTPException(500, f"Docker error: {e}")
    # Release all port allocations for this domain
    await _release_ports(db, domain)
    # Remove DNS zone from PowerDNS.
    await deprovision_domain_dns(domain)
    return {"ok": True, "removed": name}


@router.get("/containers/{domain}/logs")
async def container_logs(domain: str, tail: int = 100, _=Depends(require_admin)):
    tail = min(max(tail, 1), 1000)
    name = resolve_container(domain)
    try:
        result = await dc_container_logs(name, tail=tail)
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 404:
            raise HTTPException(404, f"Container not found: {name}")
        raise HTTPException(500, f"Docker error: {e}")
    except Exception as e:
        raise HTTPException(500, f"Docker error: {e}")
    return {"logs": result, "stderr": ""}


class AdminSshKeyRequest(BaseModel):
    public_key: str


_CONTAINER_API_PORT = 9000
_TLS_VERIFY = False   # self-signed cert on internal network


def _container_api_url(domain: str, path: str) -> str:
    name = container_name(domain)
    return f"https://{name}:{_CONTAINER_API_PORT}{path}"


@router.post("/containers/{domain}/admin-ssh-key", status_code=200)
async def inject_admin_ssh_key(
    domain: str, body: AdminSshKeyRequest,
    row: Domain = Depends(require_domain_access), _=Depends(require_admin),
):
    """
    Inject a superadmin SSH public key into the domain container's
    gnukontrolr-admin user.  After this the superadmin can SSH directly
    into the container with full bash shell + TCP-forwarding rights.

    Returns the SSH command to use (port = allocated host SSH port for the container).
    """
    url = _container_api_url(domain, "/admin/ssh-key")
    headers = _site_auth(row)
    async with panel_client(timeout=15, verify=_TLS_VERIFY) as client:
        try:
            r = await client.post(url, json={"public_key": body.public_key}, headers=headers)
            r.raise_for_status()
        except httpx.ConnectError:
            raise HTTPException(503, "Container unreachable — is it running?")
        except httpx.HTTPStatusError as exc:
            raise HTTPException(exc.response.status_code, exc.response.text)
        except Exception as exc:
            raise HTTPException(500, str(exc))

    # Return the SSH connection command using the host-mapped SSH port
    return {
        "ok": True,
        "domain": domain,
        "user": "gnukontrolr-admin",
        "note": (
            "Use `GET /api/docker/containers/{domain}/ports` to find the host SSH port, "
            "then: ssh -p <port> gnukontrolr-admin@YOUR_SERVER_IP"
        ),
    }


@router.delete("/containers/{domain}/admin-ssh-key", status_code=200)
async def revoke_admin_ssh_key(
    domain: str, row: Domain = Depends(require_domain_access), _=Depends(require_admin),
):
    """Remove the superadmin SSH key from a domain container."""
    url = _container_api_url(domain, "/admin/ssh-key")
    headers = _site_auth(row)
    async with panel_client(timeout=10, verify=_TLS_VERIFY) as client:
        try:
            r = await client.delete(url, headers=headers)
            r.raise_for_status()
        except httpx.ConnectError:
            raise HTTPException(503, "Container unreachable")
        except Exception as exc:
            raise HTTPException(500, str(exc))
    return {"ok": True}


@router.get("/containers/{domain}/stats")
async def container_stats(domain: str, db=Depends(get_db), current: User = Depends(get_current_user)):
    if not re.match(r"^[a-zA-Z0-9.-]+$", domain):
        raise HTTPException(400, "Invalid domain name")
    if current.role not in (Role.superadmin, Role.admin):
        result = await db.execute(select(Domain).where(Domain.name == domain, Domain.owner_id == current.id))
        if not result.scalar_one_or_none():
            raise HTTPException(403, "Access denied")
    name = resolve_container(domain)
    try:
        stats = await dc_container_stats(name)
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 404:
            raise HTTPException(404, f"Container not found: {name}")
        raise HTTPException(500, f"Docker error: {e}")
    except Exception as e:
        raise HTTPException(500, f"Docker error: {e}")
    return stats


async def _collect_all_stats() -> dict:
    """Returns stats keyed by container name via the HTTP API."""
    try:
        return await all_containers_stats()
    except Exception:
        return {}


@router.get("/stats")
async def all_container_stats(_=Depends(require_admin)):
    """
    Return CPU / memory stats for every running container in one call.
    Uses the Docker HTTP API to gather stats.
    """
    return await _collect_all_stats()
