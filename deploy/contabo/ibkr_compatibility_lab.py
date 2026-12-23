"""Synthetic lab for the compatibility install, release receipt and recovery tools with the REAL nft, iptables and ip.

Real here: the three guard tables, the quarantine, the owned iptables chain and hook, the scratch namespaces, the holder's and the
backend's network namespaces and processes, the bridge and veth interfaces, the activation and receipt files, the journal, and the
tools' own command allowlist. Synthetic: only what Docker would report about containers and networks.

Must run inside an isolated outer network namespace (CI uses ``unshare --net``). No Docker, no broker, no DNS, no external route.
Fails, never skips, if the kernel lacks a feature. It proves rule loading and recovery, not packet delivery.
"""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import gateway_startup_gate as gate
import ibkr_compatibility_install as inst
import ibkr_compatibility_journal as journal
import ibkr_compatibility_recover as rec
import ibkr_compatibility_release_receipt as pub
import ibkr_egress
import quarantine_apply as qa

HOLDER, BACKEND, GATEWAY = "d" * 64, "a" * 64, "9" * 64
BROKER_ID, EGRESS_ID = "b" * 64, "f" * 64
IDS = {"holder_id": HOLDER, "backend_id": BACKEND, "gateway_id": GATEWAY}
ENDPOINTS = {
    "backend": dict(id=BACKEND, network=BROKER_ID, endpoint="c" * 64, veth="vethback", mac="02:00:00:00:00:01", ip="10.250.240.20"),
    "gateway": dict(id=HOLDER, network=BROKER_ID, endpoint="e" * 64, veth="vethhold", mac="02:00:00:00:00:02", ip="10.250.240.10"),
}
EGRESS_ENDPOINT = dict(EndpointID="1" * 64, MacAddress="02:00:00:00:00:03", IPv4Address="10.250.241.10/24")
RECORDS = [{"hostname": "cdc1.ibllc.com", "ipv4": "8.17.22.31"}]
REAL_RUN = inst.run


class Crash(BaseException):
    """The process dying: nothing in the tools may catch it."""


def sh(*argv):
    r = subprocess.run(argv, capture_output=True, text=True)
    if r.returncode != 0:
        raise AssertionError((argv, r.stderr))
    return r.stdout


def network(name, ident, subnet, members, internal):
    return dict(Name=name, Id=ident, Driver="bridge", Scope="local", Internal=internal, EnableIPv6=False,
                Options={"com.docker.network.bridge.name": ibkr_egress.BRIDGES[name],
                         "com.docker.network.bridge.enable_icc": "false"},
                IPAM={"Config": [{"Subnet": subnet}]}, Containers=members)


