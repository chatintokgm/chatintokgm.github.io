import unittest
from mqtt_probe import Collector, parse_value
from location import Home


class ProbeTests(unittest.TestCase):
    def setUp(self):
        self.collector = Collector(Home(39.9, 32.8, 200), car_id=1)
        self.prefix = 'teslamate/cars/1/'

    def test_parse_location(self):
        self.assertEqual(parse_value('location', b'{"latitude": 39.9, "longitude": 32.8}'), (39.9, 32.8))

    def test_bad_location(self):
        self.assertIsNone(parse_value('location', b'{"latitude": 999, "longitude": 32.8}'))

    def test_reject_scripting_payload(self):
        self.assertIsNone(parse_value('location', b'$(rm -rf /)'))

    def test_battery(self):
        self.assertEqual(parse_value('battery_level', b'25'), 25)
        self.assertIsNone(parse_value('battery_level', b'101'))

    def test_boolean(self):
        self.assertEqual(parse_value('is_climate_on', b'false'), False)
        self.assertIsNone(parse_value('is_climate_on', b'unknown'))

    def test_retained_not_fresh(self):
        self.collector.consume(self.prefix + 'location', b'{"latitude":39.9,"longitude":32.8}', retained=True, now_mono=11)
        self.collector.consume(self.prefix + 'state', b'online', retained=True, now_mono=11)
        report = self.collector.report()
        self.assertEqual(report['yeni_mesaj_alan_sayisi'], 0)
        self.assertEqual(report['konum_mesaji'], 'retained (eski olabilir)')

    def test_hide_coordinates_vin(self):
        self.collector.consume(self.prefix + 'location', b'{"latitude":39.9,"longitude":32.8}', retained=True, now_mono=11)
        self.collector.consume(self.prefix + 'vin', b'5YJ11111111111111', retained=True, now_mono=11)
        report = self.collector.report()
        self.assertNotIn('39.9', str(report))
        self.assertNotIn('5YJ11111111111111', str(report))

    def test_since_parsing(self):
        from datetime import timezone
        ts = parse_value('since', b'2026-11-30T14:15:00Z')
        self.assertIsNotNone(ts)
        self.assertEqual(ts.tzinfo, timezone.utc)
        self.assertIsNone(parse_value('since', b'not-a-date'))

    def test_since_is_state_transition_not_freshness(self):
        self.collector.consume(self.prefix + 'since', b'2026-11-30T14:15:00Z',
                               retained=True, now_mono=11)
        report = self.collector.report()
        self.assertIn('son_durum_degisimi_dakika', report)
        self.assertEqual(report['yeni_mesaj_alan_sayisi'], 0)

    def test_healthy_report(self):
        self.collector.consume(self.prefix + 'healthy', b'true',
                               retained=False, now_mono=11)
        self.assertIs(self.collector.report()['kaydedici_saglikli'], True)

    def test_missing_climate_keeper_is_reported(self):
        report = self.collector.report()
        self.assertIn('yok', report['climate_keeper_mqtt_durumu'])

    def test_wrong_car(self):
        self.collector.consume('teslamate/cars/2/state', b'online', retained=False, now_mono=11)
        self.assertEqual(self.collector.report()['alan_sayisi'], 0)

    def test_home(self):
        self.collector.consume(self.prefix + 'location', b'{"latitude":39.9,"longitude":32.8}', retained=True, now_mono=11)
        self.assertEqual(self.collector.report()['konum_sinifi'], 'Home')

    def test_away(self):
        self.collector.consume(self.prefix + 'location', b'{"latitude":40.1,"longitude":32.8}', retained=True, now_mono=11)
        self.assertEqual(self.collector.report()['konum_sinifi'], 'Away')

    def test_empty_speed(self):
        self.assertIsNone(parse_value('speed', b''))

    def test_climate_mode(self):
        self.assertEqual(parse_value('climate_keeper_mode', b'Off'), 'off')
        self.assertIsNone(parse_value('climate_keeper_mode', b'unknown'))

if __name__ == '__main__':
    unittest.main()
