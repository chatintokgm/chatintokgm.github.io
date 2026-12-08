"""Entire test suite is local/offline; no Tesla, Docker, MQTT or Fleet calls."""
from __future__ import annotations

from datetime import datetime, timezone, timedelta
from pathlib import Path
import os
import stat
import tempfile
from types import SimpleNamespace
from unittest.mock import Mock, patch as mock_patch
import unittest

from lpm_departure_receipt import record_departure_ack, departure_ack_for_drive
from lpm_departure import check_departure, DepartureTracker
from location import Home
from patch_active_lock_sentry import patch as sentry_patch
from patch_park_departure_fallback import patch as park_patch, PatchRejected
from test_patch_active_lock_sentry import SOURCE, Cursor

AT = datetime(2026,12,8,15,0,tzinfo=timezone.utc)
HOME = Home(39.0,33.0,150)
AWAY = (39.004,33.001)


class LocalReceiptTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name) / "acks"

    def test_ack_only_same_drive_not_expired(self):
        record_departure_ack(812, AT, self.directory)
        self.assertTrue(departure_ack_for_drive(812, AT + timedelta(minutes=45), self.directory))
        self.assertFalse(departure_ack_for_drive(813, AT + timedelta(minutes=45), self.directory))
        self.assertFalse(departure_ack_for_drive(812, AT - timedelta(seconds=1), self.directory))
        self.assertFalse(departure_ack_for_drive(812, AT + timedelta(hours=25), self.directory))
        paths=list(self.directory.iterdir())
        self.assertEqual(len(paths),1)
        self.assertEqual(stat.S_IMODE(paths[0].stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.directory.stat().st_mode),0o700)

    def test_missing_tampered_or_unsafe_receipt_keeps_fallback(self):
        self.assertFalse(departure_ack_for_drive(810, AT, self.directory))
        record_departure_ack(810, AT, self.directory)
        receipt=next(self.directory.iterdir())
        receipt.chmod(0o644)
        self.assertFalse(departure_ack_for_drive(810, AT, self.directory))
        receipt.chmod(0o600)
        receipt.write_text('{"version":1,"drive_id":810,"target":"on"}')
        self.assertFalse(departure_ack_for_drive(810, AT, self.directory))
        self.assertFalse(departure_ack_for_drive(812,AT,self.directory))
        self.directory.chmod(0o755)
        self.assertFalse(departure_ack_for_drive(810,AT,self.directory))

    def test_reject_symlink_and_duplicate_no_overwrite(self):
        record_departure_ack(810, AT, self.directory)
        with self.assertRaises(FileExistsError):
            record_departure_ack(810, AT + timedelta(minutes=1), self.directory)
        self.assertTrue(departure_ack_for_drive(810, AT, self.directory))
        with tempfile.TemporaryDirectory() as temp:
            link=Path(temp)/"sym"
            link.symlink_to(self.directory, target_is_directory=True)
            self.assertFalse(departure_ack_for_drive(810,AT,link))
            with self.assertRaises(ValueError):
                record_departure_ack(812,AT,link)

    def test_accepted_exit_writes_only_after_ack(self):
        from lpm_departure import DepartureProof
        p=DepartureProof(drive_id=817, drive_age_s=100, start_lat=39.,
                         start_lon=33.,current_lat=AWAY[0],current_lon=AWAY[1],
                         position_age_s=15)
        for outcome, should_have_receipt in (("ACK_UNVERIFIED",True),
                                             ("FAILED_NO_RETRY",False),
                                             ("BLOCKED",False)):
            with self.subTest(outcome=outcome):
                receipt_writer=Mock()
                sender=Mock(return_value=(outcome,"test"))
                result=check_departure(
                    DepartureTracker(), HOME, AWAY,mode="actuate",now=AT,
                    proof_reader=lambda:p,command_sender=sender,
                    receipt_writer=receipt_writer)
                self.assertEqual(result["durum"],outcome)
                sender.assert_called_once()
                if should_have_receipt:
                    receipt_writer.assert_called_once_with(817,AT)
                else:
                    receipt_writer.assert_not_called()

    def test_receipt_write_failure_does_not_repeat_or_throw(self):
        from lpm_departure import DepartureProof
        p=DepartureProof(drive_id=818,drive_age_s=100,start_lat=39.,
                         start_lon=33.,current_lat=AWAY[0],current_lon=AWAY[1],
                         position_age_s=15)
        tracker=DepartureTracker()
        sender=Mock(return_value=("ACK_UNVERIFIED","accepted"))
        result=check_departure(tracker,HOME,AWAY,mode="actuate",now=AT,
                proof_reader=lambda:p,command_sender=sender,
                receipt_writer=Mock(side_effect=OSError("readonly")))
        self.assertEqual(result["durum"],"ACK_UNVERIFIED")
        self.assertIsNone(check_departure(tracker,HOME,AWAY,mode="actuate",now=AT,
                        proof_reader=lambda:p,command_sender=sender))
        sender.assert_called_once()


class ParkFallbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.baseline = sentry_patch(SOURCE)
        cls.patched = park_patch(cls.baseline)

    def _runtime(self, decision, *, accepted):
        ns={"Cursor":Cursor,
            "read_snapshot":lambda:object(),
            "read_home":lambda:object(),
            "docker_mqtt_settings":lambda:{"topic":"cars/1/locked"}}
        ns["decide"]=Mock(return_value=SimpleNamespace(
            kind="READY",place=decision[0],target=decision[1],drive_id=decision[2]))
        ns["send_once_lock"]=Mock(return_value=("ACK_UNVERIFIED","ok"))
        exec(compile(self.patched,"<test-live-park>", "exec"),ns)
        fake_receipt=Mock(return_value=accepted)
        return ns,fake_receipt

    def test_same_drive_ack_only_away_off_skips(self):
        ns,fake=self._runtime(("Away","off",820),accepted=True)
        with mock_patch("lpm_departure_receipt.departure_ack_for_drive",fake):
            cursor=Cursor()
            out,pending=ns["evaluate_lock"](cursor,"P","actuate",sentry_on=False)
        self.assertFalse(pending)
        self.assertEqual(out["durum"],"ATLANDI_CIKIS")
        self.assertEqual(out["surus_id"],820)
        self.assertEqual(cursor.saved,[820])
        fake.assert_called_once()
        ns["send_once_lock"].assert_not_called()

    def test_missing_ack_uses_park_off_as_fallback(self):
        ns,fake=self._runtime(("Away","off",821),accepted=False)
        with mock_patch("lpm_departure_receipt.departure_ack_for_drive",fake):
            out,_=ns["evaluate_lock"](Cursor(),"P","actuate",sentry_on=False)
        self.assertEqual(out["durum"],"ACK_UNVERIFIED")
        ns["send_once_lock"].assert_called_once()
        self.assertEqual(ns["send_once_lock"].call_args.args[1],"off")

    def test_home_on_always_active(self):
        ns,fake=self._runtime(("Home","on",822),accepted=True)
        with mock_patch("lpm_departure_receipt.departure_ack_for_drive",fake):
            out,_=ns["evaluate_lock"](Cursor(),"P","actuate",sentry_on=False)
        self.assertEqual(out["durum"],"ACK_UNVERIFIED")
        fake.assert_not_called()
        ns["send_once_lock"].assert_called_once()
        self.assertEqual(ns["send_once_lock"].call_args.args[1],"on")

    def test_away_low_battery_on_still_active(self):
        ns,fake=self._runtime(("Away","on",823),accepted=True)
        with mock_patch("lpm_departure_receipt.departure_ack_for_drive",fake):
            out,_=ns["evaluate_lock"](Cursor(),"P","actuate",sentry_on=False)
        self.assertEqual(out["durum"],"ACK_UNVERIFIED")
        fake.assert_not_called()
        ns["send_once_lock"].assert_called_once()
        self.assertEqual(ns["send_once_lock"].call_args.args[1],"on")

    def test_sentry_skip_precedes_receipt(self):
        ns,fake=self._runtime(("Away","off",824),accepted=False)
        with mock_patch("lpm_departure_receipt.departure_ack_for_drive",fake):
            out,_=ns["evaluate_lock"](Cursor(),"P","actuate",sentry_on=True)
        self.assertEqual(out["durum"],"ATLANDI_SENTR")
        fake.assert_not_called()
        ns["send_once_lock"].assert_not_called()

    def test_receipt_check_error_falls_back(self):
        ns,fake=self._runtime(("Away","off",825),accepted=False)
        fake.side_effect=OSError("receipt inaccessible")
        with mock_patch("lpm_departure_receipt.departure_ack_for_drive",fake):
            out,_=ns["evaluate_lock"](Cursor(),"P","actuate",sentry_on=False)
        self.assertEqual(out["durum"],"ACK_UNVERIFIED")
        ns["send_once_lock"].assert_called_once()

    def test_no_paid_call_observe(self):
        ns,fake=self._runtime(("Away","off",826),accepted=True)
        with mock_patch("lpm_departure_receipt.departure_ack_for_drive",fake):
            out,_=ns["evaluate_lock"](Cursor(),"P","observe",sentry_on=False)
        self.assertEqual(out["durum"],"KURU_TEST")
        ns["send_once_lock"].assert_not_called()
        fake.assert_not_called()

    def test_unsafe_source_rejected_without_mutation(self):
        with self.assertRaises(PatchRejected):
            park_patch(SOURCE)
        with self.assertRaises(PatchRejected):
            park_patch(self.patched)
        with self.assertRaises(PatchRejected):
            park_patch(self.baseline.replace("ATLANDI_SENTR","ATLANDI_OTHER"))


if __name__=="__main__":
    unittest.main()
