"""R1 — zero broker writes unless BROKER_WRITES_ENABLED is explicitly on.

These are RUNTIME tests against recording fakes (an IB whose every write is recorded, an HTTP transport that records
every request), not source-pattern checks, plus one completeness scan that fails CI if a raw write call appears
anywhere under app/ outside the choke-point module. They prove: off when unset/empty/garbage; every mutating path on
the IB client, on a GuardedIB, and on the Alpaca HTTP client raises BrokerWritesDisabledError and records NO call;
when on, writes pass through exactly as before (under EXECUTION_ENABLED true and false); and the two compose files
carry the reviewed values (Contabo off, Hetzner explicit).

Scope of this change: the choke point, the clients, the setting, startup, health detail and the compose pins.
Scheduler gating, route refusals and kill-switch behaviour are the next change (T3/T4/T7).
"""
from __future__ import annotations

import ast
import asyncio
import logging
import pathlib

import pytest
import yaml

from app.broker import write_guard as wg
from app.broker.write_guard import BrokerWritesDisabledError

REPO = pathlib.Path(__file__).resolve().parents[2]
APP = REPO / "backend" / "app"
WRITE_METHODS = {"placeOrder", "cancelOrder", "reqGlobalCancel", "modifyOrder"}


@pytest.fixture(autouse=True)
def _guard_state(monkeypatch):
    monkeypatch.setenv(wg.ENV_FLAG, "true")
    wg.reset_refused_count_for_tests()
    yield
    wg.reset_refused_count_for_tests()


def _clean_env(**extra):
    """Child processes must not inherit pytest-cov's subprocess hooks: they write a statement-only .coverage.* file that the
    parent's branch-coverage combine then rejects (DataError), failing the whole run after the tests passed."""
    import os
    env = {k: v for k, v in os.environ.items() if not k.startswith(("COV_CORE", "COVERAGE"))}
    env.update(extra)
    return env


def _off(monkeypatch, value=None):
    if value is None:
        monkeypatch.delenv(wg.ENV_FLAG, raising=False)
    else:
        monkeypatch.setenv(wg.ENV_FLAG, value)


class RecordingIB:
    """Records every call to a write method; reads return canned data."""
    def __init__(self, trades=()):
        self.writes, self._trades = [], list(trades)

    def placeOrder(self, contract, order):
        self.writes.append(("placeOrder", contract, order))
        return "trade"

    def cancelOrder(self, order, *a, **k):
        self.writes.append(("cancelOrder", order))

    def reqGlobalCancel(self):
        self.writes.append(("reqGlobalCancel",))

    def modifyOrder(self, *a, **k):
        self.writes.append(("modifyOrder",))

    def isConnected(self):
        return True

    def openTrades(self):
        return list(self._trades)


class _Obj:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def _trade(oid, symbol="AAA"):
    return _Obj(order=_Obj(orderId=oid), contract=_Obj(symbol=symbol))


# ── the setting fails closed ────────────────────────────────────────────────

@pytest.mark.parametrize("value", [None, "", " ", "false", "False", "0", "no", "off", "enabled", "tru", "2", "yes please", "null", "None"])
def test_off_when_unset_empty_or_malformed(monkeypatch, value):
    _off(monkeypatch, value)
    assert wg.writes_enabled() is False
    with pytest.raises(BrokerWritesDisabledError):
        wg.require_writes("x")


@pytest.mark.parametrize("value", ["true", "TRUE", " True ", "1", "yes", "YES"])
def test_only_an_explicit_on_enables_writes(monkeypatch, value):
    monkeypatch.setenv(wg.ENV_FLAG, value)
    assert wg.writes_enabled() is True
    wg.require_writes("x")


def test_the_setting_is_read_on_every_call_never_cached(monkeypatch):
    assert wg.writes_enabled()
    _off(monkeypatch, "false")
    assert not wg.writes_enabled()
    monkeypatch.setenv(wg.ENV_FLAG, "true")
    assert wg.writes_enabled()


def test_a_refusal_is_typed_loud_and_counted(monkeypatch, caplog):
    _off(monkeypatch)
    with caplog.at_level(logging.CRITICAL):
        with pytest.raises(BrokerWritesDisabledError):
            wg.ib_cancel_order(RecordingIB(), object())
    assert wg.refused_count() == 1
    assert any("BROKER WRITE REFUSED" in r.getMessage() for r in caplog.records)
    assert wg.status() == {"broker_writes_enabled": False, "broker_writes_refused": 1, "scheduled_jobs_skipped": 0}


# ── T1: every IB write path, recording fake ────────────────────────────────

def test_the_ib_helpers_refuse_and_record_nothing_when_off(monkeypatch):
    _off(monkeypatch)
    ib = RecordingIB()
    for call in (lambda: wg.ib_place_order(ib, "c", "o"), lambda: wg.ib_cancel_order(ib, "o"), lambda: wg.ib_global_cancel(ib)):
        with pytest.raises(BrokerWritesDisabledError):
            call()
    assert ib.writes == []


def test_the_ib_helpers_pass_through_unchanged_when_on():
    ib = RecordingIB()
    assert wg.ib_place_order(ib, "c", "o") == "trade"
    wg.ib_cancel_order(ib, "o")
    wg.ib_global_cancel(ib)
    assert [w[0] for w in ib.writes] == ["placeOrder", "cancelOrder", "reqGlobalCancel"]


@pytest.mark.parametrize("name,args", [("placeOrder", ("c", "o")), ("cancelOrder", ("o",)), ("reqGlobalCancel", ())])
def test_a_guarded_ib_refuses_its_own_write_methods_when_off(monkeypatch, name, args):
    _off(monkeypatch)
    ib = wg.make_guarded_ib()
    with pytest.raises(BrokerWritesDisabledError):
        getattr(ib, name)(*args)
    assert wg.refused_count() == 1


def _client(ib):
    from app.broker.ibkr_client import IBKRClient
    c = IBKRClient.__new__(IBKRClient)
    c.ib, c._connected = ib, True
    return c


