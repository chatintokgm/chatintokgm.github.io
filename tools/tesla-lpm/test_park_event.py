import unittest
from dataclasses import replace
from park_event import Evidence, assess, decode

BASE=Evidence('online',300,419,False,400,800,15,15)
class Tests(unittest.TestCase):
    def check(self, **kw):
        return assess(replace(BASE,**kw))['park_olayi']
    def test_recent_end(self): self.assertNotEqual(self.check(),'DOGRULANMADI')
    def test_7min_old_position(self): self.assertNotEqual(self.check(position_age_s=419),'DOGRULANMADI')
    def test_old_drive(self): self.assertEqual(self.check(last_drive_end_age_s=2000),'DOGRULANMADI')
    def test_open_drive(self): self.assertEqual(self.check(active_drive=True),'DOGRULANMADI')
    def test_unfinished_drive_diagnostic(self):
        report=assess(replace(BASE,active_drive=True,last_drive_end_age_s=None))
        self.assertTrue(report['aktif_surus_kaydi'])
        self.assertFalse(report['son_surus_kapandi'])
        self.assertIn('bitmemis',report['neden'])
        self.assertEqual(report['lpm_komutu'],'GONDERILMEDI')
    def test_no_active_drive_diagnostic(self):
        report=assess(BASE)
        self.assertIs(report['aktif_surus_kaydi'],False)
        self.assertTrue(report['son_surus_kapandi'])
        self.assertTrue(report['pozisyon_son_suruse_ait'])
    def test_unknown_drive_diagnostic(self):
        report=assess(replace(BASE,active_drive=None))
        self.assertEqual(report['aktif_surus_kaydi'],'bilinmiyor')
        self.assertEqual(report['park_olayi'],'DOGRULANMADI')
    def test_unknown_drive(self): self.assertEqual(self.check(active_drive=None),'DOGRULANMADI')
    def test_recent_drive_end(self): self.assertEqual(self.check(last_drive_end_age_s=30),'DOGRULANMADI')
    def test_old_gps(self): self.assertEqual(self.check(position_age_s=1500),'DOGRULANMADI')
    def test_gps_before_park(self): self.assertEqual(self.check(position_age_s=700,last_drive_end_age_s=400),'DOGRULANMADI')
    def test_gps_after_park_does_not_block(self):
        self.assertNotEqual(self.check(position_age_s=10,last_drive_end_age_s=500),'DOGRULANMADI')
    def test_other_drive(self): self.assertEqual(self.check(latest_position_drive_id=16),'DOGRULANMADI')
    def test_null_drive_on_position(self): self.assertNotEqual(self.check(latest_position_drive_id=None),'DOGRULANMADI')
    def test_bad_drive_times(self): self.assertEqual(self.check(last_drive_start_age_s=100),'DOGRULANMADI')
    def test_offline(self): self.assertEqual(self.check(state='offline'),'DOGRULANMADI')
    def test_no_drive(self): self.assertEqual(self.check(last_drive_id=None),'DOGRULANMADI')
    def test_unknown_state(self): self.assertEqual(self.check(state=None),'DOGRULANMADI')
    def test_missing_end(self): self.assertEqual(self.check(last_drive_end_age_s=None),'DOGRULANMADI')
    def test_no_sensitive_data(self):
        self.assertNotIn('latitude',str(assess(BASE)))
        self.assertNotIn('vin',str(assess(BASE)))
    def test_json_wrong_type(self):
        with self.assertRaises(ValueError): decode('[]')
    def test_json_invalid(self):
        with self.assertRaises(ValueError): decode('invalid')
    def test_bool_wrong_type(self): self.assertIsNone(decode('{"active_drive":"false"}').active_drive)
    def test_negative_age(self): self.assertIsNone(decode('{"state_age_s":-1}').state_age_s)
