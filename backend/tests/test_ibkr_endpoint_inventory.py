"""The read-only endpoint inventory command (deploy/contabo/ibkr_endpoint_inventory.py), over the firewall tests' fake host."""
from __future__ import annotations

import json
import os
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "deploy" / "contabo"))
import firewall_apply as fa  # noqa: E402
import ibkr_endpoint_inventory as inv  # noqa: E402
from test_firewall_apply import BACKEND, HOLDER, System, endpoints  # noqa: E402

UID = os.getuid()


@pytest.fixture
def box(tmp_path):
    out_dir = tmp_path / "drafts"
    out_dir.mkdir(mode=0o700)
    return System(tmp_path / "work"), out_dir / "inventory.json"


def go(system, path, holder=HOLDER, backend=BACKEND):
    said = []
    code = inv.run(holder, backend, str(path), read=system, owner_uid=UID, say=said.append)
    return code, "\n".join(said)


def test_it_writes_what_the_install_takes_and_only_reads(box):
    system, path = box
    code, said = go(system, path)
    assert code == 0 and json.loads(path.read_text()) == endpoints() and "approves nothing" in said
    assert oct(os.stat(path).st_mode & 0o777) == "0o600"
    assert all(fa.allowed(c) for c in system.calls) and not [c for c in system.calls if "-f" in c]


@pytest.mark.parametrize("breakage", [
    lambda s: s.net.update(Internal=False),
    lambda s: s.cs[HOLDER]["HostConfig"]["RestartPolicy"].update(Name="always"),
    lambda s: s.cs[HOLDER]["NetworkSettings"]["Networks"].pop(fa.ibkr_egress.EGRESS),
    lambda s: s.net["Containers"].update({"9" * 64: dict(EndpointID="9" * 64, MacAddress="02:00:00:00:00:09", IPv4Address="10.45.0.9/24")}),
])
def test_an_unreviewed_topology_writes_nothing(box, breakage):
    system, path = box
    breakage(system)
    code, said = go(system, path)
    assert code == 1 and said.startswith("REFUSED") and not path.exists()


@pytest.mark.parametrize("holder,backend", [("c" * 12, BACKEND), (HOLDER, "b" * 12), (HOLDER, HOLDER)])
def test_short_or_identical_ids_are_refused_before_any_read(box, holder, backend):
    system, path = box
    assert go(system, path, holder, backend)[0] == 1 and system.calls == [] and not path.exists()


def test_it_never_overwrites_and_never_writes_into_a_loose_directory(box):
    system, path = box
    path.write_text("mine")
    assert go(system, path)[0] == 1 and path.read_text() == "mine"
    os.chmod(path.parent, 0o777)
    other = path.parent / "other.json"
    assert go(system, other)[0] == 1 and not other.exists()


def test_the_command_needs_root(monkeypatch, capsys):
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    assert inv.main(["--holder-id", HOLDER, "--backend-id", BACKEND, "--out", "/x"]) == 2