class ReadTrackingIB(RecordingIB):
    """Also records whether the order book was READ: a refusal must come before any read or other action."""
    def __init__(self, trades=()):
        super().__init__(trades)
        self.reads = 0

    def openTrades(self):
        self.reads += 1
        return super().openTrades()


@pytest.mark.parametrize("method,args", [
    ("cancel_all_open_orders", ()), ("cancel_open_orders", ("AAA",)), ("cancel_orders_by_id", ([1, 2],)),
    ("place_order", (object(),)), ("place_equity_order", ("AAA", 1, "BUY")),
])
def test_every_public_ibkr_mutation_raises_a_typed_refusal_before_reading_or_acting_when_off(monkeypatch, method, args):
    _off(monkeypatch)
    ib = ReadTrackingIB([_trade(1), _trade(2)])
    with pytest.raises(BrokerWritesDisabledError):
        asyncio.run(getattr(_client(ib), method)(*args))
    assert ib.writes == [] and ib.reads == 0
    assert wg.refused_count() == 1


@pytest.mark.parametrize("execution_enabled", [True, False])
def test_with_writes_on_cancels_behave_exactly_as_before_under_both_execution_settings(monkeypatch, execution_enabled):
    from app.core.config import settings
    monkeypatch.setattr(settings, "execution_enabled", execution_enabled)
    monkeypatch.setattr("app.broker.ibkr_client.asyncio.sleep", lambda *_: _noop())
    ib = RecordingIB([_trade(1), _trade(2)])
    sweep = asyncio.run(_client(ib).cancel_all_open_orders())
    assert sweep.cancelled == 2 and not sweep.unresolved
    assert asyncio.run(_client(RecordingIB([_trade(1, "AAA"), _trade(2, "BBB")])).cancel_open_orders("AAA")) == 1
    ib2 = RecordingIB([_trade(1), _trade(2)])
    res = asyncio.run(_client(ib2).cancel_orders_by_id([1, 2]))
    assert [r["result"] for r in res] == ["cancel_sent", "cancel_sent"]
    assert [w[0] for w in ib.writes] == ["cancelOrder", "cancelOrder"]


class _Ev:
    def __iadd__(self, other):
        return self


class _FakeTrade:
    def __init__(self):
        self.order = _Obj(orderId=77, totalQuantity=1)
        self.statusEvent, self.fillEvent = _Ev(), _Ev()
        self.orderStatus = _Obj(status="Filled", filled=1, avgFillPrice=10.0)


@pytest.mark.parametrize("execution_enabled", [True, False])
def test_with_writes_on_place_equity_order_reaches_the_wire_exactly_as_before(monkeypatch, execution_enabled):
    from app.core.config import settings
    import app.broker.ibkr_client as mod
    monkeypatch.setattr(settings, "execution_enabled", execution_enabled)

    class IB(RecordingIB):
        async def qualifyContractsAsync(self, c):
            return [c]
        def placeOrder(self, contract, order):
            self.writes.append(("placeOrder", contract, order))
            return _FakeTrade()

    async def noop(*a, **k):
        return None

    async def filled(self, trade, qty, timeout):
        return ("filled", qty, 10.0)

    monkeypatch.setattr(mod, "current_entry_permit", lambda: None)
    monkeypatch.setattr(mod, "require_reconciled_entry", noop)
    monkeypatch.setattr(mod, "check_entry_permit", lambda p: None)
    monkeypatch.setattr(mod.IBKRClient, "_await_order", filled)
    ib = IB()
    result = asyncio.run(_client(ib).place_equity_order("AAA", 1, "BUY"))
    assert result.status == "filled" and [w[0] for w in ib.writes] == ["placeOrder"]


async def _noop():
    return None


# ── T1: the IB WIRE — every IB/Client, however built or reached ────────────

class RecordingWire:
    """Stands in for the socket: records every byte string that would reach the Gateway."""
    numBytesSent = 0
    numMsgSent = 0

    def __init__(self):
        self.sent = []

    def sendMsg(self, data):
        self.sent.append(bytes(data))

    def disconnect(self):
        pass


def _wired(ib):
    from ib_insync.client import Client
    ib.client.conn = RecordingWire()
    ib.client.connState = Client.CONNECTED
    ib.client._serverVersion = 176
    ib.client._apiReady, ib.client._reqIdSeq, ib.client._startTime = True, 100, 0
    return ib.client.conn


def _sent_ids(wire):
    out = []
    for raw in wire.sent:
        body = raw[4:] if len(raw) > 4 else raw           # 4-byte length prefix
        out.append(int(body.split(b"\0", 1)[0]))
    return out


def _ib_variants():
    import importlib
    from ib_insync import IB
    alias = importlib.import_module("ib_insync").IB        # an aliased / indirect constructor
    return {"plain IB()": IB, "aliased IB": alias, "make_guarded_ib": lambda: wg.make_guarded_ib(), "subclass": type("Mine", (IB,), {})}


@pytest.mark.parametrize("variant", ["plain IB()", "aliased IB", "make_guarded_ib", "subclass"])
def test_no_ib_object_however_built_can_put_a_write_on_the_wire_when_off(monkeypatch, variant):
    from ib_insync import Contract, MarketOrder
    _off(monkeypatch)
    ib = _ib_variants()[variant]()
    wire = _wired(ib)
    c = ib.client
    attempts = [
        lambda: c.placeOrder(5, Contract(symbol="AAA", secType="STK", exchange="SMART", currency="USD"), MarketOrder("BUY", 1)),
        lambda: c.cancelOrder(5), lambda: c.reqGlobalCancel(), lambda: c.reqAutoOpenOrders(True),
        lambda: c.replaceFA(1, 1, "<x/>"),
        lambda: c.exerciseOptions(1, Contract(symbol="AAA", secType="OPT"), 1, 1, "", 0),
        lambda: c.sendMsg("3\0x\0"), lambda: c.sendMsg("58\0" "1\0"), lambda: c.sendMsg("not-a-number\0"),
        lambda: ib.client.send(3, 45), lambda: ib.client.send(4, 1, 5),
    ]
    from ib_insync import Order
    attempts += [
        lambda: ib.placeOrder(Contract(symbol="AAA", secType="STK"), MarketOrder("BUY", 1)),       # the high-level methods, too
        lambda: ib.cancelOrder(Order(orderId=5)),
        lambda: ib.reqGlobalCancel(),
    ]
    refused = 0
    for attempt in attempts:
        with pytest.raises(BrokerWritesDisabledError):
            attempt()
        refused += 1
    assert wire.sent == [], "a write reached the wire"
    assert wg.refused_count() == refused


