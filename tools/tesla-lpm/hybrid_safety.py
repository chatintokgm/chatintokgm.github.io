#!/usr/bin/env python3
"""Read-only TeslaMate DB park evidence and tentative LPM target.

No Vehicle Command API, OAuth tokens or MQTT publication. Information from the
DB is not assumed to prove occupancy, climate keeper, or sentry mode; even a
positive result is a candidate only, not authorization to send a command.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
import subprocess
import sys
from typing import Any

from location import Home, classify_home, read_home


class HybridError(Exception):
    pass


@dataclass(frozen=True)
class Evidence:
    state: str | None
    state_age_s: float | None
    position_age_s: float | None
    latitude: float | None
    longitude: float | None
    speed: float | None
    battery_level: int | None
    is_climate_on: bool | None
    drive_id: int | None
    active_drive: bool | None


def _num(value: Any) -> float | None:
    if type(value) not in (float, int) or not math.isfinite(value):
        return None
    return float(value)


def _age(value: Any) -> float | None:
    result = _num(value)
    return result if result is not None and 0 <= result <= 10_000_000 else None


def parse(raw: str) -> Evidence:
    try:
        obj = json.loads(raw)
        if not isinstance(obj, dict):
            raise ValueError('not an object')
        speed = _num(obj.get('speed'))
        battery = obj.get('battery_level')
        lat, lon = _num(obj.get('latitude')), _num(obj.get('longitude'))
        drive_id = obj.get('drive_id')
        if type(drive_id) is not int or drive_id < 1:
            drive_id = None if drive_id is None else -1
        return Evidence(
            state=obj.get('state') if obj.get('state') in ('online', 'charging', 'driving', 'asleep', 'offline', 'updating') else None,
            state_age_s=_age(obj.get('state_age_s')),
            position_age_s=_age(obj.get('position_age_s')),
            latitude=lat, longitude=lon, speed=speed,
            battery_level=battery if type(battery) is int and 0 <= battery <= 100 else None,
            is_climate_on=obj.get('is_climate_on') if type(obj.get('is_climate_on')) is bool else None,
            drive_id=drive_id,
            active_drive=obj.get('active_drive') if type(obj.get('active_drive')) is bool else None,
        )
    except (ValueError, TypeError, AttributeError):
        raise HybridError('TeslaMate DB cevabi beklenen JSON biciminde degil') from None


def read_evidence(car_id: int = 1) -> Evidence:
    if not 1 <= car_id <= 99:
        raise HybridError('Gecersiz car_id')
    # SQL runs only as SELECT and never returns vehicle VIN, ownership or tokens.
    # Captured JSON carries precise coordinates only in memory, not in logs.
    sql = f"""WITH last_state AS (
      SELECT state::text AS state, start_date FROM states
      WHERE car_id = {car_id} ORDER BY start_date DESC LIMIT 1
    ), last_pos AS (
      SELECT date, latitude, longitude, speed, battery_level,
             is_climate_on, drive_id FROM positions
      WHERE car_id = {car_id} ORDER BY date DESC LIMIT 1
    )
    SELECT json_build_object(
      'state', (SELECT state FROM last_state),
      'state_age_s', (SELECT EXTRACT(EPOCH FROM NOW() - start_date)::float FROM last_state),
      'position_age_s', (SELECT EXTRACT(EPOCH FROM NOW() - date)::float FROM last_pos),
      'latitude', (SELECT latitude FROM last_pos),
      'longitude', (SELECT longitude FROM last_pos),
      'speed', (SELECT speed FROM last_pos),
      'battery_level', (SELECT battery_level FROM last_pos),
      'is_climate_on', (SELECT is_climate_on FROM last_pos),
      'drive_id', (SELECT drive_id FROM last_pos),
      'active_drive', EXISTS(SELECT 1 FROM drives WHERE car_id = {car_id} AND end_date IS NULL)
    );"""
    try:
        result = subprocess.run([
            'docker', 'exec', 'teslamate-database-1', 'psql', '-X',
            '-v', 'ON_ERROR_STOP=1', '-U', 'teslamate', '-d', 'teslamate',
            '-At', '-c', sql,
        ], capture_output=True, text=True, check=False, timeout=12)
    except (subprocess.TimeoutExpired, OSError) as exc:
        raise HybridError('Veritabani baglantisi basarisiz') from exc
    if result.returncode != 0:
        raise HybridError('TeslaMate DB sorgusu basarisiz; sema uyumlulugunu kontrol edin')
    return parse(result.stdout.strip())


def candidate(e: Evidence, home: Home, *, now: datetime) -> dict[str, Any]:
    """Fail closed; candidate is NOT authorization to send vehicle commands."""
    outcome: dict[str, Any] = {
        'sonuc': 'BEKLE', 'hedef_adayi': 'YOK', 'neden': '',
        'arac_durumu': e.state or 'bilinmiyor',
        'durum_yasi_s': round(e.state_age_s) if e.state_age_s is not None else None,
        'pozisyon_yasi_s': round(e.position_age_s) if e.position_age_s is not None else None,
        'konum': 'belirsiz',
        'batarya': e.battery_level if e.battery_level is not None else 'bilinmiyor',
        'tesla_komutu': 'GONDERILMEDI',
    }
    def block(reason: str) -> dict[str, Any]:
        outcome['neden'] = reason
        return outcome
    if now.tzinfo is None:
        return block('Saat dilimi bilinmiyor')
    if now.astimezone(__import__('zoneinfo').ZoneInfo('Europe/Istanbul')).month in (7, 8):
        return block('Temmuz-Agustos yaz istisnasi')
    if e.state != 'online':
        return block('Arac online degil')
    if e.state_age_s is None or e.state_age_s < 120:
        return block('En az 2 dakikalik istikrar henuz kanitlanmadi')
    if e.position_age_s is None or e.position_age_s > 180:
        return block('Son pozisyon 3 dakikadan eski veya bilinmiyor')
    if e.active_drive is not False:
        return block('Acik surus kaydi var veya bilinmiyor')
    if e.drive_id is not None:
        return block('Son pozisyon surus kaydina ait veya drive_id gecersiz')
    if e.speed is None or e.speed != 0:
        return block('Son pozisyon hizi sifir degil veya eksik')
    if e.latitude is None or e.longitude is None:
        return block('Koordinatlar eksik')
    place = classify_home(home, e.latitude, e.longitude)
    if place is None:
        return block('GPS sinirinda veya gecersiz')
    outcome['konum'] = place
    if e.battery_level is None:
        return block('Batarya yuzdesi eksik')
    target = 'on' if place == 'Home' or e.battery_level < 25 else 'off'
    if target == 'on' and e.is_climate_on is not False:
        return block('Klima acik veya bilinmiyor')
    outcome['sonuc'] = 'ADAY'
    outcome['hedef_adayi'] = target
    outcome['neden'] = 'DB park adayi; Sentry, occupany, kapilar, keeper ve komut oncesi canli denetim TAMAMLANMADI'
    return outcome


def main() -> int:
    parser = argparse.ArgumentParser(description='TeslaMate DB read-only LPM candidate (never commands)')
    parser.add_argument('--car-id', type=int, default=1)
    args = parser.parse_args()
    try:
        e = read_evidence(args.car_id)
        r = candidate(e, read_home(), now=datetime.now(timezone.utc))
        print(json.dumps(r, ensure_ascii=False, indent=2))
        return 0
    except (HybridError, OSError, ValueError) as exc:
        print('HATA: ' + str(exc), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
