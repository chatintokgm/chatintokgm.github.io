#!/usr/bin/env python3
"""Passive completed-drive watcher for TeslaMate PostgreSQL.

Local SELECT every 30s; no Fleet API, MQTT dependency, wake or commands.
A private, atomic cursor ensures old drives aren't replayed after restart.
A result is only a DRY PLAN, never authorization to actuate a vehicle.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import tempfile
import threading
from typing import Callable

from park_watcher import dry_plan

SETTLE_SECONDS = 150
MAX_EVENT_AGE_S = 1200
DEFAULT_POLL_SECONDS = 30
STATE_DIR = Path.home() / '.config' / 'tesla-lpm'


class WatchError(Exception):
    pass


@dataclass(frozen=True)
class CompletedDrive:
    id: int
    age_s: float


SQL = """SELECT json_build_object(
  'id', d.id,
  'age_s', EXTRACT(EPOCH FROM now()-d.end_date)::float
)
FROM (
  SELECT id, end_date FROM drives
  WHERE car_id={car_id} AND end_date IS NOT NULL
  ORDER BY id DESC LIMIT 1
) AS d;"""


def decode_completed(raw: str) -> CompletedDrive | None:
    if not raw.strip():
        return None
    try:
        obj = json.loads(raw)
        if not isinstance(obj, dict):
            raise ValueError('not an object')
        drive_id, age = obj.get('id'), obj.get('age_s')
        if type(drive_id) is not int or drive_id < 1 or drive_id >= 2**31:
            raise ValueError('invalid drive ID')
        if type(age) not in (float, int) or not math.isfinite(age) or age < 0 or age > 1e9:
            raise ValueError('invalid drive end age')
        return CompletedDrive(drive_id, float(age))
    except (TypeError, ValueError) as exc:
        raise WatchError('Tamamlanan surus kaydi dogrulanamadi') from exc


def read_latest_completed(car_id: int) -> CompletedDrive | None:
    if not 1 <= car_id <= 99:
        raise WatchError('Arac numarasi gecersiz')
    try:
        result = subprocess.run([
            'docker', 'exec', 'teslamate-database-1', 'psql',
            '-X', '-v', 'ON_ERROR_STOP=1', '-U', 'teslamate',
            '-d', 'teslamate', '-At', '-c', SQL.format(car_id=car_id)
        ], check=False, capture_output=True, text=True, timeout=12)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise WatchError('Yerel TeslaMate veritabani okunamadi') from exc
    if result.returncode != 0:
        raise WatchError('Yerel TeslaMate SELECT basarisiz')
    return decode_completed(result.stdout.strip())


class Cursor:
    """Private 0600 checkpoint, only tracks locally evaluated drive IDs."""
    def __init__(self, path: Path, car_id: int):
        self.path = Path(path)
        self.car_id = car_id
        self.value: int | None = None

    def load(self) -> None:
        if self.path.is_symlink():
            raise WatchError('Sembolik bagli durum dosyasi reddedildi')
        try:
            info = self.path.stat()
        except FileNotFoundError:
            self.value = None
            return
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600):
            raise WatchError('Durum dosyasi guvenli degil')
        try:
            obj = json.loads(self.path.read_text(encoding='utf-8'))
            if not isinstance(obj, dict) or obj.get('version') != 1 or obj.get('car_id') != self.car_id:
                raise ValueError('bad checkpoint')
            value = obj.get('last_drive_id')
            if type(value) is not int or not 0 <= value < 2**31:
                raise ValueError('bad drive ID')
            self.value = value
        except (OSError, ValueError, TypeError) as exc:
            raise WatchError('Durum dosyasi bozuk veya okunamiyor') from exc

    def save(self, drive_id: int) -> None:
        if type(drive_id) is not int or not 0 <= drive_id < 2**31:
            raise WatchError('Gecersiz surus ID')
        parent = self.path.parent
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if parent.is_symlink() or stat.S_IMODE(parent.stat().st_mode) & 0o077:
            raise WatchError('Durum dizini guvenli degil')
        if self.path.is_symlink():
            raise WatchError('Sembolik bagli durum dosyasi reddedildi')
        if self.value is not None and drive_id < self.value:
            raise WatchError('Surus isaretcisi geriye alinmaz')
        fd, pending_name = tempfile.mkstemp(prefix='.park-cursor-', dir=parent)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, 'w', encoding='utf-8') as out:
                json.dump({'version': 1, 'car_id': self.car_id,
                           'last_drive_id': drive_id}, out, separators=(',', ':'))
                out.flush()
                os.fsync(out.fileno())
            os.replace(pending_name, self.path)
            self.value = drive_id
        finally:
            try:
                os.unlink(pending_name)
            except FileNotFoundError:
                pass


def inspect_once(cursor: Cursor, latest: CompletedDrive | None, *,
                 now: datetime, planner: Callable[..., dict] = dry_plan,
                 settle_seconds: int = SETTLE_SECONDS) -> dict | None:
    """Returns one privacy-safe log record or None. Never calls Fleet or sends commands."""
    if latest is None:
        if cursor.value is None:
            cursor.save(0)
            return {'durum': 'BAZ_ALINDI', 'neden': 'Henuz tamamlanmis surus yok',
                    'son_surus_id': 0, 'lpm_komutu_gonderildi': False}
        return None
    if cursor.value is None:
        cursor.save(latest.id)
        return {'durum': 'BAZ_ALINDI', 'neden': 'Eski surusler tekrar islenmeyecek',
                'son_surus_id': latest.id, 'lpm_komutu_gonderildi': False}
    if latest.id <= cursor.value:
        return None
    if latest.age_s < settle_seconds:
        return None
    if latest.age_s > MAX_EVENT_AGE_S:
        cursor.save(latest.id)
        return {'durum': 'ESKI_OLAY_ATLANDI', 'surus_id': latest.id,
                'neden': 'Park olayi 20 dakikadan eski',
                'lpm_komutu_gonderildi': False}
    if now.tzinfo is None:
        raise WatchError('Saat dilimi eksik')
    result = planner(cursor.car_id, now=now)
    if not isinstance(result, dict) or result.get('durum') not in ('KURU_TEST', 'BEKLE'):
        raise WatchError('Park degerlendirmesi gecersiz')
    expected = f'teslamate-car-{cursor.car_id}-drive-{latest.id}'
    if result.get('durum') == 'KURU_TEST' and result.get('olay') != expected:
        result = {'durum': 'BEKLE', 'neden': 'Surus kaydi okuma sirasinda degisti',
                  'konum': 'belirsiz', 'lpm_komutu_gonderildi': False}
    cursor.save(latest.id)
    # Do not persist or report raw GPS, VIN, or Tesla security signals.
    return {'durum': result['durum'], 'surus_id': latest.id,
            'neden': str(result.get('neden', ''))[:240],
            'konum': result.get('konum', 'belirsiz') if result.get('konum') in ('Home', 'Away') else 'belirsiz',
            'lpm_komutu_gonderildi': False}


def run(*, car_id: int, poll_seconds: int, settle_seconds: int) -> int:
    if not 1 <= car_id <= 99 or not 15 <= poll_seconds <= 300 or not 120 <= settle_seconds <= 600:
        raise WatchError('Gecersiz calisma parametresi')
    cursor = Cursor(STATE_DIR / f'park-watch-car-{car_id}.json', car_id)
    cursor.load()
    stopping = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda _signum, _frame: stopping.set())
    print(json.dumps({'durum': 'IZLEME', 'kaynak': 'TESLAMATE_TAMAMLANAN_SURUS',
                      'kontrol_araligi_sn': poll_seconds, 'komut': 'KAPALI',
                      'fleet_api': 'KULLANILMIYOR'}, ensure_ascii=False), flush=True)
    last_error = ''
    while not stopping.is_set():
        try:
            result = inspect_once(cursor, read_latest_completed(car_id),
                                  now=datetime.now(timezone.utc), settle_seconds=settle_seconds)
            if result is not None:
                print(json.dumps(result, ensure_ascii=False), flush=True)
            last_error = ''
        except (WatchError, OSError, ValueError, RuntimeError):
            # Never print raw SQL, coordinates, VIN or credentials.
            if last_error != 'HATA':
                print(json.dumps({'durum': 'HATA', 'neden': 'Yerel DB/park izlemesi basarisiz',
                                  'lpm_komutu_gonderildi': False}, ensure_ascii=False), flush=True)
            last_error = 'HATA'
        stopping.wait(timeout=poll_seconds)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description='TeslaMate tamamlanan surus park izleyicisi (salt okunur)')
    parser.add_argument('--car-id', type=int, default=1)
    parser.add_argument('--poll-seconds', type=int, default=DEFAULT_POLL_SECONDS)
    parser.add_argument('--settle-seconds', type=int, default=SETTLE_SECONDS)
    parser.add_argument('--check-db', action='store_true', help='Tek salt okunur DB baglanti kontrolu')
    args = parser.parse_args()
    try:
        if args.check_db:
            latest = read_latest_completed(args.car_id)
            print(json.dumps({'db': 'OK', 'son_tamamlanan_surus_id': latest.id if latest else None,
                              'lpm_komutu_gonderildi': False}, ensure_ascii=False))
            return 0
        return run(car_id=args.car_id, poll_seconds=args.poll_seconds,
                   settle_seconds=args.settle_seconds)
    except (WatchError, OSError, ValueError):
        print('HATA: Guvenli park izleyici baslatilamadi', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
