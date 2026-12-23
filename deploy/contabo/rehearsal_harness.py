#!/usr/bin/env python3
"""Disposable rehearsal of the private-path sequence with a REAL Docker daemon, real nft/iptables and the real tools.

Containers are synthetic (a busybox image): no vendor image, no credentials, no database, no external interface. The tools are
copied into the disposable environment and their disable flags are switched on IN THAT COPY ONLY; each flip must match exactly
once. The repository stays disabled. The command-line tools are then driven as the owner would drive them.

It must run as root inside private network AND mount namespaces (``unshare --net --mount``) on a throwaway machine, because it
starts its own Docker daemon and mounts a private /run. It writes to /etc/olbos and /var/lib/olbos and removes them afterwards,
so it refuses when either already holds anything: it can never run on a configured host. It refuses otherwise too.

It does NOT rehearse a reboot, a vendor Gateway, a login, packet delivery to IBKR, or Docker 29.10 on the real host.
Steps the owner would have to improvise, because no tool offers them, are printed as GAP lines.
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time

SOURCE = pathlib.Path(__file__).resolve().parent
WORK = pathlib.Path("/run/rehearsal")
TOOLS = WORK / "repo" / "deploy" / "contabo"
BROKER, EGRESS = "olbostrade_contabo_broker_private", "olbostrade_contabo_ibkr_egress"
IMAGE = "rehearsal:synthetic"
FLAGS = (("quarantine_apply.py", "LIFECYCLE_ENABLED"), ("quarantine_boot.py", "BOOT_QUARANTINE_ENABLED"),
         ("ibkr_compatibility_install.py", "LIVE_APPLY_ENABLED"), ("ibkr_compatibility_receipt.py", "PUBLICATION_ENABLED"),
         ("ibkr_compatibility_journal.py", "LIVE_RECOVERY_ENABLED"))
GAPS: list[str] = []
# The only gate checks a synthetic Gateway may fail: it is not the vendor image, has no healthcheck or approval, and the gate
# never authorises a start. Anything else failing (or one of these passing) fails the rehearsal.
SYNTHETIC_FAILURES = frozenset({
    "startup-bypass audit passes", "namespace holder running and healthy", "gateway image equals the Compose digest pin",
    "gateway environment is paper, read-only, secondary-session, no blind trading", "gateway drops NET_ADMIN and NET_RAW",
    "root-owned start approval binds the policies, image digest, command and both effective configurations",
    "a start is authorisable in this change (isolation design wired, owner activation approval)"})
CHILDREN: list = []
HOST_STATE = (pathlib.Path("/etc/olbos"), pathlib.Path("/var/lib/olbos"))


def gap(text: str) -> None:
    GAPS.append(text)
    print("GAP " + text, flush=True)


def ok(text: str) -> None:
    print("PASS " + text, flush=True)


def sh(*argv, check=True, timeout=120):
    done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    if check and done.returncode != 0:
        raise AssertionError((argv, done.returncode, done.stdout[-2000:], done.stderr[-2000:]))
    return done


def docker(*args, **kw):
    return sh("docker", *args, **kw).stdout.strip()


def require_disposable() -> None:
    if os.geteuid() != 0:
        raise RuntimeError("root required")
    if any(os.readlink(f"/proc/self/ns/{n}") == os.readlink(f"/proc/1/ns/{n}") for n in ("net", "mnt")):
        raise RuntimeError("private network and mount namespaces required")
    hosted = os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
    if not hosted and os.environ.get("OLBOS_REHEARSAL_DISPOSABLE") != "1":
        raise RuntimeError("only on a throwaway machine (hosted runner, or OLBOS_REHEARSAL_DISPOSABLE=1)")
    if [x["ifname"] for x in json.loads(sh("ip", "-j", "link", "show").stdout)] != ["lo"]:
        raise RuntimeError("unexpected interfaces")
    if any(path.exists() and any(path.iterdir()) for path in HOST_STATE):
        raise RuntimeError("this machine already has Olbos state; the rehearsal only runs on a blank one")


def prepare_tools() -> None:
    """A private copy of the tools with the disable flags on. Never touches the repository."""
    shutil.copytree(SOURCE, TOOLS, ignore=shutil.ignore_patterns("__pycache__"))
    for compose in SOURCE.parents[1].glob("docker-compose*.yml"):      # the gate reads the pinned image from here
        shutil.copy(compose, WORK / "repo" / compose.name)
    for name, flag in FLAGS:
        path = TOOLS / name
        text, count = re.subn(rf"^{flag} = False\b", f"{flag} = True", path.read_text(), flags=re.M)
        if count != 1:
            raise AssertionError((name, flag, "expected exactly one disabled flag"))
        path.write_text(text)


class Daemon:
    def __init__(self):
        self.proc = None

    def start(self):
        log = open(WORK / "dockerd.log", "a")
        self.proc = subprocess.Popen(["dockerd", "--data-root", str(WORK / "docker"), "--exec-root", "/run/rehearsal/exec",
                                      "--pidfile", str(WORK / "docker.pid"), "-H", "unix:///run/docker.sock"],
                                     stdout=log, stderr=log)
        for _ in range(120):
            if sh("docker", "version", check=False).returncode == 0:
                return
            time.sleep(0.5)
        raise AssertionError("dockerd did not start: " + (WORK / "dockerd.log").read_text()[-2000:])

    def stop(self):
        if self.proc:
            self.proc.terminate()
            self.proc.wait(timeout=60)
            self.proc = None


def tool(name, *args, expect=0):
    done = sh(sys.executable, str(TOOLS / name), *args, check=False, timeout=300)
    print(f"  $ {name} {' '.join(a if len(a) < 40 else a[:12] + '…' for a in args)}  -> {done.returncode}", flush=True)
    for line in (done.stdout + done.stderr).strip().splitlines():
        print("      " + line[:220], flush=True)
    if expect is not None and done.returncode != expect:
        raise AssertionError((name, args, done.returncode))
    return done.stdout


def first(pattern, text):
    found = re.search(pattern, text)
    if not found:
        raise AssertionError((pattern, text))
    return found.group(1)


def failed_checks(gate_output):
    """Labels of the gate's failed checks, without the bracketed detail."""
    labels = set()
    for line in gate_output.splitlines():
        if line.startswith("[FAIL] "):
            body = line[len("[FAIL] "):]
            known = next((label for label in SYNTHETIC_FAILURES if body.startswith(label)), None)
            labels.add(known or re.sub(r" \([0-9]+ failing\)$| \(containment is.*$", "", body))
    return labels


