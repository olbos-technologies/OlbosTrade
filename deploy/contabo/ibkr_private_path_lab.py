"""Synthetic packet lab for the private backend-to-Gateway L2 rules.

Must run inside an isolated outer network namespace (CI uses ``unshare --net``).
No Docker, broker, DNS or external interface. Unlike ibkr_backend_lab.py it uses
REAL ARP (no static neighbours), starts from the blanket-drop table, then
atomically replaces it, and tests spoofing by a third endpoint.
Fails, never skips, if the kernel lacks a required feature.
"""
import json
import os
import select
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ibkr_egress import render as render_blanket
from ibkr_network_lab import ip, link, ns, probe, run, SERVER
from ibkr_private_path import render

BRIDGE = "olbosibkr0"
EVIL = ("import socket,sys;s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);"
        "s.bind((sys.argv[1],int(sys.argv[2])));s.listen();print('ready',flush=True)\n"
        "while True:\n c,a=s.accept();c.sendall(b'EVL');c.close()")
ADDR = {"backend": "10.45.0.2", "gateway": "10.45.0.3", "stranger": "10.45.0.4"}


def start(name, code, addr, port):
    p = subprocess.Popen(ns(name, sys.executable, "-u", "-c", code, addr, str(port)),
                         stdout=subprocess.PIPE, text=True)
    if not select.select([p.stdout], [], [], 5)[0] or p.stdout.readline().strip() != "ready":
        raise RuntimeError("listener failed: " + name)
    return p


def mac(name):
    return json.loads(run("ip", "-n", name, "-j", "link", "show", "dev", name + "p",
                          capture_output=True).stdout)[0]["address"]


def endpoint(name, n):
    return dict(id=str(n) * 64, network="a" * 64, endpoint=str(n + 3) * 64,
                veth=name + "h", mac=mac(name), ip=ADDR[name])


def apply(text):
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "p.nft"
        f.write_text(text)
        run("nft", "-c", "-f", str(f))
        run("nft", "-f", str(f))


def flush_neighbours(names):
    for n in names:
        ip("-n", n, "neigh", "flush", "dev", n + "p")


def blanket_bridge_only():
    text = render_blanket([])
    return text[text.index("table bridge"):]


def main():
    if os.geteuid() != 0 or os.readlink("/proc/self/ns/net") == os.readlink("/proc/1/ns/net"):
        raise RuntimeError("isolated outer network namespace required")
    if {x["ifname"] for x in json.loads(run("ip", "-j", "link", capture_output=True).stdout)} != {"lo"}:
        raise RuntimeError("unexpected interfaces")
    names = tuple(ADDR)
    servers = []
    try:
        ip("link", "add", BRIDGE, "type", "bridge")
        ip("link", "set", BRIDGE, "up")
        for name in names:
            link(name, BRIDGE, ADDR[name] + "/24")
        servers.append(start("gateway", SERVER, ADDR["gateway"], 4004))
        servers.append(start("gateway", SERVER, ADDR["gateway"], 443))
        servers.append(start("backend", SERVER, ADDR["backend"], 4004))
        expected = {"backend": endpoint("backend", 1), "gateway": endpoint("gateway", 2)}

        # 1. Baseline: the existing blanket drop blocks everything, ARP included.
        apply(blanket_bridge_only())
        probe("backend", ADDR["gateway"], 4004, False)
        flush_neighbours(names)

        # 2. Atomic replacement, applied twice (idempotent).
        rules = render(expected, expected)
        apply(rules)
        apply(rules)
        flush_neighbours(names)
        probe("backend", ADDR["gateway"], 4004, True)          # real ARP + TCP
        probe("backend", ADDR["gateway"], 443, False)          # wrong port
        probe("gateway", ADDR["backend"], 4004, False)         # gateway cannot initiate
        probe("stranger", ADDR["gateway"], 4004, False)        # third endpoint
        probe("stranger", ADDR["backend"], 4004, False)
        probe("backend", ADDR["stranger"], 4004, False)

        # 3. Spoofing: the stranger claims the gateway's IP and serves 'EVL'.
        flush_neighbours(names)
        ip("-n", "stranger", "addr", "add", ADDR["gateway"] + "/24", "dev", "stranger" + "p")
        servers.append(start("stranger", EVIL, ADDR["gateway"], 4004))
        probe("backend", ADDR["gateway"], 4004, True)          # still the real gateway ('LAB')
        neigh = json.loads(run("ip", "-n", "backend", "-j", "neigh", "show", "dev", "backendp",
                               capture_output=True).stdout)
        entry = [n for n in neigh if n.get("dst") == ADDR["gateway"]]
        if len(entry) != 1 or entry[0].get("lladdr") != expected["gateway"]["mac"]:
            raise AssertionError(("backend learned a wrong gateway MAC", entry))
        print("PASS backend learned only the reviewed gateway MAC", flush=True)

        # 4. Re-rendering for a changed inventory (restart => new MAC) refuses stale rules.
        stale = {"backend": dict(expected["backend"]), "gateway": dict(expected["gateway"], mac="02:00:00:00:00:99")}
        try:
            render(expected, stale)
        except ValueError:
            print("PASS inventory drift refused", flush=True)
        else:
            raise AssertionError("drifted inventory rendered")
        print("PASS OPS private backend-to-gateway L2 boundary (synthetic; real ARP)", flush=True)
    finally:
        for p in servers:
            p.terminate()
            p.wait(timeout=5)
        for name in names:
            subprocess.run(["ip", "netns", "delete", name], capture_output=True)


if __name__ == "__main__":
    main()
