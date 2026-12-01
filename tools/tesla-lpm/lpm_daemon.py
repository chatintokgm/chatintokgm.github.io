#!/usr/bin/env python3
"""End-to-end TeslaMate parking automation. Default is strictly offline / read-only.

One local SELECT every 30 seconds discovers newly completed drives even when
MQTT 'state' does not change. All results are local dry-run unless BOTH
the explicit --mode actuate and the private command gate are present.

No wake, periodic vehicle_data, remote telemetry polling, or API in dry-run.
The command path reuses event_controller.execute_once's one-shot budget,
live vehicle safety gate and permanent no-retry command attempt latch.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import signal
import sys
import threading
from typing import Any, Callable

from command_transport import gate_enabled
from drive_watch import (Cursor, CompletedDrive, MAX_EVENT_AGE_S,
                         SETTLE_SECONDS, STATE_DIR, read_latest_completed)
from park_watcher import dry_plan

POLL_SECONDS = 30
TERMINAL_REASONS = ('Temmuz-Agustos', 'Saat dilimi eksik')


def plan_step(cursor: Cursor, latest: CompletedDrive | None, *,
              now: datetime, mode: str,
              planner: Callable[..., dict] = dry_plan,
              executor: Callable[..., dict] | None = None,
              approval: Callable[[], bool] = gate_enabled,
              settle_seconds: int = SETTLE_SECONDS) -> dict | None:
    """Exactly one local decision. Retry transient park evidence until expiry.

    The only path to network/actuation is when --mode actuate AND a strict
    private authorization file exists; both are required.
    """
    if now.tzinfo is None:
        raise ValueError('Timezone-aware timestamp required')
    if mode not in ('observe', 'actuate'):
        raise ValueError('Unknown mode')
    if latest is None:
        if cursor.value is None:
            cursor.save(0)
            return {'durum': 'BAZ_ALINDI', 'son_surus_id': 0,
                    'lpm_komutu_gonderildi': False}
        return None
    if cursor.value is None:
        cursor.save(latest.id)
        return {'durum': 'BAZ_ALINDI', 'son_surus_id': latest.id,
                'lpm_komutu_gonderildi': False}
    if latest.id <= cursor.value:
        return None
    if latest.age_s < settle_seconds:
        return None
    if latest.age_s > MAX_EVENT_AGE_S:
        cursor.save(latest.id)
        return {'durum': 'ESKI_OLAY_ATLANDI', 'surus_id': latest.id,
                'lpm_komutu_gonderildi': False}
    plan = planner(cursor.car_id, now=now)
    if not isinstance(plan, dict) or plan.get('durum') not in ('KURU_TEST', 'BEKLE'):
        raise ValueError('Invalid local park plan')
    expected = f'teslamate-car-{cursor.car_id}-drive-{latest.id}'
    if plan.get('durum') == 'KURU_TEST' and plan.get('olay') != expected:
        plan = {'durum': 'BEKLE', 'neden': 'Surus kimligi degisti',
                'konum': 'belirsiz'}
    if plan['durum'] == 'BEKLE':
        reason = str(plan.get('neden', 'Yerel park kosullari saglanmadi'))[:180]
        if any(reason.startswith(prefix) for prefix in TERMINAL_REASONS):
            cursor.save(latest.id)
        return {'durum': 'BEKLE', 'surus_id': latest.id, 'neden': reason,
                'lpm_komutu_gonderildi': False}
    place = plan.get('konum')
    if place not in ('Home', 'Away'):
        raise ValueError('Invalid park classification')
    if mode == 'observe':
        cursor.save(latest.id)
        return {'durum': 'KURU_TEST', 'surus_id': latest.id,
                'konum': place, 'hedef_adayi': plan.get('hedef_adayi', 'YOK'),
                'lpm_komutu_gonderildi': False}
    if not approval():
        cursor.save(latest.id)
        return {'durum': 'DEVRE_DISI', 'surus_id': latest.id,
                'neden': 'Ozel komut yetkisi kapali', 'lpm_komutu_gonderildi': False}
    if executor is None:
        # Delayed import: observing never imports token/OAuth/API implementation.
        from event_controller import execute_once
        executor = execute_once
    # Actuation is still independently gated inside execute_once and send_once.
    outcome = executor(now=now, car_id=cursor.car_id, request_execution=True)
    if not isinstance(outcome, dict) or not isinstance(outcome.get('durum'), str):
        raise ValueError('Invalid execution outcome')
    # Never automatically rerun an attempted or ambiguous paid operation.
    # The low-level budget and no-retry latches independently enforce this.
    cursor.save(latest.id)
    return {'durum': outcome['durum'], 'surus_id': latest.id,
            'konum': place,
            'hedef': outcome.get('hedef') if outcome.get('hedef') in ('on','off') else 'YOK',
            'neden': str(outcome.get('neden',''))[:180],
            'lpm_komutu_gonderildi': outcome.get('lpm_komutu_gonderildi') is True,
            'komut_sonucu_fiziksel_dogrulandi': False}


def compact_report(result: dict) -> str:
    """Avoid accidentally logging precise coordinates, credentials or VIN."""
    safe_fields = ('durum', 'surus_id', 'son_surus_id', 'konum', 'hedef_adayi',
                   'hedef', 'neden', 'lpm_komutu_gonderildi',
                   'komut_sonucu_fiziksel_dogrulandi')
    return json.dumps({key: result[key] for key in safe_fields if key in result},
                      ensure_ascii=False)


def run(*, car_id: int, mode: str, poll_seconds: int = POLL_SECONDS,
        settle_seconds: int = SETTLE_SECONDS) -> int:
    if not 1 <= car_id <= 99 or mode not in ('observe', 'actuate'):
        raise ValueError('Invalid car ID or mode')
    if not 15 <= poll_seconds <= 300 or not 120 <= settle_seconds <= 600:
        raise ValueError('Invalid polling settings')
    cursor = Cursor(STATE_DIR / f'park-watch-car-{car_id}.json', car_id)
    cursor.load()
    stop = threading.Event()
    for signo in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signo, lambda _signum, _frame: stop.set())
    print(json.dumps({'durum':'IZLEME','surum':'v3','kaynak':'TESLAMATE_TAMAMLANAN_SURUS',
                      'mod':mode,'kontrol_araligi_sn':poll_seconds,
                      'fleet_api':'SADECE_ACIK_YETKILI_KOMUT' if mode=='actuate' else 'KULLANILMIYOR',
                      'wake':'YOK'},ensure_ascii=False),flush=True)
    last_report: str | None = None
    while not stop.is_set():
        try:
            result = plan_step(cursor, read_latest_completed(car_id),
                               now=datetime.now(timezone.utc), mode=mode,
                               settle_seconds=settle_seconds)
            if result is not None:
                report = compact_report(result)
                # Transient 'BEKLE' is retried silently. Log on change only.
                if report != last_report:
                    print(report,flush=True)
                last_report = report
            else:
                last_report = None
        except Exception:
            # Fail closed. A visible HATA is produced without exposing secrets.
            error_report = json.dumps({'durum':'HATA','neden':'Yerel park isleme hatasi',
                                       'lpm_komutu_gonderildi':False},ensure_ascii=False)
            if error_report != last_report:
                print(error_report,flush=True)
            last_report = error_report
        stop.wait(timeout=poll_seconds)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description='TeslaMate v3 independent parking automation')
    parser.add_argument('--car-id',type=int,default=1)
    parser.add_argument('--mode',choices=('observe','actuate'),default='observe')
    parser.add_argument('--poll-seconds',type=int,default=POLL_SECONDS)
    parser.add_argument('--settle-seconds',type=int,default=SETTLE_SECONDS)
    args = parser.parse_args()
    try:
        return run(car_id=args.car_id,mode=args.mode,poll_seconds=args.poll_seconds,
                   settle_seconds=args.settle_seconds)
    except Exception:
        print('HATA: LPM v3 guvenli baslangic kontrolu basarisiz',file=sys.stderr)
        return 1


if __name__=='__main__':
    raise SystemExit(main())
