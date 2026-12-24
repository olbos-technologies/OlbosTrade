"""Evidence assembly (deploy/contabo/cutover_evidence.py): copies reviewed outputs into the gate's document, or refuses. Never a default."""
from __future__ import annotations

import json
import os
import pathlib
import sys
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from test_cutover_gate import ACCT, NOW, ar, cg, failing, order, pos, psa, snap  # noqa: E402  (puts deploy/contabo on sys.path)
import cutover_evidence as ce  # noqa: E402
import gateway_startup_gate as g  # noqa: E402
import quarantine_apply as qa  # noqa: E402
import rehearsal_harness as rh  # noqa: E402
from app.services.cutover_order_screen import screen  # noqa: E402

HOST, NS, STATE, SEALED = "a" * 64, "b" * 64, "c" * 64, "d" * 64
GUARD = {"writes_enabled": False, "marker_present": True}
utc = lambda t: datetime.fromtimestamp(t, tz=timezone.utc)      # noqa: E731


def answer(attestation, at):
    """What the route returns, for the same book the gate's own tests use."""
    s = snap([pos()], [order(perm_id=11)])
    v = ar.assess(s, ACCT)
    out = v.as_dict()
    out["checklist"] = psa.checklist(s, v, ACCT)
    out["protection"] = psa.verify(s, v, ACCT, attestation, utc(at))
    out["order_screen"] = screen(s, ACCT)
    return json.loads(json.dumps({"verdict": out, "read_at": at}))


def gate_text(fail=()):
    lines = [f"[{'FAIL' if x in fail else 'PASS'}] {x}" for x in rh.ALL_CHECKS if x != g.START_LABEL]
    return "\n".join([*lines, f"[FAIL] {g.START_LABEL} (not implemented: this gate only reports; it never authorises)", "", "GATE: REFUSED. x"])


INSTALL = f"sealed plan digest {SEALED}\nexpected guard fingerprints host={HOST} namespace={NS}\nverified_quarantined: all owned rules verified; quarantine retained\n"
RELEASE = ("released: ok\nrelease evidence: " + json.dumps({"status": "released_verified", "state": STATE, "host": HOST, "namespace": NS,
                                                            "released_at": NOW - 900}) + "\nRESULT: released_verified\n")


@pytest.fixture
def inputs(tmp_path):
    first = answer(None, NOW - 500)
    attestation = ce.attest(first, "owner", ask=lambda prompt: prompt.split()[1], clock=lambda: NOW - 200)
    files = {"hetzner": answer(None, NOW - 7200), "contabo_1": first, "contabo_2": answer(attestation, NOW - 60), "gate_output": gate_text(),
             "install_output": INSTALL, "release_output": RELEASE, "policy": f"host={HOST}\nnamespace={NS}\n",
             "rehearsal": {"completed_at": NOW - 50000, "restore_verified": True, "rollback_verified": True, "backup_verified": True,
                           "hetzner_unchanged": True}}
    paths = {}

    def put(name, value):
        path = tmp_path / name
        path.write_text(value if isinstance(value, str) else json.dumps(value))
        paths[name] = str(path)
    for name, value in files.items():
        put(name, value)
    return SimpleNamespace(paths=paths, files=files, put=put)


def build(inputs, **over):
    return ce.assemble(**{**inputs.paths, "g2_reverified_at": NOW - 600, "guard": GUARD, "accepted": "e" * 64, "clock": lambda: NOW, **over})


def test_the_assembled_document_passes_the_real_gate(inputs):
    report = cg.evaluate(build(inputs), now=NOW)
    assert report.ready, failing(report)


