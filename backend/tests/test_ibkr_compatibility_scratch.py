"""Synthetic scratch runner tests; the real kernel is exercised in the CI lab."""
import dataclasses
import pathlib
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "deploy" / "contabo"))
import ibkr_compatibility_scratch as s
import ibkr_compatibility_plan as p
from test_ibkr_compatibility_plan import fixture


class ScratchTests(unittest.TestCase):
    def setUp(self):
        self.plan = p.prepare(**fixture())
        self.calls = []
        self.output = "-N " + self.plan.owned_chain + "\n" + "".join(
            "-A " + self.plan.owned_chain + " " + " ".join(rule) + "\n"
            for rule in self.plan.owned_rules)

    def run_fake(self, argv, **kw):
        self.calls.append((argv, kw))
        return SimpleNamespace(returncode=0, stdout=self.output)

    def bind(self):
        return s.bind_scratch(self.plan, run=self.run_fake, readlink=lambda _: "net:[1234]")

    def test_exact_disposable_command_and_bound_digest(self):
        owned, digest = self.bind()
        self.assertEqual(owned, self.output)
        self.assertEqual(len(digest), 64)
        argv, kw = self.calls[0]
        self.assertEqual(argv[:3], ["unshare", "--net", "--"])
        self.assertEqual(argv[-4:], ["-I", "-c", s.SCRATCH, "net:[1234]"])
        self.assertEqual(kw["env"], s.SAFE_ENV)
        self.assertIn("not a disposable namespace", s.SCRATCH)
        self.assertIn("unexpected scratch filter", s.SCRATCH)
        self.assertEqual(self.bind()[1], digest)
        self.plan = p.prepare(**dict(fixture(), holder_pid="4243"))
        self.assertNotEqual(self.bind()[1], digest)

    def test_canonical_order_and_tcp_module(self):
        self.output = self.output.replace("--dport 4004", "-m tcp --dport 4004")
        self.output = self.output.replace("NEW,ESTABLISHED", "ESTABLISHED,NEW")
        self.assertEqual(self.bind()[0], self.output)

    def test_refuse_missing_extra_widened_or_reordered_rule(self):
        original = self.output
        lines = original.splitlines()
        for bad in (original.replace("4004", "443"), original.replace("10.250.240.20/32", "0.0.0.0/0"),
                    original.replace("--physdev-is-bridged", ""),
                    original.replace("-j DROP", "-j ACCEPT"),
                    original + "-A OLBOS_IBKR_BRIDGE -j ACCEPT\n",
                    "\n".join([lines[0], lines[2], lines[1], lines[3]]) + "\n"):
            self.output = bad
            with self.assertRaises(ValueError):
                self.bind()

    def test_refuse_plan_tampering_and_failed_scratch(self):
        old = self.plan
        self.plan = dataclasses.replace(old, owned_rules=(("-j", "ACCEPT"), *old.owned_rules[1:]))
        with self.assertRaises(ValueError):
            self.bind()
        self.assertFalse(self.calls)
        self.plan = old
        with self.assertRaises(ValueError):
            s.bind_scratch(old, run=lambda *a, **k: SimpleNamespace(returncode=1, stdout=""),
                           readlink=lambda _: "net:[1234]")
        with self.assertRaises(ValueError):
            s.bind_scratch(old, run=self.run_fake, readlink=lambda _: "unavailable")
        self.assertFalse(self.calls)


if __name__ == "__main__":
    unittest.main()
