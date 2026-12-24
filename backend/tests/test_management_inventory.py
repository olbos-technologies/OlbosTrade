"""Management-peer inventory collector (deploy/contabo/management_inventory.py): read-only evidence for the owner's review, never an approval.

Driven with the gate's scripted World plus Coolify-like peers that mount the Docker socket."""
from __future__ import annotations

import json
import os
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from test_management_exception import CID_PROXY, FULL_PROXY, IMAGE, PROXY_CFG, PROXY_HC, SOCK, world  # noqa: E402
from test_gateway_startup_gate import UID  # noqa: E402
import gateway_startup_gate as g  # noqa: E402
import management_exception as me  # noqa: E402
import management_inventory as mi  # noqa: E402


def test_the_exact_rows_the_audit_will_compare_are_proposed(tmp_path):
    w = world(tmp_path)
    inv = mi.collect_stable(w)
    assert inv["unreadable"] == 0 and inv["ineligible"] == []
    assert len(inv["peers"]) == 1                      # caddy and the gateway holder are ordinary peers and not listed
    row = inv["peers"][0]
    assert row["id"] == FULL_PROXY and row["name"] == "coolify-proxy" and row["risks"] == ["docker_socket"]
    assert row == me.identity(FULL_PROXY, "coolify-proxy", IMAGE, PROXY_HC, PROXY_CFG, [SOCK])
    # taking the proposal's rows and adding the role makes exactly what the audit accepts
    approved = me._rows([{**row, "role": me.ROLE}])
    ok, why = me.accepted(inv["peers"], approved)
    assert ok == {FULL_PROXY} and why == []


def test_only_the_gates_read_only_commands_run(tmp_path):
    w = world(tmp_path)
    mi.collect_stable(w)
    assert w.calls and all(g.allowed(a) for a in w.calls)          # World also asserts this on every call


def test_the_screen_never_prints_environment_labels_or_full_ids(tmp_path):
    w = world(tmp_path)
    text = "\n".join(mi.screen(mi.collect_stable(w)))
    assert "REVIEW  coolify-proxy" in text and "docker_socket" in text
    assert FULL_PROXY not in text and FULL_PROXY[:12] in text
    assert f"proposal digest={mi.digest(mi.collect_stable(w)['peers'])}" in text
    assert "A=1" not in text and "coolify.managed" not in text


def test_a_container_that_changes_between_the_two_reads_gives_no_inventory(tmp_path):
    w = world(tmp_path)
    assert mi.collect_stable(w) is not None
    reads = {"n": 0}

    def runner(argv):
        if argv[3:4] == ["ps"]:
            reads["n"] += 1
            if reads["n"] == 2:                                # the proxy is redeployed between the two reads
                w.inspect[(CID_PROXY, "{{.Image}}")] = "sha256:" + "f" * 64
        return w(argv)
    assert mi.collect_stable(runner) is None
    assert mi.screen(None)[0].startswith("INVENTORY REFUSED")


def test_the_gateway_and_look_alikes_are_never_proposed(tmp_path):
    w = world(tmp_path, hc=PROXY_HC)
    w.containers[CID_PROXY] = "ibkr-gateway-helper"
    inv = mi.collect_stable(w)
    assert inv["peers"] == [] and "looks_like_the_gateway_or_its_holder" in inv["ineligible"][0]["why"]
    # the real gateway with a docker socket mounted would also be refused
    w = world(tmp_path)
    w.containers[CID_PROXY] = g.GATEWAY_NAME
    assert mi.collect_stable(w)["peers"] == []


def test_ordinary_peers_are_not_listed_and_a_label_free_row_is_never_proposable(tmp_path):
    w = world(tmp_path, hc=dict(PROXY_HC, Binds=None), mounts=[])
    assert mi.collect_stable(w)["peers"] == []                 # nothing reaches the host: nothing to review
    row = {"id": FULL_PROXY, "name": "plain", "image_id": IMAGE, "config_sha256": "1" * 64, "risks": []}
    assert "no_risk_label_the_exception_cannot_represent_it" in mi._classify(row, "plain")
    assert "identity_not_representable" in mi._classify(dict(row, risks=["docker_socket"]), "plain")
    assert "identity_not_representable" in mi._classify(dict(row, risks=["docker_socket"], name="bad name"), "bad name")