def pid(name):
    return int(docker("inspect", "-f", "{{.State.Pid}}", name))


def full_id(name):
    return docker("inspect", "-f", "{{.Id}}", name)


SERVE = ("import socket,sys\ns=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)\n"
         "s.bind(('0.0.0.0',int(sys.argv[1])));s.listen()\nprint('ready',flush=True)\n"
         "while True:\n c,_=s.accept();c.sendall(b'LAB');c.close()\n")
DIAL = ("import socket,sys\ntry:\n s=socket.create_connection((sys.argv[1],int(sys.argv[2])),timeout=2);s.settimeout(2)\n"
        " sys.exit(0 if s.recv(3)==b'LAB' else 3)\nexcept OSError:\n sys.exit(2)\n")


def listen(namespace_pid, port):
    proc = subprocess.Popen(["nsenter", "-t", str(namespace_pid), "-n", sys.executable, "-I", "-c", SERVE, str(port)],
                            stdout=subprocess.PIPE, text=True)
    CHILDREN.append(proc)
    assert proc.stdout.readline().strip() == "ready"
    return proc


def reaches(source_pid, address, port) -> bool:
    prefix = ["nsenter", "-t", str(source_pid), "-n"] if source_pid else []
    return sh(*prefix, sys.executable, "-I", "-c", DIAL, address, str(port), check=False).returncode == 0


def address(name, network=BROKER):
    return docker("inspect", "-f", f'{{{{(index .NetworkSettings.Networks "{network}").IPAddress}}}}', name)


def private_file(path, text, mode=0o400):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, "w") as handle:
        handle.write(text)


