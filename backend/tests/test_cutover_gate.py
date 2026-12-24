"""Final cutover readiness gate (deploy/contabo/cutover_gate.py): one consistent, fresh evidence set, or a named failure. Never an approval."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import pathlib
import sys
from datetime import datetime, timezone

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "deploy" / "contabo"))
import cutover_gate as cg  # noqa: E402
from app.services import authoritative_reconciliation as ar  # noqa: E402
from app.services import protective_stop_attestation as psa  # noqa: E402
from test_authoritative_reconciliation import ACCT, order, pos, snap  # noqa: E402

NOW = 1_800_000_000
FP = "f" * 64
G2 = pathlib.Path(cg.G2_FILE)


def utc(epoch):
    return datetime.fromtimestamp(epoch, tz=timezone.utc)


def build(positions=True):
    s = snap([pos()], [order(perm_id=11)]) if positions else snap()
    v = ar.assess(s, ACCT)
    d = v.as_dict()
    attestation = None
    if positions:
        att = {"fingerprint": v.fingerprint, "attested_at": utc(NOW - 60).strftime("%Y-%m-%dT%H:%M:%SZ"), "attested_by": "owner",
               "orders": [{"perm_id": 11, "transmitted": True, "no_active_time_window": True}]}
        attestation = psa.verify(s, v, ACCT, att, utc(NOW))
        assert attestation["status"] == "attested_protected"
    else:
        attestation = psa.verify(s, v, ACCT, None, utc(NOW))
    read = lambda t: {"verdict": copy.deepcopy(d), "read_at": t}
    return {
        "schema": 1, "captured_at": NOW - 30, "expected_account_suffix": ACCT[-4:],
        "hetzner": read(NOW - 120), "contabo": {"session": "contabo_gateway", "reads": [read(NOW - 100), read(NOW - 60)]},
        "order_screen": {"observation_passed": True, "cutover_authorized": False, "positions": v.positions, "resting_orders": v.resting_orders,
                         "reasons": [], "fingerprint": v.fingerprint},
        "attestation": attestation,
        "startup_gate": {"problems": [], "management": "none"},
        "firewall": {"status": "applied_verified", "host": "a" * 64, "namespace": "b" * 64},
        "approved_policy": {"host": "a" * 64, "namespace": "b" * 64},
        "write_guard": {"writes_enabled": False, "marker_present": True},
        "rehearsal": {"completed_at": NOW - 3600, "restore_verified": True, "rollback_verified": True, "backup_verified": True,
                      "hetzner_unchanged": True},
        "g2": {"record_sha256": hashlib.sha256(G2.read_bytes()).hexdigest(), "reverified_at": NOW - 600, "addresses": ["8.17.22.31"]},
    }


def judge(ev, now=NOW):
    return cg.evaluate(ev, now=now)


def failing(r):
    return [k for k, ok in r.checks.items() if not ok]


@pytest.mark.parametrize("positions", [True, False])
def test_a_complete_consistent_fresh_evidence_set_is_ready_but_never_an_authorisation(positions):
    ev = build(positions)
    r = judge(ev)
    assert r.ready and failing(r) == [] and len(r.digest) == 64
    assert cg.CUTOVER_AUTHORIZED is False
    text = "\n".join(r.lines())
    assert "cutover_authorized=false" in text and "never an approval" in text
    for secret in (ACCT, "DU1234567"):
        assert secret not in text
    assert r.digest == cg.canonical(ev) and judge(copy.deepcopy(ev)).digest == r.digest


def mutate(path, value):
    def apply(ev):
        node = ev
        for key in path[:-1]:
            node = node[key]
        if value is DELETE:
            del node[path[-1]]
        else:
            node[path[-1]] = value
    return apply


DELETE = object()
CASES = {
    "missing section": lambda ev: ev.pop("rehearsal"), "extra section": lambda ev: ev.update(extra=1), "wrong schema": mutate(["schema"], 2),
    "stale evidence": mutate(["captured_at"], NOW - 901), "future evidence": mutate(["captured_at"], NOW + 3600),
    "bad suffix": mutate(["expected_account_suffix"], "45x7"), "other account": mutate(["expected_account_suffix"], "9999"),
    "hetzner not authoritative": mutate(["hetzner", "verdict", "authoritative"], False),
    "hetzner stale read": mutate(["hetzner", "read_at"], NOW - 6 * 3600 - 1),
    "hetzner read after a contabo read": mutate(["hetzner", "read_at"], NOW - 80),
    "hetzner read at the same second as the first": mutate(["hetzner", "read_at"], NOW - 100),
    "hetzner under-covered": mutate(["hetzner", "verdict", "unprotected_positions"], [{"symbol": "X"}]),
    "hetzner orphan order": mutate(["hetzner", "verdict", "orphan_orders"], [{"symbol": "X"}]),
    "hetzner verified claim": mutate(["hetzner", "verdict", "full_protection_verified"], True),
    "contabo one read": lambda ev: ev["contabo"]["reads"].pop(),
    "contabo three reads": lambda ev: ev["contabo"]["reads"].append(copy.deepcopy(ev["contabo"]["reads"][0])),
    "contabo reads out of order": lambda ev: ev["contabo"]["reads"].reverse(),
    "contabo wrong session": mutate(["contabo", "session"], "hetzner"),
    "contabo not authoritative": mutate(["contabo", "reads", 1, "verdict", "authoritative"], False),
    "contabo stale": mutate(["contabo", "reads", 0, "read_at"], NOW - 2000),
    "contabo fingerprint differs": mutate(["contabo", "reads", 1, "verdict", "fingerprint"], "e" * 64),
    "hetzner fingerprint differs": mutate(["hetzner", "verdict", "fingerprint"], "e" * 64),
    "contabo other account": mutate(["contabo", "reads", 0, "verdict", "account_suffix"], "9999"),
    "screen failed": mutate(["order_screen", "observation_passed"], False),
    "screen reasons": mutate(["order_screen", "reasons"], ["orphan_resting_order"]),
    "screen claims authority": mutate(["order_screen", "cutover_authorized"], True),
    "screen other fingerprint": mutate(["order_screen", "fingerprint"], "e" * 64),
    "screen no fingerprint": mutate(["order_screen", "fingerprint"], DELETE),
    "screen wrong position count": mutate(["order_screen", "positions"], 7),
    "attestation unverified": mutate(["attestation", "status"], "cover_observed_unverified"),
    "attestation other fingerprint": mutate(["attestation", "fingerprint"], "e" * 64),
    "attestation with reasons": mutate(["attestation", "reasons"], ["attestation_stale"]),
    "attestation not point in time": mutate(["attestation", "point_in_time"], False),
    "gate problem": mutate(["startup_gate", "problems"], ["marker removed"]),
    "gate bad management": mutate(["startup_gate", "management"], "xyz"),
    "gate extra key": mutate(["startup_gate", "note"], "x"),
    "firewall not verified": mutate(["firewall", "status"], "rolled_back"),
    "firewall other host policy": mutate(["firewall", "host"], "c" * 64),
    "firewall other namespace policy": mutate(["firewall", "namespace"], "c" * 64),
    "policy malformed": mutate(["approved_policy", "host"], "nope"),
    "writes on": mutate(["write_guard", "writes_enabled"], True), "marker absent": mutate(["write_guard", "marker_present"], False),
    "writes unknown": mutate(["write_guard", "writes_enabled"], None),
    "rehearsal old": mutate(["rehearsal", "completed_at"], NOW - 25 * 3600),
    "no restore": mutate(["rehearsal", "restore_verified"], False), "no rollback": mutate(["rehearsal", "rollback_verified"], False),
    "no backup": mutate(["rehearsal", "backup_verified"], False), "hetzner changed": mutate(["rehearsal", "hetzner_unchanged"], False),
    "truthy not true": mutate(["rehearsal", "restore_verified"], 1),
    "g2 record changed": mutate(["g2", "record_sha256"], "0" * 64), "g2 old": mutate(["g2", "reverified_at"], NOW - 25 * 3600),
    "g2 widened": mutate(["g2", "addresses"], ["8.17.22.31", "64.190.197.40"]), "g2 other": mutate(["g2", "addresses"], ["8.8.8.8"]),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_every_inconsistency_blocks_readiness(name):
    ev = build()
    CASES[name](ev)
    r = judge(ev)
    assert not r.ready and failing(r), name
    assert "READY FOR THE OWNER'S DECISION: NO" in "\n".join(r.lines())


def test_a_flat_account_needs_no_attestation_but_a_held_position_with_a_no_position_status_is_refused():
    ev = build(positions=True)
    ev["attestation"] = {"status": "no_positions", "reasons": [], "point_in_time": True}
    assert not judge(ev).ready
    ev2 = build(positions=False)
    ev2["attestation"] = {"status": "attested_protected", "fingerprint": FP, "reasons": [], "point_in_time": True}
    assert not judge(ev2).ready


def test_garbage_and_hostile_evidence_never_raises():
    for bad in (None, [], "x", 5, {}, {"schema": 1}, {k: None for k in cg.TOP} | {"schema": 1}, {k: {} for k in cg.TOP} | {"schema": 1}):
        r = judge(bad)
        assert not r.ready
    ev = build()
    ev["hetzner"] = {"verdict": object(), "read_at": NOW}
    assert not judge(ev).ready
    ev = build()
    ev["g2"] = {"record_sha256": 1, "reverified_at": "x", "addresses": None}
    assert not judge(ev).ready


def test_a_missing_g2_file_refuses(tmp_path):
    ev = build()
    r = cg.evaluate(ev, now=NOW, g2_file=tmp_path / "gone.json")
    assert not r.ready and any("G2" in k for k in failing(r))


# ── the owner's approval binding ────────────────────────────────────────────────────────────────────────────────────────

def approval(tmp_path, digest, *, expires=NOW + 600, value=None, mode=0o600, text=None):
    path = tmp_path / "approval"
    value = value or hashlib.sha256(f"cutover-approved|{digest}|{expires}".encode()).hexdigest()
    path.write_text(text if text is not None else f"approved={value}\nexpires={expires}\n")
    os.chmod(path, mode)
    return str(path)


def bound(tmp_path, digest, **kw):
    return cg.approval_bound(digest, path=approval(tmp_path, digest, **kw), owner_uid=os.getuid(), clock=lambda: NOW)


def test_the_approval_binds_exactly_one_digest_and_expires(tmp_path):
    digest = judge(build()).digest
    assert bound(tmp_path, digest)
    assert not bound(tmp_path, digest, expires=NOW)
    assert not bound(tmp_path, digest, expires=NOW - 5)
    assert not bound(tmp_path, digest, expires=NOW + cg.MAX_APPROVAL_VALIDITY + 1)
    assert not bound(tmp_path, digest, value="0" * 64)
    assert not bound(tmp_path, digest, mode=0o644)
    assert not bound(tmp_path, digest, text="approved=" + "a" * 64 + "\n")
    assert not bound(tmp_path, digest, text="")
    other = hashlib.sha256(b"a different evidence set").hexdigest()
    assert not cg.approval_bound(other, path=approval(tmp_path, digest), owner_uid=os.getuid(), clock=lambda: NOW)   # bound to another digest
    assert not cg.approval_bound("nope", path=approval(tmp_path, digest), owner_uid=os.getuid(), clock=lambda: NOW)
    assert not cg.approval_bound(digest, path=str(tmp_path / "missing"), owner_uid=os.getuid(), clock=lambda: NOW)
    assert not cg.approval_bound(digest, path=approval(tmp_path, digest), owner_uid=os.getuid() + 1, clock=lambda: NOW)


def test_a_symlinked_approval_is_refused(tmp_path):
    digest = judge(build()).digest
    real = approval(tmp_path, digest)
    link = tmp_path / "link"
    link.symlink_to(real)
    assert not cg.approval_bound(digest, path=str(link), owner_uid=os.getuid(), clock=lambda: NOW)


def test_a_ready_report_with_a_bound_approval_still_never_authorises(tmp_path):
    ev = build()
    r = judge(ev)
    assert r.ready and bound(tmp_path, r.digest)
    assert cg.CUTOVER_AUTHORIZED is False and "cutover_authorized=false" in "\n".join(r.lines())


# ── the command line ────────────────────────────────────────────────────────────────────────────────────────────────────

def test_main_exit_codes(tmp_path, monkeypatch, capsys):
    p = tmp_path / "evidence.json"
    assert cg.main(["--evidence", str(tmp_path / "missing.json")]) == 2
    p.write_text("not json")
    assert cg.main(["--evidence", str(p)]) == 2
    bad = build()
    bad["write_guard"]["writes_enabled"] = True
    p.write_text(json.dumps(bad))
    assert cg.main(["--evidence", str(p)]) == 1
    good = build()
    p.write_text(json.dumps(good))
    monkeypatch.setattr(cg.time, "time", lambda: NOW)
    assert cg.main(["--evidence", str(p)]) == 0
    out = capsys.readouterr().out
    assert "approval_bound=no" in out and "cutover_authorized=false" in out


def test_the_module_only_reads_and_judges():
    src = pathlib.Path(cg.__file__).read_text()
    code = "\n".join(l for l in src.split('"""', 2)[2].splitlines() if not l.lstrip().startswith("#"))
    for banned in ("subprocess", "os.system", "socket", "requests", "docker ", "nft ", "unlink", "remove(", "write_text", "open("):
        assert banned not in code, banned
    assert src.count("CUTOVER_AUTHORIZED = False") == 1


