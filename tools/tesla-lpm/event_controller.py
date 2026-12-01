#!/usr/bin/env python3
"""Event-based Tesla LPM runner. DEFAULT MODE IS READ-ONLY / NO TESLA API.

Optional execute mode is independently gated by a private 0600 opt-in file
and an atomic per-park budget. No automatic wake and no retries.
"""
from __future__ import annotations
import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import json
import sys

from api_budget import Budget
from command_transport import GATE, gate_enabled, send_once
from hybrid_safety import Evidence as DbEvidence, read_evidence
from live_guard import evaluate_live
from location import Home, classify_home, read_home
from park_event import Evidence as ParkEvidence, assess, query


BUDGET_FILE = Path.home()/".config"/"tesla-lpm"/"api-budget.sqlite"


@dataclass(frozen=True)
class ParkPlan:
    event_id: str | None
    place: str | None
    reason: str


def plan_park(park: ParkEvidence, pos: DbEvidence,
              home: Home, *, now: datetime, car_id: int = 1) -> ParkPlan:
    if now.tzinfo is None:
        return ParkPlan(None,None,"Saat dilimi eksik")
    from zoneinfo import ZoneInfo
    if now.astimezone(ZoneInfo("Europe/Istanbul")).month in (7,8):
        return ParkPlan(None,None,"Temmuz-Agustos otomasyonu kapali")
    report = assess(park)
    if report["park_olayi"] == "DOGRULANMADI":
        return ParkPlan(None,None,report["neden"])
    if park.state_age_s is None or park.state_age_s < 120:
        return ParkPlan(None,None,"Arac durum istikrari 2 dakikadan az")
    if pos.state != "online" or pos.active_drive is not False:
        return ParkPlan(None,None,"Anlik DB online veya park kaniti yok")
    if (pos.drive_id is not None and park.latest_position_drive_id is not None
            and pos.drive_id != park.latest_position_drive_id):
        return ParkPlan(None,None,"Iki veritabani okumasi arasinda park kaydi degisti")
    if pos.position_age_s is None or pos.position_age_s > 1200:
        return ParkPlan(None,None,"Guncel park konumu bulunamadi")
    if pos.speed != 0:
        return ParkPlan(None,None,"Son hiz sifir degil veya bilinmiyor")
    if pos.latitude is None or pos.longitude is None:
        return ParkPlan(None,None,"DB konum eksik")
    place = classify_home(home,pos.latitude,pos.longitude)
    if place not in ("Home","Away"):
        return ParkPlan(None,None,"Ev konum siniri belirsiz")
    if park.last_drive_id is None:
        return ParkPlan(None,None,"Surus ID eksik")
    return ParkPlan(f"teslamate-car-{car_id}-drive-{park.last_drive_id}",
                    place, "Son tamamlanan surus dogrulandi; Fleet canli guvenligi ayri kontrol edilmeli")


def _result(status: str, reason: str, *, plan: ParkPlan | None = None) -> dict:
    return {
        "durum":status, "neden":reason,
        "konum":plan.place if plan and plan.place else "belirsiz",
        "lpm_komutu_gonderildi":False,
    }


def execute_once(*, now: datetime, car_id: int, request_execution: bool) -> dict:
    # All DB calls are local, read-only and free of Fleet API charges.
    home = read_home()
    park = query(car_id)
    pos = read_evidence(car_id)
    plan = plan_park(park,pos,home,now=now,car_id=car_id)
    if not plan.event_id:
        return _result("BEKLE",plan.reason,plan=plan)
    if not request_execution:
        return _result("KURU_TEST","Park olayi belirlendi; Tesla API cagrilmadi",plan=plan)
    if not gate_enabled():
        return _result("DEVRE_DISI","Ucretli islem onay dosyasi bulunmuyor",plan=plan)

    budget = Budget(BUDGET_FILE)
    try:
        if not budget.reserve(plan.event_id,"data",now):
            return _result("SINIR","Bu park icin veri sorgusu yapildi veya butce siniri",plan=plan)
        # One live data check for this event. No wake request, no retry.
        from setup import VEHICLE, FLEET, get_json, read_private, user_token
        car = read_private(VEHICLE)
        vin = car.get("vin")
        if not isinstance(vin,str) or len(vin)!=17 or not vin.isascii() or not vin.isalnum():
            return _result("ENGEL","Dogrulanmis arac VIN eksik",plan=plan)
        token = user_token()
        # Select only safety blocks; location is provided by independently
        # verified TeslaMate completed-drive evidence, not Tesla location scope.
        url = (FLEET+f"/api/1/vehicles/{vin}/vehicle_data"
               "?endpoints=drive_state%3Bcharge_state%3Bclimate_state%3Bvehicle_state")
        status,payload=get_json(url,token)
        if status != 200:
            return _result("ENGEL",f"Tesla canli veri HTTP {status}; tekrar deneme yok",plan=plan)
        checked_at=datetime.now(timezone.utc)
        live=evaluate_live(payload,home,now=checked_at,
                           db_online=True,no_active_drive=True,
                           trusted_place=plan.place)
        if live.target is None:
            return _result("ENGEL",live.reason,plan=plan)
        # Fail closed on any drive/position change during the paid API call.
        current_park=query(car_id)
        current_pos=read_evidence(car_id)
        recheck=plan_park(current_park,current_pos,home,
                          now=datetime.now(timezone.utc),car_id=car_id)
        if recheck.event_id != plan.event_id or recheck.place != plan.place:
            return _result("ENGEL","Park olayi veya konum canli sorgu sirasinda degisti",plan=plan)
        outcome=send_once(decision=live,expected_target=live.target,
                          event_id=plan.event_id, now=checked_at,budget=budget)
        return {
            "durum":outcome.status,
            "neden":outcome.reason,
            "konum":plan.place,
            "hedef":live.target,
            "lpm_komutu_gonderildi":outcome.status=="ACK_UNVERIFIED",
            "komut_sonucu_fiziksel_dogrulandi":False,
        }
    finally:
        budget.close()


def main():
    parser=argparse.ArgumentParser(description="TeslaMate event-driven LPM control")
    parser.add_argument("--execute",action="store_true",
                        help="Still requires private opt-in gate and budget")
    parser.add_argument("--car-id",type=int,default=1)
    args=parser.parse_args()
    if not 1<=args.car_id<=99:
        parser.error("car-id 1-99")
    try:
        result=execute_once(now=datetime.now(timezone.utc),car_id=args.car_id,
                            request_execution=args.execute)
        print(json.dumps(result,ensure_ascii=False,indent=2))
        # Expected blocks, successful ACK and no-retry failures must not cause
        # systemd to automatically rerun a potentially billable event.
        return 0 if result["durum"] != "HATA" else 1
    except Exception:
        # Never disclose credentials, VIN, raw coordinates or remote response.
        print(json.dumps({"durum":"HATA","neden":"Gizli ayrintilar saklandi; API veya DB denetimi basarisiz",
                          "lpm_komutu_gonderildi":False},ensure_ascii=False))
        return 1

if __name__=="__main__":
    raise SystemExit(main())