def run_sequence(daemon) -> None:
    ids_args = []

    # ── the host as the owner left it: two empty networks ────────────────────
    base = ["network", "create", "--driver", "bridge", "--ipv6=false", "-o", "com.docker.network.bridge.enable_icc=false"]
    docker(*base, "--internal", "--subnet", "10.250.240.0/24", "-o", "com.docker.network.bridge.name=olbosibkr0", BROKER)
    docker(*base, "--subnet", "10.250.241.0/24", "-o", "com.docker.network.bridge.name=olbosibkr1", EGRESS)
    facts = sh("sysctl", "-n", "net.bridge.bridge-nf-call-iptables", check=False).stdout.strip()
    forward = sh("iptables", "-S", "FORWARD").stdout.splitlines()[0]
    ok(f"real Docker {docker('version', '--format', '{{.Server.Version}}')}: bridge-nf-call-iptables={facts}, {forward}")
    if forward != "-P FORWARD DROP":
        sh("iptables", "-P", "FORWARD", "DROP")
        ok("FORWARD set to DROP to match the recorded host")

    # ── quarantine first ─────────────────────────────────────────────────────
    tool("quarantine_apply.py", "status", expect=1)
    plan = tool("quarantine_apply.py", "install")
    tool("quarantine_apply.py", "install", "--execute", "--confirm", first(r"plan digest ([0-9a-f]{12})", plan))
    tool("quarantine_apply.py", "status")
    ok("quarantine installed by its own command and verified")

    # ── holder procedure ─────────────────────────────────────────────────────
    pin = str(WORK / "network-pin.json")
    tool("holder_precheck.py", "pin", "--pin", pin)
    tool("holder_precheck.py", "check", "--pin", pin)
    common = ["--restart", "no", "--cap-drop", "ALL", "--security-opt", "no-new-privileges=true", "--pull", "never"]
    idle = [IMAGE, "/bin/busybox", "sleep", "3600"]
    docker("create", "--name", "ibkr-namespace-holder", "--network", BROKER, "--ip", "10.250.240.10", *common, *idle)
    docker("network", "connect", EGRESS, "ibkr-namespace-holder")
    docker("create", "--name", "ibkr-gateway", "--network", "container:ibkr-namespace-holder", *common, *idle)
    tool("holder_precheck.py", "check", "--pin", pin)
    docker("start", "ibkr-namespace-holder")
    docker("create", "--name", "backend", "--network", BROKER, "--ip", "10.250.240.20", "-e", "BROKER_WRITES_ENABLED=false",
           "-e", "EXECUTION_ENABLED=false", *common, *idle)
    docker("start", "backend")
    holder_pid, backend_pid = pid("ibkr-namespace-holder"), pid("backend")
    server, other = listen(holder_pid, 4004), listen(holder_pid, 4005)
    target = address("ibkr-namespace-holder")
    assert not reaches(backend_pid, target, 4004), "quarantine must block the backend before any permit"
    ok("holder and backend attached; the quarantine blocks the backend")

    ids = {"holder": full_id("ibkr-namespace-holder"), "backend": full_id("backend"), "gateway": full_id("ibkr-gateway")}
    ids_args = ["--holder-id", ids["holder"], "--backend-id", ids["backend"], "--gateway-id", ids["gateway"]]

    # ── reviewed inputs ──────────────────────────────────────────────────────
    records = WORK / "destinations.json"
    records.write_text(json.dumps([{"hostname": "cdc1.ibllc.com", "ipv4": "8.17.22.31"}]))
    sys.path.insert(0, str(TOOLS))
    import firewall_apply as fa
    import ibkr_compatibility_install as inst
    network_id = docker("network", "inspect", "-f", "{{.Id}}", BROKER)
    actual, _, _ = fa.collect_actual(inst.run, network_id, ids["backend"], ids["holder"])
    expected = WORK / "expected-inventory.json"
    expected.write_text(json.dumps(actual))
    gap("no command produces the expected endpoint inventory the install needs; this rehearsal built it in Python")

    # ── compatibility install, owner-style ───────────────────────────────────
    draft = pathlib.Path(tempfile.mkdtemp(prefix="olbos-rehearsal-drafts-", dir="/root"))   # same filesystem as /etc, for ln
    common_args = ["--destinations", str(records), "--expected-inventory", str(expected), *ids_args]
    plan = tool("ibkr_compatibility_install.py", *common_args, "--draft-activation", str(draft / "activation"), "--minutes", "30")
    sealed = first(r"sealed plan digest ([0-9a-f]{64})", plan)
    sh("ln", "-T", str(draft / "activation"), "/etc/olbos/compatibility-activation")
    tool("ibkr_compatibility_install.py", *common_args, "--execute", "--confirm", sealed[:12])
    assert not reaches(backend_pid, target, 4004), "still quarantined after the install"
    ok("compatibility rules installed and verified; the quarantine still blocks")

    # ── receipt and approved policy ──────────────────────────────────────────
    checked = tool("ibkr_compatibility_release_receipt.py", *ids_args)
    published = tool("ibkr_compatibility_release_receipt.py", *ids_args, "--execute", "--confirm",
                     first(r"draft digest ([0-9a-f]{12})", checked))
    host_fp, ns_fp = first(r"host=([0-9a-f]{64})", published), first(r"namespace=([0-9a-f]{64})", published)
    import gateway_startup_gate as gate
    private_file(gate.APPROVED_POLICY,
                 f"host={host_fp}\nnamespace={ns_fp}\n", 0o600)
    ok("receipt published; the owner records the approved policy fingerprints by hand")

    # ── release the quarantine ───────────────────────────────────────────────
    import quarantine_apply as qa
    want = qa.expected_fingerprint(inst.run, str(pathlib.Path(inst.RUN_DIR) / "quarantine.nft"))
    problems, verified = qa.verify_state(qa.run, {f"{k}_id": v for k, v in ids.items()}, want_fp=want, expect="present")
    if problems:
        raise AssertionError(problems)
    expires = int(time.time()) + 1800
    private_file(qa.ACTIVATION_FILE, f"activate={qa.activation_digest(verified, expires)}\nexpires={expires}\n")
    gap("release prints only 12 characters of the verified-state digest, so its activation file cannot be written from the "
        "tool's output; this rehearsal computed it in Python")
    dry = tool("quarantine_apply.py", "release", *ids_args)
    tool("quarantine_apply.py", "release", *ids_args, "--execute", "--confirm", first(r"verified state ([0-9a-f]{12})", dry))
    ok("quarantine released by its own command after revalidation")

    # ── what may pass, and what may not ──────────────────────────────────────
    assert reaches(backend_pid, target, 4004), "the one permitted flow must work"
    assert not reaches(backend_pid, target, 4005), "another port must stay blocked"
    assert not reaches(None, target, 4004), "the host must stay blocked"
    ok("backend reaches the holder on TCP 4004 only; other port and host are blocked")
    docker("create", "--name", "stranger", "--network", BROKER, "--ip", "10.250.240.99", *common, *idle)
    docker("start", "stranger")
    assert not reaches(pid("stranger"), target, 4004), "a stranger on the broker network must be blocked"
    ok("a stranger on the broker network cannot reach the Gateway address")
    gate_out = tool("gateway_startup_gate.py", "gate", expect=1)
    assert "[FAIL] dedicated networks hold exactly the planned endpoints" in gate_out
    docker("rm", "-f", "stranger")
    gate_out = tool("gateway_startup_gate.py", "gate", expect=1)
    failures = failed_checks(gate_out)
    if failures != SYNTHETIC_FAILURES:
        raise AssertionError(("unexpected gate result", sorted(failures - SYNTHETIC_FAILURES), sorted(SYNTHETIC_FAILURES - failures)))
    ok("on the real daemon the gate fails only the checks a synthetic Gateway must fail; a stranger fails the path checks")
    server.kill()
    other.kill()

    # ── Docker restart ───────────────────────────────────────────────────────
    daemon.stop()
    daemon.start()
    running = docker("ps", "--format", "{{.Names}}").split()
    assert not running, running
    ok("after a Docker restart no container restarted by itself")
    tool("quarantine_apply.py", "status", expect=1)
    tool("holder_precheck.py", "check", "--pin", pin, expect=1)
    after = tool("gateway_startup_gate.py", "gate", expect=1)
    assert "[FAIL] complete approved receipt equals" in after
    ok("after a Docker restart the gate and the holder pre-check both refuse")
    tool("quarantine_boot.py")
    tool("quarantine_apply.py", "status")
    ok("the boot entry point restores the quarantine, which then verifies")
    tool("ibkr_compatibility_recover.py", expect=1)
    ok("recovery refuses after the holder stopped: the leftover rules need review by hand")


