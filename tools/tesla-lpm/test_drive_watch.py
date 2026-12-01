"""Offline regression tests: completed drive detection and fail-closed cursor."""
from datetime import datetime, timezone
from pathlib import Path
import os
import stat
import tempfile
import unittest
from unittest.mock import Mock

from drive_watch import CompletedDrive, Cursor, WatchError, decode_completed, inspect_once

NOW = datetime(2026, 12, 1, 10, tzinfo=timezone.utc)


class CompletedDriveTests(unittest.TestCase):
    def test_sql_json(self):
        self.assertEqual(decode_completed('{"id":660,"age_s":152.5}'),
                         CompletedDrive(660, 152.5))

    def test_no_drives(self):
        self.assertIsNone(decode_completed(''))

    def test_reject_missing_and_invalid_values(self):
        for raw in ('[]', 'null', '{"id":0,"age_s":180}',
                    '{"id":true,"age_s":180}', '{"id":1,"age_s":-1}',
                    '{"id":1,"age_s":"160"}', '{"id":1,"age_s":null}',
                    '{"id":1,"age_s":1e999}', 'not json'):
            with self.subTest(raw=raw), self.assertRaises(WatchError):
                decode_completed(raw)


class CursorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'state.json'
        self.cursor = Cursor(self.path, 1)
        self.cursor.load()

    def test_bootstrap_only_records_latest_existing_drive(self):
        planner = Mock(side_effect=AssertionError('must never plan history'))
        result = inspect_once(self.cursor, CompletedDrive(660, 99999),
                              now=NOW, planner=planner)
        self.assertEqual(result['durum'], 'BAZ_ALINDI')
        self.assertFalse(result['lpm_komutu_gonderildi'])
        planner.assert_not_called()
        self.assertEqual(self.cursor.value, 660)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        another = Cursor(self.path, 1)
        another.load()
        self.assertEqual(another.value, 660)

    def test_completed_drive_triggers_without_mqtt_state_change(self):
        self.cursor.save(660)
        planner = Mock(return_value={'durum': 'KURU_TEST',
                                     'olay': 'teslamate-car-1-drive-661',
                                     'konum': 'Home', 'neden': 'DB confirms',
                                     'lpm_komutu_gonderildi': False})
        self.assertIsNone(inspect_once(self.cursor, CompletedDrive(661, 149),
                                       now=NOW, planner=planner))
        planner.assert_not_called()
        result = inspect_once(self.cursor, CompletedDrive(661, 150),
                              now=NOW, planner=planner)
        self.assertEqual(result['durum'], 'KURU_TEST')
        self.assertEqual(result['konum'], 'Home')
        self.assertFalse(result['lpm_komutu_gonderildi'])
        self.assertEqual(self.cursor.value, 661)
        self.assertIsNone(inspect_once(self.cursor, CompletedDrive(661, 300),
                                       now=NOW, planner=planner))
        planner.assert_called_once_with(1, now=NOW)

    def test_restart_after_completion_does_not_replay(self):
        self.cursor.save(661)
        fresh = Cursor(self.path, 1)
        fresh.load()
        plan = Mock(side_effect=AssertionError('replayed event'))
        self.assertIsNone(inspect_once(fresh, CompletedDrive(661, 200),
                                       now=NOW, planner=plan))
        plan.assert_not_called()

    def test_skip_old_completed_drive(self):
        self.cursor.save(660)
        plan = Mock(side_effect=AssertionError('old event'))
        result = inspect_once(self.cursor, CompletedDrive(661, 1201),
                              now=NOW, planner=plan)
        self.assertEqual(result['durum'], 'ESKI_OLAY_ATLANDI')
        self.assertEqual(self.cursor.value, 661)
        plan.assert_not_called()

    def test_no_drive(self):
        self.cursor.save(660)
        self.assertIsNone(inspect_once(self.cursor, None, now=NOW))

    def test_old_id_not_handled_or_replayed(self):
        self.cursor.save(661)
        self.assertIsNone(inspect_once(self.cursor, CompletedDrive(660, 160), now=NOW))
        self.assertEqual(self.cursor.value, 661)

    def test_conflicting_drive_identity_fails_closed(self):
        self.cursor.save(660)
        plan = Mock(return_value={'durum': 'KURU_TEST',
                                  'olay': 'teslamate-car-1-drive-659',
                                  'konum': 'Home', 'neden': 'stale'})
        result = inspect_once(self.cursor, CompletedDrive(661, 160),
                              now=NOW, planner=plan)
        self.assertEqual(result['durum'], 'BEKLE')
        self.assertEqual(result['konum'], 'belirsiz')
        self.assertFalse(result['lpm_komutu_gonderildi'])

    def test_rejected_park_is_logged_no_commands(self):
        self.cursor.save(660)
        plan = Mock(return_value={'durum': 'BEKLE',
                                  'konum': 'belirsiz',
                                  'neden': 'Surus devam ediyor'})
        result = inspect_once(self.cursor, CompletedDrive(661, 160),
                              now=NOW, planner=plan)
        self.assertEqual(result['durum'], 'BEKLE')
        self.assertFalse(result['lpm_komutu_gonderildi'])

    def test_planner_error_does_not_advance_cursor(self):
        self.cursor.save(660)
        with self.assertRaises(RuntimeError):
            inspect_once(self.cursor, CompletedDrive(661, 160),
                         now=NOW, planner=Mock(side_effect=RuntimeError('db down')))
        self.assertEqual(self.cursor.value, 660)

    def test_missing_data_does_not_advance_cursor(self):
        self.cursor.save(660)
        with self.assertRaises(WatchError):
            inspect_once(self.cursor, CompletedDrive(661, 160),
                         now=NOW, planner=Mock(return_value={'durum':'unknown'}))
        self.assertEqual(self.cursor.value, 660)

    def test_future_datetime_not_allowed(self):
        self.cursor.save(660)
        with self.assertRaises(WatchError):
            inspect_once(self.cursor, CompletedDrive(661, 160),
                         now=datetime(2026, 12, 1))
        self.assertEqual(self.cursor.value, 660)

    def test_corrupt_state_fails_closed(self):
        self.cursor.save(660)
        self.path.write_text('bad', encoding='utf-8')
        with self.assertRaises(WatchError):
            Cursor(self.path, 1).load()

    def test_world_readable_state_rejected(self):
        self.cursor.save(660)
        self.path.chmod(0o644)
        with self.assertRaises(WatchError):
            Cursor(self.path, 1).load()

    def test_symlink_state_rejected(self):
        other = Path(self.temp.name) / 'other'
        other.write_text('x')
        self.path.symlink_to(other)
        with self.assertRaises(WatchError):
            Cursor(self.path, 1).load()

    def test_mismatched_car_state_rejected(self):
        self.cursor.save(660)
        with self.assertRaises(WatchError):
            Cursor(self.path, 2).load()

    def test_no_rollback_checkpoint(self):
        self.cursor.save(660)
        with self.assertRaises(WatchError):
            self.cursor.save(659)
        self.assertEqual(self.cursor.value, 660)


if __name__ == '__main__':
    unittest.main()
