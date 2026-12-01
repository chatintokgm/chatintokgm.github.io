#!/usr/bin/env python3
"""Read-only TeslaMate DB state/position age report. Never wakes or commands car."""
from __future__ import annotations
import argparse
from datetime import datetime, timezone
import json
import subprocess
import sys

from location import read_home, classify_home

QUERY = """
WITH s AS (
  SELECT state, start_date
  FROM states WHERE car_id = 1 ORDER BY start_date DESC LIMIT 1
), p AS (
  SELECT date, latitude, longitude, battery_level, speed, is_climate_on
  FROM positions WHERE car_id = 1 ORDER BY date DESC LIMIT 1
)
SELECT json_build_object(
  'state', s.state,
  'state_since', s.start_date AT TIME ZONE 'UTC',
  'position_since', p.date AT TIME ZONE 'UTC',
  'latitude', p.latitude,
  'longitude', p.longitude,
  'battery_level', p.battery_level,
  'speed', p.speed,
  'is_climate_on', p.is_climate_on
)::text
FROM (SELECT 1) AS singleton
LEFT JOIN s ON true LEFT JOIN p ON true;
"""


class ProbeError(Exception):
    pass


def record():
    try:
        result = subprocess.run(
            ["docker", "exec", "teslamate-database-1",
             "psql", "-X", "-U", "teslamate", "-d", "teslamate",
             "-At", "-c", QUERY],
            capture_output=True, text=True, timeout=20, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ProbeError("TeslaMate veritabani okunamadi") from exc
    if result.returncode != 0:
        raise ProbeError("TeslaMate veritabani SELECT basarisiz (ayrintilar gizlendi)")
    try:
        data = json.loads(result.stdout.strip())
    except (ValueError, TypeError) as exc:
        raise ProbeError("TeslaMate veritabani yaniti gecersiz") from exc
    if not isinstance(data, dict):
        raise ProbeError("TeslaMate veritabani formati gecersiz")
    return data


def timestamp_age_minutes(value, *, now):
    if value is None or not isinstance(value, str):
        return None
    try:
        date = datetime.fromisoformat(value.replace("Z", "+00:00"))
        # Never infer timezone from a naive datetime, which could be local.
        # DB query converts TeslaMate UTC-naive columns to timezone-aware JSON.
        if date.tzinfo is None:
            return None
        seconds = (now - date.astimezone(timezone.utc)).total_seconds()
        return round(seconds / 60) if 0 <= seconds <= 365 * 86400 else None
    except (ValueError, OverflowError):
        return None


def summarize(data: dict, *, now: datetime, home):
    position_age = timestamp_age_minutes(data.get("position_since"), now=now)
    state_age = timestamp_age_minutes(data.get("state_since"), now=now)
    coords = (data.get("latitude"), data.get("longitude"))
    if all(type(v) in (int, float) for v in coords):
        place = classify_home(home, *coords)
    else:
        place = None
    safe = {
        "son_arac_durumu": data.get("state") if data.get("state") in
        ("online", "asleep", "offline", "charging", "driving") else "bilinmiyor",
        "son_durum_degisimi_dakika": state_age if state_age is not None else "bilinmiyor",
        "son_konum_olcumu_dakika": position_age if position_age is not None else "bilinmiyor",
        "konum_sinifi": place if place else "belirsiz",
        "batarya_son_olcum": data.get("battery_level")
              if type(data.get("battery_level")) in (int, float) else "bilinmiyor",
        "hiz_son_olcum": data.get("speed")
              if type(data.get("speed")) in (int, float) else "bilinmiyor",
        "klima_son_olcum": data.get("is_climate_on")
              if type(data.get("is_climate_on")) is bool else "bilinmiyor",
        "son_konum_guvenilir": (position_age is not None and position_age <= 3),
        "lpm_komutlari": "KAPALI"
    }
    return safe


def main():
    parser = argparse.ArgumentParser(description="TeslaMate veritabani salt okunur durum testi")
    parser.add_argument("--check", action="store_true")
    parser.parse_args()
    try:
        report = summarize(record(), now=datetime.now(timezone.utc), home=read_home())
    except (ProbeError, OSError, ValueError) as exc:
        print("HATA: " + str(exc), file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