def main() -> int:
    require_disposable()
    sh("ip", "link", "set", "lo", "up")
    sh("mount", "-t", "tmpfs", "tmpfs", "/run")
    for path in HOST_STATE:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(path, 0o700)
    WORK.mkdir(mode=0o700)
    pathlib.Path("/etc/olbos/gateway-manual-start").write_text("")
    prepare_tools()
    image = WORK / "image" / "bin"
    image.mkdir(parents=True)
    busybox = shutil.which("busybox")
    assert busybox, "busybox-static required"
    shutil.copy(busybox, image / "busybox")
    os.symlink("busybox", image / "sh")
    daemon = Daemon()
    try:
        daemon.start()
        sh("sh", "-c", f"tar -C {WORK / 'image'} -c . | docker import - {IMAGE}")
        run_sequence(daemon)
        print(f"PASS rehearsal sequence completed; {len(GAPS)} gap(s) recorded")
        return 0
    finally:
        for child in CHILDREN:
            child.kill()
        for name in ("ibkr-gateway", "backend", "ibkr-namespace-holder", "stranger"):
            sh("docker", "rm", "-f", name, check=False)
        daemon.stop()
        for path in (*HOST_STATE, *pathlib.Path("/root").glob("olbos-rehearsal-drafts-*")):   # created by this run
            shutil.rmtree(path, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
