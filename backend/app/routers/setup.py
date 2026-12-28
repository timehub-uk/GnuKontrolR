"""First-time setup wizard — status, completion, and cron creation."""

import base64
import logging
import os
import shlex
from datetime import datetime, timezone

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import hash_password_async, require_superadmin, revoke_user_sessions, validate_password_strength
from app.database import get_db
from app.docker_client import run_once
from app.models.fail2ban import Fail2banJail
from app.models.setup import SetupState
from app.models.user import User
from app.secrets import get_manifest, vault_is_mounted, vault_summary

log = logging.getLogger("webpanel")

# The wizard configures the whole server, so every endpoint here is for superadmins
router = APIRouter(prefix="/api/setup", tags=["setup"], dependencies=[Depends(require_superadmin)])

# Where GnuKontrolR is installed on the host
_HOST_INSTALL_DIR = os.environ.get("HOST_INSTALL_DIR", "/opt/gnukontrolr")

# Wizard steps that /step may set
_STEP_FIELDS = (
    "secrets_changed",
    "fail2ban_done",
    "geo_block_done",
    "grafana_done",
    "backup_cron_set",
    "cve_cron_set",
    "update_cron_set",
    "services_pruned",
    "mfa_configured",
    "dsar_contact_set",
    "data_retention_set",
    "consent_seeded",
    "privacy_policy_done",
)


async def _get_or_create_state(db: AsyncSession) -> SetupState:
    result = await db.execute(select(SetupState).limit(1))
    state = result.scalar_one_or_none()
    if not state:
        state = SetupState(completed=False, step_index=0)
        db.add(state)
        await db.commit()
        await db.refresh(state)
    return state


# ── Secrets Vault endpoints (security matrix) ─────────────────────────────


@router.get("/secrets/vault")
async def secrets_vault_status():
    """Return the secrets vault mount status and summary.

    The setup wizard uses this to verify the vault is correctly mounted
    and to display the installation UUID, secret count, and service mapping.
    """
    return vault_summary()


@router.get("/secrets/manifest")
async def secrets_manifest():
    """Return the full security matrix manifest (secrets.json).

    Maps every secret file to its purpose, owning service, permissions,
    and SHA-256 hash — for audit / verification in the setup wizard.
    """
    if not vault_is_mounted():
        raise HTTPException(status_code=503, detail="Secrets vault not mounted")
    m = get_manifest()
    if m is None:
        raise HTTPException(status_code=404, detail="No manifest found")
    return m


# ── Setup wizard status ────────────────────────────────────────────────────


@router.get("/status")
async def get_setup_status(
    db: AsyncSession = Depends(get_db),
):
    state = await _get_or_create_state(db)
    return {
        "completed": state.completed,
        "step_index": state.step_index,
        "steps": {name: getattr(state, name) for name in _STEP_FIELDS},
    }


class StepUpdate(BaseModel):
    field: str
    value: bool = True
    step_index: int | None = None


@router.post("/step")
async def update_step(body: StepUpdate, db: AsyncSession = Depends(get_db)):
    if body.field not in _STEP_FIELDS:
        raise HTTPException(400, f"Unknown setup step: {body.field}")
    state = await _get_or_create_state(db)
    setattr(state, body.field, body.value)
    if body.step_index is not None:
        state.step_index = body.step_index
    await db.commit()
    return {"ok": True}


@router.post("/complete")
async def complete_setup(
    db: AsyncSession = Depends(get_db),
):
    state = await _get_or_create_state(db)
    state.completed = True
    state.step_index = 99
    await db.commit()
    return {"ok": True}


@router.post("/reset")
async def reset_setup(
    db: AsyncSession = Depends(get_db),
):
    """Reset the setup wizard so it appears again on next page load."""
    state = await _get_or_create_state(db)
    state.completed = False
    state.step_index = 0
    for name in _STEP_FIELDS:
        setattr(state, name, False)
    await db.commit()
    return {"ok": True, "message": "Setup wizard has been reset."}


