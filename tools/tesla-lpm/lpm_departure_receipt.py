#!/usr/bin/env python3
"""Local, non-authoritative accepted-command receipt for a Home departure.

This does NOT prove physical vehicle state. It only prevents a duplicate
Away/OFF command for the same TeslaMate drive if the first CLI returned ACK.
Any missing/old/unsafe receipt fails open: existing park fallback stays active.
No network, Fleet GET, wake, or database reads.
"""
from __future__ import annotations

from datetime import datetime, timezone, timedelta
import json
import os
from pathlib import Path
import stat
import hashlib

MAX_RECEIPT_AGE = timedelta(hours=24)
DEFAULT_DIR = Path.home() / ".config" / "tesla-lpm" / "departure-acks"


def _path(drive_id: int, directory: Path) -> Path:
    if type(drive_id) is not int or not 0 < drive_id < 2**31:
        raise ValueError("invalid drive id")
    digest = hashlib.sha256(f"teslamate-car-1-departure-drive-{drive_id}".encode()).hexdigest()
    return directory / f"{digest}.ack"


def record_departure_ack(drive_id: int, now: datetime, directory: Path = DEFAULT_DIR) -> None:
    """Write once only *after* Tesla CLI accepted the OFF command."""
    if now.tzinfo is None:
        raise ValueError("timezone-aware timestamp required")
    directory = Path(directory)
    if directory.is_symlink():
        raise ValueError("unsafe receipt directory")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    st = directory.stat()
    if (not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid()
            or stat.S_IMODE(st.st_mode) & 0o077):
        raise ValueError("receipt directory is not private")
    path = _path(drive_id, directory)
    payload = json.dumps({
        "version": 1, "drive_id": drive_id, "target": "off",
        "status": "ACK_UNVERIFIED", "at": now.astimezone(timezone.utc).isoformat()
    }, separators=(",", ":"), sort_keys=True).encode("utf-8")
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())


def departure_ack_for_drive(drive_id: int, now: datetime,
                            directory: Path = DEFAULT_DIR) -> bool:
    """Fail-open toward park fallback if receipt is missing or uncertain."""
    try:
        if now.tzinfo is None:
            return False
        directory = Path(directory)
        if directory.is_symlink():
            return False
        dst = directory.stat()
        if (not stat.S_ISDIR(dst.st_mode) or dst.st_uid != os.getuid()
                or stat.S_IMODE(dst.st_mode) & 0o077):
            return False
        path = _path(drive_id, directory)
        if path.is_symlink():
            return False
        st = path.stat()
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid()
                or stat.S_IMODE(st.st_mode) != 0o600 or st.st_size > 350):
            return False
        obj = json.loads(path.read_text(encoding="utf-8"))
        if (type(obj) is not dict or obj.get("version") != 1
                or type(obj.get("drive_id")) is not int
                or obj["drive_id"] != drive_id
                or obj.get("target") != "off"
                or obj.get("status") != "ACK_UNVERIFIED"):
            return False
        ts = datetime.fromisoformat(obj["at"])
        if ts.tzinfo is None:
            return False
        diff = now.astimezone(timezone.utc) - ts.astimezone(timezone.utc)
        return timedelta(seconds=0) <= diff <= MAX_RECEIPT_AGE
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
        return False
