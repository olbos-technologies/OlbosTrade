#!/usr/bin/env python3
"""Disposable rehearsal of the private-path sequence with a REAL Docker daemon, real nft/iptables and the real tools.

Containers are synthetic (a busybox image): no vendor image, no credentials, no database, no external interface. The tools are
copied into the disposable environment and their disable flags are switched on IN THAT COPY ONLY; each flip must match exactly
once. The repository stays disabled. The command-line tools are then driven as the owner would drive them.

It must run as root inside private network and mount namespaces (``unshare --net --mount --propagation private``). Safety does
not rest on any claim about the machine: after checking that no mount can propagate, it overlays /etc and /var/lib and mounts a
private /run, so every write lands in scratch memory and the host's own files are never changed or removed. It runs its own
containerd and dockerd, talks to that socket only with a sanitized environment, and proves the daemon is its own before changing
anything. Environment variables cannot prove a machine is disposable; the hosted-runner check is a convenience, not the guard.
Kernel modules it causes to load stay loaded, so it is still meant for a throwaway machine.

It does NOT rehearse a reboot, a vendor Gateway, a login, delivery to IBKR, the egress bridge or namespace policy traffic, DNS,
UDP or IPv6, or Docker 29.10 on the real host. Its packet checks cover TCP on the broker network only.
Steps the owner would have to improvise, because no tool offers them, are printed as GAP lines.
"""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import time

SOURCE = pathlib.Path(__file__).resolve().parent
WORK = pathlib.Path("/run/rehearsal")
TOOLS = WORK / "repo" / "deploy" / "contabo"
BROKER, EGRESS = "olbostrade_contabo_broker_private", "olbostrade_contabo_ibkr_egress"
IMAGE = "rehearsal:synthetic"
SOCKET = "unix:///var/run/docker.sock"          # the path the real tools use; inside our private /run
DOCKER = ["docker", "--host", SOCKET]
CLEAN_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C", "HOME": str(WORK / "home"),
             "DOCKER_CONFIG": str(WORK / "home" / "docker")}
FLAGS = (("quarantine_apply.py", "LIFECYCLE_ENABLED"), ("quarantine_boot.py", "BOOT_QUARANTINE_ENABLED"),
         ("ibkr_compatibility_install.py", "LIVE_APPLY_ENABLED"), ("ibkr_compatibility_receipt.py", "PUBLICATION_ENABLED"),
         ("ibkr_compatibility_journal.py", "LIVE_RECOVERY_ENABLED"))
OVERLAID = (pathlib.Path("/etc"), pathlib.Path("/var/lib"))
HOST_STATE = (pathlib.Path("/etc/olbos"), pathlib.Path("/var/lib/olbos"))
DRAFTS = pathlib.Path("/etc/olbos-rehearsal-drafts")      # beside /etc/olbos (same filesystem for ``ln``), inside the overlay
GAPS: list[str] = []
CHILDREN: list = []

# ── the gate's whole verdict, exactly ────────────────────────────────────────
ALL_CHECKS = (
    "startup-bypass audit passes",
    "approved policy fingerprint file present (root-owned, host= and namespace= lines)",
    "installed host nft policy readable",
    "installed host policy fingerprint equals the approved one",
    "exactly one idle namespace-holder container",
    "namespace holder running and healthy",
    "namespace holder restart policy is exactly 'no'",
    "holder identity and process id readable",
    "namespace-local nft policy readable inside the holder",
    "namespace-local policy fingerprint equals the approved one",
    "exactly one gateway container, created and not running",
    "Compose image is digest-pinned",
    "holder effective configuration readable",
    "holder effective configuration cannot defeat the isolation",
    "gateway container is 'created' (never started)",
    "gateway image equals the Compose digest pin",
    "gateway environment is paper, read-only, secondary-session, no blind trading",
    "gateway joins exactly the holder's network namespace (container:<holder id>)",
    "gateway is not privileged",
    "gateway has no added capabilities",
    "gateway drops NET_ADMIN and NET_RAW",
    "gateway publishes no ports",
    "entrypoint and command readable",
    "gateway effective configuration readable",
    "gateway effective configuration cannot defeat the isolation",
    "full gateway identity matches the selected container",
    "compatibility filter chain matches the recorded baseline and owned chain",
    "complete approved receipt equals the live gateway, holder, backend, interfaces and guards",
    "backend broker writes and execution are exactly false",
    "dedicated networks hold exactly the planned endpoints",
    "dedicated bridges are verifiably empty, or their endpoints are fully verified behind verified guards",
    "root-owned start approval binds the policies, image digest, command and both effective configurations",
    "a start is authorisable in this change (isolation design wired, owner activation approval)",
    "identities and digests are identical across two consecutive runs",
)
LAYOUT, BINDING, MEMBERS, PROTECTED = ALL_CHECKS[26], ALL_CHECKS[27], ALL_CHECKS[29], ALL_CHECKS[30]
STABLE = ALL_CHECKS[33]
# The only checks a synthetic Gateway must fail: not the vendor image, no healthcheck or approval, and the gate never authorises.
SYNTHETIC_FAILURES = frozenset({ALL_CHECKS[i] for i in (0, 5, 15, 16, 20, 31, 32)})
STRANGER_FAILURES = SYNTHETIC_FAILURES | {BINDING, MEMBERS, PROTECTED, STABLE}
# After a Docker restart every container is stopped: nothing about a running holder or its receipt can verify.
RESTART_FAILURES = SYNTHETIC_FAILURES | {BINDING, MEMBERS, STABLE} | {ALL_CHECKS[i] for i in (7, 8, 9)}
VERDICT = "GATE: REFUSED."


