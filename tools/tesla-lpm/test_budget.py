import tempfile
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from budget import BudgetLedger, CAP, DEFAULT_RESERVE, month_key, money

NOW = datetime(2026, 11, 30, 14, tzinfo=timezone.utc)

class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dbfile = Path(self.tmp.name) / 'budget.sqlite'
        self.ledger = BudgetLedger(self.dbfile)
    def tearDown(self):
        self.ledger.close()
        self.tmp.cleanup()
    def test_cap(self):
        self.assertEqual(CAP,Decimal('9.50'))
        for _ in range(95):
            self.assertIsNotNone(self.ledger.reserve(NOW))
        self.assertIsNone(self.ledger.reserve(NOW))
        self.assertEqual(self.ledger.total(NOW),Decimal('9.50'))
    def test_failed_attempt_not_refunded(self):
        attempt=self.ledger.reserve(NOW)
        self.ledger.outcome(attempt, False)
        self.assertEqual(self.ledger.total(NOW),DEFAULT_RESERVE)
    def test_persistent_restart(self):
        self.ledger.reserve(NOW)
        self.ledger.close()
        self.ledger=BudgetLedger(self.dbfile)
        self.assertEqual(self.ledger.total(NOW),DEFAULT_RESERVE)
    def test_rollover(self):
        self.ledger.reserve(NOW)
        next_month=datetime(2026,12,1,tzinfo=timezone.utc)
        self.assertEqual(self.ledger.total(next_month),Decimal('0'))
    def test_disallow_negative(self):
        with self.assertRaises(ValueError):self.ledger.reserve(NOW,amount=Decimal('-1'))
    def test_disallow_excess_precision(self):
        with self.assertRaises(ValueError):money('0.001')
    def test_disallow_nan(self):
        with self.assertRaises(ValueError):money('NaN')
    def test_minimum_reserve(self):
        with self.assertRaises(ValueError):self.ledger.reserve(NOW,amount=Decimal('0'))
    def test_cents(self):
        self.assertEqual(money('1.50'),Decimal('1.50'))
    def test_tz_required(self):
        with self.assertRaises(ValueError):month_key(datetime(2026,11,30))

if __name__=='__main__':unittest.main()
