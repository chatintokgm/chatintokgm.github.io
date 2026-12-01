#!/usr/bin/env python3
"""MQTT-triggered, strictly read-only TeslaMate park evaluation.

Listens to local TeslaMate state messages only. After a fresh non-retained
park-like transition and a settling period, checks TeslaMate PostgreSQL once.
Never uses Fleet API, budgets, vehicle commands, or wake requests.
Does not alter the existing observer or any TeslaMate services.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import secrets
import signal
import sys
import threading
import time

from location import read_home
from mqtt_probe import ProbeError, parse_value, read_docker_mqtt_config
from park_event import query as read_park
from park_plan import plan_park
from hybrid_safety import read_evidence

SETTLE_SECONDS = 150
ALLOWED_STATES = frozenset(('online', 'charging'))


@dataclass
class TransitionTracker:
    """Only fresh, non-retained incoming states can queue an evaluation."""
    settle_seconds: int = SETTLE_SECONDS
    previous: str | None = None
    pending_at: float | None = None

    def reset(self) -> None:
        self.previous = None
        self.pending_at = None

    def observe(self, state: str | None, *, retained: bool, now_mono: float) -> None:
        if retained or state not in ('online', 'charging', 'driving', 'offline', 'asleep', 'updating'):
            return
        if state == 'driving':
            self.pending_at = None
        elif state in ALLOWED_STATES:
            if self.previous not in ALLOWED_STATES and self.pending_at is None:
                self.pending_at = now_mono + self.settle_seconds
        else:
            self.pending_at = None
        self.previous = state

    def due(self, now_mono: float) -> bool:
        if self.pending_at is None or now_mono < self.pending_at:
            return False
        self.pending_at = None
        return self.previous in ALLOWED_STATES


def dry_plan(car_id: int, *, now: datetime) -> dict:
    """Read DB snapshots and compute a candidate; no network or vehicle action."""
    home = read_home()
    park = read_park(car_id)
    pos = read_evidence(car_id)
    candidate = plan_park(park, pos, home, now=now, car_id=car_id)
    if candidate.event_id is None:
        return {'durum': 'BEKLE', 'neden': candidate.reason,
                'konum': 'belirsiz', 'lpm_komutu_gonderildi': False}
    # This is only a local *candidate*. It is NEVER authorization to actuate.
    # Full occupancy, sentry, doors, and climate keeper require fresh Fleet
    # telemetry at the separately approved command stage.
    if pos.battery_level is None:
        return {'durum': 'BEKLE', 'neden': 'TeslaMate batarya yuzdesi eksik',
                'konum': 'belirsiz', 'lpm_komutu_gonderildi': False}
    target = 'on' if candidate.place == 'Home' or pos.battery_level < 25 else 'off'
    if target == 'on' and pos.is_climate_on is not False:
        return {'durum': 'BEKLE', 'neden': 'Klima acik veya durumu bilinmiyor',
                'konum': 'belirsiz', 'lpm_komutu_gonderildi': False}
    return {'durum': 'KURU_TEST', 'neden': candidate.reason,
            'konum': candidate.place, 'hedef_adayi': target,
            'lpm_komutu_gonderildi': False, 'olay': candidate.event_id}


def run(*, car_id: int, settle_seconds: int = SETTLE_SECONDS) -> int:
    if not 1 <= car_id <= 99 or not 120 <= settle_seconds <= 600:
        raise ProbeError('Gecersiz arac ID veya park bekleme suresi')
    try:
        import paho.mqtt.client as mqtt
    except ImportError as exc:
        raise ProbeError('paho-mqtt izole Python ortaminda kurulu olmali') from exc
    read_home()  # fail early; never print configured coordinates
    config = read_docker_mqtt_config()
    namespace = config.get('MQTT_NAMESPACE', '')
    topic = 'teslamate/' + (namespace + '/' if namespace else '') + f'cars/{car_id}/state'
    tracker = TransitionTracker(settle_seconds)
    lock = threading.Lock()
    stopping = threading.Event()
    ack = threading.Event()
    connected = False
    failure = False
    seen_events: set[str] = set()

    def on_connect(cli, _userdata, _flags, reason, _properties):
        nonlocal connected, failure
        with lock:
            tracker.reset()
            connected = not reason.is_failure
            if connected:
                result, _mid = cli.subscribe(topic, qos=0)
                if result != mqtt.MQTT_ERR_SUCCESS:
                    connected = False
            if not connected:
                failure = True
        ack.set()

    def on_disconnect(_cli, _userdata, _flags, _reason, _properties):
        nonlocal connected
        with lock:
            connected = False
            tracker.reset()
        ack.set()

    def on_message(_cli, _userdata, message):
        if message.topic != topic:
            return
        state = parse_value('state', message.payload)
        with lock:
            if connected:
                tracker.observe(state, retained=message.retain,
                                now_mono=time.monotonic())

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                         client_id='tesla-lpm-park-readonly-' + secrets.token_hex(6),
                         protocol=mqtt.MQTTv311)
    client.username_pw_set(config['MQTT_USERNAME'], config['MQTT_PASSWORD'])
    client.reconnect_delay_set(min_delay=2, max_delay=60)
    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.on_message = on_message

    for signo in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signo, lambda _signo, _frame: stopping.set())
    started = False
    try:
        client.connect('127.0.0.1', 1883, keepalive=30)
        client.loop_start()
        started = True
        if not ack.wait(timeout=8):
            raise ProbeError('MQTT CONNACK alinamadi')
        with lock:
            if failure or not connected:
                raise ProbeError('MQTT yetki/abonelik basarisiz')
        print(json.dumps({'durum': 'IZLEME', 'komut': 'KAPALI',
                          'fleet_api': 'KULLANILMIYOR',
                          'tetikleyici': 'YALNIZCA_YENI_MQTT_STATE'},
                         ensure_ascii=False), flush=True)
        while not stopping.wait(timeout=1):
            with lock:
                ready = connected and tracker.due(time.monotonic())
            if not ready:
                continue
            try:
                result = dry_plan(car_id, now=datetime.now(timezone.utc))
                if result.get('olay') in seen_events:
                    continue
                if result.get('olay'):
                    seen_events.add(result['olay'])
            except Exception:
                result = {'durum': 'HATA',
                          'neden': 'Yerel DB veya park karari okunamadi',
                          'lpm_komutu_gonderildi': False}
            result['komut'] = 'KAPALI'
            print(json.dumps(result, ensure_ascii=False), flush=True)
        return 0
    except (OSError, RuntimeError, ValueError) as exc:
        raise ProbeError('Yerel MQTT kurulum/baglanti hatasi') from exc
    finally:
        if started:
            client.disconnect()
            client.loop_stop()


def main() -> int:
    parser = argparse.ArgumentParser(description='Komutsuz TeslaMate park olayi izleyicisi')
    parser.add_argument('--car-id', type=int, default=1)
    parser.add_argument('--settle-seconds', type=int, default=SETTLE_SECONDS)
    args = parser.parse_args()
    try:
        return run(car_id=args.car_id, settle_seconds=args.settle_seconds)
    except Exception:
        print('HATA: Yerel MQTT veya yapilandirma kontrolu basarisiz', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
