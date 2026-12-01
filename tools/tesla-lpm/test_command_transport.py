import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from command_transport import (ENABLE_PHRASE, SendResult, claim_event,
                               command_args, gate_enabled, send_once)
from budget import BudgetLedger
from live_guard import LiveDecision

NOW=datetime(2026,12,1,10,tzinfo=timezone.utc)

class CommandTransportTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)
        self.budget=BudgetLedger(self.root/"budget.sqlite")
    def tearDown(self):
        self.budget.close()
        self.tmp.cleanup()
    def run_blocked(self, decision, target="on"):
        return send_once(decision=decision, expected_target=target,
                         event_id="home-parking-event-20261201", now=NOW,
                         budget=self.budget, gate=self.root/"no-marker",
                         key_path=self.root/"private.pem",
                         claims=self.root/"attempts")
    def test_no_marker_blocks(self):
        self.assertEqual(self.run_blocked(LiveDecision("on","safe")).status,"BLOCKED")
        self.assertEqual(self.budget.total(NOW),0)
    def test_invalid_safety_blocks(self):
        self.assertEqual(self.run_blocked(LiveDecision(None,"unsafe")).status,"BLOCKED")
    def test_mismatched_target_blocks(self):
        self.assertEqual(self.run_blocked(LiveDecision("off","safe")).status,"BLOCKED")
    def test_marker_permissions(self):
        marker=self.root/"enabled"
        marker.write_text(ENABLE_PHRASE)
        marker.chmod(0o644)
        self.assertFalse(gate_enabled(marker))
        marker.chmod(0o600)
        self.assertTrue(gate_enabled(marker))
    def test_marker_text(self):
        marker=self.root/"enabled"
        marker.write_text("enabled")
        marker.chmod(0o600)
        self.assertFalse(gate_enabled(marker))
    def test_symlink_marker(self):
        marker=self.root/"enabled"
        marker.write_text(ENABLE_PHRASE)
        marker.chmod(0o600)
        (self.root/"alias").symlink_to(marker)
        self.assertFalse(gate_enabled(self.root/"alias"))
    def test_event_claim_exactly_once(self):
        event="20261201-home-parking-event"
        self.assertTrue(claim_event(event,self.root/"claims"))
        self.assertFalse(claim_event(event,self.root/"claims"))
    def test_no_event_id(self):
        with self.assertRaises(Exception):
            claim_event("x",self.root/"claims")
    def test_docker_command_shape(self):
        x=command_args("5YJSA1E26JF000001",self.root/"key",self.root/"token","on")
        self.assertIn("--pull=never",x)
        self.assertIn("--read-only",x)
        self.assertEqual(x[-2:],["low-power-mode","on"])
        self.assertNotIn("wake",x)
    def test_invalid_target(self):
        with self.assertRaises(ValueError):
            command_args("5YJSA1E26JF000001",self.root/"key",self.root/"token","toggle")
    def test_disabled_never_starts_docker(self):
        with patch("command_transport.subprocess.run") as execute:
            self.run_blocked(LiveDecision("on","safe"))
            execute.assert_not_called()

if __name__=="__main__":
    unittest.main()
