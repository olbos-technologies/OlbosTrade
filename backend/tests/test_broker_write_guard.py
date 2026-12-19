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
    assert wg.status() == {"broker_writes_enabled": False, "broker_writes_refused": 1}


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


def _client(ib, monkeypatch=None):
    from app.broker.ibkr_client import IBKRClient
    c = IBKRClient.__new__(IBKRClient)
    c.ib, c._connected = ib, True
    return c


@pytest.mark.parametrize("method,args", [
    ("cancel_all_open_orders", ()), ("cancel_open_orders", ("AAA",)), ("cancel_orders_by_id", ([1, 2],)),
])
def test_ibkr_client_cancels_record_nothing_and_never_report_success_when_off(monkeypatch, method, args):
    _off(monkeypatch)
    ib = RecordingIB([_trade(1), _trade(2)])
    result = asyncio.run(getattr(_client(ib), method)(*args))
    assert ib.writes == []
    assert wg.refused_count() >= 1
    if method == "cancel_all_open_orders":
        assert result.cancelled == 0 and len(result.unresolved) == 2
    elif method == "cancel_open_orders":
        assert result == 0
    else:
        assert all(r["result"] == "error" for r in result)


@pytest.mark.parametrize("execution_enabled", [True, False])
def test_with_writes_on_cancels_behave_exactly_as_before_under_both_execution_settings(monkeypatch, execution_enabled):
    from app.core.config import settings
    monkeypatch.setattr(settings, "execution_enabled", execution_enabled)
    monkeypatch.setattr(asyncio, "sleep", lambda *_: _noop())
    ib = RecordingIB([_trade(1), _trade(2)])
    sweep = asyncio.run(_client(ib).cancel_all_open_orders())
    assert sweep.cancelled == 2 and not sweep.unresolved
    assert [w[0] for w in ib.writes] == ["cancelOrder", "cancelOrder"]


async def _noop():
    return None


# ── T1: the HTTP transport (Alpaca) ────────────────────────────────────────

import httpx


class RecordingTransport(httpx.AsyncBaseTransport):
    def __init__(self):
        self.requests = []

    async def handle_async_request(self, request):
        self.requests.append((request.method, str(request.url)))
        return httpx.Response(200, json={"id": "x"})


def _patch_httpx(monkeypatch, transport):
    real = httpx.AsyncClient
    monkeypatch.setattr("app.broker.alpaca_client.httpx.AsyncClient", lambda **kw: real(transport=transport, **kw))


def _alpaca():
    from app.broker.alpaca_client import AlpacaClient
    c = AlpacaClient.__new__(AlpacaClient)
    c._headers, c._trading_base = {}, "https://paper-api.alpaca.markets"
    return c


def test_alpaca_http_writes_are_refused_and_record_no_request_when_off(monkeypatch):
    _off(monkeypatch)
    t = RecordingTransport()
    _patch_httpx(monkeypatch, t)
    c = _alpaca()
    with pytest.raises(BrokerWritesDisabledError):
        asyncio.run(c._post(c._trading_base, "/v2/orders", {}))
    with pytest.raises(BrokerWritesDisabledError):
        asyncio.run(c._delete(c._trading_base, "/v2/orders/1"))
    assert t.requests == []


def test_alpaca_reads_are_never_blocked_and_writes_pass_when_on(monkeypatch):
    t = RecordingTransport()
    _patch_httpx(monkeypatch, t)
    c = _alpaca()
    _off(monkeypatch)
    assert asyncio.run(c._get(c._trading_base, "/v2/account")) == {"id": "x"}
    monkeypatch.setenv(wg.ENV_FLAG, "true")
    asyncio.run(c._post(c._trading_base, "/v2/orders", {}))
    asyncio.run(c._delete(c._trading_base, "/v2/orders/1"))
    assert [m for m, _ in t.requests] == ["GET", "POST", "DELETE"]


@pytest.mark.parametrize("method,blocked", [("GET", False), ("HEAD", False), ("get", False), ("POST", True), ("DELETE", True),
                                            ("PUT", True), ("PATCH", True), ("post", True)])
def test_http_write_allowed_by_verb(monkeypatch, method, blocked):
    _off(monkeypatch)
    if blocked:
        with pytest.raises(BrokerWritesDisabledError):
            wg.http_write_allowed(method, "https://x")
    else:
        wg.http_write_allowed(method, "https://x")


# ── T2: completeness scan ──────────────────────────────────────────────────

def _py_files():
    files = [p for p in APP.rglob("*.py") if "__pycache__" not in p.parts]
    assert len(files) > 100, "the scan must actually read the application"
    return files


def test_no_raw_broker_write_exists_outside_the_choke_point():
    offenders = []
    for path in _py_files():
        if path.name == "write_guard.py":
            continue
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in WRITE_METHODS:
                offenders.append(f"{path.relative_to(APP)}:{node.lineno} .{node.attr}")
    assert offenders == [], offenders


def test_ib_objects_and_broker_http_writes_are_built_only_where_reviewed():
    ib_constructors, http_writes = [], []
    for path in _py_files():
        rel = str(path.relative_to(APP))
        source = path.read_text()
        uses_http = "import httpx" in source or "import requests" in source or "import aiohttp" in source
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                f = ast.unparse(node.func)
                if f in ("IB", "ib_insync.IB"):
                    ib_constructors.append(rel)
                if uses_http and rel.startswith("broker/") and rel != "broker/write_guard.py" and isinstance(node.func, ast.Attribute) \
                        and node.func.attr in ("post", "put", "patch", "delete", "request", "send"):
                    http_writes.append(f"{rel}:{node.lineno} .{node.func.attr}")
    assert ib_constructors == [], "build IB only through make_guarded_ib"
    # Alpaca's _post/_delete are the reviewed transports; each begins with http_write_allowed (asserted next).
    assert sorted(w.split(":")[0] for w in http_writes) == ["broker/alpaca_client.py", "broker/alpaca_client.py"], http_writes


def test_every_alpaca_transport_checks_the_guard_before_it_sends():
    tree = ast.parse((APP / "broker" / "alpaca_client.py").read_text())
    seen = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef) and node.name in ("_post", "_delete"):
            first = ast.unparse(node.body[0])
            seen[node.name] = first
    assert set(seen) == {"_post", "_delete"}
    assert all(v.startswith("http_write_allowed(") for v in seen.values()), seen


def test_ibkr_client_builds_its_ib_through_the_guard():
    text = (APP / "broker" / "ibkr_client.py").read_text()
    assert "self.ib = make_guarded_ib()" in text and "self.ib = IB()" not in text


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
    assert wg.status().keys() == {"broker_writes_enabled", "broker_writes_refused"}


def test_startup_runs_the_guard_check_before_the_broker_connects():
    text = (APP / "main.py").read_text()
    assert text.index("_check_broker_write_guard()") < text.index("# 1. Initialize broker and connect")


def test_the_suite_default_is_documented_and_the_application_default_is_off(monkeypatch):
    conftest = (REPO / "backend" / "tests" / "conftest.py").read_text()
    assert 'os.environ.setdefault("BROKER_WRITES_ENABLED", "true")' in conftest
    monkeypatch.delenv(wg.ENV_FLAG, raising=False)
    assert wg.writes_enabled() is False
