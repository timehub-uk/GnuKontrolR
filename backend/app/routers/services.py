"""
Customer services marketplace.
Allows customers to install / enable / disable additional services
inside their domain container: Nginx, Apache, Lighttpd, Node.js,
Laravel, WordPress, Django, etc.

All docker exec operations use the Docker HTTP API via docker-api-proxy.
"""

import asyncio

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.access import require_domain_access
from app.docker_client import exec_run_sync
from app.models.domain import Domain
from app.site_container import site_container_name

router = APIRouter(prefix="/api/services", tags=["services"])

# ────────────────────────────────────────────────────────────────────────────
# Service catalogue — what customers can install
# ────────────────────────────────────────────────────────────────────────────
CATALOGUE: dict[str, dict] = {
    # ── Web Servers ──────────────────────────────────────────────────────────
    "nginx": {
        "name": "Nginx",
        "category": "web_server",
        "description": "High-performance HTTP server and reverse proxy.",
        "icon": "🌐",
        "supervisor_program": "nginx",
        "web_server_value": "nginx",
        "incompatible": ["apache", "lighttpd"],
    },
    "apache": {
        "name": "Apache 2",
        "category": "web_server",
        "description": "The world's most widely used web server, with .htaccess support.",
        "icon": "🪶",
        "supervisor_program": "apache2",
        "web_server_value": "apache",
        "incompatible": ["nginx", "lighttpd"],
    },
    "lighttpd": {
        "name": "Lighttpd",
        "category": "web_server",
        "description": "Lightweight, high-speed web server ideal for low-memory environments.",
        "icon": "⚡",
        "supervisor_program": "lighttpd",
        "web_server_value": "lighttpd",
        "incompatible": ["nginx", "apache"],
    },
    # ── Runtime ──────────────────────────────────────────────────────────────
    "nodejs": {
        "name": "Node.js 20",
        "category": "runtime",
        "description": "JavaScript runtime powered by Chrome V8 engine, with PM2 process manager.",
        "icon": "🟢",
        "supervisor_program": "node",
        "env_key": "NODE_ENABLED",
        "env_value": "true",
        "incompatible": [],
    },
    # ── PHP Frameworks ────────────────────────────────────────────────────────
    "laravel": {
        "name": "Laravel",
        "category": "php_framework",
        "description": "The PHP framework for web artisans. Installs via Composer.",
        "icon": "🔴",
        "install_cmd": ["composer", "create-project", "laravel/laravel", "/var/www/html", "--prefer-dist"],
        "requires": ["nginx"],
        "incompatible": ["wordpress"],
    },
    "wordpress": {
        "name": "WordPress",
        "category": "php_framework",
        "description": "World's most popular CMS. Installed via WP-CLI.",
        "icon": "🔵",
        "install_cmd": [
            "bash",
            "-c",
            "wp core download --path=/var/www/html --allow-root && "
            "wp config create --path=/var/www/html --dbhost=$DB_HOST "
            "--dbname=$DB_NAME --dbuser=$DB_USER --dbpass=$DB_PASS --allow-root",
        ],
        "requires": ["nginx"],
        "incompatible": ["laravel", "django"],
    },
    "codeigniter": {
        "name": "CodeIgniter 4",
        "category": "php_framework",
        "description": "Lightweight PHP framework with a small footprint.",
        "icon": "🔥",
        "install_cmd": ["composer", "create-project", "codeigniter4/appstarter", "/var/www/html"],
        "requires": ["nginx"],
        "incompatible": ["laravel", "wordpress"],
    },
    # ── Python ────────────────────────────────────────────────────────────────
    "django": {
        "name": "Django",
        "category": "python_framework",
        "description": "High-level Python web framework. Served via Gunicorn + Nginx.",
        "icon": "🐍",
        "install_cmd": ["bash", "-c", "pip3 install django gunicorn && django-admin startproject mysite /var/www/app"],
        "requires": ["nginx"],
        "incompatible": ["laravel", "wordpress"],
    },
    "flask": {
        "name": "Flask",
        "category": "python_framework",
        "description": "Lightweight WSGI Python microframework.",
        "icon": "🫙",
        "install_cmd": ["bash", "-c", "pip3 install flask gunicorn"],
        "requires": ["nginx"],
        "incompatible": [],
    },
    # ── Databases ─────────────────────────────────────────────────────────────
    "sqlite": {
        "name": "SQLite",
        "category": "database",
        "description": "Serverless embedded SQL database. Stored at /var/db/site.db.",
        "icon": "📦",
        "incompatible": [],
    },
    # ── Other ─────────────────────────────────────────────────────────────────
    "composer": {
        "name": "Composer",
        "category": "tool",
        "description": "PHP dependency manager. Pre-installed — always available.",
        "icon": "📦",
        "always_installed": True,
        "incompatible": [],
    },
    "wpcli": {
        "name": "WP-CLI",
        "category": "tool",
        "description": "Command-line tool for managing WordPress installations.",
        "icon": "🔧",
        "always_installed": True,
        "incompatible": [],
    },
    "pm2": {
        "name": "PM2",
        "category": "tool",
        "description": "Production Node.js process manager. Available when Node.js is enabled.",
        "icon": "🔄",
        "always_installed": True,
        "incompatible": [],
    },
}