def test_reads_still_reach_the_wire_when_off(monkeypatch):
    _off(monkeypatch)
    from ib_insync import IB
    ib = IB()
    wire = _wired(ib)
    ib.client.reqOpenOrders()
    ib.client.reqAllOpenOrders()
    ib.client.reqPositions()
    ib.client.sendMsg("")                                  # a queue flush is not a write
    assert _sent_ids(wire) == [5, 16, 61]


def test_with_writes_on_the_wire_carries_exactly_what_it_did_before():
    from ib_insync import IB, Contract, MarketOrder
    ib = IB()
    wire = _wired(ib)
    ib.client.placeOrder(5, Contract(symbol="AAA", secType="STK", exchange="SMART", currency="USD"), MarketOrder("BUY", 1))
    ib.client.cancelOrder(5)
    ib.client.reqGlobalCancel()
    assert _sent_ids(wire) == [3, 4, 58]
    assert wg.refused_count() == 0


def test_the_wire_guard_is_installed_by_importing_the_guard_module_alone():
    import subprocess, sys
    code = ("import os; os.environ.pop('BROKER_WRITES_ENABLED', None)\n"
            "import app.broker.write_guard\n"
            "from ib_insync import IB\n"
            "from ib_insync.client import Client\n"
            "class Wire:\n    sent = []\n    numBytesSent = numMsgSent = 0\n    def sendMsg(self, d): self.sent.append(d)\n    def disconnect(self): pass\n"
            "ib = IB()\n"
            "ib.client.conn, ib.client.connState = Wire(), Client.CONNECTED\n"
            "ib.client._apiReady, ib.client._reqIdSeq, ib.client._startTime = True, 1, 0\n"
            "try:\n    ib.client.reqGlobalCancel()\n    print('NOT-REFUSED', Wire.sent)\n"
            "except Exception as e:\n    print(type(e).__name__, Wire.sent)\n")
    out = subprocess.run([sys.executable, "-c", code], cwd=REPO / "backend", capture_output=True, text=True, timeout=120, env=_clean_env())
    assert out.stdout.strip().endswith("BrokerWritesDisabledError []"), (out.stdout, out.stderr[-500:])


# ── T1: the HTTP transport (every verb, per-tenant construction) ───────────

import httpx


class RecordingTransport(httpx.AsyncBaseTransport):
    def __init__(self):
        self.requests = []

    async def handle_async_request(self, request):
        self.requests.append((request.method, str(request.url)))
        return httpx.Response(200, json={"id": "x"})


def _record_http(monkeypatch):
    t = RecordingTransport()
    monkeypatch.setattr(wg, "_default_inner_transport", lambda: t)
    return t


@pytest.mark.parametrize("verb", ["POST", "PUT", "PATCH", "DELETE", "post", "CUSTOM"])
def test_the_guarded_http_client_refuses_every_write_verb_by_any_route_when_off(monkeypatch, verb):
    _off(monkeypatch)
    t = _record_http(monkeypatch)

    async def go():
        async with wg.guarded_async_client() as c:
            with pytest.raises(BrokerWritesDisabledError):
                await c.request(verb, "https://paper-api.alpaca.markets/v2/orders")
            with pytest.raises(BrokerWritesDisabledError):
                await c.send(c.build_request(verb, "https://paper-api.alpaca.markets/v2/orders"))
    asyncio.run(go())
    assert t.requests == []


def test_reads_pass_and_writes_pass_only_when_on(monkeypatch):
    t = _record_http(monkeypatch)

    async def go():
        async with wg.guarded_async_client() as c:
            _off(monkeypatch)
            await c.get("https://x/a")
            await c.head("https://x/a")
            await c.options("https://x/a")
            monkeypatch.setenv(wg.ENV_FLAG, "true")
            await c.post("https://x/o", json={})
            await c.delete("https://x/o")
    asyncio.run(go())
    assert [m for m, _ in t.requests] == ["GET", "HEAD", "OPTIONS", "POST", "DELETE"]


def test_the_guarded_client_cannot_be_given_another_transport():
    with pytest.raises(TypeError):
        wg.guarded_async_client(transport=httpx.MockTransport(lambda r: httpx.Response(200)))


def _alpaca():
    from app.broker.alpaca_client import AlpacaClient
    c = AlpacaClient.__new__(AlpacaClient)
    c._headers, c._trading_base = {}, "https://paper-api.alpaca.markets"
    return c


def test_alpaca_public_mutations_and_transports_refuse_when_off(monkeypatch):
    _off(monkeypatch)
    t = _record_http(monkeypatch)
    c = _alpaca()
    for call in (lambda: c._post(c._trading_base, "/v2/orders", {}), lambda: c._delete(c._trading_base, "/v2/orders/1"),
                 lambda: c.cancel_all_open_orders(), lambda: c.cancel_open_orders("AAA"), lambda: c.place_equity_order("AAA", 1, "BUY"),
                 lambda: c.place_order(object())):
        with pytest.raises(BrokerWritesDisabledError):
            asyncio.run(call())
    assert t.requests == []


def test_a_per_tenant_alpaca_client_is_guarded_too(monkeypatch):
    from app.broker.alpaca_client import AlpacaClient
    import inspect
    _off(monkeypatch)
    t = _record_http(monkeypatch)
    sig = inspect.signature(AlpacaClient.__init__)
    kwargs = {n: "x" for n, p in sig.parameters.items() if n != "self" and p.default is inspect.Parameter.empty
              and p.kind in (p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY)}
    try:
        c = AlpacaClient(**kwargs)
    except Exception:
        pytest.fail("could not construct an AlpacaClient to prove per-tenant construction is guarded")
    with pytest.raises(BrokerWritesDisabledError):
        asyncio.run(c._post(c._trading_base, "/v2/orders", {}))
    assert t.requests == []


