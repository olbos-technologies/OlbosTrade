"""G2: the primary-only destination record, pinned exactly. Any edit must be a deliberate, reviewed change."""
from __future__ import annotations

import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "deploy" / "contabo"))
import ibkr_egress as eg  # noqa: E402
import ibkr_namespace_policy as nsp  # noqa: E402
import ibkr_private_path as pp  # noqa: E402

RECORDS = json.loads((ROOT / "deploy/contabo/ibkr-destinations.primary.json").read_text())
EXPECTED = [{"hostname": "cdc1.ibllc.com", "ipv4": "8.17.22.31"}]


def test_the_record_is_exactly_the_one_reviewed_destination():
    assert RECORDS == EXPECTED
    assert json.loads((ROOT / "deploy/contabo/ibkr-destinations.example.json").read_text()) == []   # the example stays empty


def test_it_passes_the_existing_validation_and_nothing_else_is_approved_by_it():
    assert eg.approved_addresses(RECORDS) == ["8.17.22.31"]
    assert nsp.static_hosts(RECORDS) == ["cdc1.ibllc.com:8.17.22.31"]
    assert RECORDS[0]["hostname"] in eg.HOSTS
    # the renderers' hostname allowlist is wider than this record: the record, not the allowlist, is what is reviewed here
    assert len(eg.HOSTS) > 1


def test_the_rendered_rules_allow_only_that_address_on_tcp_4000_and_4001():
    egress = eg.render(RECORDS)
    assert "elements = { 8.17.22.31 }" in egress
    assert egress.count("tcp dport { 4000, 4001 }") == 1 and egress.count("tcp sport { 4000, 4001 }") == 1
    ns = nsp.render(RECORDS)
    assert "elements = { 8.17.22.31 }" in ns and "tcp dport { 4000, 4001 }" in ns and "policy drop" in ns
    for text in (egress, ns):
        assert not re.search(r"\b(443|53|8080|4002|4003|4004)\b", re.sub(r"ip daddr 127\.0\.0\.11", "", text.replace("tcp dport 53 counter drop", "")
                                                                         .replace("udp dport 53 counter drop", ""))), "no other port is opened"
        assert "ip6" not in text.replace("nfproto ipv6", "")
        assert not re.search(r"\b\d+\.\d+\.\d+\.\d+/\d+\b", text.replace("127.0.0.0/8", ""))          # no broad CIDR except loopback


def test_the_private_path_port_is_separate_and_not_part_of_the_destination_record():
    ep = {r: dict(id=str(i) * 64, network="a" * 64, endpoint=str(i + 3) * 64, veth=f"{r}h", mac=f"02:00:00:00:00:0{i}", ip=f"10.45.0.{i + 1}")
          for r, i in (("backend", 1), ("gateway", 2))}
    assert "tcp dport 4004" in pp.render(ep, ep) and pp.PORT == 4004
    assert "4004" not in json.dumps(RECORDS)


def test_the_document_states_the_scope_the_evidence_and_the_conditions():
    doc = " ".join((ROOT / "deploy/contabo/G2_PRIMARY_DESTINATION.md").read_text().split())
    for phrase in ("ONLY destination", "cdc1.ibllc.com", "8.17.22.31", "4000 and 4001", "no `ndc1`", "no HTTPS (443)", "6428707721", "6428711775",
                   "Re-verify before cutover", "cannot check them", "applies no rule", "BROKER_WRITES_ENABLED=false"):
        assert phrase in doc, phrase
