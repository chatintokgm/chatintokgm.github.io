"""One-shot Tesla low-power-mode command transport. NOT installed or enabled.

No polling or wake commands. Every use requires a fresh LiveDecision from
live_guard, a local 0600 opt-in gate created outside this module, a paired VIN,
a working local Docker image and a reserved local budget. Calls are at most
once per caller-supplied unique parking event. ACK is not state verification.

Do not import this into the read-only observer; activation is a separate phase.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
import os
from pathlib import Path
import secrets
import stat
import subprocess
import tempfile
import time

from budget import BudgetLedger
from live_guard import LiveDecision

IMAGE = "tesla/vehicle-command:latest"
ENABLE_PHRASE = "I_ACCEPT_POTENTIAL_TESLA_BILLING_AND_LPM_ACTUATION\n"
GATE = Path.home() / ".config" / "tesla-lpm" / "execute-enabled"
PRIVATE_KEY = Path.home() / "tesla-lpm" / "keys" / "private.pem"
KEY_MOUNT = "/run/secrets/private.pem"
TOKEN_MOUNT = "/run/secrets/token"


@dataclass(frozen=True)
class SendResult:
    status: str
    reason: str


class CommandBlocked(Exception):
    pass


def gate_enabled(path: Path = GATE) -> bool:
    try:
        if path.is_symlink():
            return False
        info = path.stat()
        return (stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                and stat.S_IMODE(info.st_mode) == 0o600
                and path.read_text(encoding="utf-8") == ENABLE_PHRASE)
    except (OSError, UnicodeError):
        return False


def command_args(vin: str, private_key: Path, token_file: Path, target: str) -> list[str]:
    if target not in ("on", "off"):
        raise ValueError("LPM target must be on/off")
    if len(vin) != 17 or not vin.isascii() or not vin.isalnum():
        raise ValueError("Invalid VIN")
    return [
        "docker", "run", "--rm", "--pull=never",
        "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
        "--pids-limit=64", "--memory=128m",
        "--mount", f"type=bind,src={private_key},dst={KEY_MOUNT},readonly",
        "--mount", f"type=bind,src={token_file},dst={TOKEN_MOUNT},readonly",
        "--entrypoint=tesla-control", IMAGE,
        "-key-file", KEY_MOUNT, "-token-file", TOKEN_MOUNT,
        "-vin", vin, "low-power-mode", target,
    ]


def claim_event(event_id: str, directory: Path) -> bool:
    """Permanent attempt latch, even if API response is ambiguous.

    A crash cannot lead to a second command for the same parking event.
    """
    if not isinstance(event_id, str) or not 12 <= len(event_id) <= 200:
        raise CommandBlocked("Stable parking event ID required")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    digest = sha256(event_id.encode("utf-8")).hexdigest()
    try:
        fd = os.open(directory / (digest + ".claimed"),
                     os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        return False
    with os.fdopen(fd, "w", encoding="ascii") as stream:
        stream.write("Claimed before any possible remote command\n")
    return True


def send_once(*, decision: LiveDecision, expected_target: str,
              event_id: str, now: datetime, budget: BudgetLedger,
              gate: Path = GATE, key_path: Path = PRIVATE_KEY,
              claims: Path | None = None) -> SendResult:
    """Issue at most one command after external live evaluation.

    This method must NOT be called until live telemetry is obtained by a
    separately budgeted check and verified by live_guard.evaluate_live.
    """
    if decision.target not in ("on", "off") or decision.target != expected_target:
        return SendResult("BLOCKED", "Live safety gate did not approve target")
    if now.tzinfo is None or now.astimezone(timezone.utc).timestamp() <= 0:
        return SendResult("BLOCKED", "Clock invalid")
    if not gate_enabled(gate):
        return SendResult("BLOCKED", "Paid commands explicitly disabled")
    if key_path.is_symlink() or not key_path.is_file():
        return SendResult("BLOCKED", "Private key missing or unsafe")
    info = key_path.stat()
    if stat.S_IMODE(info.st_mode) != 0o600 or info.st_uid != os.getuid():
        return SendResult("BLOCKED", "Private key permissions insecure")
    # Verify a local image is present before consuming an attempt/budget.
    chk = subprocess.run(["docker", "image", "inspect", IMAGE],
                         capture_output=True, timeout=12, check=False)
    if chk.returncode != 0:
        return SendResult("BLOCKED", "Tesla CLI Docker image not installed")
    # A previously verified VIN is only a prerequisite, not a guarantee that
    # the vehicle remains paired. Never disclose the VIN to logs.
    from setup import VEHICLE, read_private, user_token
    try:
        car = read_private(VEHICLE)
        vin = car.get("vin")
        paired_at = car.get("paired_verified_at")
        if (not isinstance(paired_at, int) or
                not 0 <= time.time() - paired_at <= 30 * 86400 or
                not isinstance(vin, str)):
            return SendResult("BLOCKED", "Key pairing verification expired")
        # Avoid token refresh and file creation before we claim the event.
        latch_dir = claims or (gate.parent / "command-attempts")
        if not claim_event(event_id, latch_dir):
            return SendResult("BLOCKED", "Parking event already attempted")
        # Charge conservatively even if Tesla CLI later rejects the request.
        reservation_id = budget.reserve(now, amount=Decimal("0.10"))
        if reservation_id is None:
            return SendResult("BLOCKED", "9.50 USD local estimated budget exceeded")
        try:
            token = user_token()
            with tempfile.NamedTemporaryFile(
                    mode="w", prefix=".tesla-cmd-", dir=gate.parent,
                    encoding="utf-8", delete=False) as tmp:
                path = Path(tmp.name)
                os.chmod(path, 0o600)
                tmp.write(token)
                tmp.flush()
                os.fsync(tmp.fileno())
            try:
                args = command_args(vin, key_path, path, expected_target)
                result = subprocess.run(args, capture_output=True, check=False,
                                        timeout=50)
                success = result.returncode == 0
            finally:
                path.unlink(missing_ok=True)
            budget.outcome(reservation_id, success)
            return SendResult(
                "ACK_UNVERIFIED" if success else "FAILED_NO_RETRY",
                "Vehicle command acknowledged, not independently state-verified"
                if success else "Vehicle command rejected/unknown; no retries",
            )
        except Exception:
            budget.outcome(reservation_id, False)
            return SendResult("FAILED_NO_RETRY", "Command outcome uncertain; no retries")
    except (OSError, ValueError, CommandBlocked):
        return SendResult("BLOCKED", "Local prerequisites invalid")
