"""Durable local USD reservation budget for Tesla LPM commands.

This is intentionally NOT a Tesla billing feed. It limits only estimates for
commands initiated by this automation; external API usage must be monitored
separately via the Tesla Developer Portal. No Tesla API call is made here.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
import sqlite3
from typing import Optional

CAP = Decimal('9.50')
DEFAULT_RESERVE = Decimal('0.10')


def month_key(now: datetime) -> str:
    if now.tzinfo is None:
        raise ValueError('timezone-aware time required')
    return now.astimezone(timezone.utc).strftime('%Y-%m')


def money(value: str | Decimal) -> Decimal:
    try:
        amount = Decimal(value)
    except (InvalidOperation, TypeError):
        raise ValueError('invalid amount') from None
    if not amount.is_finite() or amount < 0 or amount.as_tuple().exponent < -2:
        raise ValueError('amount must be nonnegative cents')
    return amount


class BudgetLedger:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.db = sqlite3.connect(self.path, timeout=8, isolation_level=None)
        self.db.execute('PRAGMA busy_timeout = 8000')
        self.db.execute('PRAGMA journal_mode = WAL')
        self.db.execute('CREATE TABLE IF NOT EXISTS attempts ('
            'id INTEGER PRIMARY KEY, month TEXT NOT NULL, reserved_cents INTEGER NOT NULL, '
            'created_at TEXT NOT NULL, outcome TEXT NOT NULL DEFAULT "reserved")')
        self.db.execute('CREATE INDEX IF NOT EXISTS attempts_month ON attempts(month)')
        try:
            self.path.chmod(0o600)
        except OSError:
            pass

    def close(self):
        self.db.close()

    def total(self, now: datetime) -> Decimal:
        cursor = self.db.execute('SELECT COALESCE(SUM(reserved_cents),0) FROM attempts WHERE month=?',
                                 (month_key(now),))
        return Decimal(cursor.fetchone()[0]) / 100

    def reserve(self, now: datetime, *, amount: Decimal = DEFAULT_RESERVE) -> Optional[int]:
        """Reserve before any outbound command. Failed commands still count."""
        amount = money(amount)
        if amount < Decimal('0.01'):
            raise ValueError('reserve at least one cent')
        cents = int(amount * 100)
        self.db.execute('BEGIN IMMEDIATE')
        try:
            used = int(self.db.execute(
                'SELECT COALESCE(SUM(reserved_cents),0) FROM attempts WHERE month=?',
                (month_key(now),)).fetchone()[0])
            if used + cents > int(CAP * 100):
                self.db.execute('ROLLBACK')
                return None
            cursor = self.db.execute(
                'INSERT INTO attempts(month,reserved_cents,created_at) VALUES(?,?,?)',
                (month_key(now), cents, now.astimezone(timezone.utc).isoformat()))
            row_id = cursor.lastrowid
            self.db.execute('COMMIT')
            return row_id
        except Exception:
            self.db.execute('ROLLBACK')
            raise

    def outcome(self, attempt_id: int, success: bool):
        # Never refund failed attempts because they may still be billable.
        self.db.execute('UPDATE attempts SET outcome=? WHERE id=?',
                        ('ok' if success else 'failed_or_unknown', attempt_id))
