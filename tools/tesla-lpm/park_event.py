#!/usr/bin/env python3
"""Read-only TeslaMate parking-transition evidence. No vehicle commands."""
from __future__ import annotations
import argparse
from dataclasses import dataclass
import json
import math
import subprocess
import sys


@dataclass(frozen=True)
class Evidence:
    state: str | None
    state_age_s: float | None
    position_age_s: float | None
    active_drive: bool | None
    last_drive_end_age_s: float | None
    last_drive_start_age_s: float | None
    latest_position_drive_id: int | None
    last_drive_id: int | None


def _age(value):
    if type(value) not in (int, float) or not math.isfinite(value):
        return None
    return float(value) if 0 <= value < 1e8 else None


def _id(value):
    return value if type(value) is int and 1 <= value < 2**31 else None


def decode(raw: str) -> Evidence:
    try:
        obj = json.loads(raw)
        if not isinstance(obj, dict):
            raise ValueError()
        state = obj.get('state')
        if state not in ('online', 'charging', 'driving', 'asleep', 'offline', 'updating'):
            state = None
        active = obj.get('active_drive')
        return Evidence(
            state=state, state_age_s=_age(obj.get('state_age_s')),
            position_age_s=_age(obj.get('position_age_s')),
            active_drive=active if type(active) is bool else None,
            last_drive_end_age_s=_age(obj.get('last_drive_end_age_s')),
            last_drive_start_age_s=_age(obj.get('last_drive_start_age_s')),
            latest_position_drive_id=_id(obj.get('latest_position_drive_id')),
            last_drive_id=_id(obj.get('last_drive_id')),
        )
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError('TeslaMate DB JSON gecersiz') from exc


def assess(e: Evidence) -> dict:
    report = {
        'arac': e.state or 'bilinmiyor',
        'son_durum_degisimi_sn': e.state_age_s,
        'son_konum_sn': e.position_age_s,
        'son_suruse_bitis_sn': e.last_drive_end_age_s,
        'son_suruse_baslangic_sn': e.last_drive_start_age_s,
        'aktif_surus_kaydi': e.active_drive if e.active_drive is not None else 'bilinmiyor',
        'son_surus_kapandi': e.last_drive_end_age_s is not None,
        'pozisyon_son_suruse_ait': (
            e.latest_position_drive_id == e.last_drive_id
            if e.latest_position_drive_id is not None and e.last_drive_id is not None
            else 'bilinmiyor'
        ),
        'park_olayi': 'DOGRULANMADI',
        'neden': '',
        'uyari': 'Park olayi, klima/occupancy/nobetci guvenligini kanitlamaz',
        'lpm_komutu': 'GONDERILMEDI',
    }
    def reject(reason):
        report['neden'] = reason
        return report
    if e.state not in ('online', 'charging'):
        return reject('Arac online/charging degil')
    if e.active_drive is True:
        return reject('TeslaMate veritabaninda bitmemis bir surus var; komut engellendi')
    if e.active_drive is None:
        return reject('TeslaMate aktif surus bilgisi bilinmiyor; komut engellendi')
    if e.last_drive_end_age_s is None:
        return reject('Bitmis surus bilinmiyor')
    if e.last_drive_end_age_s < 120:
        return reject('Park istikrari 2 dakikadan az')
    if e.last_drive_end_age_s > 1200:
        return reject('Son park olayi 20 dakikadan eski')
    if e.position_age_s is None or e.position_age_s > 1200:
        return reject('Pozisyon 20 dakikadan eski veya yok')
    # A newer GPS point has a SMALLER age. Reject only a GPS point
    # that predates the completed drive by over 3 minutes.
    if e.position_age_s > e.last_drive_end_age_s + 180:
        return reject('Pozisyon son park olayindan cok daha eski')
    if e.last_drive_start_age_s is None or e.last_drive_start_age_s < e.last_drive_end_age_s:
        return reject('Surus zamanlari tutarsiz')
    if e.last_drive_id is None:
        return reject('Son surus ID bilinmiyor')
    if (e.latest_position_drive_id is not None
            and e.latest_position_drive_id != e.last_drive_id):
        return reject('Pozisyon baska suruse bagli')
    report['park_olayi'] = 'SON 20 DAKIKADA SURUS BITMIS'
    report['neden'] = 'Park olayi olasi; diger arac guvenlik verileri ve komut yetkisi hala zorunlu'
    return report


def query(car_id: int) -> Evidence:
    if not 1 <= car_id <= 99:
        raise ValueError('car_id 1-99 olmali')
    sql = f"""WITH s AS (SELECT state::text,state_age.start_date FROM
       (SELECT state, start_date FROM states WHERE car_id={car_id}
        ORDER BY start_date DESC LIMIT 1) AS state_age),
    p AS (SELECT date, drive_id FROM positions WHERE car_id={car_id}
          ORDER BY date DESC LIMIT 1),
    d AS (SELECT id,start_date,end_date FROM drives WHERE car_id={car_id}
          ORDER BY start_date DESC LIMIT 1)
    SELECT json_build_object(
      'state',(SELECT state FROM s),
      'state_age_s',(SELECT extract(epoch from now()-start_date)::float FROM s),
      'position_age_s',(SELECT extract(epoch from now()-date)::float FROM p),
      'latest_position_drive_id',(SELECT drive_id FROM p),
      'last_drive_id',(SELECT id FROM d),
      'last_drive_start_age_s',(SELECT extract(epoch from now()-start_date)::float FROM d),
      'last_drive_end_age_s',(SELECT extract(epoch from now()-end_date)::float FROM d),
      'active_drive',EXISTS(SELECT 1 FROM drives WHERE car_id={car_id} AND end_date IS NULL)
    );"""
    try:
        res = subprocess.run(['docker','exec','teslamate-database-1','psql',
              '-X','-v','ON_ERROR_STOP=1','-U','teslamate','-d','teslamate',
              '-At','-c',sql], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError('TeslaMate veritabani okunamadi') from exc
    if res.returncode != 0:
        raise ValueError('TeslaMate semasi uyusmuyor; veri sorgusu basarisiz')
    return decode(res.stdout.strip())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--car-id',type=int,default=1)
    args = ap.parse_args()
    try:
        print(json.dumps(assess(query(args.car_id)),ensure_ascii=False,indent=2))
        return 0
    except ValueError as exc:
        print('HATA:',str(exc),file=sys.stderr)
        return 1


if __name__=='__main__':
    raise SystemExit(main())
