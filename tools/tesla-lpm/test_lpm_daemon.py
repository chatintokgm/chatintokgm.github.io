"""v3 event orchestration tests. No Tesla network, Docker or vehicle commands."""
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from drive_watch import CompletedDrive, Cursor
from lpm_daemon import compact_report, plan_step

NOW = datetime(2026, 12, 1, 10, tzinfo=timezone.utc)


def valid_plan(drive_id: int, place='Home'):
    return {'durum':'KURU_TEST', 'olay':f'teslamate-car-1-drive-{drive_id}',
            'konum':place,'hedef_adayi':'on' if place=='Home' else 'off'}


class EndToEndTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.cursor = Cursor(Path(self.temp.name)/'car1.json',1)
        self.cursor.save(660)

    def step(self, latest=CompletedDrive(661,160), *, mode='observe',
             planner=None, executor=None, approval=None):
        return plan_step(self.cursor,latest,now=NOW,mode=mode,
                         planner=planner or Mock(return_value=valid_plan(661)),
                         executor=executor,
                         approval=approval or Mock(return_value=False))

    def test_successful_new_park_observe_is_local_only(self):
        approved = Mock(return_value=True)
        executor = Mock(side_effect=AssertionError('no paid access'))
        result=self.step(approval=approved,executor=executor)
        self.assertEqual(result['durum'],'KURU_TEST')
        self.assertEqual(result['surus_id'],661)
        self.assertEqual(result['hedef_adayi'],'on')
        self.assertFalse(result['lpm_komutu_gonderildi'])
        executor.assert_not_called()
        approved.assert_not_called()
        self.assertEqual(self.cursor.value,661)

    def test_online_to_online_with_completed_drive(self):
        # MQTT state is irrelevant. Only completed drive age is needed.
        result=self.step()
        self.assertEqual(result['durum'],'KURU_TEST')

    def test_minimum_settle_delay(self):
        planner=Mock(side_effect=AssertionError('not settled'))
        self.assertIsNone(self.step(CompletedDrive(661,149),planner=planner))
        self.assertEqual(self.cursor.value,660)
        planner.assert_not_called()

    def test_retry_transient_db_evidence_until_ready(self):
        planner=Mock(side_effect=[
            {'durum':'BEKLE','neden':'Anlik DB online veya park kaniti yok'},
            valid_plan(661)])
        result=self.step(planner=planner)
        self.assertEqual(result['durum'],'BEKLE')
        self.assertEqual(self.cursor.value,660)
        result=self.step(CompletedDrive(661,180),planner=planner)
        self.assertEqual(result['durum'],'KURU_TEST')
        self.assertEqual(self.cursor.value,661)

    def test_expire_if_never_parks_safely(self):
        planner=Mock(side_effect=AssertionError('expired'))
        result=self.step(CompletedDrive(661,1201),planner=planner)
        self.assertEqual(result['durum'],'ESKI_OLAY_ATLANDI')
        self.assertEqual(self.cursor.value,661)
        planner.assert_not_called()

    def test_summer_decision_is_terminal(self):
        result=self.step(planner=Mock(return_value={
            'durum':'BEKLE','neden':'Temmuz-Agustos otomasyonu kapali'}))
        self.assertEqual(result['durum'],'BEKLE')
        self.assertEqual(self.cursor.value,661)

    def test_missing_gps_retried(self):
        result=self.step(planner=Mock(return_value={
            'durum':'BEKLE','neden':'Son pozisyon 20 dakikadan eski'}))
        self.assertEqual(result['durum'],'BEKLE')
        self.assertEqual(self.cursor.value,660)

    def test_invalid_event_id_never_commands(self):
        executor=Mock(side_effect=AssertionError('not safe'))
        result=self.step(mode='actuate',
                         planner=Mock(return_value=valid_plan(659)),
                         executor=executor,
                         approval=Mock(return_value=True))
        self.assertEqual(result['durum'],'BEKLE')
        self.assertEqual(self.cursor.value,660)
        executor.assert_not_called()

    def test_manual_private_gate_required_to_actuate(self):
        executor=Mock(side_effect=AssertionError('no commands'))
        result=self.step(mode='actuate',executor=executor,
                         approval=Mock(return_value=False))
        self.assertEqual(result['durum'],'DEVRE_DISI')
        self.assertEqual(self.cursor.value,661)
        executor.assert_not_called()

    def test_both_modes_and_gate_required(self):
        executor=Mock(return_value={'durum':'ACK_UNVERIFIED','hedef':'on',
                                   'neden':'ack','lpm_komutu_gonderildi':True})
        result=self.step(mode='actuate',executor=executor,
                         approval=Mock(return_value=True))
        self.assertEqual(result['durum'],'ACK_UNVERIFIED')
        self.assertEqual(result['hedef'],'on')
        self.assertTrue(result['lpm_komutu_gonderildi'])
        self.assertFalse(result['komut_sonucu_fiziksel_dogrulandi'])
        executor.assert_called_once_with(now=NOW,car_id=1,request_execution=True)
        self.assertEqual(self.cursor.value,661)

    def test_no_retry_even_if_ack_was_ambiguous(self):
        executor=Mock(return_value={'durum':'FAILED_NO_RETRY',
                                   'neden':'unknown','lpm_komutu_gonderildi':False})
        self.step(mode='actuate',executor=executor,
                  approval=Mock(return_value=True))
        self.assertIsNone(self.step(mode='actuate',executor=executor,
                                    approval=Mock(return_value=True)))
        executor.assert_called_once()

    def test_executor_failure_preserves_cursor_for_local_retry(self):
        executor=Mock(side_effect=RuntimeError('transient local failure'))
        with self.assertRaises(RuntimeError):
            self.step(mode='actuate',executor=executor,
                      approval=Mock(return_value=True))
        self.assertEqual(self.cursor.value,660)

    def test_no_repeat_after_restart(self):
        self.step()
        restarted=Cursor(self.cursor.path,1)
        restarted.load()
        self.assertEqual(restarted.value,661)
        self.assertIsNone(plan_step(restarted,CompletedDrive(661,160),
                                    now=NOW,mode='observe',
                                    planner=Mock(side_effect=AssertionError('replay'))))

    def test_cursor_bootstrap_without_drive(self):
        new=Cursor(Path(self.temp.name)/'new.json',1)
        result=plan_step(new,None,now=NOW,mode='observe')
        self.assertEqual(result['durum'],'BAZ_ALINDI')
        self.assertEqual(new.value,0)

    def test_cursor_bootstrap_existing_drive(self):
        new=Cursor(Path(self.temp.name)/'new.json',1)
        result=plan_step(new,CompletedDrive(660,250000),now=NOW,mode='observe',
                         planner=Mock(side_effect=AssertionError('old')))
        self.assertEqual(result['durum'],'BAZ_ALINDI')
        self.assertEqual(new.value,660)

    def test_invalid_mode_fails_closed(self):
        with self.assertRaises(ValueError):
            self.step(mode='unsafe')

    def test_naive_timestamp_fails_closed(self):
        with self.assertRaises(ValueError):
            plan_step(self.cursor,CompletedDrive(661,160),
                      now=NOW.replace(tzinfo=None),mode='observe')

    def test_invalid_local_plan_does_not_advance(self):
        with self.assertRaises(ValueError):
            self.step(planner=Mock(return_value={'durum':'UNKNOWN'}))
        self.assertEqual(self.cursor.value,660)

    def test_invalid_location_does_not_advance(self):
        with self.assertRaises(ValueError):
            self.step(planner=Mock(return_value=valid_plan(661,'???')))
        self.assertEqual(self.cursor.value,660)

    def test_log_whitelist_scrubs_vin_and_secret(self):
        log=compact_report({'durum':'BEKLE','neden':'not safe',
                            'vin':'SECRET','token':'SENSITIVE',
                            'latitude':39.8,'longitude':32.9})
        self.assertNotIn('SECRET',log)
        self.assertNotIn('SENSITIVE',log)
        self.assertNotIn('latitude',log)
        self.assertNotIn('longitude',log)

    def test_back_to_back_drives_only_latest_processed(self):
        self.step(CompletedDrive(662,170),
                  planner=Mock(return_value=valid_plan(662)))
        self.assertEqual(self.cursor.value,662)
        self.assertIsNone(self.step(CompletedDrive(661,180)))

    def test_away_candidate_no_command(self):
        r=self.step(planner=Mock(return_value=valid_plan(661,'Away')))
        self.assertEqual(r['konum'],'Away')
        self.assertEqual(r['hedef_adayi'],'off')
        self.assertFalse(r['lpm_komutu_gonderildi'])


if __name__ == '__main__':
    unittest.main()
