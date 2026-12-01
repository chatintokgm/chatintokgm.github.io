"""Fleet API local estimated-budget gate; no network access.

Prices: official Tesla USD pricing as of 2026-12-01. Each successful
reservation is permanent, including HTTP errors and ambiguous timeouts.
The ledger covers *this application only*, not the Tesla billing account.
"""
from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import os
import sqlite3
import stat

# Unit: milli-USD. 1 = $0.001. No floating-point money.
COMMAND_MUSD = 1
LIVE_DATA_MUSD = 2
WAKE_MUSD = 20
PRICE_MUSD = {"command": COMMAND_MUSD, "data": LIVE_DATA_MUSD}
CREDIT_MUSD = 10_000
GUARD_MUSD = 9_500  # $9.50 safety buffer below $10 credit
MAX_PARK_EVENTS_DAILY = 12
MAX_PARK_EVENTS_MONTHLY = 300


class BudgetError(Exception):
    pass


def utc_parts(now: datetime) -> tuple[str, str]:
    if now.tzinfo is None:
        raise BudgetError("Timezone-aware timestamp required")
    moment = now.astimezone(timezone.utc)
    return moment.strftime("%Y-%m"), moment.strftime("%Y-%m-%d")


class Budget:
    def __init__(self, filename: Path):
        self.filename = Path(filename)
        if self.filename.is_symlink():
            raise BudgetError("Symlink ledger denied")
        self.filename.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        mode = stat.S_IMODE(self.filename.parent.stat().st_mode)
        if mode & 0o077:
            raise BudgetError("Budget directory is not private")
        # A different filename prevents silently ignoring legacy budget
        # reservations. Existing command transport is disabled separately.
        self.db = sqlite3.connect(self.filename, timeout=10, isolation_level=None)
        self.db.execute("PRAGMA busy_timeout=10000")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("""CREATE TABLE IF NOT EXISTS reservations (
            seq INTEGER PRIMARY KEY,
            event_hash TEXT NOT NULL,
            kind TEXT NOT NULL CHECK(kind IN ('data','command')),
            month_utc TEXT NOT NULL,
            day_utc TEXT NOT NULL,
            price_musd INTEGER NOT NULL,
            created_utc TEXT NOT NULL,
            UNIQUE(event_hash,kind)
        )""")
        self.db.execute("CREATE INDEX IF NOT EXISTS budget_month ON reservations(month_utc)")
        self.db.execute("CREATE INDEX IF NOT EXISTS budget_day ON reservations(day_utc)")
        self.filename.chmod(0o600)

    def close(self):
        self.db.close()

    def used_musd(self, now: datetime) -> int:
        month, _ = utc_parts(now)
        return int(self.db.execute(
            "SELECT COALESCE(SUM(price_musd),0) FROM reservations WHERE month_utc=?",
            (month,)).fetchone()[0])

    def reserve(self, event_id: str, kind: str, now: datetime) -> bool:
        """Atomic, one data + one command per parking event, no wake, no retries.

        True means the local reservation succeeded, NOT that Tesla accepted it.
        """
        if kind not in PRICE_MUSD:
            raise BudgetError("Only command/data allowed; waking disallowed")
        if not isinstance(event_id, str) or not 12 <= len(event_id) <= 160:
            raise BudgetError("Unique and stable parking event ID required")
        month, day = utc_parts(now)
        event_hash = sha256(event_id.encode("utf-8")).hexdigest()
        self.db.execute("BEGIN IMMEDIATE")
        try:
            if self.db.execute(
                "SELECT 1 FROM reservations WHERE event_hash=? AND kind=?",
                (event_hash, kind)).fetchone():
                self.db.execute("ROLLBACK")
                return False

            used, events_month, events_day = self.db.execute("""
              SELECT
                COALESCE(SUM(price_musd),0),
                COUNT(DISTINCT CASE WHEN month_utc=? THEN event_hash END),
                COUNT(DISTINCT CASE WHEN day_utc=? THEN event_hash END)
              FROM reservations WHERE month_utc=? OR day_utc=?
            """, (month,day,month,day)).fetchone()

            if int(used) + PRICE_MUSD[kind] > GUARD_MUSD:
                self.db.execute("ROLLBACK")
                return False
            already_seen_event = bool(self.db.execute(
                "SELECT 1 FROM reservations WHERE event_hash=?",
                (event_hash,)).fetchone())
            if not already_seen_event and (
                events_day >= MAX_PARK_EVENTS_DAILY or
                events_month >= MAX_PARK_EVENTS_MONTHLY
            ):
                self.db.execute("ROLLBACK")
                return False
            self.db.execute("""INSERT INTO reservations
                 (event_hash,kind,month_utc,day_utc,price_musd,created_utc)
                 VALUES(?,?,?,?,?,?)""",
                 (event_hash,kind,month,day,PRICE_MUSD[kind],
                  now.astimezone(timezone.utc).isoformat()))
            self.db.execute("COMMIT")
            return True
        except Exception:
            self.db.execute("ROLLBACK")
            raise

    def summary(self, now: datetime) -> dict:
        used = self.used_musd(now)
        return {
            "monthly_tesla_credit_usd": 10.0,
            "local_stop_usd": 9.5,
            "app_estimated_usage_usd": used / 1000,
            "local_remaining_usd": max(0, GUARD_MUSD - used) / 1000,
            "actual_tesla_account_bill_verified": False,
            "automatic_wake": False,
        }
