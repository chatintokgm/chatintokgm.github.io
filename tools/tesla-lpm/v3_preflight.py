#!/usr/bin/env python3
"""Comprehensive local-only deployment and command readiness diagnostics.

Does not contact Tesla, refresh OAuth, read token values, pull Docker images,
wake the car or issue commands. All reported fields are privacy-filtered.
"""
from __future__ import annotations

from datetime import datetime, timezone
import argparse
import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
import time

from api_budget import GUARD_MUSD
from command_transport import GATE, IMAGE, PRIVATE_KEY, gate_enabled
from drive_watch import Cursor, STATE_DIR, read_latest_completed
from location import read_home, classify_home
from setup import CLIENT, TOKENS, VEHICLE


def secure_owned_file(path: Path) -> bool:
    try:
        info = path.lstat()
        return (stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                and stat.S_IMODE(info.st_mode) == 0o600)
    except OSError:
        return False


def local_image_present() -> bool:
    try:
        r = subprocess.run(['docker','image','inspect',IMAGE],capture_output=True,
                           timeout=10,check=False)
        return r.returncode == 0
    except (OSError,subprocess.TimeoutExpired):
        return False


def paired_recent() -> bool:
    if not secure_owned_file(VEHICLE):
        return False
    try:
        car = json.loads(VEHICLE.read_text(encoding='utf-8'))
        stamp = car.get('paired_verified_at')
        return (type(stamp) is int and 0 <= time.time()-stamp <= 30*86400 and
                isinstance(car.get('vin'),str) and len(car['vin'])==17)
    except (OSError,UnicodeError,ValueError,TypeError,AttributeError):
        return False


def ledger_summary(path: Path, now: datetime) -> tuple[int | None, str]:
    """Read-only SQLite snapshot; never create a ledger during readiness."""
    if not path.exists():
        return 0, 'BOS'
    if not secure_owned_file(path):
        return None, 'DOSYA_IZNI_GECERSIZ'
    try:
        db=sqlite3.connect('file:'+str(path)+'?mode=ro',uri=True,timeout=2)
        try:
            month=now.astimezone(timezone.utc).strftime('%Y-%m')
            used=db.execute('SELECT COALESCE(SUM(price_musd),0) FROM reservations WHERE month_utc=?',(month,)).fetchone()[0]
            return int(used),'OK'
        finally:
            db.close()
    except (sqlite3.Error,OSError,ValueError):
        return None,'OKUNAMADI'


def report(*, car_id: int = 1, verify_db: bool = True,
           image_probe=local_image_present) -> dict:
    result = {
        'arac_id':car_id,'surum':'v3',
        'yazma_tesla_api':'YOK',
        'komut_otomatik_etkinlestirildi':False,
        'tesla_api_gercek_fatura_dogrulandi':False,
        'aylik_indirim_varsayimi_usd':10.0,
        'yerel_tahmini_durdurma_usd':9.50,
        'hesap_geneli_kesin_masraf_limiti':False,
    }
    try:
        home=read_home()
        result['ev_konumu']='OK' if classify_home(home,home.latitude,home.longitude)=='Home' else 'HATA'
    except Exception:
        result['ev_konumu']='HATA'
    try:
        latest=read_latest_completed(car_id) if verify_db else None
        result['db']='OK' if verify_db else 'KONTROL_EDILMEDI'
        result['son_surus_id']=latest.id if latest else None
    except Exception:
        result['db']='HATA'
        result['son_surus_id']=None
    cursor=Cursor(STATE_DIR/f'park-watch-car-{car_id}.json',car_id)
    try:
        cursor.load()
        result['cursor']='OK' if cursor.value is not None else 'HENUZ_YOK'
        result['cursor_id']=cursor.value
    except Exception:
        result['cursor']='HATA'
        result['cursor_id']=None
    result['oauth_kimlik_dosyalari']='OK' if all(map(secure_owned_file,(CLIENT,TOKENS,VEHICLE))) else 'EKSIK_VEYA_IZIN_HATASI'
    result['sanal_anahtar_kurulumu']='OK' if paired_recent() else 'EKSIK_VEYA_ESKI'
    result['ozel_anahtar']='OK' if secure_owned_file(PRIVATE_KEY) else 'EKSIK_VEYA_IZIN_HATASI'
    result['tesla_cli_docker']='HAZIR' if image_probe() else 'YOK'
    result['komut_izin_dosyasi']='ACIK' if gate_enabled() else 'KAPALI'
    # Read-only balance introspection; no sqlite writes.
    used,status=ledger_summary(STATE_DIR/'api-budget.sqlite',datetime.now(timezone.utc))
    result['yerel_butce_defteri']=status
    result['tahmini_kullanilan_usd']=round(used/1000,3) if used is not None else None
    result['yerel_kalan_usd']=round(max(0,GUARD_MUSD-used)/1000,3) if used is not None else None
    result['hazir_komut_icin'] = (
        result['ev_konumu']=='OK' and result['db']=='OK'
        and result['oauth_kimlik_dosyalari']=='OK'
        and result['sanal_anahtar_kurulumu']=='OK'
        and result['ozel_anahtar']=='OK'
        and result['tesla_cli_docker']=='HAZIR'
        and used is not None and used < GUARD_MUSD
    )
    result['onay_gerekliligi']='Arac ve API gercek komutlari kullanici ayri olarak etkinlestirmeden KAPALI'
    return result


def main() -> int:
    parser=argparse.ArgumentParser(description='Tesla LPM v3 yerel guvenlik/kurulum denetimi')
    parser.add_argument('--car-id',type=int,default=1)
    parser.add_argument('--offline',action='store_true',
                        help='Docker/DB baglantisini degil yalnizca dosyalari incele')
    parser.add_argument('--require-ready',action='store_true',
                        help='Komut icin tum yerel onkosullar hazir degilse nonzero')
    a=parser.parse_args()
    if not 1<=a.car_id<=99:
        parser.error('car-id 1-99')
    r=report(car_id=a.car_id,verify_db=not a.offline,
             image_probe=(lambda:False) if a.offline else local_image_present)
    print(json.dumps(r,ensure_ascii=False,indent=2))
    return 2 if a.require_ready and not r['hazir_komut_icin'] else 0


if __name__=='__main__':
    raise SystemExit(main())
