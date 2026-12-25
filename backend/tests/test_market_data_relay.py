"""The market data relay (deploy/contabo/market_data_relay): exact hosts, port 443, public addresses only."""
from __future__ import annotations

import asyncio
import importlib.util
import os
import pathlib
import re
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SOURCE = ROOT / "deploy/contabo/market_data_relay/relay.py"
COMPOSE = (ROOT / "docker-compose.coolify.market-data.yml").read_text()
spec = importlib.util.spec_from_file_location("market_data_relay", SOURCE)
relay = importlib.util.module_from_spec(spec)
spec.loader.exec_module(relay)


def head(host, port=443, method="CONNECT", version="1.1"):
    return f"{method} {host}:{port} HTTP/{version}\r\nHost: x\r\n\r\n".encode()


def test_only_exact_names_on_port_443_are_targets():
    assert relay.target(head("query1.finance.yahoo.com")) == "query1.finance.yahoo.com"
    assert relay.target(head("QUERY2.finance.yahoo.com", version="1.0")) == "query2.finance.yahoo.com"
    for bad in (head("example.com"), head("query1.finance.yahoo.com", 80), head("query1.finance.yahoo.com", 4430), head("yahoo.com"),
                head("query1.finance.yahoo.com.example.com"), head("x.query1.finance.yahoo.com"), head("query1.finance.yahoo.com."),
                head("user@query1.finance.yahoo.com"), head("10.250.240.10"), head("127.0.0.1"), head("paper-api.alpaca.markets"),
                head("query1.finance.yahoo.com", method="GET"), b"GET https://query1.finance.yahoo.com/ HTTP/1.1\r\n\r\n", b"\r\n\r\n",
                b"X\r\n" + head("query1.finance.yahoo.com")):
        assert relay.target(bad) is None, bad


def test_every_host_is_one_the_backend_or_yfinance_uses_and_none_can_trade():
    code = "\n".join(p.read_text(errors="ignore") for p in (ROOT / "backend/app/services/intel/providers").glob("*.py"))
    vendor = pathlib.Path(pytest.importorskip("yfinance").__file__).parent
    code += "\n".join(p.read_text(errors="ignore") for p in vendor.rglob("*.py"))
    assert len(relay.ALLOWED) == 8
    for host in relay.ALLOWED:
        assert f"https://{host}" in code, host
    assert not [h for h in relay.ALLOWED if re.search(r"alpaca|ibllc|interactivebrokers|sendgrid|olbos", h)]


async def exchange(request, monkeypatch, ips, upstream=None):
    """Send one request through a live relay whose name lookup returns `ips`; port 443 is mapped to a local stand-in."""
    async def lookup(*_a, **_k):
        return [(2, 1, 6, "", (ip, 443)) for ip in ips]
    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", lookup, raising=False)
    real, dialled = asyncio.open_connection, []

    async def dial(ip, port, **kw):
        dialled.append((ip, port))
        if upstream is None:
            raise OSError("down")
        return await real("127.0.0.1", upstream)
    state = {"open": 0}
    server = await asyncio.start_server(lambda r, w: relay.serve(r, w, state), sock=__import__("socket").create_server(("127.0.0.1", 0)), limit=relay.MAX_HEAD)
    port = server.sockets[0].getsockname()[1]
    sock = __import__("socket").create_connection(("127.0.0.1", port))
    sock.setblocking(False)
    reader, writer = await real(sock=sock)
    monkeypatch.setattr(asyncio, "open_connection", dial)
    try:
        writer.write(request)
        first = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
        echoed = b""
        if b" 200 Connection established" in first:
            writer.write(b"\x16\x03\x01bytes")
            echoed = await asyncio.wait_for(reader.read(100), 5)
        return first.split(b"\r\n")[0], echoed, dialled
    finally:
        writer.close()
        server.close()


