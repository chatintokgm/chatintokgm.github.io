import tempfile
from pathlib import Path
import unittest
from location import Home, LocationConfigurationError, classify_home, read_home

class TestLocation(unittest.TestCase):
    def parse(self, data):
        with tempfile.TemporaryDirectory() as directory:
            f = Path(directory) / 'sicaklik_bildirim.sh'
            f.write_text(data)
            return read_home(f)

    def test_basic(self):
        h = self.parse('HOME_LAT=39.912\nHOME_LNG=32.823\nHOME_RADIUS_M=200\n')
        self.assertEqual((h.latitude,h.longitude,h.radius_m),(39.912,32.823,200))
    def test_quoted(self):
        h = self.parse('HOME_LAT="39.912"\nexport HOME_LNG=\'32.823\'\nHOME_RADIUS_M=200 # meters\n')
        self.assertEqual(h.radius_m, 200)
    def test_no_bash_code_execution(self):
        with self.assertRaises(LocationConfigurationError):
            self.parse('HOME_LAT=$(id)\nHOME_LNG=32.823\nHOME_RADIUS_M=200\n')
    def test_missing(self):
        with self.assertRaises(LocationConfigurationError):
            self.parse('HOME_LAT=40\n')
    def test_duplicate(self):
        with self.assertRaises(LocationConfigurationError):
            self.parse('HOME_LAT=40\nHOME_LAT=41\nHOME_LNG=30\nHOME_RADIUS_M=100\n')
    def test_invalid_coords(self):
        with self.assertRaises(LocationConfigurationError):
            self.parse('HOME_LAT=180\nHOME_LNG=30\nHOME_RADIUS_M=100\n')
    def test_small_radius(self):
        with self.assertRaises(LocationConfigurationError):
            self.parse('HOME_LAT=40\nHOME_LNG=30\nHOME_RADIUS_M=10\n')
    def test_center(self):
        h = Home(39.9,32.8,150)
        self.assertEqual(classify_home(h,39.9,32.8),'Home')
    def test_away(self):
        h = Home(39.9,32.8,150)
        self.assertEqual(classify_home(h,39.92,32.8),'Away')
    def test_boundary(self):
        h=Home(39.9,32.8,200)
        self.assertIsNone(classify_home(h,39.9018,32.8))
    def test_invalid_position(self):
        self.assertIsNone(classify_home(Home(39.9,32.8,150),100,32.8))
    def test_shell_comments_no_exec(self):
        h = self.parse('#!/bin/bash\n#HOME_LAT=1\nHOME_LAT=39.9\nHOME_LNG=32.8\nHOME_RADIUS_M=150\n')
        self.assertEqual(h.latitude,39.9)

if __name__ == '__main__':
    unittest.main()