def test_an_unreadable_peer_is_counted_and_blocks_a_proposal(tmp_path):
    w = world(tmp_path)
    w.inspect[(CID_PROXY, "{{json .Config}}")] = "not json"
    inv = mi.collect_stable(w)
    assert inv["unreadable"] == 1 and inv["peers"] == []
    d = tmp_path / "out"
    d.mkdir()
    os.chmod(d, 0o755)
    assert mi.write_proposal(str(d / "p.json"), inv, owner_uid=UID).startswith("refused")
    assert not (d / "p.json").exists()


def test_docker_not_listable_gives_no_inventory(tmp_path):
    w = world(tmp_path)
    w.docker_ps_fails = True
    assert mi.collect_stable(w) is None


def test_the_proposal_is_never_loadable_as_an_approval(tmp_path):
    w = world(tmp_path)
    inv = mi.collect_stable(w)
    d = tmp_path / "out"
    d.mkdir()
    os.chmod(d, 0o755)
    path = d / "proposal.json"
    assert mi.write_proposal(str(path), inv, owner_uid=UID, clock=lambda: 1_800_000_000) is None
    assert oct(path.stat().st_mode & 0o7777) == "0o600"
    doc = json.loads(path.read_text())
    assert doc["proposal_only"] is True and set(doc) == mi.PROPOSAL_KEYS and doc["digest"] == mi.digest(inv["peers"])
    assert all(set(p) == mi.PEER_KEYS for p in doc["peers"])
    assert "decision" not in doc and "expires" not in doc and all("role" not in p for p in doc["peers"])
    assert me.load(str(path), owner_uid=UID, clock=lambda: 1_800_000_000) is None
    # an exact copy placed where the approval would live is still not an approval
    os.chmod(path, 0o600)
    assert me.load(str(path), owner_uid=UID) is None


def test_the_tool_never_writes_the_approval_overwrites_or_follows_links(tmp_path):
    w = world(tmp_path)
    inv = mi.collect_stable(w)
    d = tmp_path / "out"
    d.mkdir()
    os.chmod(d, 0o755)
    assert mi.write_proposal(str(d / "management-exception.json"), inv, owner_uid=UID).startswith("refused: this tool never writes the approval")
    assert mi.write_proposal(me.APPROVAL_FILE, inv, owner_uid=UID).startswith("refused: this tool never writes the approval")
    (d / "exists.json").write_text("x")
    assert mi.write_proposal(str(d / "exists.json"), inv, owner_uid=UID).startswith("refused")
    assert (d / "exists.json").read_text() == "x"
    (d / "link.json").symlink_to(d / "target.json")
    assert mi.write_proposal(str(d / "link.json"), inv, owner_uid=UID).startswith("refused") and not (d / "target.json").exists()
    open_dir = tmp_path / "open"
    open_dir.mkdir()
    os.chmod(open_dir, 0o777)
    assert mi.write_proposal(str(open_dir / "p.json"), inv, owner_uid=UID).startswith("refused: the destination directory")
    assert mi.write_proposal(str(d / "empty.json"), {"peers": [], "ineligible": [], "unreadable": 0}, owner_uid=UID).startswith("refused")
    assert mi.write_proposal(str(d / "none.json"), None, owner_uid=UID).startswith("refused")


def test_main_refuses_without_root():
    if os.geteuid() != 0:
        assert mi.main([]) == 2


def test_one_good_peer_does_not_hide_a_refused_or_unreadable_one(tmp_path):
    d = tmp_path / "out"
    d.mkdir()
    os.chmod(d, 0o755)
    good = mi.collect_stable(world(tmp_path))["peers"]
    assert good
    for extra in ({"ineligible": [{"why": ["x"]}], "unreadable": 0}, {"ineligible": [], "unreadable": 1}):
        inv = {"peers": good, **extra}
        assert mi.write_proposal(str(d / "p.json"), inv, owner_uid=UID).startswith("refused: there is nothing proposable")
    assert not (d / "p.json").exists()



def test_our_own_containers_with_only_their_reviewed_bind_need_no_review(tmp_path, monkeypatch):
    w = world(tmp_path)
    w.containers[CID_PROXY] = "backend-x1"
    assert mi.collect_stable(w)["ineligible"]                       # a host-reaching container that is not ours is listed and refused
    monkeypatch.setattr(g, "own_containers", lambda runner, rows: frozenset({CID_PROXY}))
    assert mi.collect_stable(w) == {"peers": [], "ineligible": [], "unreadable": 0}
