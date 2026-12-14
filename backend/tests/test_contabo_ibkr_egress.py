"""Offline OPS-4.2 policy regression tests."""
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location(
    "ibkr_egress", Path(__file__).resolve().parents[2] / "deploy/contabo/ibkr_egress.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def networks():
    return [
        {"Name": name, "Driver": "bridge", "Scope": "local",
         "Internal": name == m.BROKER, "EnableIPv6": False,
         "Options": {"com.docker.network.bridge.name": bridge,
                     "com.docker.network.bridge.enable_icc": "false"},
         "Containers": {}, "IPAM": {"Config": [{"Subnet": f"172.{30+i}.0.0/24"}]}}
        for i, (name, bridge) in enumerate(m.BRIDGES.items())
    ]


class EgressContract(unittest.TestCase):
    def test_empty_topology(self):
        m.validate_networks(networks())

    def test_bad_topology(self):
        for key, value in (("Internal", False), ("EnableIPv6", True),
                           ("Driver", "host"), ("Scope", "swarm"),
                           ("Containers", {"foreign": {}}), ("Options", {})):
            with self.subTest(key=key):
                n = networks()
                n[0][key] = value
                with self.assertRaises(ValueError):
                    m.validate_networks(n)
        n = networks()
        n[1]["IPAM"] = n[0]["IPAM"]
        with self.assertRaises(ValueError):
            m.validate_networks(n)

    def test_empty_policy_denies(self):
        s = m.render([])
        self.assertNotIn("elements =", s)
        for line in ('iifname "olbosibkr1" counter drop',
                     'oifname "olbosibkr1" counter drop',
                     'iifname "olbosibkr0" counter drop',
                     'oifname "olbosibkr0" counter drop',
                     'meta nfproto ipv6 counter drop',
                     'hook input', 'hook output', 'hook forward'):
            self.assertIn(line, s)
        self.assertNotIn("flush", s)

    def test_literal_destinations(self):
        # Synthetic public address for rendering only; never contact it.
        r = {"hostname": "ndc1.ibllc.com", "ipv4": "8.8.8.8"}
        s = m.render([r, r])
        self.assertIn("elements = { 8.8.8.8 }", s)
        self.assertIn("tcp dport { 4000, 4001 }", s)
        self.assertNotIn("443", s)
        for addr in ("0.0.0.0", "127.0.0.1", "10.0.0.1", "169.254.169.254",
                     "224.0.0.1", "::1", "8.8.8.0/24", "8.8.8.8; flush"):
            with self.subTest(addr=addr), self.assertRaises(ValueError):
                m.render([{**r, "ipv4": addr}])
        with self.assertRaises(ValueError):
            m.render([{**r, "hostname": "example.com"}])

    def test_gateway_attachment_drift(self):
        n = networks()
        for i, net in enumerate(n):
            net["Id"] = str(i)
            net["Containers"] = {"gateway": {}}
        c = {"Id": "gateway", "NetworkSettings": {"Networks": {
            net["Name"]: {"NetworkID": net["Id"]} for net in n}},
            "HostConfig": {"CapDrop": ["NET_ADMIN", "NET_RAW"]}}
        m.validate_gateway(n, c)
        c["NetworkSettings"]["Networks"]["extra"] = {}
        with self.assertRaises(ValueError):
            m.validate_gateway(n, c)

    def test_l2_and_broker_priority(self):
        s = m.render([])
        self.assertIn("table bridge olbos_ibkr_l2", s)
        self.assertIn("meta ibrname", s)
        self.assertLess(s.index('oifname "olbosibkr0" counter drop'),
                        s.index('tcp dport'))
