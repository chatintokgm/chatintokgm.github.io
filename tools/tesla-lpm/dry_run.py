#!/usr/bin/env python3
"""Observe TeslaMate and simulate LPM decisions. No Fleet API, no commands."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import secrets
import sys
import time

from location import classify_home, read_home
from mqtt_probe import Collector, ProbeError, read_docker_mqtt_config
from rules import Decision, Snapshot, evaluate

# Mandatory current observations. Retained MQTT data cannot prove vehicle safety.
REQUIRED = (
    'state', 'shift_state', 'speed', 'location', 'battery_level',
    'sentry_mode', 'is_climate_on', 'is_preconditioning',
    'is_user_present', 'doors_open', 'climate_keeper_mode',
)
MAX_AGE_S = 180.0


class Simulator:
    def __init__(self, collector: Collector):
        self.collector = collector
        self.park_since_mono: float | None = None

    def decide(self, *, now_mono: float, now: datetime) -> Decision:
        with self.collector.lock:
            data = dict(self.collector.data)
        for name in REQUIRED:
            event = data.get(name)
            if event is None or event.value is None:
                self.park_since_mono = None
                return Decision(None, f'MQTT eksik/bilinmiyor: {name}')
            if event.retained:
                self.park_since_mono = None
                return Decision(None, f'Eski retained MQTT: {name}')
            age = now_mono - event.received_mono
            if age < 0 or age > MAX_AGE_S:
                self.park_since_mono = None
                return Decision(None, f'MQTT verisi eski: {name}')
        pos = data['location'].value
        place = classify_home(self.collector.home, *pos)
        if place is None:
            self.park_since_mono = None
            return Decision(None, 'Ev konum siniri belirsiz')
        parked = (data['state'].value in ('online', 'charging')
                  and data['shift_state'].value == 'P'
                  and data['speed'].value == 0
                  and data['is_user_present'].value is False
                  and data['doors_open'].value is False)
        if not parked:
            self.park_since_mono = None
            return Decision(None, 'Park guvenlik kosullari saglanmiyor')
        if self.park_since_mono is None:
            self.park_since_mono = now_mono
        stable_seconds = max(0.0, now_mono - self.park_since_mono)
        snap = Snapshot(
            state=data['state'].value,
            shift_state=data['shift_state'].value,
            speed=data['speed'].value,
            geofence=place,
            battery_level=data['battery_level'].value,
            sentry_mode=data['sentry_mode'].value,
            is_climate_on=data['is_climate_on'].value,
            is_preconditioning=data['is_preconditioning'].value,
            is_user_present=data['is_user_present'].value,
            climate_keeper_mode=data['climate_keeper_mode'].value,
            doors_open=data['doors_open'].value,
            last_live_at=now,
            stable_since=now - timedelta(seconds=stable_seconds),
        )
        return evaluate(snap, now=now, home_geofence='Home',
                        reserved_usd=Decimal('0.00'))


def run(seconds: int, car_id: int) -> int:
    home = read_home()
    config = read_docker_mqtt_config()
    observer = Collector(home, car_id, config.get('MQTT_NAMESPACE', ''))
    simulator = Simulator(observer)
    try:
        import paho.mqtt.client as mqtt
    except ImportError as exc:
        raise ProbeError('paho-mqtt eksik. Izole venv icinden calistirin.') from exc
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                         client_id='lpm-dry-run-' + secrets.token_hex(6),
                         protocol=mqtt.MQTTv311)
    client.username_pw_set(config['MQTT_USERNAME'], config['MQTT_PASSWORD'])

    def connected(cli, _userdata, _flags, reason, _properties):
        observer.connected = not reason.is_failure
        if observer.connected:
            cli.subscribe(observer.prefix + '+', qos=0)
        else:
            observer.error = 'MQTT yetki hatasi'

    def received(_cli, _userdata, message):
        observer.consume(message.topic, message.payload,
                         retained=message.retain, now_mono=time.monotonic())

    client.on_connect = connected
    client.on_message = received
    started = False
    try:
        client.connect('127.0.0.1', 1883, keepalive=30)
        client.loop_start()
        started = True
        time.sleep(seconds)
        decision = simulator.decide(now_mono=time.monotonic(),
                                    now=datetime.now(timezone.utc))
    except (OSError, RuntimeError) as exc:
        raise ProbeError(f'MQTT baglanti hatasi: {type(exc).__name__}') from exc
    finally:
        if started:
            client.disconnect()
            client.loop_stop()
    if observer.error:
        raise ProbeError(observer.error)
    print(json.dumps({
        'baglanti': 'BAGLANDI' if observer.connected else 'BAGLANAMADI',
        'lpm_komutlari': 'KESINLIKLE KAPALI',
        'simulasyon_hedefi': decision.target or 'YOK',
        'neden': decision.reason,
        'mqtt_ozet': observer.report(),
        'butce': 'Bu testte talep veya harcama yok',
    }, ensure_ascii=False, indent=2))
    return 0 if observer.connected else 1


def main() -> int:
    parser = argparse.ArgumentParser(description='Salt okunur Tesla LPM kuru calistirma')
    parser.add_argument('--seconds', type=int, default=20)
    parser.add_argument('--car-id', type=int, default=1)
    args = parser.parse_args()
    if not 2 <= args.seconds <= 120:
        parser.error('seconds 2-120 olmali')
    try:
        return run(args.seconds, args.car_id)
    except (ProbeError, OSError, ValueError) as exc:
        print('HATA: ' + str(exc), file=sys.stderr)
        return 1

if __name__ == '__main__':
    raise SystemExit(main())
