#!/usr/bin/env python3
"""Read-only TeslaMate MQTT diagnostic. Never sends Tesla/Fleet API commands.

Redacts credentials, VIN, and raw GPS. Historical retained MQTT messages are
classified as stale and cannot by themselves prove the car is parked.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import re
import secrets
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from location import Home, classify_home, read_home

SCALAR_TOPICS = frozenset({
    'state', 'since', 'shift_state', 'speed', 'healthy', 'battery_level',
    'sentry_mode', 'is_climate_on', 'is_preconditioning',
    'is_user_present', 'doors_open', 'climate_keeper_mode', 'service_mode',
})
BOOL_TOPICS = frozenset({
    'healthy', 'sentry_mode', 'is_climate_on', 'is_preconditioning',
    'is_user_present', 'doors_open', 'service_mode',
})
TOPICS = SCALAR_TOPICS | {'location'}
NAMESPACE_PATTERN = re.compile(r'^[A-Za-z0-9_-]{0,64}$')


class ProbeError(Exception):
    pass


def read_docker_mqtt_config() -> dict[str, str]:
    """Inspect config locally, never print or write MQTT credentials."""
    try:
        result = subprocess.run(
            ['docker', 'inspect', 'teslamate-teslamate-1',
             '--format', '{{json .Config.Env}}'],
            capture_output=True, text=True, check=False, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ProbeError('TeslaMate Docker bilgisi okunamadi') from exc
    if result.returncode != 0:
        raise ProbeError('TeslaMate Docker bilgisi okunamadi')
    try:
        entries = json.loads(result.stdout)
    except (ValueError, TypeError) as exc:
        raise ProbeError('TeslaMate Docker yapilandirmasi gecersiz') from exc
    if not isinstance(entries, list):
        raise ProbeError('TeslaMate environment formati gecersiz')
    config = {}
    for entry in entries:
        if isinstance(entry, str) and '=' in entry:
            key, value = entry.split('=', 1)
            if key.startswith('MQTT_'):
                config[key] = value
    if not config.get('MQTT_USERNAME') or not config.get('MQTT_PASSWORD'):
        raise ProbeError('MQTT kullanici adi veya parola tanimli degil')
    if config.get('MQTT_TLS', 'false').lower() in ('true', '1'):
        raise ProbeError('Bu sunucuda TLS MQTT etkin; yerel MQTT konfigu kontrol edilmeli')
    namespace = config.get('MQTT_NAMESPACE', '')
    if not NAMESPACE_PATTERN.fullmatch(namespace):
        raise ProbeError('MQTT namespace uygun bicimde degil')
    return config


def parse_value(field: str, payload: bytes) -> Any:
    if len(payload) > 4096:
        return None
    try:
        raw = payload.decode('utf-8').strip()
    except UnicodeDecodeError:
        return None
    if not raw:
        return None
    if field in BOOL_TOPICS:
        if raw == 'true':
            return True
        if raw == 'false':
            return False
        return None
    if field == 'since':
        try:
            ts = datetime.fromisoformat(raw.replace('Z', '+00:00'))
            return ts.astimezone(timezone.utc) if ts.tzinfo is not None else None
        except (ValueError, OverflowError):
            return None
    if field == 'battery_level':
        try:
            pct = float(raw)
        except ValueError:
            return None
        return int(pct) if pct.is_integer() and 0 <= pct <= 100 else None
    if field == 'speed':
        try:
            speed = float(raw)
        except ValueError:
            return None
        return speed if 0 <= speed <= 400 else None
    if field == 'location':
        try:
            location = json.loads(raw)
            lat, lon = location['latitude'], location['longitude']
            if type(lat) not in (float, int) or type(lon) not in (float, int):
                return None
            lat, lon = float(lat), float(lon)
            return (lat, lon) if -90 <= lat <= 90 and -180 <= lon <= 180 else None
        except (ValueError, TypeError, KeyError):
            return None
    if field == 'shift_state':
        return raw if raw in ('P', 'D', 'R', 'N') else None
    if field == 'state':
        return raw if raw in ('online', 'asleep', 'charging', 'driving', 'offline', 'updating') else None
    if field == 'climate_keeper_mode':
        return raw.lower() if raw.lower() in ('off', 'on', 'dog', 'camp') else None
    return None


@dataclass(frozen=True)
class Event:
    value: Any
    retained: bool
    received_mono: float


class Collector:
    def __init__(self, home: Home, car_id: int, namespace: str = ''):
        if car_id < 1:
            raise ProbeError('Car ID en az 1 olmali')
        self.home = home
        self.prefix = 'teslamate/' + (namespace + '/' if namespace else '') + f'cars/{car_id}/'
        self.data: dict[str, Event] = {}
        self.lock = threading.Lock()
        self.connected = False
        self.error = ''

    def consume(self, topic: str, payload: bytes, *, retained: bool, now_mono: float) -> None:
        if not topic.startswith(self.prefix):
            return
        field = topic[len(self.prefix):]
        if field not in TOPICS:
            return  # VIN and other personal signals never stored
        value = parse_value(field, payload)
        with self.lock:
            self.data[field] = Event(value, retained, now_mono)

    def report(self) -> dict[str, Any]:
        with self.lock:
            records = dict(self.data)
        useful = {k: v for k, v in records.items() if v.value is not None}
        retained = [k for k, v in useful.items() if v.retained]
        live = [k for k, v in useful.items() if not v.retained]
        pos = useful.get('location')
        place = classify_home(self.home, *pos.value) if pos else None
        # since denotes the time of the last STATE CHANGE; it does NOT prove
        # that old battery, GPS or climate data is fresh.
        since = useful.get('since')
        age = ((datetime.now(timezone.utc) - since.value).total_seconds() / 60
               if since is not None else None)
        since_age = round(age) if age is not None and 0 <= age <= 1_000_000 else 'bilinmiyor'
        healthy = useful.get('healthy')
        # Do not report the actual coordinate values, VIN, or MQTT credentials.
        essentials = ['state', 'location', 'shift_state', 'speed', 'battery_level',
                      'is_user_present', 'doors_open', 'sentry_mode',
                      'is_climate_on', 'is_preconditioning', 'climate_keeper_mode']
        return {
            'baglanti': 'BAGLANDI' if self.connected else 'BAGLANAMADI',
            'alan_sayisi': len(useful),
            'retained_alan_sayisi': len(retained),
            'yeni_mesaj_alan_sayisi': len(live),
            'arac_durumu': useful.get('state').value if 'state' in useful else 'bilinmiyor',
            'son_durum_degisimi_dakika': since_age,
            'kaydedici_saglikli': healthy.value if healthy is not None else 'bilinmiyor',
            'batarya': useful.get('battery_level').value if 'battery_level' in useful else 'bilinmiyor',
            'konum_sinifi': place if place else 'belirsiz',
            'konum_mesaji': ('retained (eski olabilir)' if pos.retained else 'yeni MQTT mesaji') if pos else 'eksik',
            'eksik_alanlar': [name for name in essentials if name not in useful],
            'climate_keeper_mqtt_durumu': ('mevcut' if 'climate_keeper_mode' in useful
                                          else 'yok / standart TeslaMate MQTT belgelerinde listelenmiyor'),
            'not': 'Sadece MQTT gozlem testi; retained veriler park guvenligi kaniti degildir.',
            'lpm_komutlari': 'KAPALI',
        }


def run(seconds: int, car_id: int) -> int:
    home = read_home()
    config = read_docker_mqtt_config()
    namespace = config.get('MQTT_NAMESPACE', '')
    collector = Collector(home, car_id, namespace)
    try:
        import paho.mqtt.client as mqtt
    except ImportError as exc:
        raise ProbeError('paho-mqtt eksik; yalniz izole venv icine kurulmalidir') from exc
    client_id = 'lpm-probe-' + secrets.token_hex(6)
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                         client_id=client_id, protocol=mqtt.MQTTv311)
    client.username_pw_set(config['MQTT_USERNAME'], config['MQTT_PASSWORD'])

    def on_connect(_client, _userdata, _flags, reason_code, _properties):
        collector.connected = not reason_code.is_failure
        if collector.connected:
            _client.subscribe(collector.prefix + '+', qos=0)
        else:
            collector.error = 'MQTT yetkilendirmesi reddedildi'

    def on_message(_client, _userdata, message):
        collector.consume(message.topic, message.payload,
                          retained=message.retain, now_mono=time.monotonic())

    client.on_connect = on_connect
    client.on_message = on_message
    try:
        # Existing broker's port is bound to local loopback; don't connect to Internet.
        client.connect('127.0.0.1', 1883, keepalive=30)
        client.loop_start()
        time.sleep(seconds)
    except (OSError, RuntimeError, ValueError) as exc:
        raise ProbeError(f'Yerel MQTT baglantisi kurulamadi ({type(exc).__name__})') from exc
    finally:
        client.disconnect()
        client.loop_stop()
    if collector.error:
        raise ProbeError(collector.error)
    report = collector.report()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report['baglanti'] == 'BAGLANDI' else 1


def main() -> int:
    parser = argparse.ArgumentParser(description='Salt-okunur TeslaMate MQTT gozlem testi')
    parser.add_argument('--seconds', type=int, default=20)
    parser.add_argument('--car-id', type=int, default=1)
    args = parser.parse_args()
    if not 2 <= args.seconds <= 120:
        parser.error('--seconds must be between 2 and 120')
    try:
        return run(args.seconds, args.car_id)
    except (ProbeError, OSError, ValueError) as exc:
        print('HATA: ' + str(exc), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
