import unittest
from budget_status import forecast
class ForecastTests(unittest.TestCase):
    def test_user_7_parks_4_changes(self):
        x=forecast(30,7,4,1)
        self.assertEqual(x["parking_events"],210)
        self.assertEqual(x["data_requests"],210)
        self.assertEqual(x["lpm_commands"],120)
        self.assertEqual(x["estimated_vehicle_api_usd"],0.54)
    def test_never_wakes(self):
        self.assertEqual(forecast(30,7,4)["vehicle_wakes"],0)
    def test_without_data(self):
        self.assertEqual(forecast(30,7,4,0)["estimated_vehicle_api_usd"],0.12)
    def test_too_many_commands(self):
        with self.assertRaises(ValueError): forecast(30,7,8)
    def test_data_twice_blocked(self):
        with self.assertRaises(ValueError): forecast(30,7,4,2)
    def test_max_12_per_day(self):
        with self.assertRaises(ValueError): forecast(30,13,4)
if __name__=="__main__":unittest.main()
