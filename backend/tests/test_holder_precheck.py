"""The read-only check run before each holder-procedure mutation."""
import copy
import json
import os
import pathlib
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "deploy" / "contabo"))
import holder_precheck as h  # noqa: E402

BROKER, EGRESS = h.NETWORKS


def network(name, ident, subnet, internal, bridge):
    return dict(Name=name, Id=ident, Driver="bridge", Scope="local", Internal=internal, EnableIPv6=False,
                Options={"com.docker.network.bridge.name": bridge, "com.docker.network.bridge.enable_icc": "false"},
                IPAM={"Config": [{"Subnet": subnet}]}, Containers={})


class Host:
    def __init__(self):
        self.nets = {BROKER: network(BROKER, "1" * 64, "10.250.240.0/24", True, "olbosibkr0"),
                     EGRESS: network(EGRESS, "2" * 64, "10.250.241.0/24", False, "olbosibkr1")}
        self.quarantine, self.calls = "RESULT: verified_present", []

    def read(self, argv):
        self.calls.append(argv)
        net = self.nets.get(argv[-1])
        return SimpleNamespace(returncode=0 if net else 1, stdout=json.dumps([net]))


def run(tmp_path, host, command):
    return h.run_check(command, read=host.read, status=lambda: [host.quarantine], pin=str(tmp_path / "pin.json"),
                       owner_uid=os.geteuid(), say=lambda *a: None)


def test_pin_then_check_passes_and_only_inspects(tmp_path):
    host = Host()
    assert run(tmp_path, host, "pin") == 0 and run(tmp_path, host, "check") == 0
    assert all(argv[-3:-1] == ["network", "inspect"] for argv in host.calls)
    assert run(tmp_path, host, "pin") == 1          # never overwrites


def replaced(host):
    host.nets[BROKER]["Id"] = "3" * 64


CHANGES = {
    "quarantine gone": lambda host: setattr(host, "quarantine", "RESULT: containment_unverified"),
    "network replaced": replaced,
    "other bridge": lambda host: host.nets[BROKER]["Options"].update({"com.docker.network.bridge.name": "br-x"}),
    "icc on": lambda host: host.nets[EGRESS]["Options"].update({"com.docker.network.bridge.enable_icc": "true"}),
    "subnet changed": lambda host: host.nets[EGRESS].update(IPAM={"Config": [{"Subnet": "10.99.0.0/24"}]}),
    "stranger": lambda host: host.nets[BROKER].update(Containers={"f" * 64: {}}),
    "read fails": lambda host: host.nets.pop(EGRESS),
    "no containers field": lambda host: host.nets[BROKER].pop("Containers"),
    "no scope": lambda host: host.nets[BROKER].pop("Scope"),
}


@pytest.mark.parametrize("name", sorted(CHANGES))
def test_any_change_after_the_pin_stops(tmp_path, name):
    host = Host()
    assert run(tmp_path, host, "pin") == 0
    CHANGES[name](host)
    assert run(tmp_path, host, "check") == 1


def test_a_missing_or_exposed_pin_stops_and_a_bad_topology_is_never_pinned(tmp_path):
    host = Host()
    assert run(tmp_path, host, "check") == 1
    assert run(tmp_path, host, "pin") == 0
    os.chmod(tmp_path / "pin.json", 0o644)
    assert run(tmp_path, host, "check") == 1
    os.remove(tmp_path / "pin.json")
    bad = copy.deepcopy(host)
    bad.nets[EGRESS]["IPAM"] = {"Config": [{"Subnet": "10.250.240.0/25"}]}
    assert run(tmp_path, bad, "pin") == 1 and not (tmp_path / "pin.json").exists()
