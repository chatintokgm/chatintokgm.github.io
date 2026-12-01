import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from api_budget import Budget, BudgetError, GUARD_MUSD, PRICE_MUSD

NOW = datetime(2026,12,1,9,tzinfo=timezone.utc)

class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.path=Path(self.tmp.name)/"ledger.sqlite"
        self.path.parent.chmod(0o700)
        self.ledger=Budget(self.path)
    def tearDown(self):
        self.ledger.close()
        self.tmp.cleanup()
    def test_actual_prices(self):
        self.assertEqual(PRICE_MUSD["command"],1)
        self.assertEqual(PRICE_MUSD["data"],2)
    def test_wake_hard_block(self):
        with self.assertRaises(BudgetError):
            self.ledger.reserve("parking-event-0001","wake",NOW)
    def test_first_data(self):
        self.assertTrue(self.ledger.reserve("parking-event-0001","data",NOW))
        self.assertEqual(self.ledger.used_musd(NOW),2)
    def test_one_data_per_event(self):
        self.assertTrue(self.ledger.reserve("parking-event-0001","data",NOW))
        self.assertFalse(self.ledger.reserve("parking-event-0001","data",NOW))
    def test_one_command_per_event(self):
        self.assertTrue(self.ledger.reserve("parking-event-0001","command",NOW))
        self.assertFalse(self.ledger.reserve("parking-event-0001","command",NOW))
    def test_one_data_and_one_command(self):
        self.assertTrue(self.ledger.reserve("parking-event-0001","data",NOW))
        self.assertTrue(self.ledger.reserve("parking-event-0001","command",NOW))
        self.assertEqual(self.ledger.used_musd(NOW),3)
    def test_restart_persists(self):
        self.ledger.reserve("parking-event-0001","command",NOW)
        self.ledger.close()
        self.ledger=Budget(self.path)
        self.assertFalse(self.ledger.reserve("parking-event-0001","command",NOW))
    def test_day_limit(self):
        for k in range(12):
            self.assertTrue(self.ledger.reserve(f"parking-event-{k:04d}","data",NOW))
        self.assertFalse(self.ledger.reserve("parking-event-0012","data",NOW))
    def test_day_limit_allows_second_kind_existing_event(self):
        for k in range(12):
            self.ledger.reserve(f"parking-event-{k:04d}","data",NOW)
        self.assertTrue(self.ledger.reserve("parking-event-0000","command",NOW))
    def test_monthly_guard(self):
        # Direct DB injection of 9.499 USD usage simulates costs from
        # this same application and exercises the hard boundary.
        self.ledger.db.execute(
           "INSERT INTO reservations(event_hash,kind,month_utc,day_utc,price_musd,created_utc) "
           "VALUES ('old','data','2026-12','2026-12-01',9499,'2026-12-01')"
        )
        self.assertFalse(self.ledger.reserve("parking-event-9000","data",NOW))
        self.assertTrue(self.ledger.reserve("parking-event-9000","command",NOW))
        self.assertEqual(self.ledger.used_musd(NOW),GUARD_MUSD)
    def test_invalid_id(self):
        with self.assertRaises(BudgetError): self.ledger.reserve("x","command",NOW)
    def test_invalid_kind(self):
        with self.assertRaises(BudgetError): self.ledger.reserve("foo-event-20261201","other",NOW)
    def test_tz_required(self):
        with self.assertRaises(BudgetError): self.ledger.reserve("foo-event-20261201","command",datetime(2026,12,1))
    def test_month_switch(self):
        self.ledger.reserve("parking-event-0001","data",NOW)
        self.assertEqual(self.ledger.used_musd(NOW+timedelta(days=31)),0)
    def test_summary(self):
        self.ledger.reserve("parking-event-0001","data",NOW)
        s=self.ledger.summary(NOW)
        self.assertEqual(s["app_estimated_usage_usd"],0.002)
        self.assertFalse(s["actual_tesla_account_bill_verified"])
        self.assertFalse(s["automatic_wake"])

if __name__=="__main__": unittest.main()
