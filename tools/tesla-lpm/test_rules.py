import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from rules import Snapshot, evaluate, billing_month_utc

NOW = datetime(2026, 11, 30, 13, tzinfo=timezone.utc)


def data(**changes):
    x = Snapshot(state='online', shift_state='P', speed=0, geofence='Home',
        battery_level=80, sentry_mode=False, is_climate_on=False,
        is_preconditioning=False, is_user_present=False,
        climate_keeper_mode='off', doors_open=False,
        last_live_at=NOW - timedelta(seconds=12),
        stable_since=NOW - timedelta(seconds=300))
    return replace(x, **changes)


def target(s, *, now=NOW, spent=Decimal('0.00'), last=None):
    return evaluate(s, now=now, home_geofence='Home', reserved_usd=spent, last_command=last).target

class PolicyTest(unittest.TestCase):
    def test_home_any_battery(self):
        for pct in (0, 24, 25, 99, 100):
            self.assertEqual(target(data(battery_level=pct)), 'on')
    def test_away_threshold(self):
        for pct, expected in ((0, 'on'), (24, 'on'), (25, 'off'), (100, 'off')):
            self.assertEqual(target(data(geofence='Work', battery_level=pct)), expected)
    def test_vehicle_states(self):
        for state in ('asleep','driving','offline','unknown',None):
            self.assertIsNone(target(data(state=state)))
    def test_gear_speed(self):
        self.assertIsNone(target(data(shift_state='D')))
        self.assertIsNone(target(data(speed=10)))
    def test_unknown_occupancy(self):
        self.assertIsNone(target(data(is_user_present=None)))
        self.assertIsNone(target(data(doors_open=True)))
    def test_climate_and_sentry_block_on(self):
        for name,value in (('is_climate_on',True),('sentry_mode',True),
                            ('is_preconditioning',None),('climate_keeper_mode','camp')):
            self.assertIsNone(target(data(**{name:value})))
    def test_climate_does_not_block_off(self):
        self.assertEqual(target(data(geofence='Work', is_climate_on=True)),'off')
    def test_stale_and_settling(self):
        self.assertIsNone(target(data(last_live_at=NOW-timedelta(hours=1))))
        self.assertIsNone(target(data(stable_since=NOW-timedelta(seconds=90))))
    def test_budget_hard_edge(self):
        self.assertEqual(target(data(),spent=Decimal('9.40')),'on')
        self.assertIsNone(target(data(),spent=Decimal('9.41')))
        self.assertIsNone(target(data(),spent=Decimal('9.50')))
    def test_summer(self):
        summer=NOW.replace(month=7)
        s=replace(data(), last_live_at=summer, stable_since=summer-timedelta(minutes=5))
        self.assertIsNone(target(s,now=summer))
    def test_empty_geofence_fails_closed(self):
        # When TeslaMate has no home geofence, an empty MQTT topic is NOT proof of being away.
        self.assertIsNone(target(data(geofence="")))
        self.assertIsNone(target(data(geofence="   ")))
    def test_idempotency(self):
        self.assertIsNone(target(data(),last='on'))
    def test_month_utc(self):
        self.assertEqual(billing_month_utc(datetime(2026,12,1,0,1,tzinfo=timezone.utc)),'2026-12')

if __name__=='__main__':
    unittest.main()
