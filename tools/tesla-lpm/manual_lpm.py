#!/usr/bin/env python3
"""Explicit one-shot Home LPM ON proof, independent of automatic 20-minute cursor.

This is NOT a fallback that weakens or disables automatic safety checks.
A single manual attempt requires --execute, the existing paid-command
gate, a completed and stable HOME drive in TeslaMate, one budgeted Fleet
vehicle_data read, fresh safety telemetry, a repeat DB check, and the
permanent no-retry command latch. No explicit vehicle wake is requested.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import stat
import sys
import time
from zoneinfo import ZoneInfo
from typing import Callable

from api_budget import Budget
from command_transport import (GATE, PRIVATE_KEY, gate_enabled, send_once)
from hybrid_safety import Evidence as Position, read_evidence
from live_guard import LiveDecision, evaluate_live
from location import Home, classify_home, read_home
from park_event import Evidence as Park, query as read_park

BUDGET_FILE = Path.home() / ".config" / "tesla-lpm" / "api-budget.sqlite"
MAX_MANUAL_PARK_AGE_SECONDS = 7200
MIN_MANUAL_PARK_AGE_SECONDS = 150


@dataclass(frozen=True)
class LocalProof:
    event_id: str | None
    reason: str


def local_home_proof(park: Park, pos: Position, home: Home,
                     *, now: datetime, car_id: int) -> LocalProof:
    """Fail closed on driving, ambiguous, stale or not-Home TeslaMate data.

    The 20-minute automation cutoff is intentionally NOT used for this
    user-invoked single attempt. A separate 2-hour upper limit applies,
    plus mandatory live Fleet safety telemetry before any command.
    """
    def block(reason: str) -> LocalProof:
        return LocalProof(None, reason)
    if now.tzinfo is None or not 1 <= car_id <= 99:
        return block("Saat veya arac kimligi gecersiz")
    if now.astimezone(ZoneInfo("Europe/Istanbul")).month in (7, 8):
        return block("Temmuz-Agustos otomasyonu kapali")
    if park.state != "online" or pos.state != "online":
        return block("Arac canli park durumunda online degil")
    if park.active_drive is not False or pos.active_drive is not False:
        return block("Sürüs devam ediyor veya park kaniti eksik")
    if park.state_age_s is None or pos.state_age_s is None or (
        park.state_age_s < MIN_MANUAL_PARK_AGE_SECONDS
        or pos.state_age_s < MIN_MANUAL_PARK_AGE_SECONDS
    ):
        return block("Arac durumu en az 150 saniye istikrarli degil")
    age = park.last_drive_end_age_s
    if age is None or not MIN_MANUAL_PARK_AGE_SECONDS <= age <= MAX_MANUAL_PARK_AGE_SECONDS:
        return block("Son tamamlanan park 150 saniye - 2 saat araliginda degil")
    if park.last_drive_id is None:
        return block("Surus kimligi eksik")
    if park.last_drive_start_age_s is None or park.last_drive_start_age_s <= age:
        return block("Surus zamanlari tutarsiz")
    if (pos.position_age_s is None or
            not 0 <= pos.position_age_s <= MAX_MANUAL_PARK_AGE_SECONDS or
            pos.position_age_s > age + 180):
        return block("Son park konumu guvenilir degil")
    if pos.speed is None or not math.isfinite(pos.speed) or pos.speed != 0:
        return block("Son hiz sifir degil veya bilinmiyor")
    if pos.latitude is None or pos.longitude is None:
        return block("Park koordinatlari bilinmiyor")
    if classify_home(home, pos.latitude, pos.longitude) != "Home":
        return block("Arac ev sinirlari icinde degil")
    if (pos.drive_id is not None and pos.drive_id != park.last_drive_id):
        return block("Surus ve konum kaydi uyusmuyor")
    if (park.latest_position_drive_id is not None and
            park.latest_position_drive_id != park.last_drive_id):
        return block("Son pozisyon farkli suruse ait")
    return LocalProof(f"tesla-manual-home-car-{car_id}-drive-{park.last_drive_id}-on",
                      "Yerel HOME park kaniti dogrulandi; canli Fleet guvenlik bilgisi ayri zorunlu")


def read_local(car_id: int):
    home = read_home()
    return home, read_park(car_id), read_evidence(car_id)


def remote_vehicle_data(vin: str) -> tuple[int, dict]:
    """One budgeted GET, using the existing Tesla OAuth renewal implementation."""
    from setup import FLEET, get_json, user_token
    if not isinstance(vin, str) or len(vin) != 17 or not vin.isascii() or not vin.isalnum():
        return 0, {}
    url = (FLEET + f"/api/1/vehicles/{vin}/vehicle_data"
           "?endpoints=drive_state%3Bcharge_state%3Bclimate_state%3Bvehicle_state")
    return get_json(url, user_token())


def private_prerequisites() -> str | None:
    """No Tesla API, and do not expose credentials in results."""
    if not gate_enabled():
        return "Ucretli komut yetkisi kapali"
    try:
        if PRIVATE_KEY.is_symlink() or not PRIVATE_KEY.is_file():
            return "Ozel arac anahtari mevcut degil"
        info = PRIVATE_KEY.stat()
        if info.st_uid != __import__("os").getuid() or stat.S_IMODE(info.st_mode) != 0o600:
            return "Ozel arac anahtari izinleri guvensiz"
        from setup import VEHICLE, read_private
        car = read_private(VEHICLE)
        paired = car.get("paired_verified_at")
        vin = car.get("vin")
        if (type(paired) is not int or
                not 0 <= time.time() - paired <= 30*86400 or
                not isinstance(vin, str) or len(vin) != 17 or
                not vin.isascii() or not vin.isalnum()):
            return "Sanal anahtar eslesmesi gecersiz veya eski"
    except Exception:
        return "Yerel arac veya anahtar onkosulu hatali"
    return None


def manual_test(*, car_id: int, now: datetime, execute: bool,
                local_reader: Callable = read_local,
                fleet_reader: Callable = remote_vehicle_data,
                guard: Callable = evaluate_live,
                sender: Callable = send_once,
                approval: Callable[[], bool] = gate_enabled,
                budget_factory: Callable = Budget,
                prerequisite: Callable[[], str | None] = private_prerequisites) -> dict:
    def result(status: str, reason: str, **extra) -> dict:
        return {"durum": status, "neden": reason, "hedef": "on",
                "lpm_komutu_gonderildi": False, **extra}

    if now.tzinfo is None or not 1 <= car_id <= 99:
        return result("ENGEL", "Saat veya arac numarasi gecersiz")
    home, park, pos = local_reader(car_id)
    proof = local_home_proof(park, pos, home, now=now, car_id=car_id)
    if proof.event_id is None:
        return result("ENGEL", proof.reason)
    if not execute:
        return result("KURU_TEST", "HOME yerel kontrolu olumlu, Tesla API ve komut cagrilmadi")
    if not approval():
        return result("ENGEL", "Ayrica onaylanan komut yetkisi kapali")
    why = prerequisite()
    if why:
        return result("ENGEL", why)
    from setup import VEHICLE, read_private
    vin = read_private(VEHICLE).get("vin")
    if not isinstance(vin, str) or len(vin) != 17 or not vin.isascii() or not vin.isalnum():
        return result("ENGEL", "Arac kimligi dogrulanamadi")

    # One unique manual attempt PER TeslaMate drive, never raw VIN in the event.
    budget = budget_factory(BUDGET_FILE)
    try:
        if not budget.reserve(proof.event_id, "data", now):
            return result("SINIR", "Bu park icin manuel deneme daha once yapildi veya butce limiti")
        try:
            status, payload = fleet_reader(vin)
        except Exception:
            return result("ENGEL", "Tesla canli veri istegi hatali veya yanit alinamadi")
        if status != 200:
            return result("ENGEL", f"Tesla canli veri HTTP {status}")
        checked_at = datetime.now(timezone.utc)
        decision = guard(payload, home, now=checked_at, db_online=True,
                         no_active_drive=True, trusted_place="Home")
        if not isinstance(decision, LiveDecision) or decision.target != "on":
            why = decision.reason if isinstance(decision, LiveDecision) else "Canli guvenlik bilinmiyor"
            return result("ENGEL", why)

        # Always re-read local state after the paid request to reject movement.
        again_home, again_park, again_pos = local_reader(car_id)
        again = local_home_proof(again_park, again_pos, again_home,
                                 now=datetime.now(timezone.utc), car_id=car_id)
        if again.event_id != proof.event_id:
            return result("ENGEL", "Canli istek sirasinda park/durum degisti")

        outcome = sender(decision=decision, expected_target="on",
                         event_id=proof.event_id, now=checked_at, budget=budget)
        if outcome.status == "ACK_UNVERIFIED":
            return result("ACK_UNVERIFIED", "Tesla komutu kabul etti, arac LPM durumu henuz dogrulanmadi",
                          lpm_komutu_gonderildi=True, komut_sonucu_fiziksel_dogrulandi=False)
        return result(outcome.status, outcome.reason)
    finally:
        budget.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Tek seferlik Tesla LPM ON denemesi; Home + Fleet canli guvenlik zorunlu")
    parser.add_argument("--car-id", type=int, default=1)
    parser.add_argument("--execute", action="store_true", help="Onayli, tek ucretli Fleet GET ve uygun ise LPM ON")
    args = parser.parse_args()
    try:
        report = manual_test(car_id=args.car_id, now=datetime.now(timezone.utc),
                             execute=args.execute)
    except Exception:
        report = {"durum": "HATA", "neden": "Yerel deneme hazirligi basarisiz",
                  "lpm_komutu_gonderildi": False}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["durum"] not in ("HATA",) else 1


if __name__ == "__main__":
    raise SystemExit(main())
