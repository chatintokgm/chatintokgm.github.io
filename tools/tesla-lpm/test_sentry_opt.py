"""Offline one-way Sentry proof tests. No MQTT, no Tesla API calls."""
import unittest
from datetime import datetime, timezone, timedelta
from event_controller import sentry_proves_lpm_off
from live_guard import LiveDecision

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)


def packet(on=True, age=5):
    return {"response": {"vehicle_state": {
        "sentry_mode": on,
        "timestamp": int((NOW - timedelta(seconds=age)).timestamp() * 1000),
    }}}


class SentryProofTests(unittest.TestCase):
    def check(self, place="Away", target="off", body=None, now=NOW):
        return sentry_proves_lpm_off(place=place,
                                      decision=LiveDecision(target, "safe"),
                                      payload=packet() if body is None else body,
                                      now=now)

    def test_fresh_sentry_on_away_off_skips(self):
        self.assertTrue(self.check())
        self.assertTrue(self.check(body=packet(age=60)))

    def test_home_does_not_skip(self):
        self.assertFalse(self.check(place="Home"))

    def test_away_low_battery_on_does_not_skip(self):
        self.assertFalse(self.check(target="on"))

    def test_no_valid_live_decision_does_not_skip(self):
        self.assertFalse(self.check(target=None))

    def test_sentry_off_or_unknown_does_not_skip(self):
        for value in (False, None, "true", 1, 0):
            with self.subTest(value=value):
                self.assertFalse(self.check(body=packet(on=value)))

    def test_stale_sentry_does_not_skip(self):
        for age in (61, 120, 180, 3600):
            with self.subTest(age=age):
                self.assertFalse(self.check(body=packet(age=age)))

    def test_future_sentry_timestamp_does_not_skip(self):
        self.assertFalse(self.check(body=packet(age=-1)))

    def test_missing_timestamp_does_not_skip(self):
        p=packet()
        del p["response"]["vehicle_state"]["timestamp"]
        self.assertFalse(self.check(body=p))

    def test_incorrect_types_do_not_skip(self):
        for body in ({}, {"response":{}}, {"response":{"vehicle_state":None}},
                     {"response":{"vehicle_state":{"sentry_mode":True,"timestamp":True}}}):
            with self.subTest(body=body):
                self.assertFalse(self.check(body=body))

    def test_naive_time_does_not_skip(self):
        self.assertFalse(self.check(now=NOW.replace(tzinfo=None)))


if __name__ == "__main__":
    unittest.main()