class Lab:
    def __init__(self):
        self.pids = {}
        self.fail = None          # predicate(write_number) -> "refuse" | "crash-before" | "crash-after"
        self.writes = 0
        parent = os.readlink("/proc/self/ns/net")
        for role in ("backend", "gateway"):
            child = subprocess.Popen(["unshare", "--net", "sleep", "3600"])
            for _ in range(200):
                if os.readlink(f"/proc/{child.pid}/ns/net") != parent:
                    break
                time.sleep(0.01)
            else:
                raise AssertionError("namespace was not created")
            self.pids[role] = child
        sh("ip", "link", "add", "olbosibkr0", "type", "bridge")
        sh("ip", "link", "set", "olbosibkr0", "up")
        for role, ep in ENDPOINTS.items():
            pid = str(self.pids[role].pid)
            sh("ip", "link", "add", ep["veth"], "type", "veth", "peer", "name", "eth0", "address", ep["mac"], "netns", pid)
            sh("ip", "link", "set", ep["veth"], "master", "olbosibkr0", "up")
            sh("nsenter", "-t", pid, "-n", "ip", "addr", "add", ep["ip"] + "/24", "dev", "eth0")
            sh("nsenter", "-t", pid, "-n", "ip", "link", "set", "eth0", "up")
        # The layout the verifier requires: Docker's two chains first, FORWARD DROP, then someone else's rules.
        sh("iptables", "-P", "FORWARD", "DROP")
        for chain in ("DOCKER-USER", "DOCKER-FORWARD", "LAB-UFW"):
            sh("iptables", "-N", chain)
        for chain in ("DOCKER-USER", "DOCKER-FORWARD", "LAB-UFW"):
            sh("iptables", "-A", "FORWARD", "-j", chain)
        sh("iptables", "-A", "DOCKER-USER", "-i", "unrelated", "-j", "RETURN")

    def close(self):
        for child in self.pids.values():
            child.kill()
            child.wait(timeout=5)

    # what Docker would say ---------------------------------------------------
    def networks(self):
        broker = network(ibkr_egress.BROKER, BROKER_ID, "10.250.240.0/24", {
            e["id"]: dict(EndpointID=e["endpoint"], MacAddress=e["mac"], IPv4Address=e["ip"] + "/24")
            for e in ENDPOINTS.values()}, True)
        egress = network(ibkr_egress.EGRESS, EGRESS_ID, "10.250.241.0/24", {HOLDER: EGRESS_ENDPOINT}, False)
        return {BROKER_ID: broker, EGRESS_ID: egress, ibkr_egress.BROKER: broker, ibkr_egress.EGRESS: egress}

    def container(self, ident):
        if ident == GATEWAY:
            return dict(Id=GATEWAY, State=dict(Running=False, Status="created", Pid=0, StartedAt="0001-01-01T00:00:00Z"),
                        HostConfig=dict(RestartPolicy=dict(Name="no"), NetworkMode="container:" + HOLDER))
        role = "gateway" if ident == HOLDER else "backend"
        ep = ENDPOINTS[role]
        attached = {ibkr_egress.BROKER: dict(NetworkID=BROKER_ID, EndpointID=ep["endpoint"], MacAddress=ep["mac"], IPAddress=ep["ip"])}
        if ident == HOLDER:
            attached[ibkr_egress.EGRESS] = dict(NetworkID=EGRESS_ID, EndpointID=EGRESS_ENDPOINT["EndpointID"],
                                                MacAddress=EGRESS_ENDPOINT["MacAddress"], IPAddress="10.250.241.10")
        return dict(Id=ident, State=dict(Running=True, Status="running", Pid=self.pids[role].pid,
                                         StartedAt="2026-12-22T01:00:00Z"),
                    HostConfig=dict(RestartPolicy=dict(Name="no")),
                    Config=dict(Env=["BROKER_WRITES_ENABLED=false", "EXECUTION_ENABLED=false"]),
                    NetworkSettings=dict(Networks=attached))

    # the tools' runner, with their real allowlist for everything but Docker --
    def command(self, argv, plan=None):
        if argv[:len(gate.DOCKER)] == gate.DOCKER:
            rest = argv[len(gate.DOCKER):]
            value = self.networks()[rest[-1]] if rest[0] == "network" else self.container(rest[-1])
            return subprocess.CompletedProcess(argv, 0, json.dumps([value]), "")
        cmd = argv[4:] if argv[0] == "nsenter" else argv
        write = (cmd[0] == "nft" and cmd[1] == "-f" and not cmd[2].endswith("quarantine.nft")) or (
            cmd[0] == "iptables" and cmd[1] not in ("-S", "--version"))
        verdict = None
        if write:
            self.writes += 1
            verdict = self.fail(self.writes) if self.fail else None
        if verdict == "refuse":
            return subprocess.CompletedProcess(argv, 1, "", "injected")
        if verdict == "crash-before":
            raise Crash()
        result = REAL_RUN(argv, plan)
        if write and result.returncode != 0:
            raise AssertionError((argv, result.stderr))
        if verdict == "crash-after":
            raise Crash()
        return result


def tables(prefix=()):
    return sorted(line for line in sh(*prefix, "nft", "list", "tables").splitlines() if "olbos_ibkr" in line)


