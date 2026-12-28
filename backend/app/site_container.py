"""Settings shared by every code path that creates a customer site container."""
import hashlib
import os
import re
import secrets

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.domain import Domain

# Anonymous volumes declared by the site image. They hold the site's private
# database and customer files, so they must survive a container rebuild.
PERSISTENT_PATHS = ("/var/db", "/var/customer")


def site_container_name(domain: str) -> str:
    safe = re.sub(r"[^a-zA-Z0-9_.-]", "_", domain)
    return "site_" + safe.replace(".", "_").replace("-", "_")


def db_name_for(domain: str) -> str:
    """Schema name for a domain. MySQL allows 64 characters."""
    safe = domain.replace(".", "_").replace("-", "_")
    if len(safe) <= 64:
        return safe
    return f"{safe[:55]}_{hashlib.sha256(domain.encode()).hexdigest()[:8]}"


def new_db_name(domain: str) -> str:
    """Schema name for a newly added domain.

    The random suffix keeps a re-registered domain from inheriting the database
    of a previous owner.
    """
    safe = domain.replace(".", "_").replace("-", "_")
    return f"{safe[:50]}_{secrets.token_hex(4)}"


def db_user_for(db_name: str) -> str:
    """Database login for a schema, unique per schema (MySQL allows 32 characters)."""
    return f"{db_name[:16]}_{hashlib.sha256(db_name.encode()).hexdigest()[:12]}"


async def ensure_db_credentials(db: AsyncSession, domain: str) -> tuple[str, str, str]:
    """Return (db_name, db_user, db_password), generating the login on first use.

    The password is random per site and stored encrypted on the domain row.
    """
    row = (await db.execute(select(Domain).where(Domain.name == domain))).scalar_one_or_none()
    if row is None:
        name = db_name_for(domain)
        return name, db_user_for(name), secrets.token_hex(20)
    name = row.db_name or db_name_for(domain)
    if not (row.db_user and row.db_password):
        row.db_user, row.db_password = db_user_for(name), secrets.token_hex(20)
        await db.commit()
    return name, row.db_user, row.db_password


def site_env(domain: str, db_name: str, db_user: str, db_pass: str,
             api_token: str, web_server: str = "nginx") -> list[str]:
    """Environment for a site container. Never include shared platform credentials."""
    return [
        f"DOMAIN={domain}",
        "DB_HOST=webpanel_mysql",
        f"DB_NAME={db_name}",
        f"DB_USER={db_user}",
        f"DB_PASS={db_pass}",
        "SMTP_HOST=webpanel_postfix",
        f"WEB_SERVER={web_server}",
        f"CONTAINER_API_TOKEN={api_token}",
        f"UPLOAD_SCAN={os.environ.get('SITE_UPLOAD_SCAN', 'required')}",
    ]


def site_volumes(prefix: str, doc_root: str, app_cache: str,
                 existing: dict[str, str] | None = None) -> list[str]:
    """Bind list for a site container.

    *prefix* names the volumes and must be unique per site.  *existing* maps
    container path to volume name, taken from the container being replaced, so
    that a rebuild keeps the site's data.
    """
    existing = existing or {}
    binds = [
        f"{doc_root}:/var/www/html",
        f"{app_cache}:/var/cache/gnukontrolr/apps:ro",
    ]
    for path in PERSISTENT_PATHS:
        volume = existing.get(path) or f"{prefix}_{path.rsplit('/', 1)[-1]}"
        binds.append(f"{volume}:{path}")
    return binds


def persistent_mounts(inspect: dict) -> dict[str, str]:
    """Pick the volumes to carry over from a `docker inspect` result."""
    return {
        m["Destination"]: m["Name"]
        for m in inspect.get("Mounts", [])
        if m.get("Type") == "volume" and m.get("Name") and m.get("Destination") in PERSISTENT_PATHS
    }
