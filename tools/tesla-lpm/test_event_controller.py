import unittest
from datetime import datetime, timezone
from dataclasses import replace
from event_controller import plan_park
from hybrid_safety import Evidence as Pos
from park_event import Evidence as Park
from location import Home

NOW=datetime(2026,12,1,9,tzinfo=timezone.utc)
HOME=Home(39.9,32.8,200)
PARK=Park('online',300,419,False,400,800,15,15)
POS=Pos('online',300,419,39.9,32.8,0.,83,False,15,False)
class ControllerTests(unittest.TestCase):
    def plan(self,p=PARK,pos=POS,now=NOW):
        return plan_park(p,pos,HOME,now=now,car_id=1)
    def test_home_plan(self):
        p=self.plan()
        self.assertEqual(p.place,"Home")
        self.assertEqual(p.event_id,"teslamate-car-1-drive-15")
    def test_away_plan(self):
        p=self.plan(pos=replace(POS,latitude=40.0))
        self.assertEqual(p.place,"Away")
    def test_active_drive_blocks(self):
        self.assertIsNone(self.plan(pos=replace(POS,active_drive=True)).event_id)
    def test_conflicting_position_id_blocks(self):
        self.assertIsNone(self.plan(pos=replace(POS,drive_id=123)).event_id)
    def test_recent_state_blocks(self):
        self.assertIsNone(self.plan(p=replace(PARK,state_age_s=20)).event_id)
    def test_old_drive_blocks(self):
        self.assertIsNone(self.plan(p=replace(PARK,last_drive_end_age_s=1500)).event_id)
    def test_speed_blocks(self):
        self.assertIsNone(self.plan(pos=replace(POS,speed=3)).event_id)
    def test_unknown_speed_blocks(self):
        self.assertIsNone(self.plan(pos=replace(POS,speed=None)).event_id)
    def test_gps_boundary_blocks(self):
        self.assertIsNone(self.plan(pos=replace(POS,latitude=39.9018)).event_id)
    def test_missing_gps_blocks(self):
        self.assertIsNone(self.plan(pos=replace(POS,latitude=None)).event_id)
    def test_summer_blocks(self):
        self.assertIsNone(self.plan(now=NOW.replace(month=7)).event_id)
    def test_drive_identity(self):
        self.assertNotEqual(self.plan().event_id,self.plan(p=replace(PARK,last_drive_id=16,
                               latest_position_drive_id=16)).event_id)

if __name__=="__main__":unittest.main()
