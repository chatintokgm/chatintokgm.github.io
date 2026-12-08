"""Offline battery policy regression against a representative original planner."""
from datetime import datetime, timezone
import json
import unittest

from location import Home
from patch_lock_battery import patch, PatchRejected

SOURCE = '''\
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from location import Home,distance_m
import json
import math

MAX_DRIVE_AGE_S = 1800
MAX_POSITION_AGE_S = 420
MAX_POSITION_BEFORE_END_S = 150
LPM_HOME_RADIUS_M = 150.0

SQL = """SELECT row_to_json(t) FROM (
 SELECT d.id AS drive_id,
        st.state AS vehicle_state
 FROM drives d
 LEFT JOIN LATERAL (
    SELECT state FROM states WHERE car_id=1 ORDER BY start_date DESC LIMIT 1
 ) st ON true
) AS t;"""

@dataclass(frozen=True)
class Snapshot:
    drive_id: int
    drive_age_s: float
    active_drive: bool
    latitude: float
    longitude: float
    position_age_s: float
    vehicle_state: str

@dataclass(frozen=True)
class Decision:
    kind: str
    place: str | None
    target: str | None
    reason: str
    drive_id: int | None = None

def parse_snapshot(text: str) -> Snapshot | None:
    raw = text.strip()
    if not raw:
        return None
    obj = json.loads(raw)
    if not isinstance(obj,dict):
        raise ValueError('Invalid TeslaMate data')
    try:
        d=obj['drive_id']; age=obj['drive_age_s']; active=obj['active_drive']
        lat=obj['latitude']; lon=obj['longitude']; pos_age=obj['position_age_s']
        state=obj['vehicle_state']
        if type(d) is not int or not 0 < d < 2**31 or type(active) is not bool:
            raise ValueError('Invalid drive identity')
        if type(age) not in (int,float) or not math.isfinite(age):
            raise ValueError('Invalid drive age')
        if type(lat) not in (int,float) or type(lon) not in (int,float):
            raise ValueError('Missing location')
        if type(pos_age) not in (int,float) or not math.isfinite(pos_age):
            raise ValueError('Invalid location age')
        if not math.isfinite(lat) or not math.isfinite(lon):
            raise ValueError('Invalid coordinates')
        if not isinstance(state,str):
            raise ValueError('Missing vehicle state')
        return Snapshot(d,float(age),active,float(lat),float(lon),float(pos_age),state)
    except (KeyError,TypeError,ValueError) as e:
        raise ValueError('TeslaMate park snapshot incomplete') from e

def read_snapshot():
    return None

def decide(snapshot: Snapshot | None, home: Home, now: datetime,
           last_drive_id: int | None, *, gear: str | None, locked: bool) -> Decision:
    if now.tzinfo is None:
        return Decision('BLOCKED',None,None,'Timezone missing')
    if now.astimezone(ZoneInfo('Europe/Istanbul')).month in (7,8):
        return Decision('BLOCKED',None,None,'Temmuz-Agustos otomasyon kapali')
    if not locked:
        return Decision('BLOCKED',None,None,'Kilitleme olayi yok')
    if gear in ('D','R','N'):
        return Decision('BLOCKED',None,None,'Arac P konumunda degil')
    if snapshot is None:
        return Decision('PENDING',None,None,'Tamamlanan surus bekleniyor')
    if last_drive_id is not None and snapshot.drive_id <= last_drive_id:
        return Decision('BLOCKED',None,None,'Surus daha once islendi',snapshot.drive_id)
    if snapshot.active_drive:
        return Decision('PENDING',None,None,'Aktif surus sonlanmadi',snapshot.drive_id)
    if snapshot.vehicle_state not in ('online','charging'):
        return Decision('BLOCKED',None,None,'Arac canli degil; uyandirma yok',snapshot.drive_id)
    if not (0 <= snapshot.drive_age_s <= MAX_DRIVE_AGE_S):
        return Decision('BLOCKED',None,None,'Park kaydi eski veya gecersiz',snapshot.drive_id)
    if not (0 <= snapshot.position_age_s <= MAX_POSITION_AGE_S):
        return Decision('PENDING',None,None,'Guncel TeslaMate GPS bekleniyor',snapshot.drive_id)
    if snapshot.position_age_s > snapshot.drive_age_s + MAX_POSITION_BEFORE_END_S:
        return Decision('PENDING',None,None,'Bu park ile iliskili GPS yok',snapshot.drive_id)
    if not (-90 <= snapshot.latitude <= 90 and -180 <= snapshot.longitude <= 180):
        return Decision('BLOCKED',None,None,'GPS koordinatlari gecersiz',snapshot.drive_id)
    meters=distance_m(home.latitude,home.longitude,snapshot.latitude,snapshot.longitude)
    if not math.isfinite(meters):
        return Decision('BLOCKED',None,None,'GPS mesafesi gecersiz',snapshot.drive_id)
    place='Home' if meters <= LPM_HOME_RADIUS_M else 'Away'
    return Decision('READY',place,'on' if place=='Home' else 'off',
                    'Kilitleme ve TeslaMate park konumu dogrulandi',snapshot.drive_id)
'''


