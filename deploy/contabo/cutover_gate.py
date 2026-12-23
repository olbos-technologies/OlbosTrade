#!/usr/bin/env python3
"""G4 final cutover readiness gate: one offline, read-only judgement over one assembled evidence file. It NEVER authorises a cutover.

It answers a single question for the owner: is every technical safety condition shown, together, on ONE consistent set of fresh evidence?
It does not collect evidence, run a command, touch a broker, a host or a container, or start anything. The cutover itself, the Gateway
start and the activation of trading are separate acts that need the owner's own approvals; ``cutover_authorized`` is a constant False.

Each section of the evidence is the verbatim output of a reviewed tool (the authoritative reconciliation verdict, the order screen, the
protective-stop attestation, the startup gate's problems, the firewall apply result, the write guard status, the rehearsal record and the
G2 destination re-verification). The gate cross-checks them against each other, so a pass in one layer cannot be paired with a pass
for a different account state:

* the Hetzner verdict and BOTH Contabo-session verdicts are authoritative, for the expected paper account, with EQUAL fingerprints. A
  fingerprint covers every position and every resting order including permanent ids, so equality is the evidence that the new Gateway
  session sees the same orders as the old one and that perm ids are continuous (it is not merely a claim);
* no position is under-covered and no orphan order exists; the order screen passed on that same fingerprint; the stop attestation says
  ``attested_protected`` on that same fingerprint (or there is no position at all);
* the startup gate reports no problem, the firewall apply verified exactly the approved policy fingerprints, trading writes are still
  off with the manual-start marker present, the rehearsal (restore, rollback, backup, Hetzner unchanged) is recent, and the G2 destination
  record still hashes to the reviewed file and was re-verified recently;
* every timestamp is fresh. Anything missing, extra, malformed, stale or inconsistent fails with a fixed reason; the output carries labels,
  booleans and the evidence digest, never an account, an order or a container identifier.

``evidence_digest`` is what the owner's separate approval must bind (``approval_bound`` checks a root-owned file holding
``sha256("cutover-approved|<digest>|<expires>")``); the approval never makes this module authorise anything.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

import gateway_startup_gate as gate

CUTOVER_AUTHORIZED = False                     # constant: this module reports readiness only; asserted by tests
APPROVAL_FILE = "/etc/olbos/cutover-approval"
G2_FILE = Path(__file__).resolve().parent / "ibkr-destinations.primary.json"
MAX_EVIDENCE_AGE = 15 * 60                     # seconds between assembly and judgement, and between a live read and assembly
# Hetzner is stopped hours before the gate can run, so its read cannot be 15 minutes old. Owner decision 2026-12-23: 6 hours,
# and only before the Contabo reads, which must carry the very same fingerprint.
MAX_HETZNER_AGE = 6 * 3600
MAX_RELEASE_AGE = 4 * 3600                     # a quarantine release older than this belongs to some earlier attempt
MAX_REHEARSAL_AGE = 24 * 3600
MAX_G2_AGE = 24 * 3600
MAX_APPROVAL_VALIDITY = 3600
_HEX = re.compile(r"[0-9a-f]{64}")
TOP = {"schema", "captured_at", "expected_account_suffix", "hetzner", "contabo", "order_screen", "attestation", "startup_gate",
       "firewall", "approved_policy", "write_guard", "rehearsal", "g2"}


class Report:
    def __init__(self):
        self.checks, self.digest = {}, None

    def check(self, label: str, ok: bool) -> bool:
        self.checks[label] = bool(ok)
        return bool(ok)

    @property
    def ready(self) -> bool:
        return bool(self.checks) and all(self.checks.values())

    def lines(self) -> list[str]:
        out = [f"[{'PASS' if ok else 'FAIL'}] {label}" for label, ok in self.checks.items()]
        out.append(f"evidence_digest={self.digest}" if self.digest else "evidence_digest=unavailable")
        out.append(f"READY FOR THE OWNER'S DECISION: {'yes' if self.ready else 'NO'}. cutover_authorized=false. This is a readiness report, never an approval.")
        return out


def _epoch(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 1_000_000_000 <= value <= 4_102_444_800


def _fresh(value, now, limit) -> bool:
    return _epoch(value) and -60 <= now - value <= limit


def _fp(value) -> bool:
    return isinstance(value, str) and _HEX.fullmatch(value) is not None


def _verdict_ok(v, suffix) -> bool:
    """An authoritative reconciliation verdict (``Verdict.as_dict``) for the expected paper account, with its fingerprint."""
    return (isinstance(v, dict) and v.get("authoritative") is True and v.get("reasons") == [] and _fp(v.get("fingerprint"))
            and v.get("account_suffix") == suffix and v.get("full_protection_verified") is False
            and isinstance(v.get("positions"), int) and isinstance(v.get("resting_orders"), int)
            and v.get("unprotected_positions") == [] and v.get("orphan_orders") == [])


def _firewall_shape(fw) -> bool:
    """``firewall_apply.py``'s result, or the compatibility install's (a br_netfilter host) with its release record."""
    if not isinstance(fw, dict):
        return False
    keys = {"applied_verified": {"status", "host", "namespace"}, "verified_quarantined": {"status", "host", "namespace", "release"}}
    return isinstance(fw.get("status"), str) and set(fw) == keys.get(fw["status"])


def _released(fw, first_read_at, now) -> bool:
    record = fw.get("release")
    return (isinstance(record, dict) and set(record) == {"status", "state", "host", "namespace", "released_at"}
            and record["status"] == "released_verified" and _fp(record["state"])
            and record["host"] == fw.get("host") and record["namespace"] == fw.get("namespace")
            and _fresh(record["released_at"], now, MAX_RELEASE_AGE) and record["released_at"] <= first_read_at)


def canonical(evidence) -> str:
    return hashlib.sha256(json.dumps(evidence, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def evaluate(evidence, *, now: float | None = None, g2_file: Path = G2_FILE) -> Report:
    """Judge one evidence document. Never raises: any problem is a failed check."""
    r = Report()
    now = time.time() if now is None else now
    try:
        if not (isinstance(evidence, dict) and set(evidence) == TOP and evidence["schema"] == 1):
            r.check("evidence has exactly the expected sections", False)
            return r
        r.check("evidence has exactly the expected sections", True)
        r.digest = canonical(evidence)
        suffix = evidence["expected_account_suffix"]
        r.check("evidence is recent", _fresh(evidence["captured_at"], now, MAX_EVIDENCE_AGE))
        r.check("expected account suffix is four characters of a paper account", isinstance(suffix, str) and re.fullmatch(r"[0-9]{4}", suffix) is not None)

        hz, cb = evidence["hetzner"], evidence["contabo"]
        hz_ok = isinstance(hz, dict) and set(hz) == {"verdict", "read_at"} and _verdict_ok(hz["verdict"], suffix) and _fresh(hz["read_at"], now, MAX_HETZNER_AGE)
        r.check("Hetzner verdict is authoritative for the expected account, with no under-covered position and no orphan order, and under 6 hours old", hz_ok)
        reads = cb.get("reads") if isinstance(cb, dict) and set(cb) == {"reads", "session"} else None
        cb_ok = (isinstance(reads, list) and len(reads) == 2 and all(isinstance(x, dict) and set(x) == {"verdict", "read_at"} for x in reads)
                 and all(_verdict_ok(x["verdict"], suffix) and _fresh(x["read_at"], now, MAX_EVIDENCE_AGE) for x in reads)
                 and reads[0]["read_at"] < reads[1]["read_at"] and cb["session"] == "contabo_gateway")
        r.check("two later Contabo-session verdicts are authoritative, ordered in time, fresh, with no under-covered position and no orphan order", cb_ok)
        r.check("the Hetzner read was taken before both Contabo reads", hz_ok and cb_ok and hz["read_at"] < reads[0]["read_at"])
        fingerprints = {hz["verdict"]["fingerprint"], *[x["verdict"]["fingerprint"] for x in reads]} if hz_ok and cb_ok else None
        same = fingerprints is not None and len(fingerprints) == 1
        r.check("Hetzner and both Contabo reads have ONE fingerprint (same positions, orders and permanent ids across sessions)", same)
        fp = hz["verdict"]["fingerprint"] if same else None
        positions = hz["verdict"]["positions"] if same else None

        screen = evidence["order_screen"]
        r.check("order screen passed on that same fingerprint and never authorised anything",
                same and isinstance(screen, dict) and screen.get("observation_passed") is True and screen.get("cutover_authorized") is False
                and screen.get("reasons") == [] and screen.get("fingerprint") == fp and screen.get("positions") == positions)
        att = evidence["attestation"]
        att_ok = isinstance(att, dict) and att.get("fingerprint", fp) == fp and (
            (positions == 0 and att.get("status") == "no_positions") or (att.get("status") == "attested_protected" and att.get("fingerprint") == fp
                                                                          and att.get("reasons") == [] and att.get("point_in_time") is True))
        r.check("protective stops are attested on that same fingerprint (or the account holds no position)", same and att_ok)

        sg = evidence["startup_gate"]
        r.check("startup gate reports no problem, and the accepted management set is 'none' or a digest",
                isinstance(sg, dict) and set(sg) == {"problems", "management"} and sg["problems"] == []
                and (sg["management"] == "none" or _fp(sg["management"])))
        fw, pol = evidence["firewall"], evidence["approved_policy"]
        r.check("the applied firewall verified exactly the approved policy fingerprints",
                _firewall_shape(fw) and isinstance(pol, dict) and set(pol) == {"host", "namespace"} and _fp(pol["host"]) and _fp(pol["namespace"])
                and fw["host"] == pol["host"] and fw["namespace"] == pol["namespace"])
        if isinstance(fw, dict) and fw.get("status") == "verified_quarantined":
            # The compatibility install ends quarantined, so its result alone does not show that traffic was ever allowed.
            r.check("the quarantine was released and verified for those fingerprints, recently and before the Contabo reads",
                    cb_ok and _released(fw, reads[0]["read_at"], now))
        wg = evidence["write_guard"]
        r.check("broker writes are still off and the manual-start marker is present (activation is a separate approval)",
                isinstance(wg, dict) and set(wg) == {"writes_enabled", "marker_present"} and wg["writes_enabled"] is False and wg["marker_present"] is True)
        rh = evidence["rehearsal"]
        r.check("the rehearsal is recent: restore, rollback and backup verified, Hetzner unchanged",
                isinstance(rh, dict) and set(rh) == {"completed_at", "restore_verified", "rollback_verified", "backup_verified", "hetzner_unchanged"}
                and _fresh(rh["completed_at"], now, MAX_REHEARSAL_AGE) and all(rh[k] is True for k in ("restore_verified", "rollback_verified",
                                                                                                    "backup_verified", "hetzner_unchanged")))
        g2 = evidence["g2"]
        try:
            current = hashlib.sha256(Path(g2_file).read_bytes()).hexdigest()
        except OSError:
            current = None
        r.check("the G2 destination record is the reviewed one and was re-verified recently (primary address only)",
                isinstance(g2, dict) and set(g2) == {"record_sha256", "reverified_at", "addresses"} and g2["record_sha256"] == current
                and g2["addresses"] == ["8.17.22.31"] and _fresh(g2["reverified_at"], now, MAX_G2_AGE))
    except Exception:                                           # noqa: BLE001 - never raises; a surprise is a failed check
        r.check("evidence could be judged without an internal error", False)
    return r


def approval_bound(digest, *, path: str = APPROVAL_FILE, owner_uid: int = 0, lstat=os.lstat, clock=time.time) -> bool:
    """Whether a root-owned approval file binds THIS evidence digest (``activate``-style, short-lived). Reports nothing else."""
    if not (isinstance(digest, str) and _HEX.fullmatch(digest)):
        return False
    try:
        st = lstat(path)
        if (st.st_mode & 0o7777) not in (0o400, 0o600) or not gate._trusted_file(path, owner_uid, lstat):
            return False
        lines = (gate._read_text(path, owner_uid, lstat) or "").splitlines()
        if len(lines) != 2 or not lines[0].startswith("approved=") or not lines[1].startswith("expires="):
            return False
        value, expires = lines[0][9:], lines[1][8:]
        if not (_HEX.fullmatch(value) and re.fullmatch(r"[1-9][0-9]{0,11}", expires)):
            return False
        now = clock()
        return now < int(expires) <= now + MAX_APPROVAL_VALIDITY and value == hashlib.sha256(f"cutover-approved|{digest}|{expires}".encode()).hexdigest()
    except Exception:                                           # noqa: BLE001
        return False


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--evidence", type=Path, required=True, help="the assembled evidence JSON")
    args = ap.parse_args(argv)
    try:
        evidence = json.loads(args.evidence.read_text())
    except (OSError, ValueError):
        print("refused: the evidence file could not be read.", file=sys.stderr)
        return 2
    report = evaluate(evidence)
    print("\n".join(report.lines()))
    if report.digest:
        print(f"approval_bound={'yes' if approval_bound(report.digest) else 'no'} (a separate, short-lived, root-owned owner approval file)")
    return 0 if report.ready else 1


if __name__ == "__main__":
    sys.exit(main())
