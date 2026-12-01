"""Offline safety tests for passive MQTT park watcher; no network or Tesla commands."""
import unittest
from unittest.mock import patch
from datetime import datetime, timezone

from park_watcher import TransitionTracker, dry_plan


class TrackerTests(unittest.TestCase):
    def test_retained_park_is_not_an_event(self):
        x = TransitionTracker()
        x.observe('online', retained=True, now_mono=100)
        self.assertFalse(x.due(400))

    def test_fresh_park_triggers_once_after_150_seconds(self):
        x = TransitionTracker()
        x.observe('driving', retained=False, now_mono=90)
        x.observe('online', retained=False, now_mono=100)
        self.assertFalse(x.due(249.9))
        self.assertTrue(x.due(250))
        self.assertFalse(x.due(300))

    def test_fresh_park_without_prior_drive_is_still_db_checked(self):
        x = TransitionTracker()
        x.observe('charging', retained=False, now_mono=10)
        self.assertTrue(x.due(160))

    def test_drive_cancels_pending(self):
        x = TransitionTracker()
        x.observe('online', retained=False, now_mono=10)
        x.observe('driving', retained=False, now_mono=50)
        self.assertFalse(x.due(200))

    def test_offline_cancels_pending(self):
        x = TransitionTracker()
        x.observe('online', retained=False, now_mono=10)
        x.observe('offline', retained=False, now_mono=50)
        self.assertFalse(x.due(200))

    def test_reconnect_resets_pending(self):
        x = TransitionTracker()
        x.observe('online', retained=False, now_mono=10)
        x.reset()
        self.assertFalse(x.due(1000))

    def test_repeated_park_state_does_not_reset_timer(self):
        x = TransitionTracker()
        x.observe('online', retained=False, now_mono=10)
        x.observe('online', retained=False, now_mono=100)
        x.observe('charging', retained=False, now_mono=120)
        self.assertTrue(x.due(160))

    def test_unknown_payload_cannot_trigger(self):
        x = TransitionTracker()
        x.observe(None, retained=False, now_mono=1)
        self.assertFalse(x.due(999))

    def test_cancel_after_completed(self):
        x = TransitionTracker()
        x.observe('online', retained=False, now_mono=10)
        self.assertTrue(x.due(160))
        x.observe('driving', retained=False, now_mono=200)
        x.observe('online', retained=False, now_mono=220)
        self.assertTrue(x.due(370))


class PlanTests(unittest.TestCase):
    @patch('park_watcher.plan_park')
    @patch('park_watcher.read_evidence')
    @patch('park_watcher.read_park')
    @patch('park_watcher.read_home')
    def test_away_25_percent_switches_off(self, home, park, pos, planner):
        planner.return_value.event_id = 'teslamate-car-1-drive-661'
        planner.return_value.place = 'Away'
        planner.return_value.reason = 'safe only to plan'
        pos.return_value.battery_level = 25
        pos.return_value.is_climate_on = False
        result = dry_plan(1, now=datetime.now(timezone.utc))
        self.assertEqual(result['durum'], 'KURU_TEST')
        self.assertEqual(result['hedef_adayi'], 'off')
        self.assertFalse(result['lpm_komutu_gonderildi'])

    @patch('park_watcher.plan_park')
    @patch('park_watcher.read_evidence')
    @patch('park_watcher.read_park')
    @patch('park_watcher.read_home')
    def test_away_24_percent_switches_on(self, home, park, pos, planner):
        planner.return_value.event_id = 'teslamate-car-1-drive-661'
        planner.return_value.place = 'Away'
        planner.return_value.reason = 'safe only to plan'
        pos.return_value.battery_level = 24
        pos.return_value.is_climate_on = False
        result = dry_plan(1, now=datetime.now(timezone.utc))
        self.assertEqual(result['hedef_adayi'], 'on')

    @patch('park_watcher.plan_park')
    @patch('park_watcher.read_evidence')
    @patch('park_watcher.read_park')
    @patch('park_watcher.read_home')
    def test_on_rejected_when_climate_on(self, home, park, pos, planner):
        planner.return_value.event_id = 'teslamate-car-1-drive-661'
        planner.return_value.place = 'Home'
        planner.return_value.reason = 'safe only to plan'
        pos.return_value.battery_level = 83
        pos.return_value.is_climate_on = True
        result = dry_plan(1, now=datetime.now(timezone.utc))
        self.assertEqual(result['durum'], 'BEKLE')

    @patch('park_watcher.plan_park')
    @patch('park_watcher.read_evidence')
    @patch('park_watcher.read_park')
    @patch('park_watcher.read_home')
    def test_no_battery_never_generates_target(self, home, park, pos, planner):
        planner.return_value.event_id = 'teslamate-car-1-drive-661'
        planner.return_value.place = 'Away'
        planner.return_value.reason = 'safe only to plan'
        pos.return_value.battery_level = None
        result = dry_plan(1, now=datetime.now(timezone.utc))
        self.assertEqual(result['durum'], 'BEKLE')

    @patch('park_watcher.plan_park')
    @patch('park_watcher.read_evidence')
    @patch('park_watcher.read_park')
    @patch('park_watcher.read_home')
    def test_valid_plan_is_still_only_dry_run(self, home, park, pos, planner):
        planner.return_value.event_id = 'teslamate-car-1-drive-660'
        planner.return_value.place = 'Home'
        planner.return_value.reason = 'safe only to plan'
        pos.return_value.battery_level = 83
        pos.return_value.is_climate_on = False
        result = dry_plan(1, now=datetime.now(timezone.utc))
        self.assertEqual(result['durum'], 'KURU_TEST')
        self.assertFalse(result['lpm_komutu_gonderildi'])
        self.assertEqual(result['konum'], 'Home')
        home.assert_called_once_with()
        park.assert_called_once_with(1)
        pos.assert_called_once_with(1)

    @patch('park_watcher.plan_park')
    @patch('park_watcher.read_evidence')
    @patch('park_watcher.read_park')
    @patch('park_watcher.read_home')
    def test_rejected_plan_never_sends(self, home, park, pos, planner):
        planner.return_value.event_id = None
        planner.return_value.reason = 'old drive'
        result = dry_plan(1, now=datetime.now(timezone.utc))
        self.assertEqual(result['durum'], 'BEKLE')
        self.assertFalse(result['lpm_komutu_gonderildi'])
        self.assertNotIn('olay', result)


if __name__ == '__main__':
    unittest.main()
