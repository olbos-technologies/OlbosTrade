"""Read-only adapter and exact filter commands, driven by synthetic inventory."""
import copy
import json
import pathlib
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "deploy" / "contabo"))
import gateway_startup_gate as gate
import ibkr_compatibility_adapter as a
import ibkr_compatibility_transaction as tx
import ibkr_compatibility_plan as p
from test_ibkr_compatibility_plan import fixture, BASE


class Host:
    def __init__(self):
        self.inputs = fixture()
        self.ids = dict(holder_id="d"*64, backend_id="a"*64, gateway_id="9"*64)
        self.net = {n["Id"]: n for n in self.inputs["networks"]}
        self.containers = {}
        self.links = []
        self.peers = {}
        self.calls = []
        self.filter = BASE
        self.quarantine = True
        self.marker = True
        for index, key in enumerate(("backend", "gateway")):
            ep = self.inputs["actual"][key]
            cid, pid = ep["id"], 4242 if key == "gateway" else 4243
            self.containers[cid] = dict(Id=cid,
                State=dict(Running=True, Status="running", Pid=pid, StartedAt="2026-12-21T01:00:00Z"),
                HostConfig=dict(RestartPolicy=dict(Name="no")),
                Config=dict(Env=["BROKER_WRITES_ENABLED=false", "EXECUTION_ENABLED=false"]),
                NetworkSettings=dict(Networks={self.inputs["networks"][0]["Name"]:
                    dict(NetworkID=ep["network"], EndpointID=ep["endpoint"], MacAddress=ep["mac"], IPAddress=ep["ip"])}))
            self.links.append(dict(ifindex=20+index, link_index=30+index, master="olbosibkr0",
                                   ifname=ep["veth"], linkinfo=dict(info_kind="veth")))
            self.peers[pid] = [dict(ifindex=30+index, link_index=20+index,
                ifname="eth0", address=ep["mac"], addr_info=[dict(family="inet", local=ep["ip"])])]
        eg = self.inputs["networks"][1]
        r = eg["Containers"][self.ids["holder_id"]]
        self.containers[self.ids["holder_id"]]["NetworkSettings"]["Networks"][eg["Name"]] = dict(
            NetworkID=eg["Id"], EndpointID=r["EndpointID"], MacAddress=r["MacAddress"],
            IPAddress=r["IPv4Address"].split("/")[0])
        self.containers[self.ids["gateway_id"]] = dict(Id=self.ids["gateway_id"],
            State=dict(Running=False, Status="created", Pid=0, StartedAt="0001-01-01T00:00:00Z"),
            HostConfig=dict(RestartPolicy=dict(Name="no"), NetworkMode="container:"+self.ids["holder_id"]))

    def read(self, argv):
        self.calls.append(argv)
        assert a.read_allowed(argv), argv
        if argv == ["iptables", "--version"]: value = "iptables v1.8.10 (nf_tables)"
        elif argv == ["iptables", "-S"]: value = self.filter
        elif argv == ["ip", "-j", "-d", "link", "show"]: value = json.dumps(self.links)
        elif argv[0] == "nsenter": value = json.dumps(self.peers[int(argv[2])])
        elif argv[3] == "network": value = json.dumps([self.net[argv[-1]]])
        else: value = json.dumps([self.containers[argv[-1]]])
        return SimpleNamespace(returncode=0, stdout=value, stderr="")

    def plan(self):
        return a.initial_plan(self.read, records=self.inputs["records"], expected=self.inputs["expected"],
                              ids=self.ids, quarantine_verified=lambda: self.quarantine,
                              marker_verified=lambda: self.marker,
                              readlink=lambda path: "net:[1]" if "/4242/" in path else "net:[2]")


class AdapterTests(unittest.TestCase):
    def test_read_contract_rejects_every_write(self):
        for argv in (["iptables", "-F"], ["iptables", "-S", "DOCKER-USER"], ["nft", "-f", "/tmp/rules"],
                     ["nsenter", "-t", "4242", "-n", "ip", "link", "set", "eth0", "down"],
                     ["nsenter", "-t", "1", "-n", "ip", "-j", "addr", "show"],
                     gate.DOCKER + ["start", "a"*64], gate.DOCKER + ["inspect", "--type", "container", "short"]):
            self.assertFalse(a.read_allowed(argv), argv)
        self.assertFalse(a.LIVE_APPLY_ENABLED)

    def test_live_observation_binds_process_gateway_and_network(self):
        h = Host()
        plan = h.plan()
        self.assertEqual(plan.digest, Host().plan().digest)
        self.assertIn("endpoint_snapshot", json.loads(plan.identity_json))
        h.containers[h.ids["backend_id"]]["State"]["StartedAt"] = "2026-12-21T01:00:01Z"
        self.assertNotEqual(plan.digest, h.plan().digest)

    def test_refuse_readonly_restart_gateway_and_marker_drift(self):
        for mode in ("writes", "restart", "gateway", "marker", "quarantine"):
            h = Host()
            if mode == "writes":
                h.containers[h.ids["backend_id"]]["Config"]["Env"].append("BROKER_WRITES_ENABLED=true")
            elif mode == "restart":
                h.containers[h.ids["holder_id"]]["HostConfig"]["RestartPolicy"]["Name"] = "always"
            elif mode == "gateway":
                h.containers[h.ids["gateway_id"]]["HostConfig"]["NetworkMode"] = "bridge"
            elif mode == "marker": h.marker = False
            else: h.quarantine = False
            with self.assertRaises(ValueError):
                h.plan()

    def test_exact_commands_no_flush_or_other_rule(self):
        plan = p.prepare(**fixture())
        for pair in tx._operations(plan):
            for operation in pair:
                self.assertEqual(a.filter_argv(plan, operation), ("iptables", *operation))
        for operation in (("-F", plan.owned_chain), ("-P", "FORWARD", "ACCEPT"),
                          ("-A", plan.owned_chain, "-j", "ACCEPT"),
                          ("-D", "DOCKER-USER", "1"), ("-X", "UFW")):
            with self.assertRaises(PermissionError):
                a.filter_argv(plan, operation)


if __name__ == "__main__":
    unittest.main()