@pytest.mark.parametrize("method,blocked", [("GET", False), ("HEAD", False), ("get", False), ("POST", True), ("DELETE", True),
                                            ("PUT", True), ("PATCH", True), ("post", True), ("PROPFIND", True)])
def test_http_write_allowed_by_verb(monkeypatch, method, blocked):
    _off(monkeypatch)
    if blocked:
        with pytest.raises(BrokerWritesDisabledError):
            wg.http_write_allowed(method, "https://x")
    else:
        wg.http_write_allowed(method, "https://x")


# ── T2: completeness scan (with deliberate-bypass regression cases) ────────

WRITE_NAMES = {"placeOrder", "cancelOrder", "reqGlobalCancel", "modifyOrder", "exerciseOptions", "replaceFA",
               "reqAutoOpenOrders", "sendMsg"}
HTTP_MODULES = {"httpx", "requests", "aiohttp", "urllib3", "http.client", "urllib.request", "pycurl"}
IB_MODULES = {"ib_insync"}
HTTP_WRITE_ATTRS = {"post", "put", "patch", "delete", "request", "send", "stream", "fetch"}
# Reviewed HTTP users: every module that imports an HTTP library must be listed, with why it cannot place an order.
# A new module (or a new non-read call in a listed one) fails this scan until a reviewer adds it here deliberately.
REVIEWED_HTTP = {
    "broker/alpaca_client.py": "builds clients only through guarded_async_client; no raw httpx client",
    "services/broker_connection_health.py": "GET only (account read)",
    "services/broker_connection_service.py": "GET only (credential verification read)",
    "services/broker_oauth_service.py": "OAuth token exchange POST; no trading endpoint",
    "services/broker_paper_snapshot.py": "GET only (account snapshot read)",
    "services/intel/providers/edgar.py": "GET only (public filings)",
    "services/intel/providers/fred.py": "GET only (public data)",
    "services/intel/providers/rss_news.py": "GET only (public news)",
    "services/reference_price.py": "GET only (one public price; no credentials)",
    "services/spy_scorecard.py": "GET only (public SPY price history; no credentials)",
}
# Alpaca's post/delete go through guarded_async_client (asserted separately); the OAuth POST is a token exchange.
REVIEWED_NON_READ = {("services/broker_oauth_service.py", "post"), ("broker/alpaca_client.py", "post"), ("broker/alpaca_client.py", "delete")}
IB_ALLOWED = {"broker/ibkr_client.py", "broker/write_guard.py", "main.py"}


def scan_source(src: str, rel: str) -> list[str]:
    """Return every way `src` could reach a broker write outside the choke point (aliases and indirection included)."""
    out = []
    tree = ast.parse(src)
    aliases: dict[str, str] = {}                           # local name -> dotted origin
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                aliases[a.asname or a.name.split(".")[0]] = a.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            for a in node.names:
                aliases[a.asname or a.name] = f"{node.module}.{a.name}"
    origins = set(aliases.values())
    uses_http = any(o == m or o.startswith(m + ".") for o in origins for m in HTTP_MODULES)
    uses_ib = any(o == m or o.startswith(m + ".") for o in origins for m in IB_MODULES)
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in WRITE_NAMES:
            out.append(f"{rel}:{node.lineno} attribute .{node.attr}")
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in WRITE_NAMES:
            out.append(f"{rel}:{node.lineno} indirect name {node.value!r}")
        if isinstance(node, ast.Call):
            f = node.func
            name = ast.unparse(f)
            root = name.split(".")[0]
            origin = aliases.get(root, "")
            full = origin + name[len(root):] if origin else name
            if full.split(".")[-1] in ("IB", "Client") and full.startswith("ib_insync"):
                out.append(f"{rel}:{node.lineno} constructs {full}")
            if name in ("__import__", "importlib.import_module", "import_module", "getattr", "vars") and node.args:
                a0 = node.args[0]
                if isinstance(a0, ast.Constant) and isinstance(a0.value, str) and (
                        a0.value.split(".")[0] in {m.split(".")[0] for m in HTTP_MODULES | IB_MODULES}):
                    out.append(f"{rel}:{node.lineno} dynamic import of {a0.value}")
            literal_get = (f.attr in ("stream", "request") if isinstance(f, ast.Attribute) else False) and node.args \
                and isinstance(node.args[0], ast.Constant) and node.args[0].value == "GET"
            if isinstance(f, ast.Attribute) and f.attr in HTTP_WRITE_ATTRS and uses_http and (rel, f.attr) not in REVIEWED_NON_READ \
                    and not literal_get and rel not in ("broker/write_guard.py",):
                out.append(f"{rel}:{node.lineno} HTTP write-capable call .{f.attr}")
            if full.endswith(("AsyncClient", "Client", "Session", "ClientSession")) and full.split(".")[0] in {m.split(".")[0] for m in HTTP_MODULES} \
                    and rel == "broker/alpaca_client.py":
                out.append(f"{rel}:{node.lineno} raw HTTP client in a broker module")
    if uses_ib and rel not in IB_ALLOWED:
        out.append(f"{rel} imports ib_insync outside the reviewed modules")
    if uses_http and rel not in REVIEWED_HTTP and rel != "broker/write_guard.py":
        out.append(f"{rel} imports an HTTP library but is not a reviewed HTTP user")
    return out


def _py_files():
    files = [p for p in APP.rglob("*.py") if "__pycache__" not in p.parts]
    assert len(files) > 100, "the scan must actually read the application"
    return files


def test_the_application_has_no_unreviewed_path_to_a_broker_write():
    offenders = []
    for path in _py_files():
        rel = str(path.relative_to(APP))
        if rel == "broker/write_guard.py":
            continue
        offenders += scan_source(path.read_text(), rel)
    assert offenders == [], offenders


def test_every_reviewed_http_user_still_exists_and_still_imports_http():
    seen = set()
    for path in _py_files():
        rel = str(path.relative_to(APP))
        src = path.read_text()
        if rel in REVIEWED_HTTP and any(f"import {m}" in src or f"from {m}" in src for m in ("httpx", "requests")):
            seen.add(rel)
    assert seen == set(REVIEWED_HTTP), set(REVIEWED_HTTP) ^ seen