def test_the_document_states_the_boundaries():
    doc = " ".join((pathlib.Path(cg.__file__).parent / "CUTOVER_GATE.md").read_text().split())
    for phrase in ("never authorises", "cutover_authorized=false", "Refusal means stop", "protective stops are never touched", "One fingerprint across the Hetzner",
                   "perm-id continuity", "within 15 minutes", "approved=<sha256", "never changes the gate's", "does not collect evidence"):
        assert phrase in doc, phrase


def compatibility(release=None, **over):
    """Evidence from the br_netfilter path: the install's result plus the release record."""
    ev = build()
    record = {"status": "released_verified", "state": "c" * 64, "host": "a" * 64, "namespace": "b" * 64, "released_at": NOW - 900}
    record.update(over)
    ev["firewall"] = {"status": "verified_quarantined", "host": "a" * 64, "namespace": "b" * 64,
                      "release": record if release is None else release}
    return ev


def test_the_compatibility_chain_is_ready_only_with_its_release():
    assert judge(compatibility()).ready
    ev = compatibility()
    del ev["firewall"]["release"]
    assert not judge(ev).ready


@pytest.mark.parametrize("over", [{"status": "release_reverted"}, {"status": "dry_run"}, {"state": "c" * 12},
                                  {"host": "d" * 64}, {"namespace": "d" * 64}, {"released_at": NOW - cg.MAX_RELEASE_AGE - 1},
                                  {"released_at": NOW - 99}, {"released_at": NOW + 600}, {"released_at": "today"}, {"extra": 1}])
