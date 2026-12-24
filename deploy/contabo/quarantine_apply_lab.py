"""Synthetic lab for deploy/contabo/quarantine_apply.py with the REAL nft: the quarantine installs atomically and idempotently, reads back with
exactly the fingerprint computed in a throwaway namespace, a replaced table is restored, the release transaction removes only the two tables
(a neighbouring table survives), and the quarantine actually drops traffic on the two bridge names while an unrelated interface is unaffected.

Must run inside an isolated outer network namespace (CI uses ``unshare --net``). No Docker, no broker, no DNS, no external interface.
The tables name the bridges by string, so no bridge has to exist for them to load. Fails, never skips, if the kernel lacks a feature.
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ibkr_pre_attach_quarantine as q
import quarantine_apply as qa


def nft(*args, check=True, text=None):
    r = subprocess.run(["nft", *args], capture_output=True, text=True, input=text)
    if check and r.returncode != 0:
        raise AssertionError((args, r.stderr))
    return r


def main():
    if os.geteuid() != 0 or os.readlink("/proc/self/ns/net") == os.readlink("/proc/1/ns/net"):
        raise RuntimeError("isolated outer network namespace required")
    work = tempfile.mkdtemp(prefix="quarantine-lab-")
    os.chmod(work, 0o700)
    qa.RUN_DIR = work
    read = qa.run

    # A neighbouring table that must never be touched by anything the tool does.
    nft("-f", "-", text="table inet olbos_neighbour {\n chain c {\n  type filter hook input priority 0; policy accept;\n  counter\n }\n}\n")
    neighbour = nft("list", "table", "inet", "olbos_neighbour").stdout

    assert qa.state(read, None) == "absent"
    lines = qa.status(read, work)
    assert "quarantine: absent" in lines[0], lines
    print("PASS status reports the quarantine absent and changes nothing", flush=True)

    dry = qa.install(read, execute=False, enabled=True, run_dir=work)
    assert dry.status == "dry_run", dry.lines
    assert qa.state(read, None) == "absent"
    digest12 = dry.lines[0].split()[2].rstrip(";")
    out = qa.install(read, execute=True, confirm="0" * 12, enabled=True, run_dir=work)
    assert out.status == "refused" and qa.state(read, None) == "absent"
    out = qa.install(read, execute=True, confirm=digest12, enabled=False, run_dir=work)
    assert out.status == "refused" and "LIFECYCLE_ENABLED is False" in "\n".join(out.lines)
    out = qa.install(read, execute=True, confirm=digest12, enabled=True, run_dir=work)
    assert out.status == "installed_verified", out.lines
    path = os.path.join(work, "quarantine.nft")
    want = qa.expected_fingerprint(read, path)
    assert want and qa.state(read, want) == "present"
    first = qa.snapshots(read)
    out = qa.install(read, execute=True, confirm=digest12, enabled=True, run_dir=work)
    assert out.status == "installed_verified" and qa.snapshots(read) == first
    print("PASS install verified by fingerprint, idempotent, refused without the confirmation or the enabled constant", flush=True)

    assert nft("list", "table", "inet", "olbos_neighbour").stdout == neighbour
    # Tamper with one of the two tables: the state is no longer 'present', and a re-install restores the exact rendered tables.
    nft("-f", "-", text=f"table inet {q.TABLE}\ndelete table inet {q.TABLE}\ntable inet {q.TABLE} {{\n chain quarantine_input {{\n  type filter hook input priority -310; policy accept;\n }}\n}}\n")
    assert qa.state(read, want) == "other"
    out = qa.install(read, execute=True, confirm=digest12, enabled=True, run_dir=work)
    assert out.status == "installed_verified" and qa.state(read, want) == "present"
    print("PASS a tampered table is detected and a re-install restores exactly the rendered tables", flush=True)

    # The quarantine really drops on the two bridge names (and only those): a veth pair stands in for each, bridges are not needed.
    def sh(*cmd):
        r = subprocess.run(cmd, capture_output=True, text=True)
        assert r.returncode == 0, (cmd, r.stderr)
    for peer_a, peer_b, addr_a, addr_b in (("olbosibkr0", "lab0peer", "10.99.0.1", "10.99.0.2"), ("labplain0", "labplain1", "10.99.1.1", "10.99.1.2")):
        sh("ip", "link", "add", peer_a, "type", "veth", "peer", "name", peer_b)
        sh("ip", "addr", "add", addr_a + "/24", "dev", peer_a)
        sh("ip", "addr", "add", addr_b + "/24", "dev", peer_b)
        sh("ip", "link", "set", peer_a, "up")
        sh("ip", "link", "set", peer_b, "up")
    # A UDP packet sent out of the quarantined interface name is dropped by the output hook (the sender sees EPERM); the plain one goes out.
    import errno
    import socket

    def send(device, dst):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, device.encode())
            sock.settimeout(2)
            sock.sendto(b"lab", (dst, 9))
            return 0
        except OSError as exc:
            return exc.errno
        finally:
            sock.close()
    assert send("olbosibkr0", "10.99.0.2") == errno.EPERM, "the quarantined interface name must drop"
    assert send("labplain0", "10.99.1.2") == 0, "an unrelated interface must be unaffected"
    counters = nft("-j", "list", "table", "inet", q.TABLE).stdout
    assert any(e.get("counter", {}).get("packets", 0) > 0 for item in json.loads(counters)["nftables"] if "rule" in item for e in item["rule"]["expr"]), counters
    print("PASS packets on the quarantined interface name are dropped and counted; an unrelated interface keeps working", flush=True)

    # Release (the transaction the tool uses): only the two quarantine tables go, the neighbour stays, and the tool's own check reports 'absent'.
    release = Path(work) / "release.nft"
    release.write_text("".join(f"delete table {fam} {name}\n" for fam, name in qa.TABLES))
    assert qa.run(["nft", "-c", "-f", str(release)]).returncode == 0
    assert qa.run(["nft", "-f", str(release)]).returncode == 0
    assert qa.state(read, want) == "absent" and nft("list", "table", "inet", "olbos_neighbour").stdout == neighbour
    out = qa.install(read, execute=True, confirm=digest12, enabled=True, run_dir=work)
    assert out.status == "installed_verified" and qa.state(read, want) == "present"
    print("PASS release transaction removes only the two tables; the quarantine can be re-established afterwards", flush=True)
    # The boot entry point against the real nft, from an absent quarantine: disabled changes nothing; enabled installs exactly it.
    import quarantine_boot as qb
    release.write_text("".join(f"delete table {fam} {name}\n" for fam, name in qa.TABLES))   # install cleared it
    assert qa.run(["nft", "-f", str(release)]).returncode == 0 and qa.state(read, want) == "absent"
    boot_dir = os.path.join(work, "boot")
    qa.RUN_DIR = boot_dir          # the tool's allowlist names the run directory
    assert qb.boot(qa.run, run_dir=boot_dir) == qb.EXIT_DISABLED and qa.state(read, want) == "absent"
    assert qb.boot(qa.run, enabled=True, run_dir=boot_dir) == qb.EXIT_PRESENT and qa.state(read, want) == "present"
    assert qb.boot(qa.run, enabled=True, run_dir=boot_dir) == qb.EXIT_PRESENT
    assert nft("list", "table", "inet", "olbos_neighbour").stdout == neighbour
    print("PASS the boot entry point installs exactly the quarantine and is idempotent", flush=True)
    print("PASS quarantine lifecycle against the real nft", flush=True)


if __name__ == "__main__":
    main()