@pytest.mark.parametrize("name,value,why", [
    ("hetzner", "not json", "Hetzner read"), ("hetzner", {"verdict": {}}, "Hetzner read"),
    ("contabo_1", {"verdict": {"authoritative": False}, "read_at": NOW}, "not authoritative"),
    ("gate_output", "", "startup gate"), ("gate_output", gate_text().replace("GATE: REFUSED.", ""), "startup gate"),
    ("gate_output", "\n".join(gate_text().splitlines()[-12:]), "incomplete"), ("gate_output", gate_text() + "\n" + gate_text(), "startup gate"),
    ("install_output", INSTALL.replace("verified_quarantined", "rolled_back"), "install output"),
    ("install_output", INSTALL + INSTALL, "install output"), ("install_output", "", "install output"),
    ("release_output", "RESULT: released_verified\n", "release output"), ("release_output", RELEASE + RELEASE, "release output"),
    ("policy", f"host={HOST}\n", "approved policy"), ("rehearsal", {"restore_verified": True}, "rehearsal record"),
])
def test_a_missing_or_ambiguous_input_is_refused(inputs, name, value, why):
    inputs.put(name, value)
    with pytest.raises(ce.Refused, match=why):
        build(inputs)


def test_bad_facts_are_copied_faithfully_and_the_gate_refuses_them(inputs):
    inputs.put("gate_output", gate_text(fail=[rh.ALL_CHECKS[4]]))
    doc = build(inputs)
    assert doc["startup_gate"]["problems"] == [rh.ALL_CHECKS[4]] and not cg.evaluate(doc, now=NOW).ready
    inputs.put("gate_output", gate_text())
    inputs.put("rehearsal", {**inputs.files["rehearsal"], "rollback_verified": False})
    assert not cg.evaluate(build(inputs), now=NOW).ready
    inputs.put("rehearsal", inputs.files["rehearsal"])
    assert not cg.evaluate(build(inputs, guard={"writes_enabled": True, "marker_present": True}), now=NOW).ready
    inputs.put("policy", f"host={'9' * 64}\nnamespace={NS}\n")
    assert not cg.evaluate(build(inputs), now=NOW).ready


def test_without_the_owners_attestation_the_gate_refuses(inputs):
    inputs.put("contabo_2", answer(None, NOW - 60))
    assert not cg.evaluate(build(inputs), now=NOW).ready


@pytest.mark.parametrize("typed", ["", "y", "2", "yes"])
def test_a_stop_not_confirmed_by_its_number_writes_no_attestation(typed):
    with pytest.raises(ce.Refused, match="not confirmed"):
        ce.attest(answer(None, NOW), "owner", ask=lambda prompt: typed)


def test_a_checklist_for_another_read_or_without_ids_cannot_be_attested():
    for change in (lambda c: c.update(fingerprint="0" * 64), lambda c: c["orders"][0].update(perm_id=0), lambda c: c.update(orders=[]),
                   lambda c: c.update(available=False)):
        read = answer(None, NOW)
        change(read["verdict"]["checklist"])
        with pytest.raises(ce.Refused):
            ce.attest(read, "owner", ask=lambda prompt: "1")


def test_the_write_guard_is_read_from_the_backend_and_an_unreadable_one_is_refused():
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout=json.dumps(GUARD))
    assert ce.write_guard("backend-x", run=run) == GUARD
    assert calls[0][:5] == [*g.DOCKER, "exec", "backend-x"]
    for bad in (lambda *a, **k: SimpleNamespace(returncode=1, stdout=""), lambda *a, **k: SimpleNamespace(returncode=0, stdout="{}")):
        with pytest.raises(ce.Refused):
            ce.write_guard("backend-x", run=bad)
    with pytest.raises(ce.Refused):
        ce.write_guard("--privileged", run=run)


def test_a_failing_audit_is_refused(monkeypatch):
    monkeypatch.setattr(g, "management_kwargs", dict)
    monkeypatch.setattr(g, "audit", lambda **kw: SimpleNamespace(failed=True, management="none"))
    with pytest.raises(ce.Refused):
        ce.management()


def test_outputs_are_private_and_never_overwritten(tmp_path):
    path = tmp_path / "e.json"
    ce.write_private(path, {"a": 1})
    assert os.stat(path).st_mode & 0o777 == 0o600
    with pytest.raises(ce.Refused):
        ce.write_private(path, {"a": 2})


def test_the_release_line_is_the_one_the_release_tool_prints():
    assert ce.RELEASE_PREFIX == qa.EVIDENCE_PREFIX and ce.STABLE in rh.ALL_CHECKS
