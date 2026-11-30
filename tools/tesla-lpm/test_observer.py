import unittest
from datetime import datetime, timezone
from location import Home
from mqtt_probe import Collector
from dry_run import Simulator
from observer import sanitized_report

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
    def test_no_private_details(self):
        c=Collector(Home(39.9,32.8,150),1)
        c.consume(c.prefix+'vin',b'5YJ11111111111111',retained=True,now_mono=10)
        r=sanitized_report(c,Simulator(c),100,
                           datetime(2026,11,30,tzinfo=timezone.utc))
        self.assertNotIn('5YJ11111111111111',str(r))
        self.assertNotIn('password',str(r))

if __name__=='__main__':
    unittest.main()
