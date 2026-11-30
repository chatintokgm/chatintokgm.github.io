import unittest
from datetime import datetime, timezone
from dry_run import REQUIRED, Simulator
from location import Home
from mqtt_probe import Collector

NOW = datetime(2026, 11, 30, 13, tzinfo=timezone.utc)
MONO = 1000.0

class DryRunTests(unittest.TestCase):
    def setUp(self):
        self.collector = Collector(Home(39.9, 32.8, 200), 1)
        self.sim = Simulator(self.collector)
        self.values = dict(state='online',shift_state='P',speed='0',
                           location='{"latitude":39.9,"longitude":32.8}',
                           battery_level='70',sentry_mode='false',
                           is_climate_on='false',is_preconditioning='false',
                           is_user_present='false',doors_open='false',
                           climate_keeper_mode='off')
    def seed(self, retained=False, when=MONO):
        for name,value in self.values.items():
            self.collector.consume(self.collector.prefix + name, value.encode(),
                                   retained=retained, now_mono=when)
    def decide(self, t=MONO):
        return self.sim.decide(now_mono=t, now=NOW)
    def test_required_match_topics(self):
        from mqtt_probe import TOPICS
        self.assertFalse(set(REQUIRED) - TOPICS)
    def test_empty(self):
        self.assertIsNone(self.decide().target)
    def test_retained_never_acts(self):
        self.seed(retained=True)
        self.assertIsNone(self.decide().target)
    def test_stale_never_acts(self):
        self.seed(when=1)
        self.assertIsNone(self.decide().target)
    def test_park_grace_period(self):
        self.seed()
        self.assertIsNone(self.decide().target)
        self.assertEqual(self.decide(MONO + 120).target, 'on')
    def test_motion_blocks(self):
        self.values['speed']='20'
        self.seed()
        self.assertIsNone(self.decide(MONO+150).target)
    def test_climate_blocks(self):
        self.values['is_climate_on']='true'
        self.seed()
        self.assertIsNone(self.decide(MONO+150).target)
    def test_summer_disabled(self):
        self.seed()
        self.decide()
        summer = NOW.replace(month=7)
        self.assertIsNone(self.sim.decide(now_mono=MONO+120, now=summer).target)
    def test_location_does_not_leak(self):
        self.seed()
        self.assertNotIn('39.9', str(self.decide()))

if __name__=='__main__':
    unittest.main()
