import ast
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import unittest

from patch_active_lock_sentry import patch, PatchRejected

# Purpose-built representative of the deployed 287-line MQTT lock motor.
# The installer also checks and tests the actual server code before deployment.
SOURCE = '''\
from __future__ import annotations
import queue
import threading
import time
from datetime import datetime, timezone
INITIAL_DELAY_SECONDS=6
RECHECK_SECONDS=12
LOCK_EVENT_WINDOW_SECONDS=120
MAX_QUEUE=128
FIELDS=('locked','state','shift_state')
PARK_LOCK_WINDOW_SECONDS=900

class LockTracker:
    def __init__(self):
        self.locked:bool|None=None
        self.shift:str|None=None
        self.state:str|None=None
        self.saw_driving=False
        self.park_ready=False
        self.park_at:float|None=None
        self.lock_due:float|None=None
        self.lock_deadline:float|None=None

    def reset(self):
        self.locked=None
        self.shift=None
        self.state=None
        self.saw_driving=False
        self.park_ready=False
        self.park_at=None
        self.lock_due=None
        self.lock_deadline=None

    def observe(self,field:str,value:str,retained:bool,now:float)->str|None:
        if field=='locked':
            if value not in ('true','false'):
                return None
            locked=value=='true'
            previous=self.locked
            self.locked=locked
            if not locked:
                self.lock_due=self.lock_deadline=None
                return 'UNLOCK'
            eligible=(not retained and previous is False and
                      self.park_ready and self.park_at is not None and
                      0 <= now-self.park_at <= PARK_LOCK_WINDOW_SECONDS and
                      self.shift in ('P',''))
            if not eligible:
                return None
            self.park_ready=False
            self.park_at=None
            self.lock_due=now+INITIAL_DELAY_SECONDS
            self.lock_deadline=now+LOCK_EVENT_WINDOW_SECONDS
            return 'PARK_LOCK'
        if field=='shift_state':
            if value not in ('D','R','N','P',''):
                return None
            previous=self.shift
            self.shift=value
            if value in ('D','R'):
                self.saw_driving=True
                self.park_ready=False
                self.park_at=None
                self.lock_due=self.lock_deadline=None
                return 'SURUS'
            if value=='N':
                self.park_ready=False
                self.park_at=None
                self.lock_due=self.lock_deadline=None
                return None
            if not retained and self.saw_driving and previous not in ('P',''):
                self.park_ready=True
                self.park_at=now
                self.saw_driving=False
        if field=='state':
            self.state=value
            if value=='driving':
                self.saw_driving=True
                self.park_ready=False
                self.park_at=None
                self.lock_due=self.lock_deadline=None
                return 'SURUS'
        return None


def _listen(out:queue.Queue, stop:threading.Event)->None:
    cfg=docker_mqtt_settings()
    topics=[cfg['topic'].rsplit('/',1)[0]+'/'+f for f in FIELDS]
    return None


def evaluate_lock(cursor:Cursor,gear:str|None,mode:str)->tuple[dict|None,bool]:
    snap=read_snapshot()
    decision=decide(snap,read_home(),datetime.now(timezone.utc),cursor.value,
                    gear=gear,locked=True)
    if decision.kind=='PENDING':
        return None,True
    if decision.kind=='BLOCKED':
        return None,False
    if decision.drive_id is None or decision.target is None or decision.place is None:
        raise ValueError('Ready decision missing stable event')
    if mode=='observe':
        cursor.save(decision.drive_id)
        return ({'durum':'KURU_TEST','surus_id':decision.drive_id,
                 'konum':decision.place,'hedef':decision.target,
                 'lpm_komutu_gonderildi':False},False)
    event_id=f'teslamate-car-1-drive-{decision.drive_id}'
    cursor.save(decision.drive_id)
    result,reason=send_once_lock(event_id,decision.target,datetime.now(timezone.utc))
    return ({'durum':result,'surus_id':decision.drive_id,'konum':decision.place,
             'hedef':decision.target,'neden':reason,
             'lpm_komutu_gonderildi':result=='ACK_UNVERIFIED',
             'komut_sonucu_fiziksel_dogrulandi':False},False)


def run():
    tracker=LockTracker()
    while True:
        try:
                outcome,pending=evaluate_lock(cursor,tracker.shift,mode)
        except Exception:
            return None
    print('MQTT_LOCK_HOME_ON_AWAY_OFF')
'''


class Cursor:
    value = 712
    def __init__(self):
        self.saved = []
    def save(self, value):
        self.saved.append(value)
        self.value = value