def require(condition, message) -> None:
    """Safety predicates must not vanish under ``python -O``."""
    if not condition:
        raise AssertionError(message)


def check_gate(output: str, returncode: int, expected_failures, *, either=frozenset()) -> None:
    """Every check exactly once, with exactly the expected status, and the final refusal."""
    require(returncode == 1, ("gate exit status", returncode))
    seen: dict[str, str] = {}
    for line in output.splitlines():
        status = line[:7]
        if status not in ("[PASS] ", "[FAIL] "):
            require(not line.startswith(("[PASS]", "[FAIL]")), ("malformed gate line", line))
            continue
        body = line[7:]
        label = next((x for x in ALL_CHECKS if body == x or body.startswith(x + " (")), None)
        require(label is not None, ("unknown gate check", body))
        require(label not in seen, ("duplicated gate check", label))
        seen[label] = status[1:5]
    missing = [x for x in ALL_CHECKS if x not in seen]
    require(not missing, ("missing gate checks", missing))
    failed = {x for x, status in seen.items() if status == "FAIL"}
    failed = (failed - set(either)) | (set(expected_failures) & set(either))
    require(failed == set(expected_failures),
            ("unexpected gate result", sorted(failed - set(expected_failures)), sorted(set(expected_failures) - failed)))
    require(any(line.startswith(VERDICT) for line in output.splitlines()), "no final refusal verdict")


def gap(text: str) -> None:
    GAPS.append(text)
    print("GAP " + text, flush=True)


def ok(text: str) -> None:
    print("PASS " + text, flush=True)


def sh(*argv, check=True, timeout=120):
    done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=CLEAN_ENV)
    if check and done.returncode != 0:
        raise AssertionError((argv, done.returncode, done.stdout[-2000:], done.stderr[-2000:]))
    return done


def docker(*args, **kw):
    """Only ever the harness's own socket, with a sanitized environment."""
    return sh(*DOCKER, *args, **kw).stdout.strip()


def shared_mounts(mountinfo: str) -> list[str]:
    """Mount points that could propagate a mount or unmount to another namespace."""
    out = []
    for line in mountinfo.splitlines():
        fields = line.split()
        optional = fields[6:fields.index("-")]
        if any(x.startswith("shared:") for x in optional):
            out.append(fields[4])
    return out


def read_mountinfo() -> str:
    return pathlib.Path("/proc/self/mountinfo").read_text()


def require_disposable() -> None:
    require(not sys.flags.optimize, "refusing to run with optimisation on")
    if os.geteuid() != 0:
        raise RuntimeError("root required")
    if any(os.readlink(f"/proc/self/ns/{n}") == os.readlink(f"/proc/1/ns/{n}") for n in ("net", "mnt")):
        raise RuntimeError("private network and mount namespaces required")
    shared = shared_mounts(read_mountinfo())
    if shared:
        raise RuntimeError(f"mounts can still propagate to the host: {shared[:3]}")
    if os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted":
        raise RuntimeError("runs on a hosted throwaway runner")
    if [x["ifname"] for x in json.loads(sh("ip", "-j", "link", "show").stdout)] != ["lo"]:
        raise RuntimeError("unexpected interfaces")
    if os.path.realpath("/var/run") != "/run":
        raise RuntimeError("/var/run is not /run")
    for path in (*OVERLAID, *HOST_STATE, DRAFTS):
        if os.path.islink(path):
            raise RuntimeError(f"{path} is a symbolic link")
    if any(path.exists() and any(path.iterdir()) for path in HOST_STATE):
        raise RuntimeError("this machine already has Olbos state; the rehearsal only runs on a blank one")


