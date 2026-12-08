#!/usr/bin/env python3
"""Fail-closed patch for the *active* lpm_lock_mqtt.py (not legacy event_controller).

All modifications apply only to a STAGED local source copy. No Tesla API calls.
Retained Sentry MQTT state is never trusted as current vehicle state.
"""
from __future__ import annotations

import argparse
import ast
from pathlib import Path
import sys


class PatchRejected(ValueError):
    pass


def replace_exact(source: str, old: str, new: str, label: str) -> str:
    count = source.count(old)
    if count != 1:
        raise PatchRejected(f"{label}: unexpected source layout ({count} matches)")
    return source.replace(old, new, 1)


def preflight(source: str) -> None:
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        raise PatchRejected("original lock motor is not valid Python") from exc

    functions = {node.name: node for node in tree.body
                 if isinstance(node, ast.FunctionDef)}
    classes = {node.name: node for node in tree.body
               if isinstance(node, ast.ClassDef)}
    required = ("_listen", "evaluate_lock", "run")
    if not all(name in functions for name in required) or "LockTracker" not in classes:
        raise PatchRejected("expected lock-driven motor functions not found")
    tracker = classes["LockTracker"]
    members = {n.name for n in tracker.body if isinstance(n, ast.FunctionDef)}
    if not {"__init__", "reset", "observe"} <= members:
        raise PatchRejected("lock tracker state machine unrecognized")
    # Do not accidentally patch an unrelated or partially modified motor.
    if ("MQTT_LOCK_HOME_ON_AWAY_OFF" not in source
            or "read_snapshot()" not in source
            or "send_once_lock(" not in source
            or "claim_event(" in source
            or "def sentry_live_on(" in source
            or "ATLANDI_SENTR" in source):
        raise PatchRejected("lock motor version unsafe, already patched or unrecognized")
    if "LOCK_EVENT_WINDOW_SECONDS=120" not in source:
        raise PatchRejected("lock-event deadline has changed")
    if "self.park_ready=False" not in source:
        raise PatchRejected("drive-to-park gate missing")


def patch(source: str) -> str:
    preflight(source)
    source = replace_exact(
        source, "INITIAL_DELAY_SECONDS=6", "INITIAL_DELAY_SECONDS=60",
        "lock observation delay (60s)")
    source = replace_exact(
        source,
        "FIELDS=('locked','state','shift_state')",
        "FIELDS=('locked','state','shift_state','sentry_mode')",
        "MQTT subscriptions")

    source = replace_exact(
        source,
        "        self.lock_deadline:float|None=None\n",
        "        self.lock_deadline:float|None=None\n"
        "        self.sentry_value:bool|None=None\n"
        "        self.sentry_at:float|None=None\n",
        "tracker initializer")

    source = replace_exact(
        source,
        "        self.lock_deadline=None\n",
        "        self.lock_deadline=None\n"
        "        self.sentry_value=None\n"
        "        self.sentry_at=None\n",
        "tracker reset")

    source = replace_exact(
        source,
        "    def observe(self,field:str,value:str,retained:bool,now:float)->str|None:\n",
        "    def observe(self,field:str,value:str,retained:bool,now:float)->str|None:\n"
        "        if field=='sentry_mode':\n"
        "            # Never treat retained MQTT snapshots as fresh observations.\n"
        "            # Only a genuine message AFTER this parking lock can save a command.\n"
        "            if (not retained and self.locked is True\n"
        "                    and self.lock_deadline is not None\n"
        "                    and value in ('true','false')):\n"
        "                self.sentry_value=(value=='true')\n"
        "                self.sentry_at=now\n"
        "            return None\n",
        "Sentry message handler")

    source = replace_exact(
        source,
        "            self.lock_due=now+INITIAL_DELAY_SECONDS\n",
        "            # Previous or retained Sentry values are not proof for this lock.\n"
        "            self.sentry_value=None\n"
        "            self.sentry_at=None\n"
        "            self.lock_due=now+INITIAL_DELAY_SECONDS\n",
        "fresh lock reset")

    source = replace_exact(
        source,
        "\n\ndef _listen(out:queue.Queue, stop:threading.Event)->None:",
        "\n"
        "    def sentry_live_on(self,now:float)->bool:\n"
        "        # One-way evidence: Sentry ON implies LPM OFF (Tesla manual).\n"
        "        # A non-retained, post-lock update is necessary; absence is unknown.\n"
        "        return (self.locked is True and self.lock_deadline is not None\n"
        "                and self.sentry_value is True and self.sentry_at is not None\n"
        "                and 0 <= now-self.sentry_at <= 60)\n"
        "\n\ndef _listen(out:queue.Queue, stop:threading.Event)->None:",
        "fresh Sentry predicate")

    source = replace_exact(
        source,
        "def evaluate_lock(cursor:Cursor,gear:str|None,mode:str)->tuple[dict|None,bool]:",
        "def evaluate_lock(cursor:Cursor,gear:str|None,mode:str,*,sentry_on:bool=False)->tuple[dict|None,bool]:",
        "decision signature")

    source = replace_exact(
        source,
        "    event_id=f'teslamate-car-1-drive-{decision.drive_id}'\n",
        "    if decision.place=='Away' and decision.target=='off' and sentry_on is True:\n"
        "        # The verified drive is consumed exactly once; no token, budget,\n"
        "        # command, retry or extra Fleet status call for this parking event.\n"
        "        cursor.save(decision.drive_id)\n"
        "        return ({'durum':'ATLANDI_SENTR','surus_id':decision.drive_id,\n"
        "                 'konum':'Away','hedef':'off',\n"
        "                 'neden':'Kilitten sonra guncel Sentry ON; LPM zaten OFF',\n"
        "                 'lpm_komutu_gonderildi':False,\n"
        "                 'komut_sonucu_fiziksel_dogrulandi':False},False)\n"
        "    event_id=f'teslamate-car-1-drive-{decision.drive_id}'\n",
        "skip redundant OFF command")

    source = replace_exact(
        source,
        "                outcome,pending=evaluate_lock(cursor,tracker.shift,mode)\n",
        "                outcome,pending=evaluate_lock(\n"
        "                    cursor,tracker.shift,mode,\n"
        "                    sentry_on=tracker.sentry_live_on(time.monotonic()))\n",
        "decision call")

    # Require the original budgeted command path and one-shot cursor behavior.
    if (source.count("send_once_lock(event_id,decision.target,datetime.now(timezone.utc))") != 1
            or source.count("cursor.save(decision.drive_id)") < 3):
        raise PatchRejected("command safety path changed")
    try:
        compile(source, "<sentry-lock-stage>", "exec")
    except SyntaxError as exc:
        raise PatchRejected("modified lock motor does not compile") from exc
    return source


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--stage", required=True, type=Path)
    args = parser.parse_args()
    file = args.stage / "lpm_lock_mqtt.py"
    try:
        original = file.read_text(encoding="utf-8")
        modified = patch(original)
        # All checks happen before any stage file is written.
        file.write_text(modified, encoding="utf-8")
        print("UYUMLU: aktif MQTT lock kodunun gecici kopyasi yamalandi.")
        return 0
    except (OSError, PatchRejected, SyntaxError) as exc:
        print("YAMA REDDEDILDI (canli kod degismedi): " + str(exc), file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
