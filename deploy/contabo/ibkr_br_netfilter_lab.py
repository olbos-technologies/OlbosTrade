"""Disposable real-Docker compatibility experiment; never a host installer.

Called only by ibkr_isolated_daemon_lab after its private daemon tests.
No vendor image, external route, credentials or production socket.
"""
import json
import os
import select
import subprocess
import sys

from ibkr_br_netfilter_candidate import render
from ibkr_egress import BROKER, EGRESS, BRIDGES
from ibkr_ops46_inventory import collect

SERVER = """import socket, sys
s=socket.socket()
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s.bind((sys.argv[1], int(sys.argv[2])))
s.listen()
print("ready", flush=True)
while True:
    c, _ = s.accept()
    with c:
        c.sendall(b"LAB")
"""
CLIENT = """import socket, sys
try:
    with socket.create_connection((sys.argv[1], int(sys.argv[2])), timeout=2) as s:
        s.settimeout(2)
        data=s.recv(3)
except (TimeoutError, ConnectionRefusedError, OSError):
    sys.exit(2)
sys.exit(0 if data == b"LAB" else 3)
"""


def experiment(run, output, docker, dout):
    if (os.geteuid() != 0 or os.environ.get("GITHUB_ACTIONS") != "true"
            or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"
            or any(os.readlink("/proc/self/ns/" + n) == os.readlink("/proc/1/ns/" + n)
                   for n in ("net", "mnt"))):
        raise RuntimeError("private hosted lab required")
    for family in ("-4", "-6"):
        if output("ip", family, "route", "show", "default"):
            raise RuntimeError("external route in private lab")
    if "nf_tables" not in output("iptables", "--version"):
        raise RuntimeError("iptables-nft backend required")
    # Never change sysctls to make the test pass. Docker must reproduce the
    # observed Contabo bridge-filter state inside this isolated namespace.
    for net, subnet in ((BROKER, "10.47.0.0/24"), (EGRESS, "10.47.1.0/24")):
        flags = ["--internal"] if net == BROKER else []
        docker("network", "create", "--driver", "bridge", "--ipv6=false",
               *flags, "--subnet", subnet, "-o",
               "com.docker.network.bridge.name=" + BRIDGES[net],
               "-o", "com.docker.network.bridge.enable_icc=false", net)
    if output("sysctl", "-n", "net.bridge.bridge-nf-call-iptables") != "1":
        raise RuntimeError("br_netfilter IPv4 forwarding not active")
    # The disposable daemon may inherit IPv4 forwarding enabled and leave
    # FORWARD ACCEPT (observed with runner Docker 28). Reproduce the owner's
    # recorded DROP policy explicitly in this private network namespace.
    # The host namespace was refused above; do not change production sysctls
    # or policies. Do not permit traffic to compensate for this difference.
    forward = output("iptables", "-S", "FORWARD").splitlines()
    if not forward or forward[0] not in ("-P FORWARD ACCEPT", "-P FORWARD DROP"):
        raise RuntimeError("unexpected private FORWARD policy")
    run("iptables", "-C", "FORWARD", "-j", "DOCKER-USER")
    if len(forward) < 2 or forward[1] != "-A FORWARD -j DOCKER-USER":
        raise RuntimeError("unexpected Docker forward jump order")
    if forward[0] == "-P FORWARD ACCEPT":
        run("iptables", "-P", "FORWARD", "DROP")
    observed = output("iptables", "-S", "FORWARD").splitlines()
    if observed != ["-P FORWARD DROP", *forward[1:]]:
        raise RuntimeError("private FORWARD policy fixture drift")
    print("PASS private lab reproduces FORWARD DROP with existing Docker jumps", flush=True)

    names = ("brlab-backend", "brlab-gateway", "brlab-stranger")
    listeners = []
    created = []
    def idle(name, network):
        docker("run", "-d", "--name", name, "--network", network,
               "--restart", "no", "--cap-drop", "ALL",
               "--security-opt", "no-new-privileges=true", "--pull=never",
               "ops46-local:lab", "/busybox", "sleep", "600")
        created.append(name)

    def pid(name):
        p = int(dout("inspect", "-f", "{{.State.Pid}}", name))
        if p <= 1 or os.readlink(f"/proc/{p}/ns/net") in (
                os.readlink("/proc/1/ns/net"), os.readlink("/proc/self/ns/net")):
            raise RuntimeError("unexpected probe namespace")
        return p

    def listen(name, addr, port):
        proc = subprocess.Popen(["nsenter", "-t", str(pid(name)), "-n",
                                 sys.executable, "-u", "-c", SERVER, addr, str(port)],
                                stdout=subprocess.PIPE, text=True)
        listeners.append(proc)
        if not select.select([proc.stdout], [], [], 5)[0] or proc.stdout.readline().strip() != "ready":
            raise RuntimeError("synthetic server failed")

    def probe(name, addr, port, allowed):
        result = subprocess.run(["nsenter", "-t", str(pid(name)), "-n",
                                 sys.executable, "-c", CLIENT, addr, str(port)],
                                timeout=8)
        if result.returncode != (0 if allowed else 2):
            raise AssertionError(("private Docker path", name, addr, port,
                                  allowed, result.returncode))

    def apply(policy):
        run("nft", "-c", "-f", "-", input=policy)
        run("nft", "-f", "-", input=policy)

    try:
        idle(names[0], BROKER)
        idle(names[1], BROKER)
        docker("network", "connect", EGRESS, names[1])
        assert not output("ip", "-4", "route", "show", "default")
        nid = dout("network", "inspect", "-f", "{{.Id}}", BROKER)
        roles = {role: dout("inspect", "-f", "{{.Id}}", name)
                 for role, name in zip(("diag", "gateway"), names[:2])}
        def peers(p):
            if os.readlink(f"/proc/{p}/ns/net") in (
                    os.readlink("/proc/1/ns/net"), os.readlink("/proc/self/ns/net")):
                raise RuntimeError("unexpected peer namespace")
            return json.loads(output("nsenter", "-t", str(p), "-n",
                                     "ip", "-j", "-d", "addr", "show"))
        def inventory():
            rows = collect(nid, BRIDGES[BROKER], roles,
                           lambda n: json.loads(dout("network", "inspect", n))[0],
                           lambda c: json.loads(dout("inspect", "--type", "container", c))[0],
                           lambda: json.loads(output("ip", "-j", "-d", "link", "show")),
                           peers)
            return {"backend": rows["diag"], "gateway": rows["gateway"]}
        expected = inventory()
        backend, gateway = (expected[r]["ip"] for r in ("backend", "gateway"))
        listen(names[1], gateway, 4004)
        listen(names[1], gateway, 443)
        listen(names[0], backend, 4004)
        rules = render([], expected, inventory())
        assert rules["activation_authorized"] is False
        # Docker ICC=false alone must actually block the established lab
        # listeners. L2/inet accepts alone must not bypass Docker.
        probe(names[0], gateway, 4004, False)
        apply(rules["inet_guard"] + rules["l2_guard"])
        probe(names[0], gateway, 4004, False)

        # Dedicated test daemon only: install the candidate owned chain.
        # No additional base-chain policy changes are made.
        chain = rules["owned_chain"]
        run("iptables", "-N", chain)
        for rule in rules["owned_chain_rules"]:
            run("iptables", "-A", chain, *rule)
        run("iptables", "-I", "DOCKER-USER", "1", *rules["docker_user_hook"])
        probe(names[0], gateway, 4004, True)
        probe(names[0], gateway, 443, False)
        probe(names[1], backend, 4004, False)
        idle(names[2], BROKER)
        stranger = json.loads(dout("inspect", names[2]))[0]["NetworkSettings"]["Networks"][BROKER]["IPAddress"]
        listen(names[2], stranger, 4004)
        probe(names[2], gateway, 4004, False)
        probe(names[0], stranger, 4004, False)
        probe(names[2], backend, 4004, False)
        probe(names[0], gateway, 4004, True)
        try:
            inventory()
        except ValueError as exc:
            if str(exc) != "membership drift":
                raise
        else:
            raise AssertionError("unexpected real member accepted")
        # Remove the scoped exception and show the same working path fails.
        run("iptables", "-D", "DOCKER-USER", *rules["docker_user_hook"])
        probe(names[0], gateway, 4004, False)
        run("iptables", "-F", chain)
        run("iptables", "-X", chain)
        print("PASS real Docker ICC=false/br_netfilter=1 scoped compatibility controls", flush=True)
    finally:
        for proc in listeners:
            proc.terminate()
            proc.wait(timeout=5)
        for name in reversed(created):
            docker("rm", "-f", name)
        # Any residual test rules are confined to the disposable outer
        # namespace; the parent always stops its private daemon.