def context():
    ns = {}
    exec(compile(patch(SOURCE),"<battery-policy-test>","exec"),ns)
    return ns


class BatteryPolicyTests(unittest.TestCase):
    def setUp(self):
        self.ns=context()
        self.now=datetime(2026,12,8,12,0,tzinfo=timezone.utc)
        self.home=Home(39,33,300)

    def decision(self,lat=39.005,battery=26,battery_age=15,**kw):
        s=self.ns["Snapshot"](
            drive_id=900,drive_age_s=120,active_drive=False,
            latitude=lat,longitude=33.001,position_age_s=30,
            vehicle_state="online",battery_level=battery,
            battery_age_s=battery_age,**kw)
        return self.ns["decide"](s,self.home,self.now,899,
                                 gear="P",locked=True)

    def test_away_battery_24_on(self):
        d=self.decision(battery=24)
        self.assertEqual((d.kind,d.target,d.place),("READY","on","Away"))

    def test_away_battery_25_off(self):
        d=self.decision(battery=25)
        self.assertEqual((d.kind,d.target,d.place),("READY","off","Away"))

    def test_home_on_ignores_battery(self):
        d=self.decision(lat=39.00001,battery=None,battery_age=None)
        self.assertEqual((d.kind,d.target,d.place),("READY","on","Home"))

    def test_away_missing_battery_is_pending(self):
        for battery,age in ((None,None),(26,None),(26,450),(26,-1)):
            with self.subTest(battery=battery,age=age):
                self.assertEqual(self.decision(
                    battery=battery,battery_age=age).kind, "PENDING")

    def test_original_safety_gates_still_active(self):
        ns=self.ns
        s=ns["Snapshot"](901,120,True,39.005,33.001,20,"online",30,20)
        decision=ns["decide"](s,self.home,self.now,899,
                              gear="P",locked=True)
        self.assertEqual(decision.kind,"PENDING")
        s=ns["Snapshot"](901,120,False,39.005,33.001,20,"online",30,20)
        decision=ns["decide"](s,self.home,self.now,899,
                              gear="D",locked=True)
        self.assertEqual(decision.kind,"BLOCKED")
        decision=ns["decide"](s,self.home,self.now,899,
                              gear="P",locked=False)
        self.assertEqual(decision.kind,"BLOCKED")

    def test_summer_guard(self):
        self.now=datetime(2026,7,8,12,tzinfo=timezone.utc)
        self.assertEqual(self.decision().kind,"BLOCKED")

    def test_parse_battery_values(self):
        orig=dict(drive_id=800,drive_age_s=1,active_drive=False,
                  latitude=39.005,longitude=33.001,
                  position_age_s=1,vehicle_state="online",
                  battery_level=24,battery_age_s=8)
        self.assertEqual(self.ns["parse_snapshot"](
            json.dumps(orig)).battery_level,24)
        orig["battery_level"] = None
        self.assertIsNone(self.ns["parse_snapshot"](
            json.dumps(orig)).battery_level)

    def test_invalid_battery_rejected(self):
        orig=dict(drive_id=800,drive_age_s=1,active_drive=False,
                  latitude=39.005,longitude=33.001,
                  position_age_s=1,vehicle_state="online",
                  battery_level=25,battery_age_s=8)
        for value in ("25",25.5,True,-1,101):
            with self.subTest(value=value):
                orig["battery_level"] = value
                with self.assertRaises(ValueError):
                    self.ns["parse_snapshot"](json.dumps(orig))

    def test_patcher_is_idempotent_fail_closed(self):
        with self.assertRaises(PatchRejected):
            patch(patch(SOURCE))

    def test_unknown_source_rejected(self):
        with self.assertRaises(PatchRejected):
            patch(SOURCE.replace("MAX_POSITION_AGE_S = 420",
                                 "MAX_POSITION_AGE_S = 500"))


if __name__=="__main__":
    unittest.main()
