#!/usr/bin/env python3
"""Diagnose TeslaMate incomplete drives without mutating data or waking car.

Never prints VIN, GPS, access tokens, or raw SQL errors.
"""
from __future__ import annotations
import argparse
from dataclasses import dataclass
import json
import math
import subprocess
import sys


class DiagnosisError(Exception):
    pass


@dataclass(frozen=True)
class DriveStatus:
    state: str | None
    open_drive_count: int | None
    newest_open_drive_age_min: float | None
    last_completed_drive_age_min: float | None
    last_position_age_min: float | None
    last_position_speed: float | None
    position_linked_to_open_drive: bool | None


def _minutes(v):
    if type(v) not in (float, int) or not math.isfinite(v) or v < 0 or v > 1e7:
        return None
    return round(float(v), 1)


def decode(raw: str) -> DriveStatus:
    try:
        obj = json.loads(raw)
        if not isinstance(obj, dict):
            raise ValueError("not JSON object")
        count = obj.get("open_drive_count")
        if type(count) is not int or count < 0:
            count = None
        state = obj.get("state")
        if state not in ("online", "offline", "asleep", "driving", "charging", "updating"):
            state = None
        speed = obj.get("last_position_speed")
        if type(speed) not in (int, float) or not math.isfinite(speed) or speed < 0:
            speed = None
        linked = obj.get("position_linked_to_open_drive")
        if type(linked) is not bool:
            linked = None
        return DriveStatus(
            state=state,
            open_drive_count=count,
            newest_open_drive_age_min=_minutes(obj.get("newest_open_drive_age_min")),
            last_completed_drive_age_min=_minutes(obj.get("last_completed_drive_age_min")),
            last_position_age_min=_minutes(obj.get("last_position_age_min")),
            last_position_speed=float(speed) if speed is not None else None,
            position_linked_to_open_drive=linked,
        )
    except (TypeError, ValueError, AttributeError) as exc:
        raise DiagnosisError("TeslaMate DB JSON gecersiz") from exc


def interpret(status: DriveStatus) -> dict:
    result = {
        "arac_durumu": status.state or "bilinmiyor",
        "bitmemis_surus_sayisi": status.open_drive_count,
        "en_yeni_bitmemis_surus_yasi_dakika": status.newest_open_drive_age_min,
        "son_tamamlanmis_surus_yasi_dakika": status.last_completed_drive_age_min,
        "son_konum_kaydi_yasi_dakika": status.last_position_age_min,
        "son_kayit_hizi": status.last_position_speed,
        "son_konum_bitmemis_suruse_bagli": status.position_linked_to_open_drive,
        "degerlendirme": "",
        "lpm_komutu": "GONDERILMEDI",
        "teslamate_veritabani_degistirildi": False,
    }
    if status.open_drive_count is None:
        result["degerlendirme"] = "Acik surus bilgisi dogrulanamadi; komut yasak"
    elif status.open_drive_count == 0:
        result["degerlendirme"] = "Bitmemis surus bulunmuyor; diger park kurallari incelenmeli"
    elif status.open_drive_count > 0:
        result["degerlendirme"] = (
            "Bitmemis surus kaydi mevcut; gercek surus veya TeslaMate yarim kalmis kayit "
            "olabilir. Otomatik olarak kapatilmaz, LPM komutu engellenir."
        )
    return result


def query(car_id: int) -> DriveStatus:
    if not 1 <= car_id <= 99:
        raise DiagnosisError("car-id 1-99 olmali")
    sql = f"""WITH
    st AS (
      SELECT state::text AS state FROM states WHERE car_id={car_id}
      ORDER BY start_date DESC LIMIT 1
    ),
    last_pos AS (
      SELECT date,speed,drive_id FROM positions WHERE car_id={car_id}
      ORDER BY date DESC LIMIT 1
    ),
    open_drives AS (
      SELECT id,start_date FROM drives
      WHERE car_id={car_id} AND end_date IS NULL
    )
    SELECT json_build_object(
      'state',(SELECT state FROM st),
      'open_drive_count',(SELECT COUNT(*) FROM open_drives),
      'newest_open_drive_age_min',(SELECT EXTRACT(EPOCH FROM (NOW()-MAX(start_date)))/60 FROM open_drives),
      'last_completed_drive_age_min',(SELECT EXTRACT(EPOCH FROM (NOW()-MAX(end_date)))/60 FROM drives WHERE car_id={car_id} AND end_date IS NOT NULL),
      'last_position_age_min',(SELECT EXTRACT(EPOCH FROM (NOW()-date))/60 FROM last_pos),
      'last_position_speed',(SELECT speed FROM last_pos),
      'position_linked_to_open_drive',(
         SELECT CASE WHEN p.drive_id IS NULL THEN NULL
           ELSE EXISTS(SELECT 1 FROM open_drives o WHERE o.id=p.drive_id) END
         FROM last_pos p)
    );"""
    try:
        p = subprocess.run(
            ["docker", "exec", "teslamate-database-1", "psql", "-X",
             "-v", "ON_ERROR_STOP=1", "-U", "teslamate", "-d", "teslamate",
             "-At", "-c", sql],
            text=True, capture_output=True, timeout=15, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DiagnosisError("TeslaMate salt-okunur baglanti kurulamadi") from exc
    if p.returncode:
        raise DiagnosisError("TeslaMate tablo/kolon semasi sorguya uygun degil")
    return decode(p.stdout.strip())


def main() -> int:
    parser = argparse.ArgumentParser(description="TeslaMate salt-okunur surus tanisi")
    parser.add_argument("--car-id", type=int, default=1)
    args = parser.parse_args()
    try:
        print(json.dumps(interpret(query(args.car_id)), indent=2, ensure_ascii=False))
        return 0
    except DiagnosisError as exc:
        print("HATA:", str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