def test_a_failed_stale_late_or_mismatched_release_is_refused(over):
    assert not judge(compatibility(**over)).ready


@pytest.mark.parametrize("release", [{}, "released_verified", []])
def test_a_release_that_is_not_a_record_is_refused(release):
    assert not judge(compatibility(release=release)).ready


@pytest.mark.parametrize("status", ["rolled_back_quarantined", "containment_unverified", "rollback_unverified", "dry_run", None, []])
def test_only_the_two_verified_apply_results_count(status):
    ev = compatibility()
    ev["firewall"]["status"] = status
    assert not judge(ev).ready


def test_a_hetzner_read_hours_old_counts_only_with_the_same_fingerprint():
    assert cg.MAX_HETZNER_AGE == 6 * 3600 and cg.MAX_EVIDENCE_AGE == 15 * 60          # the Contabo limit is unchanged
    ev = build()
    ev["hetzner"]["read_at"] = NOW - 6 * 3600
    assert judge(ev).ready
    ev["hetzner"]["verdict"]["fingerprint"] = "e" * 64
    assert not judge(ev).ready


def test_the_real_order_layout_passes_from_the_route_to_the_gate(monkeypatch):
    """Every section taken from the authoritative route's own answer, for the layout the paper account really holds."""
    from unittest.mock import patch
    from app.core.config import settings
    from test_authoritative_reconciliation import URL, RouteBroker, _app
    from test_cutover_order_screen import pair
    monkeypatch.setattr(settings, "secret_key", "operator-key")

    def ask(snapshot, attestation=None):
        with patch("app.broker.broker_factory.get_broker", return_value=RouteBroker(snapshot)):
            return _app().post(URL, json={"expected_account": ACCT, "attestation": attestation}, headers={"X-Api-Key": "operator-key"}).json()
    first = ask(pair())
    attested = ask(pair(), {"fingerprint": first["fingerprint"], "attested_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                            "attested_by": "owner", "orders": [{"perm_id": 11, "transmitted": True, "no_active_time_window": True}]})
    ev = build()
    for section in (ev["hetzner"], *ev["contabo"]["reads"]):
        section["verdict"] = copy.deepcopy(first)
    ev["order_screen"], ev["attestation"] = attested["order_screen"], attested["protection"]
    assert judge(ev).ready, failing(judge(ev))
    ev["order_screen"] = ask(pair(tp={"oca_type": 1}, stop={"oca_type": 1}))["order_screen"]
    assert not judge(ev).ready
