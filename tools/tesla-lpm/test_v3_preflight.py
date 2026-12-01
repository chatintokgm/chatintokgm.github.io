"""No-network validation for privacy-safe LPM deployment diagnostics."""
from datetime import datetime, timezone
from pathlib import Path
import os
import tempfile
import unittest
from unittest.mock import patch

from v3_preflight import secure_owned_file, ledger_summary, report
from api_budget import Budget


class V3PreflightTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.root.chmod(0o700)

    def test_credential_mode_and_symlinks(self):
        p = self.root / 'key'
        p.write_text('not real key')
        p.chmod(0o600)
        self.assertTrue(secure_owned_file(p))
        p.chmod(0o644)
        self.assertFalse(secure_owned_file(p))
        p.chmod(0o600)
        l = self.root / 'alias'
        l.symlink_to(p)
        self.assertFalse(secure_owned_file(l))

    def test_no_ledger_means_no_spend(self):
        used, state = ledger_summary(self.root / 'nonexistent.sqlite',
                                     datetime(2026,12,1,tzinfo=timezone.utc))
        self.assertEqual((used,state),(0,'BOS'))

    def test_existing_ledger_read_only(self):
        p=self.root/'api-budget.sqlite'
        db=Budget(p)
        self.assertTrue(db.reserve('parking-20261201-661','data',
                                   datetime(2026,12,1,tzinfo=timezone.utc)))
        db.close()
        used,state=ledger_summary(p,datetime(2026,12,1,tzinfo=timezone.utc))
        self.assertEqual((used,state),(2,'OK'))

    def test_budget_file_wrong_mode_fails_closed(self):
        p=self.root/'budget'
        p.write_text('ignored')
        p.chmod(0o644)
        used,state=ledger_summary(p,datetime.now(timezone.utc))
        self.assertIsNone(used)
        self.assertEqual(state,'DOSYA_IZNI_GECERSIZ')

    @patch('v3_preflight.read_home',side_effect=FileNotFoundError())
    @patch('v3_preflight.paired_recent',return_value=False)
    @patch('v3_preflight.secure_owned_file',return_value=False)
    def test_not_ready_cannot_be_mistaken_for_authorized(self,*_mocks):
        with patch('v3_preflight.ledger_summary',return_value=(0,'BOS')),\
             patch('v3_preflight.gate_enabled',return_value=False),\
             patch('v3_preflight.Cursor') as fake_cursor:
            fake_cursor.return_value.value=None
            fake_cursor.return_value.load.return_value=None
            status=report(car_id=1,verify_db=False,image_probe=lambda:False)
            self.assertFalse(status['hazir_komut_icin'])
            self.assertFalse(status['komut_otomatik_etkinlestirildi'])
            self.assertFalse(status['hesap_geneli_kesin_masraf_limiti'])
            self.assertEqual(status['db'],'KONTROL_EDILMEDI')
            self.assertEqual(status['tesla_cli_docker'],'YOK')
            self.assertNotIn('vin',str(status).lower())
            self.assertNotIn('token',str(status).lower())


if __name__ == '__main__':
    unittest.main()