# ── Scheduled jobs on the host ─────────────────────────────────────────────

_CRON_FILE = "/etc/cron.d/gnukontrolr"


class CronChoice(BaseModel):
    backup: bool = True
    cve: bool = True
    update: bool = True


@router.post("/crons")
async def create_crons(body: CronChoice, db: AsyncSession = Depends(get_db)):
    """Install the panel's scheduled jobs on the host.

    Backup and update drive Docker Compose, so they must run on the host, not in this
    container. The panel refreshes its CVE feed by itself, so that choice is only recorded.
    """
    setup = f"cd {shlex.quote(_HOST_INSTALL_DIR)} && bash setup.sh"
    jobs = []
    if body.backup:
        jobs.append(f"0 2 * * * root {setup} backup >> /var/log/gnukontrolr-backup.log 2>&1")
    if body.update:
        jobs.append(f"0 5 * * 0 root {setup} update >> /var/log/gnukontrolr-update.log 2>&1")
    header = (
        "# GnuKontrolR scheduled jobs, written by the setup wizard\n"
        "SHELL=/bin/bash\nPATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin\n"
    )
    await _configure_host({_CRON_FILE: header + "".join(f"{job}\n" for job in jobs)}, [])

    state = await _get_or_create_state(db)
    state.backup_cron_set = body.backup
    state.cve_cron_set = body.cve
    state.update_cron_set = body.update
    await db.commit()
    return {"ok": True, "crons": len(jobs)}


@router.get("/crons/status")
async def cron_status(db: AsyncSession = Depends(get_db)):
    state = await _get_or_create_state(db)
    entries = [
        name
        for name, on in (
            ("backup", state.backup_cron_set),
            ("cve", state.cve_cron_set),
            ("update", state.update_cron_set),
        )
        if on
    ]
    return {"enabled": bool(entries), "entries": entries}


# ── Administrator password ─────────────────────────────────────────────────


class AdminPassword(BaseModel):
    new_password: str


@router.post("/admin-password")
async def set_admin_password(
    body: AdminPassword,
    db: AsyncSession = Depends(get_db),
    current: User = Depends(require_superadmin),
):
    """Change the signed-in superadmin's password and sign out their sessions.

    Infrastructure secrets (the session key and the database passwords) are changed on
    the server with ``bash setup.sh rotate-secrets``: they live in .env, which this
    container cannot write, and every service needs the new value at the same moment.
    """
    problem = validate_password_strength(body.new_password)
    if problem:
        raise HTTPException(400, problem)
    current.hashed_password = await hash_password_async(body.new_password)
    current.password_changed_at = datetime.now(timezone.utc)
    (await _get_or_create_state(db)).secrets_changed = True
    await db.commit()
    await revoke_user_sessions(current.id)
    return {"ok": True}


# ── fail2ban jail installer ────────────────────────────────────────────────────

_FILTERS: dict[str, str] = {
    "gnu-traefik": (
        '[Definition]\nfailregex = ^<HOST> - - \\S+ "\\w+ /[^"]*" (401|403) \\d+ ".*" ".*"$\nignoreregex =\n'
    ),
    "gnu-panel-api": (
        '[Definition]\nfailregex = ^.*?INFO:     <HOST>:\\d+ - "POST /api/auth/token HTTP/.*" 401\\b\nignoreregex =\n'
    ),
    "gnu-postfix": (
        "[Definition]\n"
        "failregex = ^.*?postfix/smtpd\\[\\d+\\]: warning: .*\\[<HOST>\\]: SASL (LOGIN|PLAIN) authentication failed\\b\n"
        "            ^.*?postfix/smtpd\\[\\d+\\]: warning: .*\\[<HOST>\\]: lost connection after AUTH\\b\n"
        "            ^.*?postfix/smtpd\\[\\d+\\]: warning: .*\\[<HOST>\\]: SASL authentication failed\\b\n"
        "ignoreregex =\n"
    ),
    "gnu-dovecot": (
        "[Definition]\n"
        "failregex = ^.*?dovecot.*?auth(?:-worker)?:\\s+(?:Error|Info|Warning):\\s+.*?(?:Authentication failed|aborted login|disconnected).*?\\[<HOST>\\]\\b\n"
        "            ^.*?dovecot.*?auth(?:-worker)?:\\s+(?:Error|Info|Warning):\\s+.*?\\[<HOST>\\].*?(?:Authentication failed|aborted login|disconnected)\\b\n"
        "ignoreregex =\n"
    ),
}

