import dataclasses
from datetime import datetime, timezone
import json
import unittest
from hybrid_safety import Evidence, HybridError, candidate, parse
from location import Home

NOW = datetime(2026, 11, 30, 15, tzinfo=timezone.utc)
HOME = Home(39.9,32.8,200)
BASE = Evidence('online', 300., 12., 39.9, 32.8, 0., 83, False, None, False)

class TestHybrid(unittest.TestCase):
    def result(self, **kw):
        return candidate(dataclasses.replace(BASE, **kw), HOME, now=NOW)
    def test_home_candidate_only(self):
        x=self.result()
        self.assertEqual(x['hedef_adayi'], 'on')
        self.assertEqual(x['tesla_komutu'], 'GONDERILMEDI')
    def test_away_above_25(self):
        self.assertEqual(self.result(latitude=40., battery_level=25)['hedef_adayi'],'off')
    def test_away_under_25(self):
        self.assertEqual(self.result(latitude=40., battery_level=24)['hedef_adayi'],'on')
    def test_state_offline_blocks(self):
        self.assertEqual(self.result(state='offline')['hedef_adayi'],'YOK')
    def test_driving_blocks(self):
        self.assertEqual(self.result(active_drive=True)['hedef_adayi'],'YOK')
    def test_position_from_drive_blocks(self):
        self.assertEqual(self.result(drive_id=100)['hedef_adayi'],'YOK')
    def test_unknown_speed_blocks(self):
        self.assertEqual(self.result(speed=None)['hedef_adayi'],'YOK')
    def test_fast_speed_blocks(self):
        self.assertEqual(self.result(speed=4.)['hedef_adayi'],'YOK')
    def test_stale_position_blocks(self):
        self.assertEqual(self.result(position_age_s=181)['hedef_adayi'],'YOK')
    def test_recent_state_stability_blocks(self):
        self.assertEqual(self.result(state_age_s=30)['hedef_adayi'],'YOK')
    def test_climate_blocks_on(self):
        self.assertEqual(self.result(is_climate_on=True)['hedef_adayi'],'YOK')
        self.assertEqual(self.result(is_climate_on=None)['hedef_adayi'],'YOK')
    def test_summer_blocks(self):
        now=NOW.replace(month=7)
        self.assertEqual(candidate(BASE, HOME, now=now)['hedef_adayi'],'YOK')
    def test_invalid_gps(self):
        self.assertEqual(self.result(latitude=99)['hedef_adayi'],'YOK')
    def test_no_private_coordinates(self):
        s=str(self.result())
        self.assertNotIn('39.9',s)
        self.assertNotIn('32.8',s)
    def test_parse_bool_and_age(self):
        obj=dataclasses.asdict(BASE)
        self.assertEqual(parse(json.dumps(obj)), BASE)
    def test_parse_rejects_invalid(self):
        with self.assertRaises(HybridError): parse('garbage')
    def test_parse_rejects_wrong_type(self):
        with self.assertRaises(HybridError): parse('[]')
    def test_bool_fails_closed(self):
        obj=dataclasses.asdict(BASE)
        obj['is_climate_on']='false'
        self.assertIsNone(parse(json.dumps(obj)).is_climate_on)
    def test_invalid_drive_id_fails_closed(self):
        obj=dataclasses.asdict(BASE)
        obj['drive_id']=-100
        self.assertEqual(parse(json.dumps(obj)).drive_id,-1)
    def test_battery_invalid_fails_closed(self):
        obj=dataclasses.asdict(BASE)
        obj['battery_level']=101
        self.assertIsNone(parse(json.dumps(obj)).battery_level)

if __name__ == '__main__': unittest.main()
