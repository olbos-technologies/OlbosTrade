"""Offline contract checks: not proof of real packet delivery."""
import copy
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "deploy/contabo"))
import ibkr_br_netfilter_candidate as c
import ibkr_egress as e
import ibkr_private_path as p


def pair():
    return {
        "backend": dict(id="a"*64, network="b"*64, endpoint="c"*64, veth="vethback",
                        mac="02:00:00:00:00:01", ip="10.250.240.20"),
        "gateway": dict(id="d"*64, network="b"*64, endpoint="e"*64, veth="vethhold",
                        mac="02:00:00:00:00:02", ip="10.250.240.10"),
    }


class CandidateTests(unittest.TestCase):
    def test_only_two_exact_directional_permits_then_drop(self):
        expected = pair()
        plan = c.render([], expected, copy.deepcopy(expected))
        self.assertIs(plan["activation_authorized"], False)
        self.assertEqual(plan["docker_user_hook"],
                         ["-i", "olbosibkr0", "-o", "olbosibkr0", "-j", "OLBOS_IBKR_BRIDGE"])
        rules = plan["owned_chain_rules"]
        self.assertEqual(rules, [
            ["-i", "olbosibkr0", "-o", "olbosibkr0", "-m", "physdev", "--physdev-is-bridged",
             "--physdev-in", "vethback", "--physdev-out", "vethhold", "-s", "10.250.240.20/32",
             "-d", "10.250.240.10/32", "-p", "tcp", "--dport", "4004", "-m", "conntrack",
             "--ctstate", "NEW,ESTABLISHED", "--ctdir", "ORIGINAL", "-j", "ACCEPT"],
            ["-i", "olbosibkr0", "-o", "olbosibkr0", "-m", "physdev", "--physdev-is-bridged",
             "--physdev-in", "vethhold", "--physdev-out", "vethback", "-s", "10.250.240.10/32",
             "-d", "10.250.240.20/32", "-p", "tcp", "--sport", "4004", "-m", "conntrack",
             "--ctstate", "ESTABLISHED", "--ctdir", "REPLY", "-j", "ACCEPT"],
            ["-j", "DROP"],
        ])
        self.assertEqual(plan["l2_guard"], p.render(expected, expected))

    def test_only_two_lines_added_to_existing_inet_guard(self):
        expected = pair()
        for records in ([], [{"hostname": "cdc1.ibllc.com", "ipv4": "8.17.22.31"}]):
            with self.subTest(records=records):
                original = e.render(records).split("table bridge ", 1)[0]
                rendered = c.render(records, expected, expected)["inet_guard"]
                lines = rendered.splitlines(keepends=True)
                added = [l for l in lines if 'iifname "olbosibkr0" oifname "olbosibkr0"' in l]
                self.assertEqual(len(added), 2)
                self.assertEqual(added[0].strip(), 'iifname "olbosibkr0" oifname "olbosibkr0" ip saddr 10.250.240.20 ip daddr 10.250.240.10 tcp dport 4004 ct state { new, established } ct direction original counter accept')
                self.assertEqual(added[1].strip(), 'iifname "olbosibkr0" oifname "olbosibkr0" ip saddr 10.250.240.10 ip daddr 10.250.240.20 tcp sport 4004 ct state established ct direction reply counter accept')
                self.assertEqual("".join(l for l in lines if l not in added), original)
                self.assertLess(rendered.index(added[1]), rendered.index('iifname "olbosibkr0" counter drop'))

    def test_identity_drift_and_third_peer_refused(self):
        for key, value in (("id", "f"*64), ("network", "f"*64), ("endpoint", "f"*64),
                           ("ip", "10.250.240.99"), ("veth", "vethnew"),
                           ("mac", "02:00:00:00:00:ff")):
            with self.subTest(key=key):
                expected, actual = pair(), pair()
                actual["gateway"][key] = value
                with self.assertRaises(ValueError):
                    c.render([], expected, actual)
        actual = pair()
        actual["third"] = copy.deepcopy(actual["gateway"])
        with self.assertRaises(ValueError):
            c.render([], pair(), actual)

    def test_refuses_bridge_as_endpoint_and_invalid_input(self):
        for key, value in (("veth", "olbosibkr0"), ("veth", "olbosibkr1"),
                           ("veth", "x;drop"), ("ip", "8.8.8.8"),
                           ("ip", "10.250.240.10")):
            with self.subTest(key=key, value=value):
                expected = pair()
                expected["backend"][key] = value
                with self.assertRaises(ValueError):
                    c.render([], expected, expected)

    def test_current_live_apply_builder_does_not_use_candidate(self):
        root = pathlib.Path(__file__).resolve().parents[2]
        existing = (root / "deploy/contabo/firewall_apply.py").read_text()
        self.assertIn("def build_texts(", existing)
        self.assertNotIn("ibkr_br_netfilter_candidate", existing)
        self.assertIn("APPLY_ENABLED = False", existing)


if __name__ == "__main__":
    unittest.main()
