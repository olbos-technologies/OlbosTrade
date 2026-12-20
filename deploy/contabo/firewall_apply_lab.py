"""Synthetic lab for deploy/contabo/firewall_apply.py with the REAL nft: the rendered rule files must load, replace atomically and
idempotently, produce exactly the fingerprint computed in a throwaway namespace, and a snapshot restore must reproduce the previous state.

Must run inside an isolated outer network namespace (CI uses ``unshare --net``). No Docker, no broker, no DNS, no external interface; the
holder's namespace is simulated by the same throwaway namespace. Fails, never skips, if the kernel lacks a required feature.
"""
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import firewall_apply as fa
import gateway_startup_gate as gate
import ibkr_egress

RECORDS = [{"hostname": "cdc1.ibllc.com", "ipv4": "8.17.22.31"}]
EP = {role: dict(id=str(i) * 64, network="a" * 64, endpoint=str(i + 3) * 64, veth=f"{role}h", mac=f"02:00:00:00:00:0{i}", ip=f"10.45.0.{i + 1}")
      for role, i in (("backend", 1), ("gateway", 2))}


def host_fp():
    return fa.fingerprints(fa.run, None)


def main():
    if os.geteuid() != 0 or os.readlink("/proc/self/ns/net") == os.readlink("/proc/1/ns/net"):
        raise RuntimeError("isolated outer network namespace required")
    work = tempfile.mkdtemp(prefix="fw-apply-lab-")
    os.chmod(work, 0o700)
    fa.RUN_DIR = work
    fa._prepare_dir(work)
    host, ns = fa.build_texts(RECORDS, EP, EP, "eth1")

    # A "before" state to restore: the blanket tables from ibkr_egress.
    baseline = Path(work) / "baseline.nft"
    baseline.write_text(ibkr_egress.render([]))
    gate_run = fa.subprocess.run(["nft", "-f", str(baseline)], capture_output=True, text=True)
    assert gate_run.returncode == 0, gate_run.stderr
    before_fp = host_fp()[0]
    snap = fa.snapshots(fa.run, None)
    assert snap[("inet", "olbos_ibkr_guard")] and snap[("bridge", "olbos_ibkr_l2")] and snap[("inet", "olbos_ibkr_namespace")] is None
    print("PASS baseline tables loaded and snapshotted; namespace table absent", flush=True)

    host_file, ns_file = fa._write(work, "host.nft", host), fa._write(work, "ns.nft", ns)
    for path in (host_file, ns_file):
        assert fa.run(["nft", "-c", "-f", path]).returncode == 0
    want = fa.expected_fingerprints(fa.run, host_file, ns_file)
    assert want and all(want), want
    print("PASS rendered files validate and expected fingerprints computed in a throwaway namespace", flush=True)

    for round_ in (1, 2):                                          # the second round proves a replace is idempotent
        for path in (host_file, ns_file):
            r = fa.run(["nft", "-f", path])
            assert r.returncode == 0, r.stderr
        got = fa.fingerprints(fa.run, None)
        assert got == want, (round_, got, want)
    assert got[0] != before_fp
    print("PASS applied twice: installed tables read back with exactly the expected fingerprints", flush=True)
    assert gate.installed_policy_fingerprint(fa.run) == want[0]
    print("PASS the gate's own host fingerprint function agrees", flush=True)

    # A rule file that does not validate changes nothing.
    bad = fa._write(work, "rollback-host.nft", "table inet olbos_ibkr_guard {\n chain x { type filter hook nosuchhook priority 0; }\n}\n")
    assert fa.run(["nft", "-c", "-f", bad]).returncode != 0
    assert fa.fingerprints(fa.run, None) == want
    os.unlink(bad)
    print("PASS an invalid file is rejected by the syntax check and nothing changed", flush=True)

    out = fa.Outcome()
    assert fa._restore(fa.run, None, snap, work, out), out.lines
    assert host_fp()[0] == before_fp
    assert fa.snapshots(fa.run, None)[("inet", "olbos_ibkr_namespace")] is None
    print("PASS restore reproduced the previous host tables and removed the namespace table, confirmed by fingerprint", flush=True)
    print("PASS OPS firewall apply tool against the real nft (synthetic namespace)", flush=True)


if __name__ == "__main__":
    main()