def isolate_filesystem() -> None:
    """Private /run, and copy-on-write /etc and /var/lib backed by it. The host's files are never written."""
    sh("mount", "-t", "tmpfs", "-o", "mode=0755", "tmpfs", "/run")
    (WORK / "home").mkdir(parents=True, mode=0o700)
    for path in OVERLAID:
        name = path.name
        upper, work = WORK / f"{name}-upper", WORK / f"{name}-work"
        upper.mkdir()
        work.mkdir()
        sh("mount", "-t", "overlay", "overlay", "-o", f"lowerdir={path},upperdir={upper},workdir={work}", str(path))
    for path in (*HOST_STATE, DRAFTS):
        path.mkdir(mode=0o700, exist_ok=True)
        os.chmod(path, 0o700)                                  # in the overlay only


def source_digest() -> str:
    h = hashlib.sha256()
    for path in sorted(SOURCE.glob("*.py")):
        h.update(path.name.encode() + path.read_bytes())
    return h.hexdigest()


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
    """A containerd and dockerd that this process owns, on the private filesystem."""

    def __init__(self):
        self.containerd = self.proc = None
        self.verified = False

    def start(self):
        require(not os.path.lexists("/run/docker.sock"), "a docker socket already exists in the private /run")
        log = open(WORK / "dockerd.log", "a")
        runtime = str(WORK / "containerd.sock")
        self.containerd = subprocess.Popen(
            ["containerd", "--address", runtime, "--root", str(WORK / "containerd-root"),
             "--state", str(WORK / "containerd-state"), "--config", "/dev/null"], stdout=log, stderr=log, env=CLEAN_ENV)
        config = WORK / "daemon.json"
        config.write_text("{}")
        self.proc = subprocess.Popen(
            ["dockerd", "--config-file", str(config), "--data-root", str(WORK / "docker"), "--exec-root", str(WORK / "exec"),
             "--pidfile", str(WORK / "docker.pid"), "--containerd", runtime, "--host", "unix:///run/docker.sock"],
            stdout=log, stderr=log, env=CLEAN_ENV)
        for _ in range(120):
            require(self.proc.poll() is None and self.containerd.poll() is None,
                    "daemon exited: " + (WORK / "dockerd.log").read_text()[-2000:])
            if sh(*DOCKER, "version", check=False).returncode == 0:
                self.require_own()
                return
            time.sleep(0.5)
        raise AssertionError("dockerd did not start: " + (WORK / "dockerd.log").read_text()[-2000:])

    def require_own(self):
        """The daemon answering on the socket must be the child we started."""
        require(self.proc is not None and self.proc.poll() is None, "our dockerd is not running")
        root = docker("info", "--format", "{{.DockerRootDir}}")
        require(root == str(WORK / "docker"), ("another daemon answered", root))
        require((WORK / "docker.pid").read_text().strip() == str(self.proc.pid), "pid file is not our daemon")
        self.verified = True

    def stop(self):
        for proc in (self.proc, self.containerd):
            if proc and proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=60)
        if os.path.lexists("/run/docker.sock"):                # ours, in the private /run
            os.unlink("/run/docker.sock")
        self.proc = self.containerd = None
        self.verified = False


def tool(name, *args, expect=0):
    done = sh(sys.executable, str(TOOLS / name), *args, check=False, timeout=300)
    print(f"  $ {name} {' '.join(a if len(a) < 40 else a[:12] + '…' for a in args)}  -> {done.returncode}", flush=True)
    for line in (done.stdout + done.stderr).strip().splitlines():
        print("      " + line[:220], flush=True)
    if expect is not None and done.returncode != expect:
        raise AssertionError((name, args, done.returncode))
    return done.stdout


def gate_check(expected_failures, *, either=frozenset()) -> None:
    done = sh(sys.executable, str(TOOLS / "gateway_startup_gate.py"), "gate", check=False, timeout=300)
    print(f"  $ gateway_startup_gate.py gate  -> {done.returncode}", flush=True)
    for line in done.stdout.splitlines():
        print("      " + line[:220], flush=True)
    check_gate(done.stdout, done.returncode, expected_failures, either=either)


def first(pattern, text):
    found = re.search(pattern, text)
    if not found:
        raise AssertionError((pattern, text))
    return found.group(1)


