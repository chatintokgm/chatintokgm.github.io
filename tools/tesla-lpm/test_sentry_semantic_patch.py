"""Regression tests for preserving locally-modified LPM source (no Fleet calls)."""
import ast
import tempfile
import unittest
from pathlib import Path

from sentry_semantic_patch import (
    PatchRejected, patch_event_controller, patch_live_guard, patch_stage,
)

LIVE = '''\
from dataclasses import dataclass
@dataclass(frozen=True)
class LiveDecision:
    target: str | None
    reason: str
def evaluate_live(payload, home, *, now, db_online, no_active_drive,
                  trusted_place: str | None = None) -> LiveDecision:
    target = "on"
    place = trusted_place
    vehicle = payload["vehicle_state"]
    def block(reason):
        return LiveDecision(None, reason)
    if target == 'on':
        if vehicle.get("sentry_mode") is not False:
            return block("Nobetci Modu acik veya bilinmiyor")
    return LiveDecision(target, "OK")
'''

CONTROLLER = '''\
from datetime import datetime, timezone
from dataclasses import dataclass
def execute_once(*, now, car_id, request_execution):
    # A local-only location fix may change the original file context.
    location_fix_applied = True
    if not budget.reserve(plan.event_id, "data", now):
        return "budget_blocked"
    status, payload = get_json(url, token)
    checked_at = now
    live = evaluate_live(payload, home, now=checked_at,
                         db_online=True, no_active_drive=True,
                         trusted_place=plan.place)
    if live.target is None:
        return "blocked"
    current_park = query(car_id)
    current_pos = read_evidence(car_id)
    recheck = plan_park(current_park, current_pos, home, now=now, car_id=car_id)
    if recheck.event_id != plan.event_id or recheck.place != plan.place:
        return "moved"
    outcome = send_once(decision=live, expected_target=live.target,
                        event_id=plan.event_id, now=now, budget=budget)
    return outcome
'''


class SemanticPatchTests(unittest.TestCase):
    def test_patch_compiles_and_preserves_location_fix(self):
        l = patch_live_guard(LIVE)
        c = patch_event_controller(CONTROLLER)
        compile(l, "live_guard.py", "exec")
        compile(c, "event_controller.py", "exec")
        self.assertIn("location_fix_applied = True", c)
        self.assertIn("trusted_place=plan.place", c)
        self.assertIn("allow_home_sentry=plan.place == 'Home'", c)
        self.assertIn("sentry_proves_lpm_off", c)
        self.assertLess(c.index("recheck.event_id"), c.index("if sentry_proves_lpm_off("))
        self.assertIn("allow_home_sentry: bool = False", l)

    def test_recheck_missing_fails_closed(self):
        with self.assertRaises(PatchRejected):
            patch_event_controller(CONTROLLER.replace(
                "recheck.event_id != plan.event_id or recheck.place != plan.place",
                "recheck.event_id != plan.event_id"))

    def test_untrusted_home_fails_closed(self):
        with self.assertRaises(PatchRejected):
            patch_event_controller(CONTROLLER.replace(
                "trusted_place=plan.place", "trusted_place='Home'"))

    def test_removed_budget_fails_closed(self):
        with self.assertRaises(PatchRejected):
            patch_event_controller(CONTROLLER.replace(
                'budget.reserve(plan.event_id, "data", now)',
                'budget.is_ready(plan.event_id)'))

    def test_removed_sentry_guard_fails_closed(self):
        with self.assertRaises(PatchRejected):
            patch_live_guard(LIVE.replace(
                'vehicle.get("sentry_mode") is not False',
                'vehicle.get("sentry_mode") is True'))

    def test_unknown_sentry_never_allowed(self):
        body = patch_live_guard(LIVE)
        env = {}
        exec(body, env)
        from datetime import datetime, timezone
        now = datetime(2026, 12, 8, tzinfo=timezone.utc)
        evaluate = env["evaluate_live"]
        for sentry in (None, "true"):
            with self.subTest(sentry=sentry):
                self.assertIsNone(evaluate({"vehicle_state":{"sentry_mode":sentry}},
                                           None,now=now,db_online=True,
                                           no_active_drive=True,trusted_place="Home",
                                           allow_home_sentry=True).target)
        self.assertEqual(evaluate({"vehicle_state":{"sentry_mode":True}},
                                  None,now=now,db_online=True,
                                  no_active_drive=True,trusted_place="Home",
                                  allow_home_sentry=True).target, "on")

    def test_atomic_stage_preflight(self):
        with tempfile.TemporaryDirectory() as d:
            a = Path(d)
            (a / "live_guard.py").write_text(LIVE)
            (a / "event_controller.py").write_text(CONTROLLER)
            patch_stage(a)
            self.assertIn("allow_home_sentry", (a / "live_guard.py").read_text())
            self.assertIn("sentry_proves_lpm_off", (a / "event_controller.py").read_text())
            with self.assertRaises(PatchRejected):
                patch_stage(a)


if __name__ == "__main__":
    unittest.main()
