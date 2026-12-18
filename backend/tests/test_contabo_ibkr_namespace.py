"""Regression tests for the offline gateway-only namespace policy."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "deploy/contabo"))
from ibkr_namespace_policy import render


class NamespacePolicyTests(unittest.TestCase):
    def test_empty_default_deny(self):
        result = render([])
        self.assertEqual(result.count("policy drop;"), 3)
        self.assertIn("set ibkr4 { type ipv4_addr; }", result)
        self.assertNotIn("elements =", result)

    def test_resolver_denied_before_dnat_and_loopback(self):
        result = render([])
        self.assertIn("hook output priority -150", result)
        for rule in ("ip daddr 127.0.0.11 counter drop",
                     "udp dport 53 counter drop", "tcp dport 53 counter drop"):
            self.assertLess(result.index(rule), result.index('oifname "lo"'))
        self.assertEqual(result.count("meta nfproto ipv6 counter drop"), 2)

    def test_exact_remote_tuples_only(self):
        result = render([{"hostname": "ndc1.ibllc.com", "ipv4": "8.8.8.8"}])
        self.assertIn("elements = { 8.8.8.8 }", result)
        self.assertIn("ip daddr @ibkr4 tcp dport { 4000, 4001 } ct state { new, established }", result)
        self.assertIn("ip saddr @ibkr4 tcp sport { 4000, 4001 } ct state established", result)
        self.assertNotIn("4004", result)
        self.assertNotIn("443", result)

    def test_reject_unapproved_destinations(self):
        for host, address in (("not-ibkr.example", "8.8.8.8"),
                              ("ndc1.ibllc.com", "127.0.0.1"),
                              ("ndc1.ibllc.com", "8.8.8.0/24"),
                              ("ndc1.ibllc.com", "::1")):
            with self.subTest(host=host, address=address), self.assertRaises(ValueError):
                render([{"hostname": host, "ipv4": address}])

    def test_lab_reaches_candidate_and_gateway_stays_locked(self):
        lab = (ROOT / "deploy/contabo/ibkr_network_lab.py").read_text()
        self.assertIn("render_namespace(", lab)
        self.assertIn("PASS independent namespace policy without host guard", lab)
        compose = (ROOT / "docker-compose.coolify.ibkr.yml").read_text()
        self.assertIn("unconditional startup lock remains", compose)
        self.assertIn("Intentionally NO invocation", compose)


if __name__ == "__main__":
    unittest.main()
