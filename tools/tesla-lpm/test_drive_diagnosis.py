import unittest
from drive_diagnosis import DriveStatus, decode, interpret, DiagnosisError


def sample(count=0):
    return DriveStatus("online", count, 48., 120., 7., 0., False)


class DiagnosisTests(unittest.TestCase):
    def test_no_open_drive(self):
        report=interpret(sample())
        self.assertIn("bulunmuyor",report["degerlendirme"])
    def test_open_drive_blocks(self):
        report=interpret(sample(1))
        self.assertIn("komutu engellenir",report["degerlendirme"])
        self.assertEqual(report["lpm_komutu"],"GONDERILMEDI")
    def test_multiple_drives_blocks(self):
        self.assertIn("engellenir",interpret(sample(3))["degerlendirme"])
    def test_unknown_drive_fails_closed(self):
        self.assertIn("komut yasak",interpret(sample(None))["degerlendirme"])
    def test_private_data_hidden(self):
        data=str(interpret(sample(1))).lower()
        self.assertNotIn("latitude",data)
        self.assertNotIn("longitude",data)
        self.assertNotIn("vin",data)
    def test_no_db_edit(self):
        self.assertFalse(interpret(sample(1))["teslamate_veritabani_degistirildi"])
    def test_valid_decode(self):
        x=decode('{"state":"online","open_drive_count":1,"last_position_speed":0}')
        self.assertEqual(x.open_drive_count,1)
        self.assertEqual(x.last_position_speed,0)
    def test_unknown_state(self):
        self.assertIsNone(decode('{"state":"unknown","open_drive_count":0}').state)
    def test_bad_json(self):
        with self.assertRaises(DiagnosisError): decode("no")
    def test_bad_json_type(self):
        with self.assertRaises(DiagnosisError): decode("[]")
    def test_negative_duration(self):
        self.assertIsNone(decode('{"newest_open_drive_age_min":-10}').newest_open_drive_age_min)
    def test_negative_speed(self):
        self.assertIsNone(decode('{"last_position_speed":-1}').last_position_speed)
    def test_boolean_count(self):
        self.assertIsNone(decode('{"open_drive_count":true}').open_drive_count)
    def test_null_link(self):
        self.assertIsNone(decode('{"position_linked_to_open_drive":null}').position_linked_to_open_drive)


if __name__ == "__main__":
    unittest.main()
