"""Disposable real-Docker compatibility experiment; never a host installer.

Called only by ibkr_isolated_daemon_lab after its private daemon tests.
No vendor image, external route, credentials or production socket.
"""
import json
import ibkr_bridge_layout as filter_layout
from ibkr_compatibility_scratch import canonical_owned
from ibkr_compatibility_plan import prepare as prepare_compatibility
from ibkr_compatibility_adapter import filter_argv
import ibkr_compatibility_nft as nft_guard
from ibkr_compatibility_transaction import _operations, _stage
import os
import select
import subprocess
import sys

from ibkr_br_netfilter_candidate import render
from ibkr_pre_attach_quarantine import TABLE as QUARANTINE, render as quarantine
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
source = (sys.argv[3], 0) if len(sys.argv) == 4 else None
if source is not None:
    # A bind failure is a broken spoof fixture, not a successful denial.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as check:
        check.bind(source)
try:
    with socket.create_connection((sys.argv[1], int(sys.argv[2])), timeout=2, source_address=source) as s:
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
    host_addresses = {BROKER: "10.47.0.1", EGRESS: "10.47.1.1"}
    for net, subnet in ((BROKER, "10.47.0.0/24"), (EGRESS, "10.47.1.0/24")):
        flags = ["--internal"] if net == BROKER else []
        docker("network", "create", "--driver", "bridge", "--ipv6=false",
               *flags, "--subnet", subnet, "--gateway", host_addresses[net], "-o",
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
    control_net = "brlab-unrelated"
    control_bridge = "brlabctrl0"
    control_names = ("brlab-control-a", "brlab-control-b")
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

    def prefix(name):
        return [] if name is None else ["nsenter", "-t", str(pid(name)), "-n"]

    def listen(name, addr, port):
        proc = subprocess.Popen([*prefix(name),
                                 sys.executable, "-u", "-c", SERVER, addr, str(port)],
                                stdout=subprocess.PIPE, text=True)
        listeners.append(proc)
        if not select.select([proc.stdout], [], [], 5)[0] or proc.stdout.readline().strip() != "ready":
            raise RuntimeError("synthetic server failed")

    def probe(name, addr, port, allowed, source=None):
        result = subprocess.run([*prefix(name), sys.executable, "-c", CLIENT, addr, str(port),
                                 *([source] if source is not None else [])],
                                timeout=8)
        if result.returncode != (0 if allowed else 2):
            raise AssertionError(("private Docker path", name, addr, port,
                                  allowed, result.returncode))

    def apply(policy):
        run("nft", "-c", "-f", "-", input=policy)
        run("nft", "-f", "-", input=policy)

    def release_lab_quarantine():
        # Synthetic lab only: operational release must bind reviewed identities,
        # every installed guard, and the disabled workload. No such tool exists.
        apply(f"delete table inet {QUARANTINE}\ndelete table bridge {QUARANTINE}\n")

    try:
        # A separate ordinary bridge gives a positive unrelated-flow control.
        docker("network", "create", "--driver", "bridge", "--internal", "--ipv6=false",
               "--subnet", "10.47.2.0/24", "-o",
               "com.docker.network.bridge.name=" + control_bridge, control_net)
        for name in control_names:
            idle(name, control_net)
        control_addr = json.loads(dout("inspect", control_names[1]))[0]["NetworkSettings"]["Networks"][control_net]["IPAddress"]
        listen(control_names[1], control_addr, 4004)
        probe(control_names[0], control_addr, 4004, True)
        # Simulate the relevant ordering of the observed UFW forwarding chain.
        # This is not a test of an actual UFW installation.
        ufw = "BRLAB_UFW_EQUIV"
        run("iptables", "-N", ufw)
        run("iptables", "-A", ufw, "-i", BRIDGES[BROKER], "-o", BRIDGES[BROKER], "-j", "DROP")
        run("iptables", "-A", "FORWARD", "-j", ufw)
        layout = output("iptables", "-S", "FORWARD").splitlines()
        assert layout.index("-A FORWARD -j DOCKER-USER") < layout.index("-A FORWARD -j DOCKER-FORWARD") < layout.index("-A FORWARD -j " + ufw)
        # Preserve a pre-existing unrelated DOCKER-USER rule exactly.
        sentinel = ["-i", control_bridge, "-o", control_bridge, "-j", "RETURN"]
        run("iptables", "-I", "DOCKER-USER", "1", *sentinel)
        user_before = output("iptables", "-S", "DOCKER-USER").splitlines()
        probe(control_names[0], control_addr, 4004, True)
        # Install the additional guard before attaching either endpoint.
        for net in (BROKER, EGRESS):
            assert not json.loads(dout("network", "inspect", net))[0].get("Containers")
        apply(quarantine())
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
        # Host here means only the disposable outer network namespace.
        def bridge_host_address(net):
            # Internal Docker networks can omit Gateway in network inspect.
            # A container's default gateway is not the bridge's host address.
            # Read the actual configured interface and refuse an absent or
            # ambiguous lab fixture rather than assuming a reachable address.
            expected = host_addresses[net]
            links = json.loads(output("ip", "-j", "-4", "addr", "show", "dev", BRIDGES[net]))
            actual = [(a.get("local"), a.get("prefixlen"))
                      for link in links if link["ifname"] == BRIDGES[net]
                      for a in link.get("addr_info", []) if a.get("family") == "inet"]
            if actual != [(expected, 24)]:
                raise RuntimeError(f"unexpected synthetic bridge address for {net}: {actual}")
            return expected
        broker_host = bridge_host_address(BROKER)
        egress_host = bridge_host_address(EGRESS)
        print("PASS synthetic host bridge addresses verified from kernel", flush=True)
        gateway_egress = json.loads(dout("inspect", names[1]))[0]["NetworkSettings"]["Networks"][EGRESS]["IPAddress"]
        listen(None, broker_host, 4004)
        listen(None, egress_host, 4001)
        listen(names[1], gateway_egress, 4001)
        # Quarantine is active from before attachment, including on the
        # externally routed bridge. The unrelated Docker network must survive.
        probe(names[0], gateway, 4004, False)
        probe(names[0], broker_host, 4004, False)
        probe(None, gateway, 4004, False)
        probe(names[1], egress_host, 4001, False)
        probe(None, gateway_egress, 4001, False)
        probe(control_names[0], control_addr, 4004, True)
        print("PASS pre-attachment quarantine blocks both bridges; unrelated flow retained", flush=True)
        # Release only in this disposable fixture to run the original controls.
        release_lab_quarantine()
        # Positive controls: the listeners and routes actually work before guards.
        probe(names[0], broker_host, 4004, True)
        probe(None, gateway, 4004, True)
        probe(names[1], egress_host, 4001, True)
        probe(None, gateway_egress, 4001, True)
        rules = render([], expected, inventory())
        assert rules["activation_authorized"] is False
        # Docker ICC=false alone must actually block the established lab
        # listeners. L2/inet accepts alone must not bypass Docker.
        probe(names[0], gateway, 4004, False)
        apply(rules["inet_guard"] + rules["l2_guard"])
        probe(names[0], gateway, 4004, False)

        # Dedicated test daemon only: install the candidate owned chain.
        # No additional base-chain policy changes are made.
        apply(quarantine())
        chain = rules["owned_chain"]
        # Production candidate uses a fresh nested network namespace, not a
        # temporary chain on the real host. Compare it with the independent lab
        # scratch chain before installing either operational rule.
        nested_canonical = canonical_owned([], expected, inventory())
        # Independent canonical rendering in an unreferenced scratch chain.
        scratch = "BRLAB_EXPECT"
        run("iptables", "-N", scratch)
        for rule in rules["owned_chain_rules"]:
            run("iptables", "-A", scratch, *rule)
        canonical = "\n".join(line.replace(scratch, chain, 1)
                              for line in output("iptables", "-S", scratch).splitlines())
        run("iptables", "-F", scratch)
        run("iptables", "-X", scratch)
        if nested_canonical.splitlines() != canonical.splitlines():
            raise AssertionError("nested scratch canonicalization disagrees with lab")
        print("PASS nested scratch canonicalization matches independent lab chain", flush=True)
        filter_before = output("iptables", "-S")
        filter_layout.baseline(filter_before)

        holder_pid = pid(names[1])
        interfaces = [link["ifname"] for link in peers(holder_pid)
                      if link.get("address") == expected["gateway"]["mac"]
                      and any(a.get("local") == gateway for a in link.get("addr_info", []))]
        if len(interfaces) != 1:
            raise RuntimeError("ambiguous lab holder interface")
        compat_plan = prepare_compatibility(
            records=[], expected=expected, actual=inventory(),
            networks=[json.loads(dout("network", "inspect", net))[0] for net in (BROKER, EGRESS)],
            interface=interfaces[0], holder_pid=str(holder_pid),
            holder_netns=os.readlink(f"/proc/{holder_pid}/ns/net"),
            filter_before=filter_before, filter_recheck=output("iptables", "-S"))
        canonical = canonical.rstrip() + "\n"

        # Independent nft expectation and exact inverse, all behind quarantine
        # in this disposable Docker daemon. No operational mutation entrypoint.
        guard_proof = nft_guard.expected_proof(compat_plan)
        observed = nft_guard.capture(compat_plan)
        assert nft_guard.snapshot_fingerprints(observed) == (*guard_proof.per_table[:2], None)
        def apply_holder(policy):
            run("nsenter", "-t", str(holder_pid), "-n", "nft", "-c", "-f", "-", input=policy)
            run("nsenter", "-t", str(holder_pid), "-n", "nft", "-f", "-", input=policy)
        apply_holder(compat_plan.namespace_nft)
        observed = nft_guard.capture(compat_plan)
        assert nft_guard.expected_installed(compat_plan, guard_proof, observed) == guard_proof.combined
        for scope, inverse in nft_guard.recovery_batches(compat_plan, guard_proof, observed):
            (apply_holder if scope == "namespace" else apply)(inverse)
            observed = nft_guard.capture(compat_plan)
            if scope == "namespace":
                assert nft_guard.snapshot_fingerprints(observed) == (*guard_proof.per_table[:2], None)
        nft_guard.initial_absent(compat_plan, guard_proof, observed)
        apply(compat_plan.host_nft)
        assert nft_guard.snapshot_fingerprints(nft_guard.capture(compat_plan)) == (*guard_proof.per_table[:2], None)
        print("PASS scoped nft guard proof, exact inverse and reinstall behind quarantine", flush=True)

        def install_candidate():
            for index, (forward, _) in enumerate(_operations(compat_plan)):
                assert _stage(compat_plan, canonical, output("iptables", "-S")) == index
                run(*filter_argv(compat_plan, forward))
                assert _stage(compat_plan, canonical, output("iptables", "-S")) == index + 1
            filter_layout.verify_installed(filter_before, output("iptables", "-S"), canonical)

        install_candidate()
        # Drift and rollback probes stay behind quarantine in this private lab.
        run("iptables", "-A", ufw, "-i", control_bridge, "-j", "RETURN")
        try:
            filter_layout.verify_installed(filter_before, output("iptables", "-S"), canonical)
        except ValueError:
            pass
        else:
            raise AssertionError("unrelated filter drift accepted")
        finally:
            run("iptables", "-D", ufw, "-i", control_bridge, "-j", "RETURN")
        for index in range(4, -1, -1):
            assert _stage(compat_plan, canonical, output("iptables", "-S")) == index + 1
            run(*filter_argv(compat_plan, _operations(compat_plan)[index][1]))
            assert _stage(compat_plan, canonical, output("iptables", "-S")) == index
        filter_layout.verify_removed(filter_before, output("iptables", "-S"))
        install_candidate()
        print("PASS exact adapter increments and inverses with whole-filter stage verification", flush=True)
        print("PASS exact filter layout, drift rejection and rollback while quarantined", flush=True)
        # Prove the exact-flow exception cannot bypass the quarantine even
        # when every later accept is installed. Release only the two lab tables.
        probe(names[0], gateway, 4004, False)
        probe(control_names[0], control_addr, 4004, True)
        release_lab_quarantine()
        probe(names[0], gateway, 4004, True)
        print("PASS quarantine overrides scoped permit until lab-only release", flush=True)
        probe(control_names[0], control_addr, 4004, True)
        user_after = output("iptables", "-S", "DOCKER-USER").splitlines()
        assert user_after == [user_before[0], "-A DOCKER-USER " + " ".join(rules["docker_user_hook"]), *user_before[1:]]
        probe(names[0], gateway, 443, False)
        probe(names[0], broker_host, 4004, False)
        probe(None, gateway, 4004, False)
        probe(names[1], egress_host, 4001, False)
        probe(None, gateway_egress, 4001, False)
        print("PASS private and egress bridge host access blocked in both directions", flush=True)
        probe(names[1], backend, 4004, False)
        idle(names[2], BROKER)
        stranger = json.loads(dout("inspect", names[2]))[0]["NetworkSettings"]["Networks"][BROKER]["IPAddress"]
        listen(names[2], stranger, 4004)
        probe(names[2], gateway, 4004, False)
        probe(names[0], stranger, 4004, False)
        probe(names[2], backend, 4004, False)
        # A root-controlled synthetic endpoint claims the approved source IP.
        # Use a /32 alias on its own veth and bind the probe explicitly to it.
        # This is source-IP spoofing only, not a claim about arbitrary L2 attacks.
        stranger_links = peers(pid(names[2]))
        ifaces = [link["ifname"] for link in stranger_links if any(a.get("local") == stranger for a in link.get("addr_info", []))]
        if len(ifaces) != 1:
            raise RuntimeError("unexpected stranger interface")
        spoof = [*prefix(names[2]), "ip", "addr"]
        run(*spoof, "add", backend + "/32", "dev", ifaces[0])
        def l2_drops():
            table = json.loads(output("nft", "-j", "list", "table", "bridge", "olbos_ibkr_l2"))
            return sum(expr["counter"]["packets"]
                       for item in table["nftables"] if "rule" in item
                       for expr in item["rule"]["expr"]
                       if "counter" in expr and any("drop" in e for e in item["rule"]["expr"]))
        try:
            before_spoof = l2_drops()
            probe(names[2], gateway, 4004, False, source=backend)
            assert l2_drops() > before_spoof, "no bridge drop observed for spoof probe"
        finally:
            run(*spoof, "del", backend + "/32", "dev", ifaces[0])
        probe(names[0], gateway, 4004, True)
        print("PASS third peer with spoofed backend source IPv4 refused; real path retained", flush=True)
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
        assert output("iptables", "-S", "DOCKER-USER").splitlines() == user_before
        probe(control_names[0], control_addr, 4004, True)
        run("iptables", "-F", chain)
        run("iptables", "-X", chain)
        run("iptables", "-D", "DOCKER-USER", *sentinel)
        run("iptables", "-D", "FORWARD", "-j", ufw)
        run("iptables", "-F", ufw)
        run("iptables", "-X", ufw)
        print("PASS unrelated Docker flow preserved, exact DOCKER-USER restoration, simulated UFW order", flush=True)
        print("PASS real Docker ICC=false/br_netfilter=1 scoped compatibility controls", flush=True)
    finally:
        for proc in listeners:
            proc.terminate()
            proc.wait(timeout=5)
        for name in reversed(created):
            docker("rm", "-f", name)
        # Any residual test rules are confined to the disposable outer
        # namespace; the parent always stops its private daemon.
