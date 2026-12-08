import unittest
from copy import deepcopy
from datetime import datetime, timezone
from live_guard import evaluate_live
from location import Home

NOW=datetime(2026,12,1,7,tzinfo=timezone.utc)
HOME=Home(39.9,32.8,150)
def payload():
    stamp=int(NOW.timestamp()*1000)
    return {"response":{
      "drive_state":{"timestamp":stamp,"shift_state":None,"speed":0,"latitude":39.9,"longitude":32.8},
      "charge_state":{"timestamp":stamp,"battery_level":83},
      "climate_state":{"timestamp":stamp,"is_climate_on":False,"is_preconditioning":False,"climate_keeper_mode":"off"},
      "vehicle_state":{"timestamp":stamp,"is_user_present":False,"sentry_mode":False,
                       "df":0,"dr":0,"pf":0,"pr":0,"ft":0,"rt":0}
    }}
def evaluate(p,**kwargs):
    return evaluate_live(p,HOME,now=kwargs.pop("now",NOW),db_online=kwargs.pop("db_online",True),
                         no_active_drive=kwargs.pop("no_active_drive",True),
                         trusted_place=kwargs.pop("trusted_place",None),
                         allow_home_sentry=kwargs.pop("allow_home_sentry",False))
class TestLiveGuard(unittest.TestCase):
    def test_home_on(self):self.assertEqual(evaluate(payload()).target,"on")
    def test_away_25_off(self):
        p=payload();p["response"]["drive_state"]["latitude"]=40.
        self.assertEqual(evaluate(p).target,"off")
    def test_away_24_on(self):
        p=payload();p["response"]["drive_state"]["latitude"]=40.
        p["response"]["charge_state"]["battery_level"]=24
        self.assertEqual(evaluate(p).target,"on")
    def test_absent_safety_blocks(self):
        for name in ("drive_state","charge_state","climate_state","vehicle_state"):
            p=payload();del p["response"][name]
            self.assertIsNone(evaluate(p).target,name)
    def test_old_blocks(self):
        for name in ("drive_state","charge_state","climate_state","vehicle_state"):
            p=payload();p["response"][name]["timestamp"]-=181000
            self.assertIsNone(evaluate(p).target,name)
    def test_150_second_park_delay_still_accepts_live_blocks(self):
        p=payload()
        for x in p["response"].values():
            x["timestamp"]-=160000
        self.assertEqual(evaluate(p).target,"on")

    def test_drive_block_missing_is_distinguished_from_stale(self):
        p=payload()
        del p["response"]["drive_state"]
        missing=evaluate(p)
        self.assertIsNone(missing.target)
        self.assertIn("blok eksik: drive_state", missing.reason)
        p=payload()
        p["response"]["drive_state"]["timestamp"]-=190000
        stale=evaluate(p)
        self.assertIsNone(stale.target)
        self.assertIn("blok eski: drive_state", stale.reason)
        self.assertIn("190 saniye", stale.reason)

    def test_drive_block_timestamp_missing_is_distinct(self):
        p=payload()
        del p["response"]["drive_state"]["timestamp"]
        result=evaluate(p)
        self.assertIsNone(result.target)
        self.assertIn("zaman damgasi eksik: drive_state", result.reason)

    def test_future_drive_timestamp_rejected(self):
        p=payload()
        p["response"]["drive_state"]["timestamp"]+=10000
        result=evaluate(p)
        self.assertIsNone(result.target)
        self.assertIn("gelecekte: drive_state", result.reason)

    def test_no_active_drive(self):self.assertIsNone(evaluate(payload(),no_active_drive=False).target)
    def test_offline(self):self.assertIsNone(evaluate(payload(),db_online=False).target)
    def test_drive_shift(self):
        p=payload();p["response"]["drive_state"]["shift_state"]="D"
        self.assertIsNone(evaluate(p).target)
    def test_speed(self):
        p=payload();p["response"]["drive_state"]["speed"]=2
        self.assertIsNone(evaluate(p).target)
    def test_sentry(self):
        p=payload();p["response"]["vehicle_state"]["sentry_mode"]=True
        self.assertIsNone(evaluate(p).target)
    def test_away_low_battery_sentry_on_blocks_lpm(self):
        # LPM ON turns Sentry OFF; never silently reduce outside security.
        p=payload()
        p["response"]["drive_state"]["latitude"]=40.0
        p["response"]["charge_state"]["battery_level"]=24
        p["response"]["vehicle_state"]["sentry_mode"]=True
        decision=evaluate(p)
        self.assertIsNone(decision.target)
        self.assertIn("Nobetci",decision.reason)

    def test_away_sentry_on_allows_lpm_off(self):
        # LPM OFF does not intentionally disable Sentry security.
        p=payload()
        p["response"]["drive_state"]["latitude"]=40.0
        p["response"]["charge_state"]["battery_level"]=83
        p["response"]["vehicle_state"]["sentry_mode"]=True
        self.assertEqual(evaluate(p).target,"off")

    def test_occupancy_unknown(self):
        p=payload();p["response"]["vehicle_state"]["is_user_present"]=None
        self.assertIsNone(evaluate(p).target)
    def test_door_open(self):
        for name in ("df","dr","pf","pr","ft","rt"):
            p=payload();p["response"]["vehicle_state"][name]=1
            self.assertIsNone(evaluate(p).target,name)
    def test_missing_door(self):
        p=payload();del p["response"]["vehicle_state"]["df"]
        self.assertIsNone(evaluate(p).target)
    def test_climate(self):
        p=payload();p["response"]["climate_state"]["is_climate_on"]=True
        self.assertIsNone(evaluate(p).target)
    def test_keeper_unknown(self):
        p=payload();del p["response"]["climate_state"]["climate_keeper_mode"]
        self.assertIsNone(evaluate(p).target)
    def test_keeper_camp(self):
        p=payload();p["response"]["climate_state"]["climate_keeper_mode"]="camp"
        self.assertIsNone(evaluate(p).target)
    def test_summer(self):
        p=payload();summer=NOW.replace(month=7)
        for x in p["response"].values():x["timestamp"]=int(summer.timestamp()*1000)
        self.assertIsNone(evaluate(p,now=summer).target)
    def test_expired_future(self):
        p=payload();p["response"]["drive_state"]["timestamp"]+=60000
        self.assertIsNone(evaluate(p).target)
    def test_battery_unknown(self):
        p=payload();p["response"]["charge_state"]["battery_level"]=None
        self.assertIsNone(evaluate(p).target)
    def test_verified_park_location_without_live_gps(self):
        p=payload()
        del p["response"]["drive_state"]["latitude"]
        del p["response"]["drive_state"]["longitude"]
        self.assertEqual(evaluate(p,trusted_place="Home").target,"on")
        self.assertIsNone(evaluate(p).target)

    def test_location_disagreement_blocks(self):
        p=payload()
        self.assertIsNone(evaluate(p,trusted_place="Away").target)

    def test_untrusted_location_name_blocks(self):
        p=payload()
        del p["response"]["drive_state"]["latitude"]
        del p["response"]["drive_state"]["longitude"]
        self.assertIsNone(evaluate(p,trusted_place="unknown").target)

    def test_invalid_payload(self):
        self.assertIsNone(evaluate({}).target)

    def test_home_sentry_on_requires_explicit_home_exception(self):
        p=payload()
        p["response"]["vehicle_state"]["sentry_mode"]=True
        self.assertIsNone(evaluate(p, trusted_place="Home").target)
        self.assertEqual(evaluate(p, trusted_place="Home",
                                  allow_home_sentry=True).target, "on")

    def test_home_sentry_unknown_never_bypasses(self):
        p=payload()
        p["response"]["vehicle_state"]["sentry_mode"]=None
        self.assertIsNone(evaluate(p, trusted_place="Home",
                                   allow_home_sentry=True).target)

    def test_home_sentry_exception_cannot_bypass_other_safety(self):
        p=payload()
        p["response"]["vehicle_state"]["sentry_mode"]=True
        p["response"]["vehicle_state"]["df"]=1
        self.assertIsNone(evaluate(p, trusted_place="Home",
                                   allow_home_sentry=True).target)
        p=payload()
        p["response"]["vehicle_state"]["sentry_mode"]=True
        p["response"]["climate_state"]["is_climate_on"]=True
        self.assertIsNone(evaluate(p, trusted_place="Home",
                                   allow_home_sentry=True).target)

    def test_home_sentry_exception_disallowed_outside_home(self):
        p=payload()
        p["response"]["drive_state"]["latitude"]=40.0
        p["response"]["charge_state"]["battery_level"]=24
        p["response"]["vehicle_state"]["sentry_mode"]=True
        self.assertIsNone(evaluate(p, trusted_place="Away",
                                   allow_home_sentry=True).target)

    def test_home_sentry_exception_requires_trusted_home(self):
        p=payload()
        p["response"]["vehicle_state"]["sentry_mode"]=True
        self.assertIsNone(evaluate(p, allow_home_sentry=True).target)

if __name__=="__main__":unittest.main()
