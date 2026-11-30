#!/usr/bin/env python3
"""Persistent read-only TeslaMate observer; never calls Tesla or sends commands.

Launch as an independent systemd service after the unit tests pass.
No external telemetry endpoint is contacted. MQTT is subscribed only.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import secrets
import signal
import sys
import threading
import time
from typing import Any

from dry_run import Simulator
from location import read_home
from mqtt_probe import Collector, ProbeError, read_docker_mqtt_config


def sanitized_report(collector: Collector, simulator: Simulator,
                     now_mono: float, now: datetime) -> dict[str, Any]:
    decision = simulator.decide(now_mono=now_mono, now=now)
    info = collector.report()
    return {
        'baglanti': info['baglanti'],
        'arac': info['arac_durumu'],
        'kaydedici_saglikli': info['kaydedici_saglikli'],
        'son_durum_degisimi_dakika': info['son_durum_degisimi_dakika'],
        'konum': info['konum_sinifi'],
        'retained_alan': info['retained_alan_sayisi'],
        'yeni_alan': info['yeni_mesaj_alan_sayisi'],
        'eksik_alan': len(info['eksik_alanlar']),
        'eksik_alan_adlari': info['eksik_alanlar'],
        'climate_keeper_mqtt_durumu': info['climate_keeper_mqtt_durumu'],
        'simulasyon_hedefi': decision.target or 'YOK',
        'neden': decision.reason,
        'lpm_komutlari': 'KAPALI',
    }


def wait_for_mqtt_connack(event: threading.Event, collector: Collector,
                          *, timeout_seconds: float = 8.0) -> None:
    """A successful TCP connect alone does not prove MQTT auth/CONNACK."""
    if not event.wait(timeout=timeout_seconds):
        raise ProbeError('MQTT CONNACK 8 saniye icinde gelmedi; test BASARISIZ')
    if not collector.connected:
        raise ProbeError(collector.error or 'MQTT baglantisi onaylanmadi')


def run(*, car_id: int, report_seconds: int, until_seconds: int) -> int:
    if not 10 <= report_seconds <= 3600:
        raise ProbeError('Rapor araligi 10-3600 saniye olmali')
    if car_id < 1:
        raise ProbeError('Car ID gecersiz')
    if until_seconds < 0:
        raise ProbeError('Test suresi negatif olamaz')
    try:
        import paho.mqtt.client as mqtt
    except ImportError as exc:
        raise ProbeError('paho-mqtt izole venv icinde kurulu olmali') from exc

    home = read_home()
    config = read_docker_mqtt_config()
    collector = Collector(home, car_id, config.get('MQTT_NAMESPACE', ''))
    simulator = Simulator(collector)
    stopping = threading.Event()
    connack = threading.Event()
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                         client_id='tesla-lpm-observer-' + secrets.token_hex(6),
                         protocol=mqtt.MQTTv311)
    client.username_pw_set(config['MQTT_USERNAME'], config['MQTT_PASSWORD'])
    client.reconnect_delay_set(min_delay=2, max_delay=60)
    last_seen: tuple | None = None
    last_logged_mono = float('-inf')

    def connect(cli, _userdata, _flags, reason, _properties):
        # After reconnection, previously observed messages cannot be assumed current.
        with collector.lock:
            collector.data.clear()
        simulator.park_since_mono = None
        collector.connected = not reason.is_failure
        if collector.connected:
            result, _mid = cli.subscribe(collector.prefix + '+', qos=0)
            if result != mqtt.MQTT_ERR_SUCCESS:
                collector.error = 'MQTT topic aboneligi basarisiz'
                collector.connected = False
        else:
            collector.error = 'MQTT yetkilendirme sorunu'
        connack.set()

    def disconnected(_cli, _userdata, _flags, _reason, _properties):
        collector.connected = False
        connack.set()  # Fail the initial health check rather than falsely pass.
        with collector.lock:
            collector.data.clear()
        simulator.park_since_mono = None

    def receive(_cli, _userdata, msg):
        collector.consume(msg.topic, msg.payload, retained=msg.retain,
                          now_mono=time.monotonic())

    client.on_connect = connect
    client.on_disconnect = disconnected
    client.on_message = receive
    for event in (signal.SIGTERM, signal.SIGINT):
        signal.signal(event, lambda _signum, _frame: stopping.set())

    try:
        # The existing Mosquitto Docker port is bound on localhost:1883.
        client.connect('127.0.0.1', 1883, keepalive=30)
        client.loop_start()
        wait_for_mqtt_connack(connack, collector)
        # Allow an initial retained MQTT snapshot to arrive before reporting.
        stopping.wait(timeout=0.5)
        start_mono = time.monotonic()
        deadline = (start_mono + until_seconds) if until_seconds else None
        next_report = start_mono
        while not stopping.is_set():
            # Avoid logging unchanged state more than once per 15 minutes.
            mono = time.monotonic()
            if deadline is not None and mono >= deadline:
                break
            if mono >= next_report:
                report = sanitized_report(collector, simulator, mono,
                                          datetime.now(timezone.utc))
                status = (report['baglanti'], report['arac'], report['konum'],
                          report['kaydedici_saglikli'],
                          report['son_durum_degisimi_dakika'],
                          report['retained_alan'], report['yeni_alan'],
                          report['eksik_alan'], report['simulasyon_hedefi'],
                          report['neden'])
                if status != last_seen or mono - last_logged_mono >= 900:
                    print(json.dumps({'zaman_utc': datetime.now(timezone.utc).isoformat(),
                                      **report}, ensure_ascii=False), flush=True)
                    last_seen = status
                    last_logged_mono = mono
                next_report = mono + report_seconds
            stopping.wait(timeout=min(1.0, max(0.05, next_report - mono)))
        if not collector.connected:
            raise ProbeError('MQTT baglantisi testi sonunda aktif degil')
        return 0
    except (OSError, RuntimeError, ValueError) as exc:
        raise ProbeError('Yerel MQTT servisine baglanilamadi (' + type(exc).__name__ + ')') from exc
    finally:
        client.disconnect()
        client.loop_stop()


def main() -> int:
    parser = argparse.ArgumentParser(description='Tesla LPM salt-okunur kalici gozlemci')
    parser.add_argument('--car-id', type=int, default=1)
    parser.add_argument('--report-seconds', type=int, default=30)
    parser.add_argument('--until-seconds', type=int, default=0)
    args = parser.parse_args()
    try:
        return run(car_id=args.car_id, report_seconds=args.report_seconds,
                   until_seconds=args.until_seconds)
    except (ProbeError, OSError, ValueError) as exc:
        print('HATA: ' + str(exc), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
