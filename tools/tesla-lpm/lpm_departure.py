#!/usr/bin/env python3
"""Event-driven Tesla LPM Home departure controller.

Separately subscribes to TeslaMate MQTT. Only a fresh driving transition and a
fresh, non-retained location update can trigger ONE local TeslaMate SQL SELECT.
The SQL independently proves same-car active drive, verified HOME start
position, current AWAY position, and a recently sampled >=25% battery.
No Fleet GET, wake, periodic DB polling, or GPS/token/secret logging.

Default = observe. An explicitly permitted --mode actuate uses the existing
claim-once, budget-gated lpm_lock_transport.send_once_lock backend.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
import queue
import secrets
import signal
import socket
import ssl
import struct
import subprocess
import threading
import time
from typing import Any
from zoneinfo import ZoneInfo

from location import Home, distance_m, read_home

CAR_ID = 1
HOME_START_MAX_M = 150
OUTSIDE_MIN_M = 250
MATCH_MQTT_DB_MAX_M = 500
MAX_DRIVE_AGE_S = 900
MAX_POSITION_AGE_S = 75
MAX_BATTERY_AGE_S = 120
MIN_BATTERY = 25
RECHECK_THROTTLE_S = 20
EVENT_WINDOW_S = 900
TOPICS = ("state", "shift_state", "location")

# Drive id must come from TeslaMate's live database, not MQTT or user input.
SQL = """SELECT row_to_json(t) FROM (
 SELECT d.id AS drive_id,
        EXTRACT(EPOCH FROM (now() - d.start_date))::float AS drive_age_s,
        sp.latitude::float AS start_lat,
        sp.longitude::float AS start_lon,
        pp.latitude::float AS current_lat,
        pp.longitude::float AS current_lon,
        EXTRACT(EPOCH FROM (now() - pp.date))::float AS position_age_s,
        bp.battery_level::int AS battery_level,
        EXTRACT(EPOCH FROM (now() - bp.date))::float AS battery_age_s
 FROM drives d
 JOIN positions sp ON sp.id = d.start_position_id AND sp.car_id = 1
 JOIN LATERAL (
   SELECT latitude, longitude, date FROM positions
   WHERE car_id = 1 AND drive_id = d.id
     AND ideal_battery_range_km IS NOT NULL
   ORDER BY date DESC LIMIT 1
 ) pp ON true
 JOIN LATERAL (
   SELECT battery_level, date FROM positions
   WHERE car_id = 1 AND drive_id = d.id
     AND ideal_battery_range_km IS NOT NULL
     AND battery_level IS NOT NULL
   ORDER BY date DESC LIMIT 1
 ) bp ON true
 WHERE d.car_id = 1 AND d.end_date IS NULL
 ORDER BY d.start_date DESC LIMIT 1
) t;"""


@dataclass(frozen=True)
class DepartureProof:
    drive_id: int
    drive_age_s: float
    start_lat: float
    start_lon: float
    current_lat: float
    current_lon: float
    position_age_s: float
    battery_level: int
    battery_age_s: float


def _number(obj: dict[str, Any], key: str) -> float:
    v = obj.get(key)
    if type(v) not in (int, float) or not math.isfinite(float(v)):
        raise ValueError("Unreliable TeslaMate departure evidence")
    return float(v)


def parse_proof(raw: str) -> DepartureProof | None:
    val = raw.strip()
    if not val or val == "null":
        return None
    obj = json.loads(val)
    if not isinstance(obj, dict):
        raise ValueError("Invalid TeslaMate departure row")
    drive_id = obj.get("drive_id")
    battery = obj.get("battery_level")
    if type(drive_id) is not int or not (0 < drive_id < 2**31):
        raise ValueError("Invalid drive id")
    if type(battery) is not int or not (0 <= battery <= 100):
        raise ValueError("Invalid battery percent")
    return DepartureProof(
        drive_id,
        _number(obj, "drive_age_s"),
        _number(obj, "start_lat"),
        _number(obj, "start_lon"),
        _number(obj, "current_lat"),
        _number(obj, "current_lon"),
        _number(obj, "position_age_s"),
        battery,
        _number(obj, "battery_age_s"),
    )


def read_proof() -> DepartureProof | None:
    p = subprocess.run(
        ["docker", "exec", "teslamate-database-1", "psql",
         "-X", "-v", "ON_ERROR_STOP=1", "-U", "teslamate", "-d", "teslamate",
         "-At", "-c", SQL],
        capture_output=True, text=True, timeout=12, check=False,
    )
    if p.returncode:
        raise RuntimeError("TeslaMate local SQL departure evidence unavailable")
    return parse_proof(p.stdout)


def parse_mqtt_location(raw: str) -> tuple[float, float] | None:
    try:
        obj = json.loads(raw)
        if not isinstance(obj, dict):
            return None
        lat = _number(obj, "latitude")
        lon = _number(obj, "longitude")
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            return None
        return lat, lon
    except (ValueError, TypeError, json.JSONDecodeError):
        return None


def qualified_departure(
    proof: DepartureProof | None,
    home: Home,
    mqtt_location: tuple[float, float],
    at: datetime,
) -> bool:
    if proof is None or at.tzinfo is None:
        return False
    if at.astimezone(ZoneInfo("Europe/Istanbul")).month in (7, 8):
        return False
    if not (0 <= proof.drive_age_s <= MAX_DRIVE_AGE_S):
        return False
    if not (0 <= proof.position_age_s <= MAX_POSITION_AGE_S):
        return False
    if not (0 <= proof.battery_age_s <= MAX_BATTERY_AGE_S):
        return False
    if proof.battery_level < MIN_BATTERY:
        return False
    coords = (
        (proof.start_lat, proof.start_lon),
        (proof.current_lat, proof.current_lon),
        mqtt_location,
    )
    if not all(-90 <= lat <= 90 and -180 <= lon <= 180
               and math.isfinite(lat) and math.isfinite(lon)
               for lat, lon in coords):
        return False
    # Departure must be from Home. Two different sources must agree on Away.
    if distance_m(home.latitude, home.longitude, *coords[0]) > HOME_START_MAX_M:
        return False
    if distance_m(home.latitude, home.longitude, *coords[1]) < OUTSIDE_MIN_M:
        return False
    if distance_m(home.latitude, home.longitude, *coords[2]) < OUTSIDE_MIN_M:
        return False
    if distance_m(*coords[1], *coords[2]) > MATCH_MQTT_DB_MAX_M:
        return False
    return True


class DepartureTracker:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.driving = False
        self.armed_at: float | None = None
        self.last_attempt_at: float | None = None
        self.handled_drives: set[int] = set()

    def observe(self, field: str, raw: str, *, retained: bool,
                monotonic_now: float) -> tuple[float, float] | None:
        # Any unexpected MQTT restart resets state; retained values are NOT
        # proof of this drive, even if they say D or driving.
        if retained:
            return None
        if field == "state":
            if raw == "driving":
                if not self.driving:
                    self.armed_at = monotonic_now
                self.driving = True
            elif raw in ("online", "charging", "asleep", "offline", "updating"):
                self.driving = False
                self.armed_at = None
            return None
        if field == "shift_state":
            if raw in ("D", "R"):
                if not self.driving:
                    self.armed_at = monotonic_now
                self.driving = True
            elif raw in ("P", "N", ""):
                self.driving = False
                self.armed_at = None
            return None
        if field != "location" or not self.driving or self.armed_at is None:
            return None
        if not 0 <= monotonic_now - self.armed_at <= EVENT_WINDOW_S:
            return None
        return parse_mqtt_location(raw)

    def should_check(self, now: float) -> bool:
        if self.last_attempt_at is not None and now - self.last_attempt_at < RECHECK_THROTTLE_S:
            return False
        self.last_attempt_at = now
        return True


def notify_safe(result: dict[str, Any]) -> None:
    # Never print coordinates, MQTT credentials, VIN or token.
    print(json.dumps({k: result[k] for k in (
        "durum", "surus_id", "hedef", "neden", "lpm_komutu_gonderildi",
        "komut_sonucu_fiziksel_dogrulandi",
    ) if k in result}, ensure_ascii=False), flush=True)


def check_departure(
    tracker: DepartureTracker,
    home: Home,
    location: tuple[float, float],
    *,
    mode: str,
    now: datetime,
    proof_reader=read_proof,
    command_sender=None,
) -> dict[str, Any] | None:
    if distance_m(home.latitude, home.longitude, *location) < OUTSIDE_MIN_M:
        return None
    try:
        proof = proof_reader()
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired):
        return None
    if not qualified_departure(proof, home, location, now):
        return None
    assert proof is not None
    if proof.drive_id in tracker.handled_drives:
        return None
    tracker.handled_drives.add(proof.drive_id)
    result = {
        "surus_id": proof.drive_id,
        "hedef": "off",
        "lpm_komutu_gonderildi": False,
        "komut_sonucu_fiziksel_dogrulandi": False,
    }
    if mode == "observe":
        return result | {
            "durum": "KURU_TEST",
            "neden": "Evden cikis / surus / GPS / pil >=25 yerel dogrulandi",
        }
    if mode != "actuate":
        raise ValueError("Unknown departure mode")
    # Separate permanent event claim for this drive. Transport atomically
    # claims before paid authorization/token request; no retry on ambiguity.
    event_id = f"teslamate-car-1-departure-drive-{proof.drive_id}"
    if command_sender is None:
        from lpm_lock_transport import send_once_lock
        command_sender = send_once_lock
    status, reason = command_sender(event_id, "off", now)
    return result | {
        "durum": status,
        "neden": reason,
        "lpm_komutu_gonderildi": status == "ACK_UNVERIFIED",
    }


def _listen(out: queue.Queue, stop: threading.Event) -> None:
    from lpm_mqtt_wire import (
        docker_mqtt_settings, mqtt_string, make_packet, read_packet, parse_publish,
    )
    while not stop.is_set():
        sock: socket.socket | ssl.SSLSocket | None = None
        try:
            cfg = docker_mqtt_settings()
            prefix = cfg["topic"].rsplit("/", 1)[0]
            topics = [prefix + "/" + name for name in TOPICS]
            raw = socket.create_connection((cfg["host"], cfg["port"]), timeout=7)
            sock = (ssl.create_default_context().wrap_socket(
                raw, server_hostname=cfg["tls_name"]) if cfg["tls"] else raw)
            with sock:
                sock.settimeout(4)
                flags = 0x02 | (0x80 if cfg["user"] else 0) | (0x40 if cfg["password"] else 0)
                creds = mqtt_string("lpm-departure-" + secrets.token_hex(7))
                if cfg["user"]:
                    creds += mqtt_string(cfg["user"])
                if cfg["password"]:
                    creds += mqtt_string(cfg["password"])
                sock.sendall(make_packet(0x10, mqtt_string("MQTT") +
                                        b"\x04" + bytes([flags]) +
                                        struct.pack("!H", 45) + creds))
                h, p = read_packet(sock)
                if h != 0x20 or len(p) != 2 or p[1] != 0:
                    raise RuntimeError("MQTT connect rejected")
                sock.sendall(make_packet(0x82, b"\x00\x01" +
                                        b"".join(mqtt_string(t) + b"\x00" for t in topics)))
                h, p = read_packet(sock)
                if h != 0x90 or len(p) != 2 + len(topics) or p[:2] != b"\x00\x01" or any(code != 0 for code in p[2:]):
                    raise RuntimeError("MQTT subscribe rejected")
                out.put(("reset", "", "", False))
                last_recv = time.monotonic()
                last_ping = last_recv
                while not stop.is_set():
                    try:
                        h, p = read_packet(sock)
                        last_recv = time.monotonic()
                        if h & 0xf0 == 0x30:
                            topic, val, retained = parse_publish(h, p)
                            if topic in topics:
                                out.put_nowait(("message", topic.rsplit("/", 1)[1],
                                                val, retained))
                    except socket.timeout:
                        pass
                    if time.monotonic() - last_recv > 70:
                        raise TimeoutError("MQTT heartbeat missing")
                    if time.monotonic() - last_ping >= 20:
                        sock.sendall(b"\xc0\x00")
                        last_ping = time.monotonic()
        except (OSError, ValueError, RuntimeError, TimeoutError, KeyError, queue.Full):
            # No raw exceptions, credentials, or GPS in logs.
            pass
        finally:
            try:
                out.put_nowait(("reset", "", "", False))
            except queue.Full:
                while True:
                    try:
                        out.get_nowait()
                    except queue.Empty:
                        break
                out.put_nowait(("reset", "", "", False))
        stop.wait(5)


def run(*, mode: str, car_id: int) -> int:
    if mode not in ("observe", "actuate") or car_id != CAR_ID:
        raise ValueError("Invalid mode or car")
    home = read_home()
    stop = threading.Event()
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda _sig, _frame: stop.set())
    q: queue.Queue = queue.Queue(maxsize=128)
    thread = threading.Thread(target=_listen, args=(q, stop), daemon=True,
                              name="lpm-departure-mqtt")
    thread.start()
    tracker = DepartureTracker()
    notify_safe({"durum": "IZLEME", "neden": "MQTT_HOME_DEPARTURE, no Fleet GET, default observe"})
    try:
        while not stop.is_set():
            try:
                kind, field, raw, retained = q.get(timeout=1)
            except queue.Empty:
                continue
            if kind == "reset":
                tracker.reset()
                continue
            monotonic_now = time.monotonic()
            candidate = tracker.observe(field, raw, retained=retained,
                                        monotonic_now=monotonic_now)
            if candidate is None or not tracker.should_check(monotonic_now):
                continue
            result = check_departure(tracker, home, candidate, mode=mode,
                                     now=datetime.now(timezone.utc))
            if result:
                notify_safe(result)
    finally:
        stop.set()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--car-id", type=int, default=1)
    parser.add_argument("--mode", choices=("observe", "actuate"), default="observe")
    args = parser.parse_args()
    return run(mode=args.mode, car_id=args.car_id)


if __name__ == "__main__":
    raise SystemExit(main())
