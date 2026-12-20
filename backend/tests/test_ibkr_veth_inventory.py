import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "deploy" / "contabo"))
from ibkr_veth_inventory import reconcile
from ibkr_private_path import render


def snapshot():
    network = "a" * 64
    bridge = "olbosibkr0"
    host_links = [{"ifindex": 2, "name": bridge, "kind": "bridge", "master": None}]
    members, roles = {}, {}
    for i, role in enumerate(("backend", "gateway"), 1):
        cid = str(i) * 64
        attachment = dict(network=network, endpoint=str(i + 2) * 64,
                          mac=f"02:00:00:00:00:0{i}", ip=f"10.20.0.{i+1}", prefix=24)
        members[cid] = copy.deepcopy(attachment)
        roles[role] = dict(id=cid, running=True, pid=100+i, netns=f"net:[{1000+i}]",
                           attachment=attachment,
                           links=[dict(ifindex=3, iflink=10+i, name="eth0", kind="veth",
                                       mac=attachment["mac"], ipv4=[[attachment["ip"], 24]], ipv6=[])])
        host_links.append(dict(ifindex=10+i, iflink=3, name=f"veth{i}",
                               kind="veth", master=bridge))
    return dict(network=dict(id=network, name="olbostrade_contabo_broker_private",
                             scope="local", icc=False, driver="bridge", internal=True, ipv6=False,
                             bridge=bridge, members=members),
                roles=roles, host_links=host_links, host_netns="net:[999]")


class EvidenceTests(unittest.TestCase):
    def test_match_is_not_authorization(self):
        s = snapshot()
        result = reconcile(s, copy.deepcopy(s))
        self.assertEqual(result["inventory"]["backend"]["veth"], "veth1")
        self.assertEqual(result["inventory"]["gateway"]["ip"], "10.20.0.3")
        self.assertIs(result["activation_authorized"], False)
        rules = render(result["inventory"], result["inventory"])
        self.assertIn('iifname "veth1" oifname "veth2"', rules)

    def test_mismatch_and_missing_evidence(self):
        def change(s, path, value):
            for part in path[:-1]:
                s = s[part]
            s[path[-1]] = value
        cases = [
            (("roles", "backend", "running"), False),
            (("roles", "backend", "pid"), True),
            (("roles", "backend", "netns"), "net:[999]"),
            (("roles", "backend", "links", 0, "iflink"), 12),
            (("roles", "backend", "links", 0, "mac"), "02:00:00:00:00:09"),
            (("roles", "backend", "links", 0, "ipv4"), [["10.20.0.9", 24]]),
            (("roles", "backend", "links", 0, "ipv6"), ["fe80::1"]),
            (("host_links", 1, "iflink"), 4),
            (("host_links", 1, "master"), "otherbridge"),
            (("host_links", 1, "ifindex"), 12),
            (("network", "internal"), False),
            (("network", "icc"), True),
            (("network", "name"), "other"),
            (("host_links", 1, "iflink"), True),
            (("network", "ipv6"), True),
            (("network", "members", "9"*64), {}),
            (("roles", "backend", "attachment", "endpoint"), "f"*64),
        ]
        for path, value in cases:
            with self.subTest(path=path):
                s = snapshot()
                change(s, path, value)
                with self.assertRaises(ValueError):
                    reconcile(s, s)

    def test_drift_between_valid_captures(self):
        for key, value in (("pid", 456), ("netns", "net:[5432]")):
            with self.subTest(key=key):
                before = snapshot()
                after = copy.deepcopy(before)
                after["roles"]["backend"][key] = value
                with self.assertRaises(ValueError):
                    reconcile(before, after)

    def test_extra_bridge_member(self):
        s = snapshot()
        s["host_links"].append(dict(ifindex=99, name="extra", kind="veth", master="olbosibkr0"))
        with self.assertRaises(ValueError):
            reconcile(s, s)

    def test_missing_host_data(self):
        s = snapshot()
        del s["host_links"]
        with self.assertRaises(ValueError):
            reconcile(s, s)
