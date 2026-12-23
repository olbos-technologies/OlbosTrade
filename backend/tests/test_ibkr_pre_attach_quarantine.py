"""Offline guarantees for the quarantine renderer; real packet proof is in CI."""
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "deploy" / "contabo"))
import ibkr_pre_attach_quarantine as q


class QuarantineTests(unittest.TestCase):
    def test_separate_tables_and_no_permits(self):
        text = q.render()
        self.assertFalse(q.ACTIVATION_AUTHORIZED)
        self.assertEqual(text, q.render())
        for family in ("inet", "bridge"):
            self.assertEqual(text.count(f"delete table {family} {q.TABLE}\n"), 1)
            self.assertEqual(text.count(f"table {family} {q.TABLE} {{"), 1)
        self.assertNotIn("flush", text)
        self.assertNotIn("counter accept", text)
        self.assertNotIn("ct state", text)
        self.assertEqual(text.count("policy accept;"), 6)

    def test_exact_scoped_drops_in_all_directions(self):
        text = q.render()
        pair = '{ "olbosibkr0", "olbosibkr1" }'
        for key in ("iifname", "oifname", "meta ibrname", "meta obrname"):
            self.assertEqual(text.count(f"{key} {pair} counter drop"), 2)
        self.assertEqual(text.count("counter drop"), 8)
        for hook in ("input", "output", "forward"):
            for priority in (-310, -350):
                self.assertIn(f"hook {hook} priority {priority};", text)

    def test_only_lab_uses_renderer_and_the_unused_lock_stays_off(self):
        deploy = ROOT / "deploy" / "contabo"
        for file, lock in (("firewall_apply.py", "APPLY_ENABLED = False"),
                           ("gateway_start.py", "START_ENABLED = True")):
            source = (deploy / file).read_text()
            self.assertNotIn("ibkr_pre_attach_quarantine", source)
            self.assertIn(lock, source)
        lab = (deploy / "ibkr_br_netfilter_lab.py").read_text()
        self.assertLess(lab.index("apply(quarantine())"), lab.index("idle(names[0], BROKER)"))
        self.assertIn("PASS quarantine overrides scoped permit until lab-only release", lab)
