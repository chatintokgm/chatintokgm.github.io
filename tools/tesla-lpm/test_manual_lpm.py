"""Offline-only manual Home LPM proof tests: zero Tesla API/vehicle use."""
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from api_budget import Budget
from command_transport import SendResult
from hybrid_safety import Evidence as Pos
from live_guard import LiveDecision, evaluate_live
from location import Home
from manual_lpm import local_home_proof, manual_test
from park_event import Evidence as Park

NOW = datetime(2026, 12, 1, 21, 51, tzinfo=timezone.utc)
HOME = Home(39.9, 32.8, 200)
PARK = Park("online", 5500, 3600, False, 3650, 6500, 664, 664)
POS = Pos("online", 5500, 3600, 39.9, 32.8, 0, 74, False, 664, False)


class ManualProofTests(unittest.TestCase):
    def proof(self, p=PARK, pos=POS, now=NOW):
        return local_home_proof(p,pos,HOME,now=now,car_id=1)

    def test_hour_old_home_park_is_accepted_for_manual_proof(self):
        r = self.proof()
        self.assertEqual(r.event_id,"tesla-manual-home-car-1-drive-664-on")

    def test_automatic_twenty_minute_window_not_used(self):
        self.assertGreater(PARK.last_drive_end_age_s,1200)
        self.assertIsNotNone(self.proof().event_id)

    def test_driving_blocks(self):
        for p,pos in ((replace(PARK,active_drive=True),POS),
                      (PARK,replace(POS,active_drive=True)),
                      (replace(PARK,active_drive=None),POS)):
            self.assertIsNone(self.proof(p,pos).event_id)

    def test_not_home_blocks(self):
        self.assertIsNone(self.proof(pos=replace(POS,latitude=40.0)).event_id)

    def test_park_too_old_blocks(self):
        self.assertIsNone(self.proof(p=replace(PARK,last_drive_end_age_s=7201)).event_id)

    def test_recent_park_blocks(self):
        self.assertIsNone(self.proof(p=replace(PARK,last_drive_end_age_s=140)).event_id)

    def test_position_stale_blocks(self):
        self.assertIsNone(self.proof(pos=replace(POS,position_age_s=7201)).event_id)

    def test_position_from_before_drive_blocks(self):
        self.assertIsNone(self.proof(pos=replace(POS,position_age_s=4000)).event_id)

    def test_conflicting_drive_id_blocks(self):
        self.assertIsNone(self.proof(pos=replace(POS,drive_id=663)).event_id)
        self.assertIsNone(self.proof(p=replace(PARK,latest_position_drive_id=663)).event_id)

    def test_unknown_speed_blocks(self):
        self.assertIsNone(self.proof(pos=replace(POS,speed=None)).event_id)

    def test_offline_blocks(self):
        self.assertIsNone(self.proof(p=replace(PARK,state="asleep")).event_id)
        self.assertIsNone(self.proof(pos=replace(POS,state="offline")).event_id)

    def test_climate_safety_not_assumed_from_local(self):
        # Even with TeslaMate climate False, live Fleet climate must separately pass.
        self.assertIsNotNone(self.proof().event_id)

    def test_summer_manual_command_is_blocked(self):
        self.assertIsNone(self.proof(now=NOW.replace(month=7)).event_id)


class ManualExecutionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root=Path(self.tmp.name)
        root.chmod(0o700)
        self.ledger=root/'api-budget.sqlite'
        self.local=Mock(return_value=(HOME,PARK,POS))
        self.fleet=Mock(return_value=(200,{}))
        self.guard=Mock(return_value=LiveDecision('on','safe'))
        self.send=Mock(return_value=SendResult('ACK_UNVERIFIED','ack'))
        self.prereq=Mock(return_value=None)
        self.approve=Mock(return_value=True)
        self.addCleanup(patch.stopall)

    def run_manual(self,execute=True):
        with patch('setup.read_private', return_value={'vin':'5YJSA1E26JF000001'}):
            return manual_test(
                car_id=1,now=NOW,execute=execute,
                local_reader=self.local,
                fleet_reader=self.fleet,
                guard=self.guard,
                sender=self.send,
                approval=self.approve,
                budget_factory=lambda _unused:Budget(self.ledger),
                prerequisite=self.prereq)

    def test_default_dry_run_never_contacts_tesla(self):
        r=self.run_manual(execute=False)
        self.assertEqual(r['durum'],'KURU_TEST')
        self.fleet.assert_not_called()
        self.send.assert_not_called()
        self.approve.assert_not_called()
        self.assertFalse(self.ledger.exists())

    def test_private_gate_blocks_all_paid_requests(self):
        self.approve.return_value=False
        r=self.run_manual()
        self.assertEqual(r['durum'],'ENGEL')
        self.fleet.assert_not_called()
        self.send.assert_not_called()

    def test_on_command_once_after_live_safety(self):
        r=self.run_manual()
        self.assertEqual(r['durum'],'ACK_UNVERIFIED')
        self.assertTrue(r['lpm_komutu_gonderildi'])
        self.assertFalse(r['komut_sonucu_fiziksel_dogrulandi'])
        self.fleet.assert_called_once_with('5YJSA1E26JF000001')
        self.send.assert_called_once()
        self.assertEqual(self.send.call_args.kwargs['expected_target'],'on')
        self.assertEqual(self.send.call_args.kwargs['event_id'],
                         'tesla-manual-home-car-1-drive-664-on')
        used=Budget(self.ledger)
        self.assertEqual(used.used_musd(NOW),2)
        used.close()

    def test_second_manual_on_same_drive_does_not_repeat(self):
        first=self.run_manual()
        second=self.run_manual()
        self.assertEqual(first['durum'],'ACK_UNVERIFIED')
        self.assertEqual(second['durum'],'SINIR')
        self.fleet.assert_called_once()
        self.send.assert_called_once()

    def test_no_live_data_fails_closed_after_one_reservation(self):
        self.guard.return_value=LiveDecision(None,'Canli blok eksik: drive_state')
        result=self.run_manual()
        self.assertEqual(result['durum'],'ENGEL')
        self.assertIn('drive_state',result['neden'])
        self.send.assert_not_called()

    def test_remote_http_failure_no_command(self):
        self.fleet.return_value=(403,{})
        r=self.run_manual()
        self.assertEqual(r['durum'],'ENGEL')
        self.assertIn('403',r['neden'])
        self.guard.assert_not_called()
        self.send.assert_not_called()

    def test_changed_drive_after_paid_check_blocks(self):
        self.local.side_effect=[
            (HOME,PARK,POS),
            (HOME,replace(PARK,last_drive_id=665,latest_position_drive_id=665),
             replace(POS,drive_id=665))]
        r=self.run_manual()
        self.assertEqual(r['durum'],'ENGEL')
        self.send.assert_not_called()

    def test_away_never_calls_fleet(self):
        self.local.return_value=(HOME,PARK,replace(POS,latitude=40.0))
        result=self.run_manual()
        self.assertEqual(result['durum'],'ENGEL')
        self.fleet.assert_not_called()

    def test_no_prereq_never_calls_fleet(self):
        self.prereq.return_value='Key missing'
        result=self.run_manual()
        self.assertEqual(result['durum'],'ENGEL')
        self.fleet.assert_not_called()

    def test_after_failed_command_never_retry_same_drive(self):
        self.send.return_value=SendResult('FAILED_NO_RETRY','unknown')
        first=self.run_manual()
        second=self.run_manual()
        self.assertEqual(first['durum'],'FAILED_NO_RETRY')
        self.assertEqual(second['durum'],'SINIR')
        self.send.assert_called_once()


if __name__ == '__main__':
    unittest.main()
