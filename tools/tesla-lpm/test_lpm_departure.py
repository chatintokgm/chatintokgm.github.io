"""Offline regression: never contacts Tesla, MQTT broker, or live database."""
from datetime import datetime, timezone
import json
from types import SimpleNamespace
from unittest.mock import Mock, patch
import unittest

from location import Home
from lpm_departure import (
    DepartureProof, DepartureTracker, TOPICS, SQL,
    parse_proof, read_proof, parse_mqtt_location, qualified_departure,
    check_departure,
)

HOME = Home(39.0, 33.0, 150)
NOW = datetime(2026, 12, 8, 14, 0, tzinfo=timezone.utc)
PLACE = (39.004, 33.001)


def proof(**kw):
    value = dict(
        drive_id=800, drive_age_s=100, start_lat=39.00001,
        start_lon=33.00001, current_lat=39.004, current_lon=33.001,
        position_age_s=12,
    )
    value.update(kw)
    return DepartureProof(**value)


class DepartureProofTests(unittest.TestCase):
    def test_sql_proves_current_drive_without_paid_fleet(self):
        self.assertIn("d.end_date IS NULL", SQL)
        self.assertIn("ORDER BY date ASC LIMIT 1", SQL)
        self.assertIn("ORDER BY date DESC LIMIT 1", SQL)
        self.assertIn("drive_id = d.id", SQL)
        self.assertNotIn("battery_level", SQL)
        self.assertNotIn("vehicle_data", SQL)
        self.assertEqual(TOPICS, ("state", "shift_state", "location"))

    def test_valid_json(self):
        p = proof()
        payload = json.dumps(p.__dict__)
        self.assertEqual(parse_proof(payload), p)
        self.assertIsNone(parse_proof("null"))
        self.assertIsNone(parse_proof(""))

    def test_battery_is_not_required(self):
        data = dict(proof().__dict__)
        data["battery_level"] = None
        data["battery_age_s"] = None
        self.assertEqual(parse_proof(json.dumps(data)), proof())

    def test_missing_fields_or_bad_types_fail_closed(self):
        for patch_data in (
            {"start_lat":None}, {"position_age_s":"3"},
            {"current_lon":float("nan")}, {"drive_id":-1},
        ):
            with self.subTest(patch_data=patch_data):
                data = dict(proof().__dict__, **patch_data)
                with self.assertRaises(ValueError):
                    parse_proof(json.dumps(data))

    def test_local_sql_read_is_only_read(self):
        cmd = Mock(return_value=SimpleNamespace(returncode=0,
                   stdout=json.dumps(proof().__dict__)))
        with patch("lpm_departure.subprocess.run", cmd):
            value = read_proof()
        self.assertEqual(value.drive_id, 800)
        argv = cmd.call_args.args[0]
        self.assertEqual(argv[0:3], ["docker", "exec", "teslamate-database-1"])
        self.assertEqual(argv[-2], "-c")
        self.assertIn("SELECT row_to_json", argv[-1])

    def test_fresh_home_start_and_away_transition(self):
        self.assertTrue(qualified_departure(proof(), HOME, PLACE, NOW))

    def test_low_battery_does_not_prevent_departure_off(self):
        # Departures are all OFF independent of the battery, unlike parking.
        sender = Mock(return_value=("ACK_UNVERIFIED", "ack"))
        t = DepartureTracker()
        self.assertTrue(qualified_departure(proof(), HOME, PLACE, NOW))
        result = check_departure(
            t, HOME, PLACE, mode="actuate", now=NOW,
            proof_reader=lambda:proof(), command_sender=sender)
        self.assertEqual(result["hedef"], "off")
        sender.assert_called_once()

    def test_no_home_start_fails(self):
        self.assertFalse(qualified_departure(
            proof(start_lat=39.007), HOME, PLACE, NOW))

    def test_boundary_and_gps_disagreement_fail(self):
        self.assertFalse(qualified_departure(
            proof(current_lat=39.0002), HOME, PLACE, NOW))
        self.assertFalse(qualified_departure(proof(), HOME, (39.0001,33), NOW))
        self.assertFalse(qualified_departure(proof(), HOME, (39.12,33), NOW))

    def test_stale_or_future_sample_fails(self):
        for modifications in (
            {"position_age_s":76}, {"position_age_s":-1},
            {"drive_age_s":901}, {"drive_age_s":-1},
        ):
            with self.subTest(modifications=modifications):
                self.assertFalse(qualified_departure(
                    proof(**modifications), HOME, PLACE, NOW))

    def test_summer_and_naive_clock_fails(self):
        self.assertFalse(qualified_departure(
            proof(), HOME, PLACE, datetime(2026,7,14,tzinfo=timezone.utc)))
        self.assertFalse(qualified_departure(
            proof(), HOME, PLACE, datetime(2026,12,8)))

    def test_payload_location_validation(self):
        self.assertEqual(parse_mqtt_location(
            '{"latitude":39.004,"longitude":33.001}'), PLACE)
        for val in (
            "", "null", "{}", "hello", '{"latitude":"39.004","longitude":33}',
            '{"latitude":100,"longitude":33}', '{"latitude":true,"longitude":33}',
        ):
            with self.subTest(val=val):
                self.assertIsNone(parse_mqtt_location(val))