def main():
    if os.geteuid() != 0 or os.readlink("/proc/self/ns/net") == os.readlink("/proc/1/ns/net"):
        raise RuntimeError("isolated outer network namespace required")
    root = pathlib.Path(tempfile.mkdtemp(prefix="compat-lab-"))
    etc = root / "etc"
    etc.mkdir(mode=0o700)
    drafts = root / "drafts"          # the tool refuses to draft beside the activation file itself
    drafts.mkdir(mode=0o700)
    marker = etc / "gateway-manual-start"
    marker.write_text("")
    inst.RUN_DIR = str(root / "run")
    qa.RUN_DIR = str(root / "quarantine")
    gate.MARKER = str(marker)
    gate.APPROVED_POLICY = str(etc / "approved-policy")
    qa.FILTER_BASELINE, qa.FILTER_OWNED = str(etc / "filter-baseline"), str(etc / "filter-owned")
    qa.ENDPOINT_BINDING = str(etc / "endpoint-binding.json")
    activation, journal_dir, review = str(etc / "compatibility-activation"), str(root / "journal"), str(root / "review")

    lab = Lab()
    command = lab.command            # ONE object: the tools pick the plan-aware allowlist by ``command is run``
    inst.run = command
    try:
        installed = qa.install(qa.run, execute=False, enabled=True, run_dir=qa.RUN_DIR)
        assert installed.status == "dry_run", installed.lines
        digest = installed.lines[0].split()[2].rstrip(";")
        installed = qa.install(qa.run, execute=True, confirm=digest, enabled=True, run_dir=qa.RUN_DIR)
        assert installed.status == "installed_verified", installed.lines
        baseline = sh("iptables", "-S")
        quarantined = tables()
        holder_ns = ("nsenter", "-t", str(lab.pids["gateway"].pid), "-n")

        expected = root / "expected.json"
        expected.write_text(json.dumps(ENDPOINTS))

        def install(**kw):
            return inst.install(command, records=RECORDS, expected=ENDPOINTS, ids=IDS, activation_file=activation,
                                run_dir=inst.RUN_DIR, journal_dir=journal_dir, review_dir=review, **kw)

        def approve():
            draft = str(drafts / "draft-activation")
            out = install(activation_draft=draft, minutes=30)
            assert out.status == "dry_run" and "DRAFT written" in "\n".join(out.lines), out.lines
            if os.path.exists(activation):
                os.unlink(activation)
            os.link(draft, activation)
            os.unlink(draft)
            return next(x for x in out.lines if x.startswith("sealed")).split()[-1]

        def apply():
            sealed = approve()
            lab.writes = 0
            return install(execute=True, confirm=sealed[:12], enabled=True)

        def recover(**kw):
            return rec.recover(command, run_dir=inst.RUN_DIR, journal_dir=journal_dir, **kw)

        def undo():
            dry = recover()
            assert dry.status == "dry_run", dry.lines
            out = recover(execute=True, confirm=dry.lines[0].split()[-1][:12], enabled=True)
            assert out.status == "recovered_quarantined", out.lines

        def clean(label):
            assert sh("iptables", "-S") == baseline, (label, sh("iptables", "-S"))
            assert tables() == quarantined, (label, tables())
            assert tables(holder_ns) == [], (label, tables(holder_ns))

        sealed = approve()
        out = install(execute=True, confirm=sealed[:12], enabled=False)
        assert out.status == "refused" and "LIVE_APPLY_ENABLED is False" in "\n".join(out.lines), out.lines
        clean("disabled")
        print("PASS dry run on the real host tools; disabled apply changes nothing", flush=True)

        out = apply()
        assert out.status == "verified_quarantined", out.lines
        assert "grants nothing" in "\n".join(out.lines), out.lines
        assert "-A DOCKER-USER -i olbosibkr0 -o olbosibkr0 -j OLBOS_IBKR_BRIDGE" in sh("iptables", "-S")
        assert len(tables()) == len(quarantined) + 2 and len(tables(holder_ns)) == 1
        print("PASS install verified against real nft and iptables; quarantine retained", flush=True)

        def publish(**kw):
            return pub.publish(command, draft=str(pathlib.Path(review) / "compatibility-review.draft.json"), ids=IDS,
                               run_dir=inst.RUN_DIR, **kw)
        dry = publish()
        assert dry.status == "dry_run", dry.lines
        out = publish(execute=True, confirm=dry.lines[0].split()[-1][:12], enabled=True)
        assert out.status == "published", out.lines
        pathlib.Path(gate.APPROVED_POLICY).write_text(out.lines[-1].split("\n", 1)[1] + "\n")
        want = qa.expected_fingerprint(command, str(pathlib.Path(inst.RUN_DIR) / "quarantine.nft"))
        problems, verified = qa.verify_state(command, IDS, want_fp=want, expect="present")
        assert problems == [] and verified, problems
        print("PASS published receipt satisfies the quarantine release verifier with no problems", flush=True)

        undo()
        clean("undo verified install")
        print("PASS a verified install is undone to the exact baseline", flush=True)

        for at in range(1, 8):
            lab.fail = lambda n, at=at: "refuse" if n == at else None
            out = apply()
            lab.fail = None
            assert out.status == "rolled_back_quarantined", (at, out.lines)
            clean(f"refused write {at}")
            leftover = pathlib.Path(journal_dir)
            if leftover.exists():          # keep the evidence, free the path for the next attempt
                leftover.rename(f"{journal_dir}.refused-{at}")
                os.rename(inst.bundle_path(journal_dir), f"{inst.bundle_path(journal_dir)}.refused-{at}")
        print("PASS each of the seven writes failing rolls back to the exact baseline", flush=True)

        for at in range(1, 8):
            for when in ("crash-before", "crash-after"):
                lab.fail = lambda n, at=at, when=when: when if n == at else None
                try:
                    apply()
                except Crash:
                    pass
                else:
                    raise AssertionError((at, when, "did not crash"))
                lab.fail = None
                undo()
                clean(f"{when} {at}")
        assert not journal.LIVE_RECOVERY_ENABLED
        print("PASS a crash before and after each of the seven writes is recovered to the exact baseline", flush=True)
        print("PASS compatibility install, receipt and recovery against the real nft and iptables", flush=True)
    finally:
        inst.run = REAL_RUN
        lab.close()


if __name__ == "__main__":
    main()
