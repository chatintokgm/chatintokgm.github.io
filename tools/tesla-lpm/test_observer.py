import unittest
import threading
from datetime import datetime, timezone
from location import Home
from mqtt_probe import Collector
from dry_run import Simulator
from observer import sanitized_report, wait_for_mqtt_connack
from mqtt_probe import ProbeError

class ObserverTests(unittest.TestCase):
    def test_offline_retained_no_command(self):
        c = Collector(Home(39.9,32.8,150),1)
        c.connected=True
        c.consume(c.prefix+'state',b'offline',retained=True,now_mono=10)
        c.consume(c.prefix+'location',b'{"latitude":39.9,"longitude":32.8}',
                  retained=True,now_mono=10)
        r = sanitized_report(c,Simulator(c),100,
                             datetime(2026,11,30,tzinfo=timezone.utc))
        self.assertEqual(r['simulasyon_hedefi'],'YOK')
        self.assertEqual(r['arac'],'offline')
        self.assertEqual(r['konum'],'Home')
        self.assertEqual(r['lpm_komutlari'],'KAPALI')
        self.assertNotIn('39.9',str(r))
    def test_connack_success(self):
        c=Collector(Home(39.9,32.8,150),1)
        c.connected=True
        ack=threading.Event()
        ack.set()
        wait_for_mqtt_connack(ack,c,timeout_seconds=0)

    def test_connack_timeout_is_failure(self):
        c=Collector(Home(39.9,32.8,150),1)
        with self.assertRaises(ProbeError):
            wait_for_mqtt_connack(threading.Event(),c,timeout_seconds=0)

    def test_connack_rejected_is_failure(self):
        c=Collector(Home(39.9,32.8,150),1)
        c.error='MQTT yetkilendirme sorunu'
        ack=threading.Event()
        ack.set()
        with self.assertRaises(ProbeError):
            wait_for_mqtt_connack(ack,c,timeout_seconds=0)

    def test_state_since_health_and_missing_mode(self):
        c=Collector(Home(39.9,32.8,150),1)
        c.connected=True
        c.consume(c.prefix+'healthy',b'true',retained=True,now_mono=10)
        c.consume(c.prefix+'since',b'2026-11-30T14:00:00Z',retained=True,now_mono=10)
        r=sanitized_report(c,Simulator(c),100,
                          datetime(2026,11,30,tzinfo=timezone.utc))
        self.assertTrue(r['kaydedici_saglikli'])
        self.assertIn('son_durum_degisimi_dakika',r)
        self.assertIn('climate_keeper_mode',r['eksik_alan_adlari'])
        self.assertEqual(r['lpm_komutlari'],'KAPALI')

    def test_no_private_details(self):
        c=Collector(Home(39.9,32.8,150),1)
        c.consume(c.prefix+'vin',b'5YJ11111111111111',retained=True,now_mono=10)
        r=sanitized_report(c,Simulator(c),100,
                           datetime(2026,11,30,tzinfo=timezone.utc))
        self.assertNotIn('5YJ11111111111111',str(r))
        self.assertNotIn('password',str(r))

if __name__=='__main__':
    unittest.main()