class Tests(unittest.TestCase):
    def setUp(self):
        self.new = patch(SOURCE)
        self.assertEqual(patch.__name__, "patch")

    def runtime(self):
        g = {"Cursor": Cursor, "read_snapshot": lambda: object(),
             "read_home": lambda: object(), "docker_mqtt_settings": lambda: {"topic":"cars/1/locked"}}
        g["send_once_lock"] = Mock(return_value=("ACK_UNVERIFIED","ack"))
        exec(compile(self.new, "<test-lock-motor>", "exec"), g)
        return g

    def park(self, tracker, start=1000):
        tracker.observe("locked", "false", False, start)
        tracker.observe("shift_state", "D", False, start+1)
        tracker.observe("shift_state", "P", False, start+2)
        result = tracker.observe("locked","true",False,start+3)
        self.assertEqual(result,"PARK_LOCK")
        self.assertEqual(tracker.lock_due,start+63)
        return start+3

    def test_60_second_delay_without_changed_deadline(self):
        ns = self.runtime()
        self.assertEqual(ns["INITIAL_DELAY_SECONDS"], 60)
        self.assertEqual(ns["LOCK_EVENT_WINDOW_SECONDS"], 120)
        self.assertIn("sentry_mode", ns["FIELDS"])

    def test_retained_cannot_skip(self):
        tracker = self.runtime()["LockTracker"]()
        lock = self.park(tracker)
        tracker.observe("sentry_mode","true",True,lock+1)
        self.assertFalse(tracker.sentry_live_on(lock+2))

    def test_fresh_sentry_on_skip_and_expiry(self):
        tracker = self.runtime()["LockTracker"]()
        lock = self.park(tracker)
        tracker.observe("sentry_mode","true",False,lock+5)
        self.assertTrue(tracker.sentry_live_on(lock+60))
        self.assertFalse(tracker.sentry_live_on(lock+66))

    def test_false_or_unknown_never_skips(self):
        tracker = self.runtime()["LockTracker"]()
        lock = self.park(tracker)
        tracker.observe("sentry_mode","true",False,lock+5)
        tracker.observe("sentry_mode","false",False,lock+6)
        self.assertFalse(tracker.sentry_live_on(lock+7))
        tracker.observe("sentry_mode","unknown",False,lock+8)
        self.assertFalse(tracker.sentry_live_on(lock+9))

    def test_unlocked_or_reconnected_cannot_skip(self):
        tracker = self.runtime()["LockTracker"]()
        lock = self.park(tracker)
        tracker.observe("sentry_mode","true",False,lock+5)
        tracker.observe("locked","false",False,lock+6)
        self.assertFalse(tracker.sentry_live_on(lock+7))
        tracker.reset()
        self.assertFalse(tracker.sentry_live_on(lock+8))

    def test_away_sentry_on_avoids_paid_command(self):
        ns = self.runtime()
        ns["decide"] = Mock(return_value=SimpleNamespace(
            kind="READY",place="Away",target="off",drive_id=713))
        cursor = Cursor()
        result, pending = ns["evaluate_lock"](cursor,"P","actuate",sentry_on=True)
        self.assertFalse(pending)
        self.assertEqual(result["durum"],"ATLANDI_SENTR")
        self.assertEqual(cursor.saved,[713])
        ns["send_once_lock"].assert_not_called()

    def test_home_still_sends_on_with_sentry(self):
        ns = self.runtime()
        ns["decide"] = Mock(return_value=SimpleNamespace(
            kind="READY",place="Home",target="on",drive_id=713))
        cursor = Cursor()
        result,_ = ns["evaluate_lock"](cursor,"P","actuate",sentry_on=True)
        self.assertEqual(result["durum"],"ACK_UNVERIFIED")
        ns["send_once_lock"].assert_called_once()
        self.assertEqual(ns["send_once_lock"].call_args.args[1],"on")

    def test_away_sentry_unknown_keeps_original_command(self):
        ns = self.runtime()
        ns["decide"] = Mock(return_value=SimpleNamespace(
            kind="READY",place="Away",target="off",drive_id=714))
        cursor = Cursor()
        result,_ = ns["evaluate_lock"](cursor,"P","actuate",sentry_on=False)
        self.assertEqual(result["durum"],"ACK_UNVERIFIED")
        ns["send_once_lock"].assert_called_once()

    def test_observe_mode_has_no_command(self):
        ns = self.runtime()
        ns["decide"] = Mock(return_value=SimpleNamespace(
            kind="READY",place="Away",target="off",drive_id=715))
        result,_ = ns["evaluate_lock"](Cursor(),"P","observe",sentry_on=True)
        self.assertEqual(result["durum"],"KURU_TEST")
        ns["send_once_lock"].assert_not_called()

    def test_unknown_source_fails_before_any_changes(self):
        with self.assertRaises(PatchRejected):
            patch(SOURCE.replace("LOCK_EVENT_WINDOW_SECONDS=120",
                                 "LOCK_EVENT_WINDOW_SECONDS=121"))

    def test_second_patch_fails_closed(self):
        with self.assertRaises(PatchRejected):
            patch(self.new)


if __name__ == "__main__":
    unittest.main()