@pytest.mark.parametrize("name,src", [
    ("direct attribute", "def f(ib, o):\n    ib.cancelOrder(o)\n"),
    ("getattr string", "def f(ib):\n    return getattr(ib, 'reqGlobalCancel')()\n"),
    ("string table", "NAMES = ['placeOrder']\n"),
    ("client-level raw send", "def f(ib):\n    ib.client.sendMsg('58\\0')\n"),
    ("aliased IB constructor", "from ib_insync import IB as Thing\nx = Thing()\n"),
    ("module alias constructor", "import ib_insync as brk\nx = brk.IB()\n"),
    ("aliased Client constructor", "from ib_insync.client import Client as C\nx = C(None)\n"),
    ("dynamic ib import", "import importlib\nm = importlib.import_module('ib_insync')\n"),
    ("dunder import", "m = __import__('httpx')\n"),
    ("aliased httpx post", "import httpx as h\nasync def f():\n    async with h.AsyncClient() as c:\n        await c.post('https://x')\n"),
    ("from-import alias", "from httpx import AsyncClient as A\nasync def f():\n    await A().put('https://x')\n"),
    ("requests", "import requests\nrequests.delete('https://x')\n"),
    ("aiohttp session", "import aiohttp\nasync def f(s):\n    await s.request('POST', 'https://x')\n"),
    ("new module importing http", "import httpx\n"),
])
def test_the_scanner_catches_deliberate_bypasses(name, src):
    assert scan_source(src, "services/new_thing.py"), name


def test_alpaca_builds_every_http_client_through_the_guard():
    text = (APP / "broker" / "alpaca_client.py").read_text()
    assert "httpx.AsyncClient(" not in text and text.count("guarded_async_client(") >= 4


def test_the_scanner_is_quiet_about_ordinary_code():
    assert scan_source("import json\n\ndef f(x):\n    return json.dumps(x)\n", "services/ok.py") == []


def test_ibkr_client_builds_its_ib_through_the_guard():
    text = (APP / "broker" / "ibkr_client.py").read_text()
    assert "self.ib = make_guarded_ib()" in text and "self.ib = IB()" not in text


def test_the_default_with_the_environment_unset_is_off_and_refuses_in_a_clean_process():
    """The suite's blanket default (conftest) must not hide a deployment-default-off regression: prove it in a process that
    never imported conftest and has the variable removed."""
    import subprocess, sys
    code = ("import os, asyncio\nos.environ.pop('BROKER_WRITES_ENABLED', None)\n"
            "from app.broker import write_guard as wg\n"
            "from app.broker.ibkr_client import IBKRClient\n"
            "from app.broker.alpaca_client import AlpacaClient\n"
            "assert wg.writes_enabled() is False\n"
            "c = IBKRClient()\n"
            "bad = []\n"
            "for coro in (c.cancel_all_open_orders(), c.cancel_open_orders('A'), c.cancel_orders_by_id([1]), "
            "c.place_equity_order('A', 1, 'BUY'), AlpacaClient.cancel_all_open_orders(object.__new__(AlpacaClient))):\n"
            "    try:\n        asyncio.run(coro)\n        bad.append('not refused')\n"
            "    except wg.BrokerWritesDisabledError:\n        pass\n"
            "print('OK' if not bad else bad)\n")
    out = subprocess.run([sys.executable, "-c", code], cwd=REPO / "backend", capture_output=True, text=True, timeout=180, env=_clean_env())
    assert out.stdout.strip().endswith("OK"), (out.stdout[-300:], out.stderr[-800:])


# ── T5: startup, marker, compose pins ──────────────────────────────────────

def test_startup_is_fine_with_no_marker_dir_configured(monkeypatch):
    monkeypatch.delenv(wg.ENV_MARKER_DIR, raising=False)
    wg.check_startup()


def test_a_configured_but_missing_or_unreadable_marker_dir_fails_startup(monkeypatch, tmp_path):
    monkeypatch.setenv(wg.ENV_MARKER_DIR, str(tmp_path / "does-not-exist"))
    with pytest.raises(wg.WriteGuardStartupError):
        wg.check_startup()
    f = tmp_path / "afile"
    f.write_text("x")
    monkeypatch.setenv(wg.ENV_MARKER_DIR, str(f))
    with pytest.raises(wg.WriteGuardStartupError):
        wg.check_startup()


def test_the_marker_is_seen_and_vetoes_writes_but_never_enables_them(monkeypatch, tmp_path):
    monkeypatch.setenv(wg.ENV_MARKER_DIR, str(tmp_path))
    (tmp_path / wg.MARKER_NAME).write_text("")
    monkeypatch.setenv(wg.ENV_FLAG, "true")
    with pytest.raises(wg.WriteGuardStartupError):
        wg.check_startup()
    _off(monkeypatch, "false")
    wg.check_startup()                                  # marker present + writes off is the intended Contabo state
    (tmp_path / wg.MARKER_NAME).unlink()
    _off(monkeypatch, "false")
    wg.check_startup()
    assert wg.writes_enabled() is False                  # absence of the marker does not enable anything


def _compose(name):
    return yaml.safe_load((REPO / name).read_text())


def test_contabo_candidate_pins_writes_off_and_mounts_the_marker_directory_read_only():
    svc = _compose("docker-compose.coolify.prod.yml")["services"]["backend"]
    env = svc["environment"]
    assert env["BROKER_WRITES_ENABLED"] == "false"
    assert env["EXECUTION_ENABLED"] == "false"
    mount = env["BROKER_WRITES_HOST_MARKER_DIR"]
    binds = [v for v in svc["volumes"] if isinstance(v, dict) and v.get("source") == "/etc/olbos"]
    assert len(binds) == 1
    b = binds[0]
    assert b["type"] == "bind" and b["target"] == mount and b["read_only"] is True
    assert b["bind"]["create_host_path"] is False        # a missing host directory must fail the start, not be created


