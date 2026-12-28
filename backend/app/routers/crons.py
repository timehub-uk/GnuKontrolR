"""Cron job management — list, add, edit, delete, toggle system crontab entries."""

import logging
import re
import subprocess
import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from typing import Optional

from app.models.user import User
from app.auth import require_superadmin

log = logging.getLogger("webpanel")

router = APIRouter(prefix="/api/crons", tags=["crons"])

_CRON_HEADER = "# GnuKontrolR — auto-managed crons (DO NOT EDIT BELOW THIS LINE)"
_CRON_FOOTER = "# GnuKontrolR — end auto-managed crons"
_CRON_PATTERN = re.compile(
    r"^(\s*(?:#?\s*)?)"
    r"((?:@(?:reboot|yearly|annually|monthly|weekly|daily|hourly|midnight))\s+|"
    r"(?:[0-9*,/\-]+)\s+(?:[0-9*,/\-]+)\s+(?:[0-9*,/\-]+)\s+(?:[0-9*,/\-]+)\s+(?:[0-9*,/\-]+)\s+)"
    r"(.*)$"
)


class CronEntry(BaseModel):
    id: str
    schedule: str
    command: str
    comment: Optional[str] = None
    enabled: bool = True
    managed: bool = False


class CronCreate(BaseModel):
    schedule: str
    command: str
    comment: Optional[str] = None


class CronUpdate(BaseModel):
    schedule: Optional[str] = None
    command: Optional[str] = None
    comment: Optional[str] = None
    enabled: Optional[bool] = None


_SCHEDULE_RE = re.compile(
    r"^(?:@(?:reboot|yearly|annually|monthly|weekly|daily|hourly|midnight)|"
    r"[0-9*,/\-]+(?:[ \t]+[0-9*,/\-]+){4})$"
)


def _validate(schedule: str, command: str) -> tuple[str, str]:
    """Return the cleaned pair, or raise 400. One entry is always exactly one line."""
    schedule, command = schedule.strip(), command.strip()
    if not schedule or not command:
        raise HTTPException(400, "schedule and command are required")
    if any(c in schedule + command for c in "\r\n\0"):
        raise HTTPException(400, "schedule and command must be a single line")
    if not _SCHEDULE_RE.match(schedule):
        raise HTTPException(400, "Invalid cron schedule")
    return schedule, command


def _read_crontab() -> str:
    try:
        r = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=10)
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _write_crontab(content: str) -> None:
    try:
        subprocess.run(
            ["crontab", "-"], input=content.rstrip("\n") + "\n", capture_output=True, text=True, timeout=10, check=True
        )
    except subprocess.CalledProcessError as exc:
        raise HTTPException(400, f"crontab rejected the change: {exc.stderr.strip()[:200]}")
    except (OSError, subprocess.SubprocessError) as exc:
        log.error("crontab write failed: %s", exc)
        raise HTTPException(500, "Could not update the crontab")


def _parse_crontab() -> tuple[list[CronEntry], set[str], str]:
    raw = _read_crontab()
    lines = raw.splitlines()
    entries: list[CronEntry] = []
    in_managed = False
    managed_ids: set[str] = set()

    # First pass — assign stable IDs based on line content hash
    for i, line in enumerate(lines):
        stripped = line.strip()
        if _CRON_HEADER in stripped:
            in_managed = True
            continue
        if _CRON_FOOTER in stripped:
            in_managed = False
            continue
        if not stripped or stripped.startswith("#") and not _CRON_PATTERN.match(stripped):
            continue

        match = _CRON_PATTERN.match(stripped)
        if not match:
            continue

        schedule = match.group(2).strip()
        command = match.group(3).strip()
        is_commented = stripped.startswith("#")
        enabled = not is_commented
        comment = None

        label = f"{schedule} {command}"
        label_hash = str(uuid.uuid5(uuid.NAMESPACE_DNS, label))

        if in_managed:
            managed_ids.add(label_hash)

        entries.append(
            CronEntry(
                id=label_hash,
                schedule=schedule,
                command=command,
                comment=comment,
                enabled=enabled,
                managed=in_managed,
            )
        )

    return entries, managed_ids, raw


def _format_cron_line(entry: CronEntry) -> str:
    line = f"{entry.schedule} {entry.command}"
    if not entry.enabled:
        line = "# " + line
    return line


def _rebuild_crontab(entries: list[CronEntry]) -> str:
    managed: list[str] = []
    user: list[str] = []
    for e in entries:
        if e.managed:
            managed.append(_format_cron_line(e))
        else:
            user.append(_format_cron_line(e))

    parts = []
    if user:
        parts.append("\n".join(user))
    if managed:
        parts.append(_CRON_HEADER)
        parts.append("\n".join(managed))
        parts.append(_CRON_FOOTER)
    return "\n".join(parts) + "\n"


@router.get("/")
def list_crons(current: User = Depends(require_superadmin)):
    entries, managed_ids, raw = _parse_crontab()
    return {
        "entries": [e.model_dump() for e in entries],
        "managed_ids": list(managed_ids),
        "raw": raw,
    }


@router.post("/", status_code=201)
def create_cron(
    body: CronCreate,
    current: User = Depends(require_superadmin),
):
    schedule, command = _validate(body.schedule, body.command)
    label = f"{schedule} {command}"
    entry_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, label))
    new_entry = CronEntry(
        id=entry_id,
        schedule=schedule,
        command=command,
        comment=body.comment,
        enabled=True,
        managed=False,
    )

    entries, _, _ = _parse_crontab()
    entries.append(new_entry)
    _write_crontab(_rebuild_crontab(entries))
    return new_entry


@router.put("/{entry_id}")
def update_cron(
    entry_id: str,
    body: CronUpdate,
    current: User = Depends(require_superadmin),
):
    entries, _, _ = _parse_crontab()
    found = None
    for e in entries:
        if e.id == entry_id:
            found = e
            break
    if not found:
        raise HTTPException(404, "Cron entry not found")

    found.schedule, found.command = _validate(
        found.schedule if body.schedule is None else body.schedule,
        found.command if body.command is None else body.command,
    )
    if body.comment is not None:
        found.comment = body.comment
    if body.enabled is not None:
        found.enabled = body.enabled

    _write_crontab(_rebuild_crontab(entries))
    return found


@router.delete("/{entry_id}", status_code=204)
def delete_cron(
    entry_id: str,
    current: User = Depends(require_superadmin),
):
    entries, _, _ = _parse_crontab()
    new_entries = [e for e in entries if e.id != entry_id]
    if len(new_entries) == len(entries):
        raise HTTPException(404, "Cron entry not found")
    _write_crontab(_rebuild_crontab(new_entries))


@router.post("/{entry_id}/toggle")
def toggle_cron(
    entry_id: str,
    current: User = Depends(require_superadmin),
):
    entries, _, _ = _parse_crontab()
    found = None
    for e in entries:
        if e.id == entry_id:
            found = e
            break
    if not found:
        raise HTTPException(404, "Cron entry not found")
    found.enabled = not found.enabled
    _write_crontab(_rebuild_crontab(entries))
    return found