_JAILS_CONF: list[dict] = [
    {
        "name": "sshd",
        "port": "ssh",
        "filter_name": "sshd",
        "logpath": "/var/log/auth.log",
        "maxretry": 5,
        "findtime": 600,
        "bantime": 3600,
        "comment": "SSH brute-force protection",
    },
    {
        "name": "gnu-traefik",
        "port": "http,https",
        "filter_name": "gnu-traefik",
        "logpath": "/var/log/containers/webpanel_traefik.log",
        "maxretry": 10,
        "findtime": 600,
        "bantime": 3600,
        "comment": "Traefik unauthorized access (401/403)",
    },
    {
        "name": "gnu-panel-api",
        "port": "http,https",
        "filter_name": "gnu-panel-api",
        "logpath": "/var/log/containers/webpanel_api.log",
        "maxretry": 5,
        "findtime": 300,
        "bantime": 7200,
        "comment": "Panel API failed login attempts",
    },
    {
        "name": "gnu-postfix",
        "port": "smtp,submission",
        "filter_name": "gnu-postfix",
        "logpath": "/var/log/containers/webpanel_postfix.log",
        "maxretry": 3,
        "findtime": 300,
        "bantime": 86400,
        "comment": "Postfix SASL auth failures",
    },
    {
        "name": "gnu-dovecot",
        "port": "imap,imaps,pop3,pop3s",
        "filter_name": "gnu-dovecot",
        "logpath": "/var/log/containers/webpanel_dovecot.log",
        "maxretry": 3,
        "findtime": 300,
        "bantime": 86400,
        "comment": "Dovecot IMAP/POP3 auth failures",
    },
]

_TAILER_SCRIPT_START = """#!/usr/bin/env bash
set -euo pipefail
LOGDIR=/var/log/containers
mkdir -p "$LOGDIR"
for name in webpanel_traefik webpanel_postfix webpanel_dovecot webpanel_api; do
  pidfile="/var/run/docker-log-${name}.pid"
  if [ -f "$pidfile" ] && kill -0 "$(cat "$pidfile")" 2>/dev/null; then
    continue
  fi
  nohup docker logs -f --tail=0 "$name" > "${LOGDIR}/${name}.log" 2>&1 &
  echo $! > "$pidfile"
done
"""

_TAILER_SCRIPT_STOP = """#!/usr/bin/env bash
set -euo pipefail
for name in webpanel_traefik webpanel_postfix webpanel_dovecot webpanel_api; do
  pidfile="/var/run/docker-log-${name}.pid"
  if [ -f "$pidfile" ]; then
    pid=$(cat "$pidfile")
    kill "$pid" 2>/dev/null || true
    rm -f "$pidfile"
  fi
done
"""

_TAILER_SYSTEMD_UNIT = """[Unit]
Description=Docker container log tailers for fail2ban
After=docker.service
Requires=docker.service

[Service]
Type=oneshot
ExecStart=/usr/local/bin/start-docker-log-tailers
RemainAfterExit=true
ExecStop=/usr/local/bin/stop-docker-log-tailers

[Install]
WantedBy=multi-user.target
"""

_JAIL_DEFAULTS_CONF = (
    "# GnuKontrolR fail2ban defaults — do not edit manually\n"
    "[DEFAULT]\n"
    "bantime = 3600\n"
    "findtime = 600\n"
    "maxretry = 5\n"
    "banaction = nftables-multiport\n"
    "banaction_allports = nftables-allports\n"
    "ignoreip = 127.0.0.1/8 ::1 172.30.0.0/16\n"
    "backend = auto\n"
)