def pid(name):
    return int(docker("inspect", "-f", "{{.State.Pid}}", name))


def full_id(name):
    return docker("inspect", "-f", "{{.Id}}", name)


SERVE = ("import socket,sys\ns=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)\n"
         "s.bind(('0.0.0.0',int(sys.argv[1])));s.listen()\nprint('ready',flush=True)\n"
         "while True:\n c,_=s.accept();c.sendall(b'LAB');c.close()\n")
# 0: connected and got the token. 3: connected, but no or wrong token (still a delivered handshake). 2: no connection.
# Anything else is the probe itself failing, and is never read as "blocked".
DIAL = ("import socket,sys\ntry:\n s=socket.create_connection((sys.argv[1],int(sys.argv[2])),timeout=2)\n"
        "except (TimeoutError,ConnectionRefusedError,OSError):\n sys.exit(2)\n"
        "try:\n s.settimeout(2);d=s.recv(3)\nexcept OSError:\n sys.exit(3)\n"
        "sys.exit(0 if d==b'LAB' else 3)\n")


def listen(namespace_pid, port):
    proc = subprocess.Popen(["nsenter", "-t", str(namespace_pid), "-n", sys.executable, "-I", "-c", SERVE, str(port)],
                            stdout=subprocess.PIPE, text=True, env=CLEAN_ENV)
    CHILDREN.append(proc)
    require(proc.stdout.readline().strip() == "ready", "listener did not start")
    return proc


def probe(source_pid, address, port) -> int:
    prefix = ["nsenter", "-t", str(source_pid), "-n"] if source_pid else []
    code = sh(*prefix, sys.executable, "-I", "-c", DIAL, address, str(port), check=False).returncode
    require(code in (0, 2, 3), ("probe failed rather than answered", source_pid, address, port, code))
    return code


def require_allowed(source_pid, address, port) -> None:
    require(probe(source_pid, address, port) == 0, ("expected an answered connection", address, port))


def require_blocked(source_pid, address, port) -> None:
    code = probe(source_pid, address, port)
    require(code == 2, ("traffic got through" if code in (0, 3) else "unexpected", address, port, code))


def drop_count() -> int:
    """Packets counted by drop rules in our nft tables and the owned iptables chain."""
    total = 0
    for item in json.loads(sh("nft", "-j", "list", "ruleset").stdout)["nftables"]:
        rule = item.get("rule")
        if rule and str(rule.get("table", "")).startswith("olbos_ibkr") and any("drop" in e for e in rule["expr"]):
            total += sum(e["counter"]["packets"] for e in rule["expr"] if "counter" in e)
    listing = sh("iptables", "-nvxL", check=False).stdout.splitlines()
    total += sum(int(x.split()[0]) for x in listing if len(x.split()) > 2 and x.split()[2] == "DROP" and "olbos" in x)
    return total


def require_dropped(source_pid, address, port) -> None:
    """Blocked, and one of our drop rules saw it: not merely a missing route or a dead listener."""
    before = drop_count()
    require_blocked(source_pid, address, port)
    require(drop_count() > before, ("no drop rule of ours counted the attempt", address, port))


def address(name, network=BROKER):
    return docker("inspect", "-f", f'{{{{(index .NetworkSettings.Networks "{network}").IPAddress}}}}', name)


def private_file(path, text, mode=0o400):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, "w") as handle:
        handle.write(text)


