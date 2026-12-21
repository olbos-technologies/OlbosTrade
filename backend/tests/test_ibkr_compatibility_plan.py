"""Pure compatibility planning: no Docker, iptables or nft invocation."""
import copy
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "deploy" / "contabo"))
import ibkr_compatibility_plan as p
import ibkr_egress as e

BASE = """-P INPUT ACCEPT
-P FORWARD DROP
-P OUTPUT ACCEPT
-N DOCKER-USER
-N DOCKER-FORWARD
-N UFW
-A FORWARD -j DOCKER-USER
-A FORWARD -j DOCKER-FORWARD
-A FORWARD -j UFW
-A DOCKER-USER -i unrelated -j RETURN
"""


def fixture():
    pair = {
        "backend": dict(id="a"*64, network="b"*64, endpoint="c"*64,
                        veth="vethback", mac="02:00:00:00:00:01", ip="10.250.240.20"),
        "gateway": dict(id="d"*64, network="b"*64, endpoint="e"*64,
                        veth="vethhold", mac="02:00:00:00:00:02", ip="10.250.240.10"),
    }
    def network(name, ident, subnet, members, internal):
        return dict(Name=name, Id=ident, Driver="bridge", Scope="local",
                    Internal=internal, EnableIPv6=False,
                    Options={"com.docker.network.bridge.name": e.BRIDGES[name],
                             "com.docker.network.bridge.enable_icc": "false"},
                    IPAM={"Config": [{"Subnet": subnet}]}, Containers=members)
    broker = network(e.BROKER, "b"*64, "10.250.240.0/24", {
        v["id"]: dict(EndpointID=v["endpoint"], MacAddress=v["mac"],
                      IPv4Address=v["ip"] + "/24") for v in pair.values()}, True)
    egress = network(e.EGRESS, "f"*64, "10.250.241.0/24", {
        pair["gateway"]["id"]: dict(EndpointID="1"*64, MacAddress="02:00:00:00:00:03",
                                    IPv4Address="10.250.241.10/24")}, False)
    return dict(records=[{"hostname": "cdc1.ibllc.com", "ipv4": "8.17.22.31"}],
                expected=copy.deepcopy(pair), actual=pair, networks=[broker, egress],
                interface="eth0", holder_pid="4242", holder_netns="net:[1234]",
                filter_before=BASE, filter_recheck=BASE)


class PlanTests(unittest.TestCase):
    def test_exact_rules_and_immutable_plan(self):
        inputs = fixture()
        plan = p.prepare(**inputs)
        self.assertFalse(p.ACTIVATION_AUTHORIZED)
        self.assertEqual(plan.digest, p.prepare(**fixture()).digest)
        self.assertEqual(len(plan.digest), 64)
        self.assertEqual(plan.owned_rules[-1], ("-j", "DROP"))
        self.assertEqual(len(plan.owned_rules), 3)
        self.assertIn("--dport", plan.owned_rules[0])
        self.assertIn("--sport", plan.owned_rules[1])
        self.assertIn("olbos_ibkr_guard", plan.host_nft)
        self.assertIn("olbos_ibkr_l2", plan.host_nft)
        self.assertIn("olbos_ibkr_namespace", plan.namespace_nft)
        self.assertIn("ct direction original counter accept", plan.host_nft)
        old = plan.digest
        inputs["actual"]["gateway"]["ip"] = "10.250.240.99"
        self.assertEqual(plan.digest, old)

    def test_digest_binds_process_policy_and_full_filter(self):
        a = p.prepare(**fixture()).digest
        for key, value in (("holder_pid", "4243"), ("holder_netns", "net:[1235]"),
                           ("records", []), ("interface", "eth1")):
            inputs = fixture()
            inputs[key] = value
            self.assertNotEqual(a, p.prepare(**inputs).digest)
        inputs = fixture()
        inputs["filter_before"] = inputs["filter_recheck"] = BASE.replace("unrelated", "other")
        self.assertNotEqual(a, p.prepare(**inputs).digest)
        inputs = fixture()
        inputs["networks"][1]["Containers"]["d"*64]["IPv4Address"] = "10.250.241.11/24"
        self.assertNotEqual(a, p.prepare(**inputs).digest)

    def test_refuse_identity_and_configuration_drift(self):
        for key, value in (("holder_pid", "1"), ("holder_netns", "net:[0]"),
                           ("filter_recheck", BASE.replace("unrelated", "other"))):
            inputs = fixture()
            inputs[key] = value
            with self.assertRaises(ValueError):
                p.prepare(**inputs)
        inputs = fixture()
        inputs["actual"]["gateway"]["veth"] = "vethchanged"
        with self.assertRaises(ValueError):
            p.prepare(**inputs)
        inputs = fixture()
        inputs["networks"][0]["EnableIPv6"] = True
        with self.assertRaises(ValueError):
            p.prepare(**inputs)

    def test_whole_filter_precondition_and_rollback(self):
        plan = p.prepare(**fixture())
        p.check_baseline(plan, BASE)
        p.check_rollback(plan, BASE)
        for changed in (BASE.replace("unrelated", "other"), BASE + "-A UFW -j ACCEPT\n",
                        BASE + "-N OLBOS_IBKR_BRIDGE\n"):
            with self.assertRaises(ValueError):
                p.check_baseline(plan, changed)
            with self.assertRaises(ValueError):
                p.check_rollback(plan, changed)


if __name__ == "__main__":
    unittest.main()