class DepartureTrackerTests(unittest.TestCase):
    def test_retained_never_arms(self):
        t = DepartureTracker()
        self.assertIsNone(t.observe("state","driving",retained=True,monotonic_now=0))
        self.assertIsNone(t.observe("location",
            '{"latitude":39.004,"longitude":33.001}',retained=False,monotonic_now=3))
        self.assertFalse(t.driving)

    def test_driving_arms_fresh_location(self):
        t = DepartureTracker()
        t.observe("shift_state","D",retained=False,monotonic_now=20)
        self.assertEqual(t.observe("location",
            '{"latitude":39.004,"longitude":33.001}',
            retained=False,monotonic_now=28), PLACE)
        self.assertIsNone(t.observe("location",
            '{"latitude":39.004,"longitude":33.001}',
            retained=True,monotonic_now=29))
        self.assertIsNone(t.observe("location",
            '{"latitude":39.004,"longitude":33.001}',
            retained=False,monotonic_now=921))

    def test_park_clears_departure(self):
        t = DepartureTracker()
        t.observe("state","driving",retained=False,monotonic_now=20)
        t.observe("shift_state","P",retained=False,monotonic_now=21)
        self.assertIsNone(t.observe("location",
            '{"latitude":39.004,"longitude":33.001}',
            retained=False,monotonic_now=22))

    def test_local_probe_throttle(self):
        t = DepartureTracker()
        self.assertTrue(t.should_check(10))
        self.assertFalse(t.should_check(25))
        self.assertTrue(t.should_check(30))
        t.reset()
        self.assertTrue(t.should_check(31))

    def test_observe_mode_never_commands(self):
        sender = Mock()
        t = DepartureTracker()
        result = check_departure(t,HOME,PLACE,mode="observe",now=NOW,
                                 proof_reader=lambda:proof(),command_sender=sender)
        self.assertEqual(result["durum"],"KURU_TEST")
        self.assertFalse(result["lpm_komutu_gonderildi"])
        sender.assert_not_called()

    def test_actuate_one_shot_unique_event(self):
        sender=Mock(return_value=("ACK_UNVERIFIED","ack"))
        t=DepartureTracker()
        result=check_departure(t,HOME,PLACE,mode="actuate",now=NOW,
                               proof_reader=lambda:proof(),command_sender=sender)
        self.assertEqual(result["durum"],"ACK_UNVERIFIED")
        self.assertTrue(result["lpm_komutu_gonderildi"])
        self.assertFalse(result["komut_sonucu_fiziksel_dogrulandi"])
        sender.assert_called_once_with(
            "teslamate-car-1-departure-drive-800","off",NOW)
        self.assertIsNone(check_departure(
            t,HOME,PLACE,mode="actuate",now=NOW,
            proof_reader=lambda:proof(),command_sender=sender))
        sender.assert_called_once()

    def test_no_outbound_on_invalid_guard(self):
        sender=Mock()
        t=DepartureTracker()
        for invalid in (
            proof(start_lat=39.008),
            proof(position_age_s=100),
            None,
        ):
            with self.subTest(invalid=invalid):
                self.assertIsNone(check_departure(
                    t,HOME,PLACE,mode="actuate",now=NOW,
                    proof_reader=lambda v=invalid:v,command_sender=sender))
        sender.assert_not_called()

    def test_no_outbound_on_sql_failure(self):
        def fail():
            raise RuntimeError("postgres down")
        sender=Mock()
        self.assertIsNone(check_departure(
            DepartureTracker(),HOME,PLACE,mode="actuate",now=NOW,
            proof_reader=fail,command_sender=sender))
        sender.assert_not_called()

    def test_failed_first_send_never_repeat_in_process(self):
        sender=Mock(return_value=("FAILED_NO_RETRY","denied"))
        t=DepartureTracker()
        first=check_departure(
            t,HOME,PLACE,mode="actuate",now=NOW,
            proof_reader=lambda:proof(),command_sender=sender)
        self.assertEqual(first["durum"],"FAILED_NO_RETRY")
        self.assertIsNone(check_departure(
            t,HOME,PLACE,mode="actuate",now=NOW,
            proof_reader=lambda:proof(),command_sender=sender))
        sender.assert_called_once()


if __name__ == "__main__":
    unittest.main()
