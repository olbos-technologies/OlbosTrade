import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "deploy" / "contabo"))
from ibkr_egress import BROKER, EGRESS, BRIDGES, validate_networks
from ibkr_private_candidate import candidate


class TestPrivatePath(unittest.TestCase):
    def setUp(self):
        self.plan = {}
        self.net = dict(Name=BROKER, Id="f"*64, Driver="bridge", Scope="local", Internal=True, EnableIPv6=False,
                        Options={"com.docker.network.bridge.name": BRIDGES[BROKER],
                                 "com.docker.network.bridge.enable_icc": "false"}, Containers={},
                        IPAM={"Config": [{"Subnet": "10.42.0.0/24"}]})
        self.egress = dict(Name=EGRESS, Id="e"*64, Driver="bridge", Scope="local", Internal=False, EnableIPv6=False,
                           Options={"com.docker.network.bridge.name": BRIDGES[EGRESS],
                                    "com.docker.network.bridge.enable_icc": "false"},
                           Containers={"3"*64: dict(EndpointID="7"*64, MacAddress="02:00:00:00:01:03", IPv4Address="10.43.0.3/24")},
                           IPAM={"Config": [{"Subnet": "10.43.0.0/24"}]})
        for n, role in enumerate(("backend", "holder"), 2):
            e = dict(id=str(n)*64, network="f"*64, endpoint=str(n+2)*64, veth=f"veth{n}",
                     mac=f"02:00:00:00:00:0{n}", ip=f"10.42.0.{n}")
            self.plan[role] = e
            self.net["Containers"][e["id"]] = dict(EndpointID=e["endpoint"], MacAddress=e["mac"], IPv4Address=e["ip"]+"/24")
        self.seen = copy.deepcopy(self.plan)
        self.opts = dict(mode="container:"+"3"*64, interface="eth1", writes=False, execution=False)

    def render(self, **changes):
        return candidate(self.plan, self.seen, [self.net, self.egress], **{**self.opts, **changes})

    def test_one_way_and_no_remote_destinations(self):
        result = self.render()
        self.assertIs(result["activation"], False)
        for policy in (result["namespace"], result["bridge"]):
            self.assertIn("ip saddr 10.42.0.2 ip daddr 10.42.0.3 tcp dport 4004 ct state { new, established }", policy)
            self.assertIn("ip saddr 10.42.0.3 ip daddr 10.42.0.2 tcp sport 4004 ct state established", policy)
        self.assertNotIn("elements =", result["namespace"])
        self.assertIn("policy drop", result["namespace"])
        self.assertIn("delete table bridge olbos_ibkr_l2", result["bridge"])
        self.assertNotIn("ops46_endpoint", result["bridge"])
        self.assertEqual(result["bridge"].count("arp operation"), 4)

    def test_refuse_unsafe_inputs(self):
        for change in [dict(mode="host"), dict(interface="lo"), dict(writes=True), dict(execution=True), dict(writes=0)]:
            with self.assertRaises(ValueError):
                self.render(**change)

    def test_refuse_extra_members_and_identity_drift(self):
        for network in (self.net, self.egress):
            network["Containers"]["other"] = {}
            with self.assertRaises(ValueError):
                self.render()
            del network["Containers"]["other"]
        for key in self.seen["backend"]:
            self.seen["backend"][key] = "changed"
            with self.assertRaises(ValueError):
                self.render()
            self.seen = copy.deepcopy(self.plan)

    def test_refuse_bad_network(self):
        for network in (self.net, self.egress):
            for k, v in [("Internal", not network["Internal"]), ("EnableIPv6", True), ("Id", "f"*64 if network is self.egress else "0"*64)]:
                saved, network[k] = network[k], v
                with self.assertRaises(ValueError):
                    self.render()
                network[k] = saved
            saved = network.pop("Options")
            with self.assertRaises(ValueError):
                self.render()
            network["Options"] = saved
        self.net["Containers"]["2"*64]["IPv4Address"] = "10.42.0.2/16"
        with self.assertRaises(ValueError):
            self.render()
        del self.net["Containers"]["2"*64]["MacAddress"]
        with self.assertRaises(ValueError):
            self.render()

    def test_legacy_network_validator_does_not_allow_backend(self):
        with self.assertRaises(ValueError):
            validate_networks([self.net, self.egress], "3"*64)
        del self.net["Containers"]["2"*64]
        validate_networks([self.net, self.egress], "3"*64)

    def test_overlapping_subnets_and_egress_identity(self):
        self.egress["IPAM"]["Config"][0]["Subnet"] = "10.42.0.0/24"
        with self.assertRaises(ValueError):
            self.render()
        self.egress["IPAM"]["Config"][0]["Subnet"] = "10.43.0.0/24"
        self.egress["Containers"]["3"*64]["EndpointID"] = "4"*64
        with self.assertRaises(ValueError):
            self.render()

    def test_malformed_network_shapes_and_egress_records(self):
        for key, value in [("Options", None), ("IPAM", None), ("IPAM", {"Config":[{}]}),
                           ("Id", "not-an-id"), ("Containers", [])]:
            saved, self.egress[key] = self.egress[key], value
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    self.render()
            self.egress[key] = saved
        remote = self.egress["Containers"]["3"*64]
        for key, value in [("MacAddress", "not-a-mac"), ("EndpointID", "not-an-id"),
                           ("IPv4Address", "10.43.0.3/16"), ("IPv6Address", "::1")]:
            saved = remote.get(key)
            had = key in remote
            remote[key] = value
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    self.render()
            if had:
                remote[key] = saved
            else:
                del remote[key]
