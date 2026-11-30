import unittest
from datetime import datetime, timezone
from location import Home
from db_probe import summarize, timestamp_age_minutes

NOW = datetime(2026,11,30,15,0,tzinfo=timezone.utc)
HOME = Home(40.0,30.0,200)

class DatabaseProbeTests(unittest.TestCase):
    def test_recent(self):
        self.assertEqual(timestamp_age_minutes('2026-11-30T14:59:00Z', now=NOW),1)
    def test_future_rejected(self):
        self.assertIsNone(timestamp_age_minutes('2026-11-30T15:01:00Z',now=NOW))
    def test_naive_rejected(self):
        self.assertIsNone(timestamp_age_minutes('2026-11-30T14:59:00',now=NOW))
    def test_absent(self):
        self.assertIsNone(timestamp_age_minutes(None,now=NOW))
    def test_safe_output(self):
        data={'state':'offline','state_since':'2026-11-30T14:00:00Z',
              'position_since':'2026-11-30T14:59:00Z','latitude':40.0,
              'longitude':30.0,'battery_level':83,'speed':0,'is_climate_on':False}
        r=summarize(data,now=NOW,home=HOME)
        self.assertEqual(r['konum_sinifi'],'Home')
        self.assertEqual(r['son_konum_olcumu_dakika'],1)
        self.assertNotIn('40.0',str(r))
        self.assertNotIn('30.0',str(r))
        self.assertEqual(r['lpm_komutlari'],'KAPALI')
    def test_old_position_rejected(self):
        r=summarize({'state':'offline','position_since':'2026-11-29T00:00:00Z',
          'latitude':40.0,'longitude':30.0},now=NOW,home=HOME)
        self.assertFalse(r['son_konum_guvenilir'])
    def test_unknown_location(self):
        r=summarize({'state':'online','latitude':None,'longitude':30},
                    now=NOW,home=HOME)
        self.assertEqual(r['konum_sinifi'],'belirsiz')
    def test_bad_battery(self):
        r=summarize({'battery_level':'unknown'},now=NOW,home=HOME)
        self.assertEqual(r['batarya_son_olcum'],'bilinmiyor')

if __name__=='__main__':
    unittest.main()