# ────────────────────────────────────────────────────────────────────────────
# Helpers
# ────────────────────────────────────────────────────────────────────────────


def _run_in_container(domain: str, cmd: list[str], timeout: int = 120) -> tuple[int, str]:
    """Run a catalogue command. Blocking: call it from a worker thread."""
    try:
        return exec_run_sync(site_container_name(domain), cmd, timeout=timeout)
    except httpx.HTTPError as exc:
        return -1, str(exc)


def _supervisor_ctl(domain: str, action: str, program: str) -> tuple[int, str]:
    return _run_in_container(domain, ["supervisorctl", action, program])


def _detect_installed(domain: str) -> dict[str, bool]:
    """Detect which services are running inside the container."""
    _, out = _run_in_container(domain, ["supervisorctl", "status"])
    running = {line.split()[0] for line in out.splitlines() if " RUNNING " in f"{line} "}
    return {
        key: bool(info.get("always_installed")) or info.get("supervisor_program") in running
        for key, info in CATALOGUE.items()
    }


# ────────────────────────────────────────────────────────────────────────────
# Routes
# ────────────────────────────────────────────────────────────────────────────


@router.get("/catalogue")
async def get_catalogue():
    """Return the full services catalogue."""
    return CATALOGUE


def _catalogue_entry(service_id: str) -> dict:
    info = CATALOGUE.get(service_id)
    if info is None:
        raise HTTPException(404, f"Unknown service: {service_id}")
    return info


def _set_container_env(domain: str, key: str, value: str) -> None:
    """Set KEY=value in the container's /etc/environment, replacing an earlier value."""
    _run_in_container(
        domain,
        [
            "sh",
            "-c",
            'sed -i "/^$1=/d" /etc/environment; echo "$1=$2" >> /etc/environment',
            "sh",
            key,
            value,
        ],
    )


@router.get("/{domain}")
async def list_domain_services(row: Domain = Depends(require_domain_access)):
    """List installed / running services for a domain container."""
    return {
        "domain": row.name,
        "services": await asyncio.to_thread(_detect_installed, row.name),
        "catalogue": CATALOGUE,
    }


class ServiceAction(BaseModel):
    action: str  # enable | disable | install | uninstall | start | stop


_ACTIONS = {
    "enable": "enable",
    "start": "enable",
    "disable": "disable",
    "stop": "disable",
    "install": "install",
    "uninstall": "uninstall",
}


def _apply_action(domain: str, service_id: str, info: dict, action: str) -> dict:
    """Carry out *action*. Blocking: runs in a worker thread."""
    program = info.get("supervisor_program")

    if action == "enable":
        if "web_server_value" in info:
            for other in info.get("incompatible", []):
                other_program = CATALOGUE.get(other, {}).get("supervisor_program")
                if other_program:
                    _supervisor_ctl(domain, "stop", other_program)
            _set_container_env(domain, "WEB_SERVER", info["web_server_value"])
        elif "env_key" in info:
            _set_container_env(domain, info["env_key"], info["env_value"])
        else:
            raise HTTPException(400, f"Service {service_id} cannot be enabled this way.")
        if not program:
            return {"ok": True}
        code, out = _supervisor_ctl(domain, "start", program)
        return {"ok": code == 0, "output": out}

    if action == "disable":
        if not program:
            raise HTTPException(400, f"Service {service_id} cannot be disabled this way.")
        code, out = _supervisor_ctl(domain, "stop", program)
        return {"ok": code == 0, "output": out}

    if action == "install":
        if not info.get("install_cmd"):
            return {"ok": True, "message": f"{info['name']} is pre-installed. Use 'enable' to activate."}
        code, out = _run_in_container(domain, info["install_cmd"], timeout=300)
        if code != 0:
            raise HTTPException(500, f"Install failed: {out[-500:]}")
        return {"ok": True, "output": out}

    # uninstall: only stop the service, customer files stay
    if program:
        _supervisor_ctl(domain, "stop", program)
    return {"ok": True, "message": f"{info['name']} stopped. Files preserved."}


@router.post("/{domain}/{service_id}")
async def service_action(
    service_id: str,
    body: ServiceAction,
    row: Domain = Depends(require_domain_access),
):
    """Enable, disable, install, or uninstall a service on a domain container."""
    info = _catalogue_entry(service_id)
    if info.get("always_installed"):
        return {"ok": True, "message": f"{info['name']} is always available."}
    action = _ACTIONS.get(body.action.lower())
    if not action:
        raise HTTPException(400, f"Unknown action: {body.action}")
    return await asyncio.to_thread(_apply_action, row.name, service_id, info, action)


@router.get("/{domain}/{service_id}/status")
async def service_status(service_id: str, row: Domain = Depends(require_domain_access)):
    """Check status of a specific service in a domain container."""
    info = _catalogue_entry(service_id)
    if "supervisor_program" in info:
        _, out = await asyncio.to_thread(_supervisor_ctl, row.name, "status", info["supervisor_program"])
        return {"service": service_id, "running": "RUNNING" in out, "detail": out}
    return {"service": service_id, "running": info.get("always_installed", False)}