async def _configure_host(files: dict[str, str], commands: list[str]) -> None:
    """Write *files* on the host, then run *commands* there.

    Uses a one-off privileged container that enters the host's namespaces. Paths,
    contents and commands all come from this module, never from a request.
    """
    lines = ["set -e"]
    for path, content in files.items():
        encoded = base64.b64encode(content.encode()).decode()
        mode = "755" if path.startswith("/usr/local/bin/") else "644"
        quoted = shlex.quote(path)
        lines += [
            f"mkdir -p {shlex.quote(os.path.dirname(path))}",
            f"echo {encoded} | base64 -d > {quoted}",
            f"chmod {mode} {quoted}",
        ]
    lines += commands
    try:
        code, output = await run_once(
            "alpine:3.21",
            ["nsenter", "-t", "1", "-m", "-u", "-i", "-n", "-p", "--", "sh", "-c", "\n".join(lines)],
            {"Privileged": True, "PidMode": "host"},
        )
    except httpx.HTTPError as exc:
        log.error("Host setup could not run: %s", exc)
        raise HTTPException(502, "Docker refused the host setup step. See the panel log.")
    if code != 0:
        log.error("Host setup failed (%s): %s", code, output[-1000:])
        raise HTTPException(500, f"Host setup failed: {output[-300:].strip()}")


@router.post("/setup-fail2ban")
async def setup_fail2ban(db: AsyncSession = Depends(get_db)):
    """Install or re-apply fail2ban config. Idempotent, safe to call repeatedly."""
    files = {f"/etc/fail2ban/filter.d/{name}.conf": content for name, content in _FILTERS.items()}
    files["/etc/fail2ban/jail.d/00-webpanel-defaults.conf"] = _JAIL_DEFAULTS_CONF
    files["/usr/local/bin/start-docker-log-tailers"] = _TAILER_SCRIPT_START
    files["/usr/local/bin/stop-docker-log-tailers"] = _TAILER_SCRIPT_STOP
    files["/etc/systemd/system/docker-log-tailers.service"] = _TAILER_SYSTEMD_UNIT
    for cfg in _JAILS_CONF:
        files[f"/etc/fail2ban/jail.d/webpanel-{cfg['name']}.conf"] = (
            "# Auto-generated by GnuKontrolR\n"
            f"[{cfg['name']}]\n"
            "enabled  = true\n"
            f"maxretry = {cfg['maxretry']}\n"
            f"findtime = {cfg['findtime']}\n"
            f"bantime  = {cfg['bantime']}\n"
            f"port     = {cfg['port']}\n"
            f"filter   = {cfg['filter_name']}\n"
            f"logpath  = {cfg['logpath']}\n"
        )
    await _configure_host(
        files,
        [
            "command -v fail2ban-client >/dev/null || { echo 'fail2ban is not installed on the server'; exit 1; }",
            "systemctl daemon-reload",
            "systemctl enable --now docker-log-tailers",
            "systemctl restart fail2ban",
        ],
    )

    # Create jail records in the database if they do not exist yet
    existing = {j.name for j in (await db.execute(select(Fail2banJail))).scalars().all()}
    created = []
    for cfg in _JAILS_CONF:
        if cfg["name"] not in existing:
            jail = Fail2banJail(
                name=cfg["name"],
                port=cfg["port"],
                filter_name=cfg["filter_name"],
                logpath=cfg["logpath"],
                maxretry=cfg["maxretry"],
                findtime=cfg["findtime"],
                bantime=cfg["bantime"],
                comment=cfg["comment"],
                enabled=True,
            )
            db.add(jail)
            created.append(jail.name)

    state = await _get_or_create_state(db)
    state.fail2ban_done = True
    await db.commit()

    return {"ok": True, "jails": created or list(existing)}