def run_sequence(daemon, created) -> None:
    def create(name, *args):
        daemon.require_own()
        created.append(docker("create", "--name", name, *args))

    # ── the host as the owner left it: two empty networks ────────────────────
    daemon.require_own()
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
    create("ibkr-namespace-holder", "--network", BROKER, "--ip", "10.250.240.10", *common, *idle)
    docker("network", "connect", EGRESS, "ibkr-namespace-holder")
    create("ibkr-gateway", "--network", "container:ibkr-namespace-holder", *common, *idle)
    tool("holder_precheck.py", "check", "--pin", pin)
    docker("start", "ibkr-namespace-holder")
    create("backend", "--network", BROKER, "--ip", "10.250.240.20", "-e", "BROKER_WRITES_ENABLED=false",
           "-e", "EXECUTION_ENABLED=false", *common, *idle)
    docker("start", "backend")
    holder_pid, backend_pid = pid("ibkr-namespace-holder"), pid("backend")
    server, other = listen(holder_pid, 4004), listen(holder_pid, 4005)
    listen(backend_pid, 4100)
    target = address("ibkr-namespace-holder")
    # Controls: both listeners answer, and the probe works inside each source namespace.
    for port in (4004, 4005):
        require_allowed(holder_pid, "127.0.0.1", port)
    require_allowed(backend_pid, "127.0.0.1", 4100)
    require_blocked(backend_pid, target, 4004)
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
    draft = DRAFTS
    common_args = ["--destinations", str(records), "--expected-inventory", str(expected), *ids_args]
    plan = tool("ibkr_compatibility_install.py", *common_args, "--draft-activation", str(draft / "activation"), "--minutes", "30")
    sealed = first(r"sealed plan digest ([0-9a-f]{64})", plan)
    sh("ln", "-T", str(draft / "activation"), "/etc/olbos/compatibility-activation")
    tool("ibkr_compatibility_install.py", *common_args, "--execute", "--confirm", sealed[:12])
    require_dropped(backend_pid, target, 4004)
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
    require_allowed(backend_pid, target, 4004)
    require_dropped(backend_pid, target, 4005)
    require_blocked(None, target, 4004)
    require_allowed(backend_pid, target, 4004)                 # the permitted path still works after the denials
    ok("TCP on the broker network: backend reaches the holder on 4004; port 4005 is dropped by our rules; the host is blocked")
    create("stranger", "--network", BROKER, "--ip", "10.250.240.99", *common, *idle)
    docker("start", "stranger")
    stranger_pid = pid("stranger")
    listen(stranger_pid, 4100)
    require_allowed(stranger_pid, "127.0.0.1", 4100)
    require_dropped(stranger_pid, target, 4004)
    ok("a stranger on the broker network is dropped by our rules")
    gate_check(STRANGER_FAILURES)
    daemon.require_own()
    docker("rm", "-f", created[-1])
    created.pop()
    gate_check(SYNTHETIC_FAILURES)
    ok("on the real daemon the gate fails only the checks a synthetic Gateway must fail; a stranger fails binding, members and protection")
    server.kill()
    other.kill()

    # ── Docker restart ───────────────────────────────────────────────────────
    daemon.stop()
    daemon.start()
    running = docker("ps", "--format", "{{.Names}}").split()
    require(not running, ("containers restarted by themselves", running))
    ok("after a Docker restart no container restarted by itself")
    tool("quarantine_apply.py", "status", expect=1)
    tool("holder_precheck.py", "check", "--pin", pin, expect=1)
    # Whether a Docker restart rewrites the recorded filter layout differs between Docker versions; either result is safe
    # because the other checks refuse. Which one happened is in the transcript above.
    gate_check(RESTART_FAILURES, either=frozenset({LAYOUT}))
    ok("after a Docker restart the gate and the holder pre-check both refuse")
    tool("quarantine_boot.py")
    tool("quarantine_apply.py", "status")
    ok("the boot entry point restores the quarantine, which then verifies")
    tool("ibkr_compatibility_recover.py", expect=1)
    ok("recovery refuses after the holder stopped: the leftover rules need review by hand")


def main() -> int:
    require_disposable()
    before = source_digest()
    sh("ip", "link", "set", "lo", "up")
    isolate_filesystem()
    pathlib.Path("/etc/olbos/gateway-manual-start").write_text("")
    prepare_tools()
    image = WORK / "image" / "bin"
    image.mkdir(parents=True)
    busybox = shutil.which("busybox")
    require(busybox, "busybox-static required")
    shutil.copy(busybox, image / "busybox")
    os.symlink("busybox", image / "sh")
    daemon, created = Daemon(), []
    try:
        daemon.start()
        daemon.require_own()
        sh("sh", "-c", f"tar -C {WORK / 'image'} -c . | docker --host {SOCKET} import - {IMAGE}")
        run_sequence(daemon, created)
        require(source_digest() == before, "the repository's tools changed during the rehearsal")
        print(f"PASS rehearsal sequence completed; {len(GAPS)} gap(s) recorded")
        print("NOT COVERED: reboot, egress and namespace-policy traffic, DNS, UDP, IPv6, vendor Gateway, database, Docker 29.10")
        return 0
    finally:
        for child in CHILDREN:
            child.kill()
        if daemon.verified:                                    # never remove anything through an unverified daemon
            for ident in reversed(created):
                sh(*DOCKER, "rm", "-f", ident, check=False)
        daemon.stop()
        require(source_digest() == before, "the repository's tools changed during the rehearsal")


if __name__ == "__main__":
    sys.exit(main())
