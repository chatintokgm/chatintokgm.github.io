#!/usr/bin/env python3
"""Fail-closed source patch for the REAL Oracle lpm_lock_mqtt.py park motor.

Applies only on a staged copy. Suppresses Away/OFF if an accepted Home
departure OFF receipt exists for the SAME TeslaMate drive. Other decisions,
existing Sentry optimization, budget gate and cursor remain unchanged.
"""
from __future__ import annotations

import argparse
import ast
from pathlib import Path
import sys


class PatchRejected(ValueError):
    pass


ANCHOR = "    event_id=f'teslamate-car-1-drive-{decision.drive_id}'\n"
INSERT = """\
    if decision.place=='Away' and decision.target=='off':
        # The departure and park services share the same TeslaMate drive ID.
        # Missing/invalid receipt must KEEP the existing park fallback active.
        try:
            from lpm_departure_receipt import departure_ack_for_drive
            departure_accepted=departure_ack_for_drive(
                decision.drive_id,datetime.now(timezone.utc))
        except Exception:
            departure_accepted=False
        if departure_accepted:
            cursor.save(decision.drive_id)
            return ({'durum':'ATLANDI_CIKIS','surus_id':decision.drive_id,
                     'konum':'Away','hedef':'off',
                     'neden':'Ayni suruste evden cikis OFF komutu kabul edildi; park tekrari yok',
                     'lpm_komutu_gonderildi':False,
                     'komut_sonucu_fiziksel_dogrulandi':False},False)
"""


def patch(source: str) -> str:
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        raise PatchRejected("invalid active park source") from exc

    functions = {node.name: node for node in tree.body
                 if isinstance(node, ast.FunctionDef)}
    if not {"_listen", "evaluate_lock", "run"} <= set(functions):
        raise PatchRejected("active park motor functions not found")
    code = functions["evaluate_lock"]
    if len(code.body) < 3:
        raise PatchRejected("unrecognized active park motor")
    if (source.count(ANCHOR) != 1 or source.count(
            "send_once_lock(event_id,decision.target,datetime.now(timezone.utc))"
    ) != 1 or source.count("cursor.save(decision.drive_id)") < 3):
        raise PatchRejected("park budgeted send/cursor source layout changed")
    if ("ATLANDI_SENTR" not in source or "def sentry_live_on(" not in source
            or "MQTT_LOCK_HOME_ON_AWAY_OFF" not in source
            or "sentry_on=tracker.sentry_live_on(" not in source):
        raise PatchRejected("expected active Sentry-enhanced park watcher absent")
    if ("ATLANDI_CIKIS" in source or "departure_ack_for_drive" in source):
        raise PatchRejected("fallback already installed or conflicting source")
    if ("if decision.kind=='PENDING':" not in source
            or "if decision.kind=='BLOCKED':" not in source
            or "if mode=='observe':" not in source):
        raise PatchRejected("park decision flow not recognized")
    modified = source.replace(ANCHOR, INSERT + ANCHOR, 1)
    try:
        compile(modified, "<park-departure-fallback-stage>", "exec")
    except SyntaxError as exc:
        raise PatchRejected("patched park watcher does not compile") from exc
    if modified.count("send_once_lock(event_id,decision.target,datetime.now(timezone.utc))") != 1:
        raise PatchRejected("park command path changed")
    return modified


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--stage", type=Path, required=True)
    args = parser.parse_args()
    source_file = args.stage / "lpm_lock_mqtt.py"
    try:
        original = source_file.read_text(encoding="utf-8")
        modified = patch(original)
        source_file.write_text(modified, encoding="utf-8")
        print("UYUMLU: Evden cikis ACK park/OFF fallback yamasi SADECE gecici kopyaya uygulandi.")
        return 0
    except (OSError, PatchRejected, SyntaxError) as exc:
        print("YAMA REDDEDILDI, canli park servisi korunuyor: " + str(exc),
              file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
