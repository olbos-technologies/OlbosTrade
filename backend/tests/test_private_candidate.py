import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "deploy" / "contabo"))
from ibkr_private_candidate import BROKER, BRIDGES, candidate


class TestPrivatePath(unittest.TestCase):
    def setUp(self):
        self.plan = {}
        self.net = dict(Name=BROKER, Id="f"*64, Driver="bridge", Scope="local", Internal=True, EnableIPv6=False,
                        Options={"com.docker.network.bridge.name": BRIDGES[BROKER],
                                 "com.docker.network.bridge.enable_icc": "false"}, Containers={})
        for n, role in enumerate(("backend", "holder"), 2):
            e = dict(id=str(n)*64, network="f"*64, endpoint=str(n+2)*64, veth=f"veth{n}",
                     mac=f"02:00:00:00:00:0{n}", ip=f"10.42.0.{n}")
            self.plan[role] = e
            self.net["Containers"][e["id"]] = dict(EndpointID=e["endpoint"], MacAddress=e["mac"], IPv4Address=e["ip"]+"/24")
        self.seen = copy.deepcopy(self.plan)
        self.opts = dict(mode="container:"+"3"*64, interface="eth1", writes=False, execution=False)

    def render(self, **changes):
        return candidate(self.plan, self.seen, self.net, **{**self.opts, **changes})

    def test_one_way_and_no_remote_destinations(self):
        result = self.render()
        self.assertFalse(result["activation"])
        for policy in (result["namespace"], result["bridge"]):
            self.assertIn("ip saddr 10.42.0.2 ip daddr 10.42.0.3 tcp dport 4004 ct state { new, established }", policy)
            self.assertIn("ip saddr 10.42.0.3 ip daddr 10.42.0.2 tcp sport 4004 ct state established", policy)
        self.assertNotIn("elements =", result["namespace"])
        self.assertIn("policy drop", result["namespace"])

    def test_refuse_unsafe_inputs(self):
        for change in [dict(mode="host"), dict(interface="lo"), dict(writes=True), dict(execution=True), dict(writes=0)]:
            with self.assertRaises(ValueError):
                self.render(**change)

    def test_refuse_extra_members_and_identity_drift(self):
        self.net["Containers"]["other"] = {}
        with self.assertRaises(ValueError):
            self.render()
        del self.net["Containers"]["other"]
        for key in self.seen["backend"]:
            self.seen["backend"][key] = "changed"
            with self.assertRaises(ValueError):
                self.render()
            self.seen = copy.deepcopy(self.plan)

    def test_refuse_bad_network(self):
        for k, v in [("Internal", False), ("EnableIPv6", True), ("Id", "0"*64)]:
            saved, self.net[k] = self.net[k], v
            with self.assertRaises(ValueError):
                self.render()
            self.net[k] = saved
        self.net["Containers"]["2"*64]["IPv4Address"] = "10.42.0.2/16"
        with self.assertRaises(ValueError):
            self.render()
