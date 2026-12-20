"""Offline tests for the private backend-to-Gateway L2 candidate. Applies nothing."""
import copy
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "deploy" / "contabo"))
import ibkr_private_path as p


def inv():
    return {role: dict(id=str(i) * 64, network="a" * 64, endpoint=str(i + 2) * 64,
                       veth=role + "h", mac=f"02:00:00:00:00:0{i}", ip=f"10.45.0.{i + 1}")
            for role, i in (("backend", 1), ("gateway", 2))}


class PrivatePathRender(unittest.TestCase):
    def test_exactly_the_intended_rules_in_order(self):
        text = p.render(inv(), inv())
        lines = [x.strip() for x in text.splitlines()]
        self.assertEqual(lines[:3], ["table bridge olbos_ibkr_l2", "delete table bridge olbos_ibkr_l2",
                                     "table bridge olbos_ibkr_l2 {"])
        accepts = [x for x in lines if x.endswith("counter accept")]
        self.assertEqual(len(accepts), 6)
        drops = [x for x in lines if x.endswith("counter drop")]
        self.assertEqual(len(drops), 2)
        self.assertTrue(lines.index(accepts[-1]) < lines.index(drops[0]))  # drops come last
        self.assertIn('{ "olbosibkr0", "olbosibkr1" }', text)
        # Only TCP 4004, only backend->gateway may open a connection.
        self.assertEqual(sum("tcp dport 4004 ct state { new, established }" in x for x in accepts), 1)
        self.assertEqual(sum("tcp sport 4004 ct state established" in x for x in accepts), 1)
        for x in accepts:
            self.assertNotIn("udp", x)
            self.assertNotIn("ip6", x)
        self.assertFalse(p.ACTIVATION_AUTHORIZED)

    def test_every_accept_pins_both_interfaces_and_macs_or_arp_identity(self):
        for line in p.render(inv(), inv()).splitlines():
            if line.strip().endswith("counter accept"):
                self.assertIn("iifname", line)
                self.assertIn("oifname", line)
                self.assertIn("ether saddr 02:00:00:00:00:0", line)
                self.assertTrue(("arp saddr ip" in line and "arp saddr ether" in line)
                                or ("ip saddr" in line and "ether daddr" in line))

    def test_arp_replies_pin_both_ends_requests_pin_sender(self):
        text = p.render(inv(), inv())
        replies = [x for x in text.splitlines() if "arp operation reply" in x]
        self.assertEqual(len(replies), 2)
        for line in replies:
            self.assertIn("ether daddr", line)
            self.assertIn("arp daddr ether", line)

    def test_drift_and_malformed_inventory_refuse(self):
        for role in ("backend", "gateway"):
            for key in inv()[role]:
                actual = copy.deepcopy(inv())
                actual[role][key] = "changed"
                with self.subTest(role=role, key=key), self.assertRaises(ValueError):
                    p.render(inv(), actual)
            with self.assertRaises(ValueError):
                p.render(inv(), {k: v for k, v in inv().items() if k != role})
        extra = inv()
        extra["stranger"] = extra["backend"]
        with self.assertRaises(ValueError):
            p.render(extra, extra)
        for bad in (None, [], {}, "x"):
            with self.assertRaises(ValueError):
                p.render(bad, inv())
        same = inv()
        same["gateway"]["ip"] = same["backend"]["ip"]
        with self.assertRaises(ValueError):
            p.render(same, same)
        bad_ip = inv()
        bad_ip["backend"]["ip"] = "192.168.1.5"
        with self.assertRaises(ValueError):
            p.render(bad_ip, bad_ip)
        injected = inv()
        injected["backend"]["veth"] = 'x"; accept #'
        with self.assertRaises(ValueError):
            p.render(injected, injected)

    @unittest.skipUnless(shutil.which("nft"), "nft absent")
    def test_nft_accepts_the_syntax(self):
        # Check-only (-c). If the kernel/user cannot run nft at all this is a
        # skip reported by the lab in CI, which runs it for real and fails.
        with tempfile.TemporaryDirectory() as d:
            f = pathlib.Path(d) / "p.nft"
            f.write_text(p.render(inv(), inv()))
            r = subprocess.run(["unshare", "-n", "nft", "-c", "-f", str(f)], capture_output=True, text=True)
            # Kernel capability gaps ("Protocol error"/"Operation not supported"
            # for ct or ibrname) are not syntax errors; any other error fails.
            if "unshare failed" in r.stderr:  # unprivileged runner; the CI lab runs nft -c as root
                self.skipTest("cannot create a network namespace unprivileged")
            errors = [x for x in r.stderr.splitlines() if "Error:" in x]
            if errors and all(("Protocol error" in x or "Operation not supported" in x
                               or "Operation not permitted" in x) for x in errors):
                self.skipTest("kernel lacks nft features here: " + errors[0][-60:])
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_lab_is_wired_into_ci_and_is_isolated(self):
        root = pathlib.Path(__file__).resolve().parents[2]
        ci = (root / ".github/workflows/ci.yml").read_text()
        self.assertIn("unshare --net --mount --propagation private python3 deploy/contabo/ibkr_private_path_lab.py", ci)
        lab = (root / "deploy/contabo/ibkr_private_path_lab.py").read_text()
        self.assertIn("isolated outer network namespace required", lab)
        self.assertNotIn('"neigh", "replace"', lab)  # real ARP, no static neighbours
        for needle in ("backend learned a wrong gateway MAC", "apply(rules)\n        apply(rules)",
                       '"gateway", ADDR["backend"], 4004, False'):
            self.assertIn(needle, lab)
        # Nothing in the rendering module can apply rules or start anything.
        mod = (root / "deploy/contabo/ibkr_private_path.py").read_text()
        for banned in ("subprocess", "os.system", "socket", "docker "):
            self.assertNotIn(banned, mod)


if __name__ == "__main__":
    unittest.main()