@pytest.mark.asyncio
async def test_an_allowed_host_is_dialled_by_its_public_address_and_bytes_pass_unread(monkeypatch):
    async def echo(r, w):
        w.write(b"echo:" + await r.read(100))
        await w.drain()
        w.close()
    stand_in = await asyncio.start_server(echo, "127.0.0.1", 0)
    status, echoed, dialled = await exchange(head("query1.finance.yahoo.com"), monkeypatch, ["8.8.8.8"], stand_in.sockets[0].getsockname()[1])
    stand_in.close()
    assert status == b"HTTP/1.1 200 Connection established" and echoed == b"echo:\x16\x03\x01bytes" and dialled == [("8.8.8.8", 443)]


@pytest.mark.asyncio
@pytest.mark.parametrize("ips", [["10.250.240.10"], ["127.0.0.1"], ["169.254.169.254"], ["8.8.8.8", "172.17.0.1"], []])
async def test_a_name_that_resolves_to_a_private_address_is_never_dialled(monkeypatch, ips):
    status, _, dialled = await exchange(head("query1.finance.yahoo.com"), monkeypatch, ips, 1)
    assert status == b"HTTP/1.1 502 Bad Gateway" and dialled == []


@pytest.mark.asyncio
async def test_refusals_dial_nothing_and_an_unreachable_host_is_reported(monkeypatch):
    status, _, dialled = await exchange(head("example.com"), monkeypatch, ["8.8.8.8"], 1)
    assert status == b"HTTP/1.1 403 Forbidden" and dialled == []
    monkeypatch.undo()
    status, _, dialled = await exchange(head("www.sec.gov"), monkeypatch, ["8.8.8.8", "1.1.1.1"])
    assert status == b"HTTP/1.1 502 Bad Gateway" and dialled == [("8.8.8.8", 443), ("1.1.1.1", 443)]


def test_the_libraries_the_backend_uses_send_https_through_the_setting():
    """yfinance's curl_cffi and httpx must both honour HTTPS_PROXY, or prices would silently stay unavailable."""
    code = '''
import socket, sys, threading
s = socket.create_server(("127.0.0.1", 0)); s.settimeout(10); seen = []
def one():
    c, _ = s.accept(); seen.append(c.recv(4096).split(b"\\r\\n")[0].decode()); c.sendall(b"HTTP/1.1 403 Forbidden\\r\\nContent-Length: 0\\r\\n\\r\\n"); c.close()
import os; os.environ["HTTPS_PROXY"] = f"http://127.0.0.1:{s.getsockname()[1]}"; os.environ["NO_PROXY"] = "localhost,127.0.0.1"
def ask(call):
    t = threading.Thread(target=one); t.start()
    try: call()
    except Exception: pass
    t.join(10)
from curl_cffi import requests as c
import httpx
ask(lambda: c.Session(impersonate="chrome").get("https://query1.finance.yahoo.com/v8", timeout=5))
ask(lambda: httpx.get("https://www.sec.gov/x", timeout=5))
print(seen)
'''
    pytest.importorskip("curl_cffi")
    env = {k: v for k, v in os.environ.items() if "proxy" not in k.lower()}
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60, env=env)
    assert "CONNECT query1.finance.yahoo.com:443 HTTP/1.1" in done.stdout and "CONNECT www.sec.gov:443 HTTP/1.1" in done.stdout, done.stderr


def test_the_app_is_only_the_relay_with_no_port_route_secret_or_broker_network():
    keys = "\n".join(ln for ln in COMPOSE.splitlines() if not ln.lstrip().startswith("#"))
    assert re.findall(r"(?m)^  ([a-z]+):$", keys.split("\nnetworks:")[0]) == ["relay"]
    for word in ("ports:", "expose:", "labels:", "environment:", "volumes:", "secrets:", "env_file:", "privileged", "cap_add", "network_mode",
                 "olbostrade_contabo", "docker.sock", "traefik", "coolify"):
        assert word not in keys, word
    for word in ("read_only: true", "cap_drop: [ALL]", "no-new-privileges:true", "aliases: [olbos-market-data]"):
        assert word in keys, word
    # Coolify's rule for the text of a network name's variable (see test_contabo_dashboard_contract.py).
    assert re.search(r'name: "\$\{DATA_APP_NETWORK:\?[A-Za-z0-9 _.,:!-]*\}"', keys)
