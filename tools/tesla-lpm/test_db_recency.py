import unittest
from db_recency import decode, safe_minutes

class Tests(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(decode('online|2|9\n')['db_son_arac_durumu'], 'online')
    def test_missing(self):
        self.assertIsNone(decode('offline|unknown|unknown\n')['db_son_pozisyon_dakika'])
    def test_no_private_data(self):
        self.assertNotIn('vin', str(decode('asleep|40|35\n')).lower())
        self.assertNotIn('latitude', str(decode('asleep|40|35\n')).lower())
    def test_unexpected_state(self):
        self.assertEqual(decode('unexpected|1|2\n')['db_son_arac_durumu'], 'unknown')
    def test_invalid_rows(self):
        with self.assertRaises(ValueError):
            decode('unexpected output')
    def test_negative_age(self):
        self.assertIsNone(safe_minutes('-1'))

if __name__ == '__main__':
    unittest.main()