def test_the_disposable_rehearsal_neither_mounts_the_host_nor_enables_writes():
    import importlib.util
    spec = importlib.util.spec_from_file_location("render_rehearsal", REPO / "deploy" / "contabo" / "render_rehearsal.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    out = mod.render((REPO / "docker-compose.coolify.prod.yml").read_bytes())
    svc = yaml.safe_load(out)["services"]["backend"]
    assert "host-olbos" not in out and "MARKER_DIR" not in out          # comments may mention the host; config must not
    assert not [v for v in svc["volumes"] if isinstance(v, dict) and v.get("source") == "/etc/olbos"]
    assert svc["environment"]["BROKER_WRITES_ENABLED"] == "false"


def test_hetzner_carries_an_explicit_reviewed_value_so_r1_cannot_silently_stop_it_trading():
    env = _compose("docker-compose.hetzner.yml")["services"]["backend"]["environment"]
    assert env["BROKER_WRITES_ENABLED"] == "true"
    assert "BROKER_WRITES_HOST_MARKER_DIR" not in env


def test_no_other_compose_file_enables_broker_writes():
    for path in REPO.glob("docker-compose*.yml"):
        if path.name in ("docker-compose.hetzner.yml",):
            continue
        text = path.read_text()
        assert 'BROKER_WRITES_ENABLED: "true"' not in text, path.name


def test_health_detail_reports_the_state_without_environment_values():
    text = (APP / "main.py").read_text()
    assert '"broker_writes"' in text and "write_guard" in text
    assert wg.status().keys() == {"broker_writes_enabled", "broker_writes_refused", "scheduled_jobs_skipped"}


def test_startup_runs_the_guard_check_before_the_broker_connects():
    text = (APP / "main.py").read_text()
    assert text.index("_check_broker_write_guard()") < text.index("# 1. Initialize broker and connect")


def test_the_suite_default_is_documented_and_the_application_default_is_off(monkeypatch):
    conftest = (REPO / "backend" / "tests" / "conftest.py").read_text()
    assert 'os.environ.setdefault("BROKER_WRITES_ENABLED", "true")' in conftest
    monkeypatch.delenv(wg.ENV_FLAG, raising=False)
    assert wg.writes_enabled() is False


# ── T5 (continued): inspection errors fail closed; a real read-only bind mount ─

def test_a_dangling_marker_symlink_counts_as_present_and_vetoes(monkeypatch, tmp_path):
    import os
    (tmp_path / "d").mkdir()
    os.symlink(tmp_path / "nowhere", tmp_path / "d" / wg.MARKER_NAME)        # exists() would say False; lstat says present
    monkeypatch.setenv(wg.ENV_MARKER_DIR, str(tmp_path / "d"))
    monkeypatch.setenv(wg.ENV_FLAG, "true")
    with pytest.raises(wg.WriteGuardStartupError):
        wg.check_startup()


@pytest.mark.parametrize("exc", [PermissionError, OSError, TimeoutError])
def test_an_inspection_error_is_a_startup_failure_never_absent(monkeypatch, tmp_path, exc):
    monkeypatch.setenv(wg.ENV_MARKER_DIR, str(tmp_path))
    _off(monkeypatch, "false")
    real = wg.os.lstat

    def boom(path, *a, **k):
        if str(path).endswith(wg.MARKER_NAME):
            raise exc("denied")
        return real(path, *a, **k)
    monkeypatch.setattr(wg.os, "lstat", boom)
    with pytest.raises(wg.WriteGuardStartupError):
        wg.check_startup()


def test_a_missing_marker_is_absent_only_when_the_directory_itself_is_inspectable(monkeypatch, tmp_path):
    monkeypatch.setenv(wg.ENV_MARKER_DIR, str(tmp_path))
    _off(monkeypatch, "false")
    assert wg._marker_state(str(tmp_path)) == "absent"
    with pytest.raises(wg.WriteGuardStartupError):
        wg._marker_state(str(tmp_path / "missing"))


def test_the_check_inspects_only_the_one_named_marker_and_never_lists_the_directory():
    tree = ast.parse((APP / "broker" / "write_guard.py").read_text())
    called = {ast.unparse(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
    assert not (called & {"os.listdir", "os.scandir", "os.walk", "glob.glob", "pathlib.Path.iterdir", "Path.iterdir"})


def _root_prefix():
    import os, shutil
    if os.geteuid() == 0:
        return []
    return ["sudo", "-n"] if shutil.which("sudo") else None


def test_a_real_read_only_bind_mount_shows_present_absent_and_failure(tmp_path):
    """Isolated mount namespace, throwaway directories, no Docker and no production path: bind a temp directory read-only at
    a target and run the real startup check against it from a fresh process."""
    import os, shutil, subprocess, sys
    prefix = _root_prefix()
    if (prefix is None or not shutil.which("unshare")):
        assert not os.environ.get("CI"), "CI must be able to run the isolated mount test"
        pytest.skip("this machine cannot create a mount namespace (not CI)")
    host, target = tmp_path / "host", tmp_path / "target"
    host.mkdir(); target.mkdir()
    probe = (
        "import os, sys\n"
        "os.environ['BROKER_WRITES_ENABLED'] = sys.argv[2]\n"
        "os.environ['BROKER_WRITES_HOST_MARKER_DIR'] = sys.argv[1]\n"
        "from app.broker import write_guard as wg\n"
        "try:\n    wg.check_startup(); print('STARTED')\nexcept wg.WriteGuardStartupError as e:\n    print('REFUSED')\n"
        "try:\n    open(os.path.join(sys.argv[1], 'x'), 'w'); print('WRITABLE')\nexcept OSError:\n    print('READONLY')\n")
    script = (
        "set -e\n"
        f"mount --bind {host} {target}\nmount -o remount,bind,ro {target}\n"
        f"cd {REPO / 'backend'}\n"
        f"{sys.executable} -c \"$PROBE\" {target} false\n"                   # marker absent, writes off  -> STARTED
        f"touch {host}/{wg.MARKER_NAME}\n"
        f"{sys.executable} -c \"$PROBE\" {target} false\n"                   # marker visible, writes off -> STARTED
        f"{sys.executable} -c \"$PROBE\" {target} true\n"                    # marker visible, writes on  -> REFUSED
        f"{sys.executable} -c \"$PROBE\" {tmp_path}/does-not-exist false\n"  # failed mount               -> REFUSED
    )
    env = _clean_env(PROBE=probe)
    res = subprocess.run(prefix + ["unshare", "--mount", "--propagation", "private", "env", f"PROBE={probe}", "sh", "-c", script],
                         capture_output=True, text=True, timeout=240, env=env)
    lines = [ln for ln in res.stdout.splitlines() if ln in ("STARTED", "REFUSED", "READONLY", "WRITABLE")]
    assert res.returncode == 0, (res.stdout[-400:], res.stderr[-600:])
    assert [l for l in lines if l in ("STARTED", "REFUSED")] == ["STARTED", "STARTED", "REFUSED", "REFUSED"], lines
    assert "WRITABLE" not in lines and lines.count("READONLY") == 4, lines          # the mount really is read-only


# ── pinned protocol coverage (ib_insync 0.9.86): every Client request method is classified ──────────────────

def _client_send_methods():
    import inspect
    import ib_insync.client as c
    cls = next(n for n in ast.parse(inspect.getsource(c)).body if isinstance(n, ast.ClassDef) and n.name == "Client")
    out = {}
    for f in cls.body:
        if not isinstance(f, ast.FunctionDef):
            continue
        ids = set()
        for n in ast.walk(f):
            if isinstance(n, ast.Call) and ast.unparse(n.func) == "self.send" and n.args:
                a = n.args[0]
                if isinstance(a, ast.Constant) and isinstance(a.value, int):
                    ids.add(a.value)
                elif isinstance(a, ast.Starred):
                    for m in ast.walk(f):
                        if isinstance(m, ast.Assign) and any(getattr(t, "id", "") == "fields" for t in m.targets) \
                                and isinstance(m.value, ast.List) and m.value.elts and isinstance(m.value.elts[0], ast.Constant):
                            ids.add(m.value.elts[0].value)
        if ids:
            out[f.name] = ids
    return out


MUTATING_CLIENT_METHODS = {"placeOrder": 3, "cancelOrder": 4, "reqAutoOpenOrders": 15, "replaceFA": 19, "exerciseOptions": 21,
                           "reqGlobalCancel": 58}
# Reviewed READ methods (market data, reference data, account/position/order READS, subscription cancels, handshake): the
# only messages allowed to reach the Gateway while writes are off. See the allowlist comment in write_guard.py.
ALLOWED_READ_METHODS = set(['calculateImpliedVolatility', 'calculateOptionPrice', 'cancelAccountSummary', 'cancelAccountUpdatesMulti', 'cancelCalculateImpliedVolatility', 'cancelCalculateOptionPrice', 'cancelFundamentalData', 'cancelHeadTimeStamp', 'cancelHistogramData', 'cancelHistoricalData', 'cancelMktData', 'cancelMktDepth', 'cancelPnL', 'cancelPnLSingle', 'cancelPositions', 'cancelPositionsMulti', 'cancelRealTimeBars', 'cancelScannerSubscription', 'cancelTickByTickData', 'reqAccountSummary', 'reqAccountUpdates', 'reqAccountUpdatesMulti', 'reqAllOpenOrders', 'reqCompletedOrders', 'reqContractDetails', 'reqCurrentTime', 'reqExecutions', 'reqFamilyCodes', 'reqFundamentalData', 'reqHeadTimeStamp', 'reqHistogramData', 'reqHistoricalData', 'reqHistoricalNews', 'reqHistoricalTicks', 'reqIds', 'reqManagedAccts', 'reqMarketDataType', 'reqMarketRule', 'reqMatchingSymbols', 'reqMktData', 'reqMktDepth', 'reqMktDepthExchanges', 'reqNewsArticle', 'reqNewsProviders', 'reqOpenOrders', 'reqPnL', 'reqPnLSingle', 'reqPositions', 'reqPositionsMulti', 'reqRealTimeBars', 'reqScannerParameters', 'reqScannerSubscription', 'reqSecDefOptParams', 'reqSmartComponents', 'reqSoftDollarTiers', 'reqTickByTickData', 'startApi'])
# Not mutating, but NOT allowlisted: configuration, authentication, UI state, or unused by this application. Refused while
# writes are off; adding one is a reviewed change. A new or renamed Client method after an ib_insync upgrade belongs to none
# of the three sets and fails the test below until a reviewer classifies it.
REFUSED_NOT_ALLOWLISTED_METHODS = set(['cancelNewsBulletins', 'cancelWshEventData', 'cancelWshMetaData', 'queryDisplayGroups', 'reqNewsBulletins', 'reqUserInfo', 'reqWshEventData', 'reqWshMetaData', 'requestFA', 'setServerLogLevel', 'subscribeToGroupEvents', 'unsubscribeFromGroupEvents', 'updateDisplayGroup', 'verifyAndAuthMessage', 'verifyAndAuthRequest', 'verifyMessage', 'verifyRequest'])


def test_every_client_request_method_is_classified_once_for_the_pinned_ib_insync():
    import importlib.metadata as md
    assert md.version("ib_insync") == "0.9.86", "ib_insync changed: re-review every Client request method before activation"
    table = _client_send_methods()
    mutating = set(MUTATING_CLIENT_METHODS)
    assert {n: ids for n, ids in table.items() if n in mutating} == {n: {i} for n, i in MUTATING_CLIENT_METHODS.items()}
    assert wg._IB_MUTATING_MSG_IDS == frozenset(MUTATING_CLIENT_METHODS.values())
    assert mutating.isdisjoint(ALLOWED_READ_METHODS) and mutating.isdisjoint(REFUSED_NOT_ALLOWLISTED_METHODS)
    assert ALLOWED_READ_METHODS.isdisjoint(REFUSED_NOT_ALLOWLISTED_METHODS)
    assert set(table) == mutating | ALLOWED_READ_METHODS | REFUSED_NOT_ALLOWLISTED_METHODS, \
        sorted(set(table) ^ (mutating | ALLOWED_READ_METHODS | REFUSED_NOT_ALLOWLISTED_METHODS))
    allowed_ids = {i for n in ALLOWED_READ_METHODS for i in table[n]}
    assert allowed_ids == set(wg._IB_READ_MSG_IDS)
    refused_ids = {i for n in REFUSED_NOT_ALLOWLISTED_METHODS for i in table[n]}
    assert refused_ids.isdisjoint(wg._IB_READ_MSG_IDS) and wg._IB_MUTATING_MSG_IDS.isdisjoint(wg._IB_READ_MSG_IDS)
    # no allowlisted method name looks like a write (order/cancel of ORDERS), and the approved names are all reads or
    # cancellations of data subscriptions
    for name in ALLOWED_READ_METHODS:
        assert not any(w in name for w in ("placeOrder", "cancelOrder", "GlobalCancel", "exercise", "replace", "modify")), name


@pytest.mark.parametrize("msg_id", sorted(wg._IB_READ_MSG_IDS))
def test_every_allowlisted_message_reaches_the_wire_when_writes_are_off(monkeypatch, msg_id):
    from ib_insync import IB
    _off(monkeypatch)
    ib = IB()
    wire = _wired(ib)
    ib.client.sendMsg(f"{msg_id}\0x\0")
    assert _sent_ids(wire) == [msg_id] and wg.refused_count() == 0


def test_every_other_numeric_id_is_refused_when_writes_are_off(monkeypatch):
    from ib_insync import IB
    _off(monkeypatch)
    ib = IB()
    wire = _wired(ib)
    others = [i for i in list(range(-5, 400)) + [10**6, 2**31] if i not in wg._IB_READ_MSG_IDS]
    for msg_id in others:
        with pytest.raises(BrokerWritesDisabledError):
            ib.client.sendMsg(f"{msg_id}\0x\0")
    assert wire.sent == [] and wg.refused_count() == len(others)


@pytest.mark.parametrize("msg", ["", "abc", "3x", " 71", "71 ", "\0", "1.5\0", "٣\0", "99999999999999999999\0", "-1\0", "+71\0", "071\0", "0\0"])
def test_unparsable_or_oddly_formed_messages_do_not_slip_through_the_allowlist(monkeypatch, msg):
    # Only an empty queue-flush and exactly-formed allowlisted ids pass; Python's int() accepts " 71", "+71" and unicode
    # digits, so those are checked explicitly rather than assumed.
    _off(monkeypatch)
    ok = wg._ib_message_is_allowlisted_read(msg)
    if msg == "":
        assert ok is True
    else:
        head = msg.split("\0", 1)[0]
        assert ok is False, msg


def test_with_writes_on_every_message_passes_exactly_as_before_including_unknown_ids(monkeypatch):
    from ib_insync import IB
    ib = IB()
    wire = _wired(ib)
    ids = [3, 4, 15, 19, 21, 58, 71, 5, 999, 123456]
    for i in ids:
        ib.client.sendMsg(f"{i}\0x\0")
    assert _sent_ids(wire) == ids and wg.refused_count() == 0


def test_a_connect_with_client_id_zero_cannot_succeed_while_writes_are_off(monkeypatch):
    """ib_insync's connect() sends reqAutoOpenOrders (id 15) when clientId == 0; the allowlist refuses it, so clientId 0 is
    unusable on a writes-off deployment. The application's default is 1."""
    from ib_insync import IB
    _off(monkeypatch)
    ib = IB()
    wire = _wired(ib)
    with pytest.raises(BrokerWritesDisabledError):
        ib.reqAutoOpenOrders(True)
    assert wire.sent == []
    from app.core.config import settings
    assert settings.ibkr_client_id != 0


def test_a_missing_wire_guard_is_a_startup_failure_when_ib_insync_is_present(monkeypatch):
    monkeypatch.setattr(wg, "_wire_guard_installed", False)
    monkeypatch.delenv(wg.ENV_MARKER_DIR, raising=False)
    with pytest.raises(wg.WriteGuardStartupError):
        wg.check_startup()


# ── oversized / hostile message heads never raise a parser error ─────────────

@pytest.mark.parametrize("digits", [4299, 4300, 4301, 5000, 100_000])
def test_an_oversized_numeric_head_is_a_typed_refusal_with_writes_off_and_untouched_with_writes_on(monkeypatch, digits):
    from ib_insync import IB
    msg = "9" * digits + "\0x\0"
    _off(monkeypatch)
    ib = IB()
    wire = _wired(ib)
    with pytest.raises(BrokerWritesDisabledError):          # never a ValueError from int()
        ib.client.sendMsg(msg)
    assert wire.sent == [] and wg.refused_count() == 1
    monkeypatch.setenv(wg.ENV_FLAG, "true")
    ib.client.sendMsg(msg)                                   # writes on: handed to the original transport, no parser involved
    assert len(wire.sent) == 1


def test_the_allowlist_check_is_pure_string_membership_and_cannot_raise():
    import sys
    old = sys.get_int_max_str_digits() if hasattr(sys, "get_int_max_str_digits") else None
    try:
        if old is not None:
            sys.set_int_max_str_digits(640)                  # the strictest setting Python permits
        for head in ["9" * 100_000, "٣" * 50, "-" * 10, "1" * 700, "\u2460", "71\u0000".strip("\u0000")]:
            assert isinstance(wg._ib_message_is_allowlisted_read(head + "\0x"), bool)
    finally:
        if old is not None:
            sys.set_int_max_str_digits(old)
    assert wg._ib_message_is_allowlisted_read("71\0") is True and wg._ib_message_is_allowlisted_read("") is True
    assert "int(" not in ast.unparse(next(n for n in ast.walk(ast.parse((APP / "broker" / "write_guard.py").read_text()))
                                          if isinstance(n, ast.FunctionDef) and n.name == "_ib_message_is_allowlisted_read"))


def test_with_writes_on_the_guard_does_not_parse_the_message_at_all(monkeypatch):
    calls = []
    monkeypatch.setattr(wg, "_ib_message_is_allowlisted_read", lambda m: calls.append(m) or True)
    from ib_insync import IB
    ib = IB()
    _wired(ib)
    ib.client.sendMsg("3\0x\0")
    assert calls == []                                       # short-circuited by writes_enabled()
