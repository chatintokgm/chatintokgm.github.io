"""Fail-closed live Fleet vehicle_data safety gate for LPM.

This module NEVER performs network calls or issues vehicle commands.
Every required telemetry block must carry a recent timestamp. No retained MQTT
value or old TeslaMate DB position is allowed to stand in for live safety data.
"""
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo
from location import Home, classify_home

ISTANBUL = ZoneInfo("Europe/Istanbul")
# The daemon waits 150 s after drive end and polls every 30 s. A 120 s
# block threshold guaranteed rejecting unchanged park-state blocks.
# Allow 180 s only alongside the independent, post-Fleet TeslaMate recheck.
MAX_BLOCK_AGE_SECONDS = 180


@dataclass(frozen=True)
class LiveDecision:
    target: str | None
    reason: str


def _is_fresh(block: Any, now: datetime) -> bool:
    if not isinstance(block, dict):
        return False
    millis = block.get("timestamp")
    if type(millis) not in (int, float):
        return False
    try:
        age = now.timestamp() - float(millis) / 1000
    except (OverflowError, ValueError):
        return False
    return 0 <= age <= MAX_BLOCK_AGE_SECONDS


def _block_diagnostic(name: str, value: Any, now: datetime) -> str:
    """Privacy-safe reason, distinguishing missing from stale block metadata.

    No VIN, token, GPS, cabin state, or raw vehicle response is logged.
    """
    if not isinstance(value, dict):
        return f"Canli blok eksik: {name}"
    millis = value.get("timestamp")
    if type(millis) not in (int, float):
        return f"Canli zaman damgasi eksik: {name}"
    try:
        age = now.timestamp() - float(millis) / 1000
        if not __import__("math").isfinite(age):
            return f"Canli zaman damgasi gecersiz: {name}"
    except (OverflowError, ValueError):
        return f"Canli zaman damgasi gecersiz: {name}"
    if age < 0:
        return f"Canli zaman damgasi gelecekte: {name}"
    if age > MAX_BLOCK_AGE_SECONDS:
        return f"Canli blok eski: {name} ({int(age)} saniye)"
    return f"Canli blok dogrulanamadi: {name}"


def evaluate_live(payload: Any, home: Home, *, now: datetime,
                  db_online: bool, no_active_drive: bool,
                  trusted_place: str | None = None,
                  allow_home_sentry: bool = False) -> LiveDecision:
    """Return desired state only if every mandatory online/park/safety fact is fresh."""
    def block(reason: str) -> LiveDecision:
        return LiveDecision(None, reason)
    if now.tzinfo is None:
        return block("Saat dilimi eksik")
    if now.astimezone(ISTANBUL).month in (7, 8):
        return block("Temmuz-Agustos: otomasyon kapali")
    if db_online is not True or no_active_drive is not True:
        return block("TeslaMate arac online veya surussuz degil")
    if not isinstance(payload, dict) or not isinstance(payload.get("response"), dict):
        return block("Tesla canli aracin yaniti eksik")
    car = payload["response"]
    blocks = {}
    for name in ("drive_state", "charge_state", "climate_state", "vehicle_state"):
        value = car.get(name)
        if not _is_fresh(value, now):
            return block(_block_diagnostic(name, value, now))
        blocks[name] = value
    drive, charge, climate, vehicle = (blocks[k] for k in
                                      ("drive_state", "charge_state", "climate_state", "vehicle_state"))
    # Shift state is often null while in P; only accept when the live speed is
    # exactly 0 or null AND independent TeslaMate confirms no active drive.
    if drive.get("shift_state") not in (None, "", "P"):
        return block("Vites parkta degil")
    if drive.get("speed") not in (None, 0):
        return block("Hiz sifir degil")
    latitude, longitude = drive.get("latitude"), drive.get("longitude")
    if type(latitude) in (int, float) and type(longitude) in (int, float):
        live_place = classify_home(home, float(latitude), float(longitude))
        if live_place is None:
            return block("Canli GPS siniri belirsiz")
        if trusted_place in ("Home", "Away") and trusted_place != live_place:
            return block("Canli GPS ve TeslaMate konumu uyusmuyor")
        place = live_place
    elif trusted_place in ("Home", "Away"):
        # Only the caller's verified completed-drive park event may supply
        # trusted_place. Never infer it from retained MQTT values alone.
        place = trusted_place
    else:
        return block("Canli GPS veya dogrulanmis park konumu yok")
    battery = charge.get("battery_level")
    if type(battery) is not int or not 0 <= battery <= 100:
        return block("Canli batarya yuzdesi gecersiz")
    if vehicle.get("is_user_present") is not False:
        return block("Arac icinde kisi var veya bilgi bilinmiyor")
    for key in ("df", "dr", "pf", "pr", "ft", "rt"):
        if vehicle.get(key) != 0 or type(vehicle.get(key)) is not int:
            return block("Kapi/bagaj acik veya veri eksik")
    target = "on" if place == "Home" or battery < 25 else "off"
    if target == "on":
        # At verified Home only, a requested LPM ON may intentionally turn
        # off Sentry. Unknown/missing Sentry remains an unconditional block.
        sentry = vehicle.get("sentry_mode")
        if sentry is not False and not (allow_home_sentry is True
                                        and place == "Home"
                                        and trusted_place == "Home"
                                        and sentry is True):
            return block("Nobetci Modu acik veya bilinmiyor")
        if climate.get("is_climate_on") is not False:
            return block("Klima acik veya bilinmiyor")
        if climate.get("is_preconditioning") is not False:
            return block("On iklimlendirme acik veya bilinmiyor")
        if climate.get("climate_keeper_mode") not in ("off", "Off"):
            return block("Camp/Dog/Keep Climate durumu guvenilir degil")
    return LiveDecision(target, "Canli Fleet verisi ve TeslaMate park kosullari uygun")
