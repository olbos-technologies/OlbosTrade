"""R1 part 2 — scheduler gating, API route safeguards and kill-switch behaviour when broker writes are OFF.

Runtime tests against recording fakes. The invariant everywhere: with BROKER_WRITES_ENABLED off, ZERO broker mutations are
sent and nothing reports a success it did not have; with it on, behaviour is exactly what it was before.

T3 scheduler ticks hold an orphaned order and a position without a stop and record every broker write.
T4 every human route that can write is exercised over HTTP (dependency order included) and by an AST completeness check.
T7 replaces the freeze-safety characterisation pins that described the gap (see test_migration_freeze_safety.py).
"""
from __future__ import annotations

import ast
import asyncio
import pathlib
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.main as m
from app.broker import write_guard as wg
from app.services.kill_switch import KillSwitch
from app.services.trade_recorder import trade_recorder

from conftest import single_operator_work

APP = pathlib.Path(__file__).resolve().parents[1] / "app"
UNAVAILABLE = "cancel_and_flatten_unavailable_writes_disabled"


@pytest.fixture(autouse=True)
def _state(monkeypatch):
    monkeypatch.setenv(wg.ENV_FLAG, "true")
    wg.reset_refused_count_for_tests()
    wg.reset_skipped_for_tests()
    yield


def _off(monkeypatch, value="false"):
    monkeypatch.setenv(wg.ENV_FLAG, value)


class RecordingBroker:
    """Holds an orphaned order and a position with no stop, and records EVERY mutating call and every read."""
    def __init__(self):
        self.writes, self.reads = [], []

    def _w(self, name, *a):
        self.writes.append((name,) + a)

    async def place_order(self, *a, **k):
        self._w("place_order")

    async def place_equity_order(self, *a, **k):
        self._w("place_equity_order")

    async def cancel_all_open_orders(self, *a, **k):
        self._w("cancel_all_open_orders")
        return MagicMock(cancelled=1, requested=1, unresolved={}, enumeration_error=None)

    async def cancel_open_orders(self, symbol):
        self._w("cancel_open_orders", symbol)
        return 1

    async def cancel_orders_by_id(self, ids):
        self._w("cancel_orders_by_id", ids)
        return [{"order_id": i, "result": "cancel_sent"} for i in ids]

    async def get_open_orders(self, refresh=False):
        self.reads.append("get_open_orders")
        return {"source": "refreshed", "orders": [{"order_id": 9, "symbol": "ORPH", "order_type": "STP", "status": "Submitted"}]}

    async def get_positions(self):
        self.reads.append("get_positions")
        return [MagicMock(symbol="NOSTOP", underlying="NOSTOP", quantity=10, strike=0)]


# ── T3: the scheduler ───────────────────────────────────────────────────────

def test_the_orphan_sweep_does_nothing_across_several_ticks_when_off(monkeypatch):
    _off(monkeypatch)
    broker = RecordingBroker()
    with patch("app.broker.broker_factory.get_broker", return_value=broker):
        for _ in range(5):
            asyncio.run(m._sweep_orphaned_orders())
    assert broker.writes == [] and broker.reads == []
    assert wg.status()["scheduled_jobs_skipped"] == 5


def test_the_orphan_sweep_still_runs_when_on(monkeypatch):
    called = AsyncMock(return_value={"nothing_to_do": True})
    with patch("app.broker.broker_factory.get_broker", return_value=RecordingBroker()), \
         patch("app.services.orphan_order_sweep.sweep_orphaned_orders", called):
        asyncio.run(m._sweep_orphaned_orders())
    called.assert_awaited_once()
    assert wg.status()["scheduled_jobs_skipped"] == 0


def test_the_sweep_service_refuses_a_live_run_but_still_allows_a_read_only_dry_run(monkeypatch):
    from app.services.orphan_order_sweep import sweep_orphaned_orders
    _off(monkeypatch)
    broker = RecordingBroker()
    live = asyncio.run(sweep_orphaned_orders(broker, dry_run=False))
    assert live["status"] == "skipped" and "disabled" in live["reason"]
    assert broker.reads == [] and broker.writes == []
    asyncio.run(sweep_orphaned_orders(broker, dry_run=True))
    assert "get_open_orders" in broker.reads and broker.writes == []


def _open_trade(underlying):
    t = MagicMock()
    t.id, t.status, t.underlying = f"open-{underlying}", "open", underlying
    t.entry_date, t.spread_type = datetime.now(timezone.utc) - timedelta(days=1), "equity_long"
    return t


def _sequenced_session(*rows_by_call):
    session = AsyncMock()
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    results = []
    for rows in rows_by_call:
        r = MagicMock()
        r.scalars.return_value = MagicMock(all=lambda rows=rows: rows)
        results.append(r)
    session.execute = AsyncMock(side_effect=results)
    return session


@pytest.mark.parametrize("enabled", [False, True])
def test_the_reconciliation_closed_symbol_canceller_obeys_the_setting(monkeypatch, enabled):
    if not enabled:
        _off(monkeypatch)
    broker = MagicMock()
    broker.get_positions = AsyncMock(return_value=[])
    broker.cancel_open_orders = AsyncMock(return_value=2)
    del broker.ib
    trade = _open_trade("EXC")
    with patch("app.broker.broker_factory.get_broker", return_value=broker), \
         patch("app.core.database.AsyncSessionLocal", return_value=_sequenced_session([trade], [])), \
         patch.object(m, "_release_claims_on_broker_evidence", new=AsyncMock()), \
         patch.object(m, "_compute_exit_price", return_value=41.5), \
         patch.object(trade_recorder, "record_exit", new=AsyncMock()) as rec, \
         patch("app.services.unified_risk.emotion_guard._persist_to_db", new=AsyncMock()):
        asyncio.run(m._poll_fills_for_scope(single_operator_work()))
    rec.assert_awaited_once()                                   # the local booking of the close is unaffected
    if enabled:
        broker.cancel_open_orders.assert_awaited_once_with("EXC")
        assert wg.status()["scheduled_jobs_skipped"] == 0
    else:
        broker.cancel_open_orders.assert_not_called()
        assert wg.status()["scheduled_jobs_skipped"] == 1


def test_autopilot_entries_are_blocked_before_any_state_is_touched_when_off(monkeypatch):
    import app.api.routes.trade_desk as td
    _off(monkeypatch)
    boom = MagicMock(side_effect=AssertionError("database touched"))
    with patch("app.core.database.AsyncSessionLocal", boom):
        result = asyncio.run(td._execute_signal({"id": "s1", "ticker": "AAA", "asset_type": "equity"}, approved_by="autopilot"))
    assert result["result"] == "blocked" and result["reason"] == "broker_writes_disabled"
    boom.assert_not_called()


# ── kill switch ─────────────────────────────────────────────────────────────

def _engage(ks, reason="test"):
    with patch("app.services.kill_switch.AsyncSessionLocal") as db:
        sess = MagicMock(add=MagicMock(), commit=AsyncMock())
        db.return_value.__aenter__ = AsyncMock(return_value=sess)
        db.return_value.__aexit__ = AsyncMock(return_value=False)
        return asyncio.run(ks.engage(reason)), sess


def test_kill_switch_with_writes_off_halts_entries_persists_and_sends_nothing(monkeypatch):
    _off(monkeypatch)
    ks, broker, scheduler = KillSwitch(), RecordingBroker(), MagicMock()
    ks.configure(broker, scheduler)
    epoch = ks.entry_epoch
    result, sess = _engage(ks)
    assert ks.is_engaged is True and ks.entry_epoch == epoch + 1          # the local entry halt is set
    scheduler.pause.assert_called_once()
    assert broker.writes == [], "a broker mutation was sent"
    assert result["cancel_and_flatten"] == UNAVAILABLE and result["broker_writes_enabled"] is False
    assert result["orders_cancelled"] == 0 and result["positions_flattened"] == 0 and result["cancel_attempted"] is False
    assert result["db_persisted"] is True and sess.add.called           # persisted
    assert result["errors"] == []                                         # an expected state, not a failure


def test_kill_switch_with_writes_on_behaves_exactly_as_before(monkeypatch):
    ks, broker, scheduler = KillSwitch(), RecordingBroker(), MagicMock()
    ks.configure(broker, scheduler)
    result, _ = _engage(ks)
    assert ("cancel_all_open_orders",) in broker.writes
    assert result["cancel_and_flatten"] == "attempted" and result["broker_writes_enabled"] is True
    assert result["orders_cancelled"] == 1


def test_re_engaging_with_writes_off_reports_the_same_and_still_sends_nothing(monkeypatch):
    _off(monkeypatch)
    ks, broker = KillSwitch(), RecordingBroker()
    ks.configure(broker, MagicMock())
    _engage(ks)
    again, _ = _engage(ks)
    assert again["status"] == "already_engaged" and again["cancel_and_flatten"] == UNAVAILABLE
    assert broker.writes == []


def test_the_risk_routes_say_plainly_that_cancel_and_flatten_did_not_happen(monkeypatch):
    from app.api.routes import risk
    _off(monkeypatch)
    for route in (risk.engage_kill_switch_ui, risk.trigger_kill_switch):
        ks, broker = KillSwitch(), RecordingBroker()
        ks.configure(broker, MagicMock())
        with patch.object(risk, "kill_switch_service", ks), patch("app.services.kill_switch.AsyncSessionLocal") as db:
            db.return_value.__aenter__ = AsyncMock(return_value=MagicMock(add=MagicMock(), commit=AsyncMock()))
            db.return_value.__aexit__ = AsyncMock(return_value=False)
            body = asyncio.run(route())
        assert body["status"] == "engaged_entry_halt_only", route.__name__
        assert body["cancel_and_flatten"] == UNAVAILABLE
        assert "UNAVAILABLE" in body["message"] and "no order was cancelled" in body["message"]
        assert "flattened." not in body["message"].replace("no position was flattened.", "")
        assert broker.writes == []


def test_the_trade_desk_kill_switch_route_reports_it_too(monkeypatch):
    import app.api.routes.trade_desk as td
    _off(monkeypatch)
    ks, broker = KillSwitch(), RecordingBroker()
    ks.configure(broker, MagicMock())
    with patch.object(td, "kill_switch_service", ks), patch("app.services.kill_switch.AsyncSessionLocal") as db:
        db.return_value.__aenter__ = AsyncMock(return_value=MagicMock(add=MagicMock(), commit=AsyncMock()))
        db.return_value.__aexit__ = AsyncMock(return_value=False)
        body = asyncio.run(td.set_kill_switch(td.KillSwitchRequest(engaged=True)))
    assert body["cancel_and_flatten"] == UNAVAILABLE and body["broker_writes_enabled"] is False
    assert body["orders_cancelled"] == 0 and body["positions_flattened"] == 0
    assert broker.writes == []


# ── kill switch: unattempted cancellation must never read as "flat" ─────────

class BookBroker(RecordingBroker):
    def __init__(self, positions=(), book=None, book_error=None):
        super().__init__()
        self._positions, self._book, self._book_error = list(positions), book, book_error

    async def get_positions(self):
        return list(self._positions)

    async def get_open_orders(self, refresh=False):
        self.reads.append("get_open_orders")
        if self._book_error:
            raise self._book_error
        return self._book


def _reconciliation(monkeypatch, broker, enabled=False, twice=False):
    if not enabled:
        _off(monkeypatch)
    ks = KillSwitch()
    ks.configure(broker, MagicMock())
    result, _ = _engage(ks)
    if twice:
        result, _ = _engage(ks)
    return result["reconciliation"], result


RESTING = {"order_id": 9, "symbol": "ORPH", "status": "Submitted"}


@pytest.mark.parametrize("twice", [False, True], ids=["first engage", "re-engage"])
def test_no_positions_but_a_resting_order_is_not_flat(monkeypatch, twice):
    b = BookBroker(book={"source": "refreshed", "orders": [RESTING]})
    rec, result = _reconciliation(monkeypatch, b, twice=twice)
    assert rec["flat"] is False and rec["resting_orders"] == 1 and rec["orders_verified"] is True
    assert result["cancel_and_flatten"] == UNAVAILABLE and b.writes == []


@pytest.mark.parametrize("book,error", [
    (None, RuntimeError("read failed")),
    ({"source": "cache", "orders": []}, None),                        # a cache answer proves nothing
    ({"source": "cache_after_refresh_failed", "orders": []}, None),
    ({"source": "refreshed", "orders": "x"}, None),
    ({"source": "refreshed", "orders": [1]}, None),
    ("nonsense", None), ({}, None),
], ids=["read failed", "cache", "refresh failed", "orders not a list", "malformed row", "not a dict", "empty dict"])
@pytest.mark.parametrize("twice", [False, True], ids=["first engage", "re-engage"])
def test_an_unverifiable_book_leaves_flat_unknown_never_true(monkeypatch, book, error, twice):
    b = BookBroker(book=book, book_error=error)
    rec, _ = _reconciliation(monkeypatch, b, twice=twice)
    assert rec["flat"] is None and rec["orders_verified"] is False and rec["reason"] == "resting_orders_unverified"
    assert b.writes == []


@pytest.mark.parametrize("status", [["Submitted"], {"s": 1}, None, 7, ("Filled",)], ids=["list", "dict", "none", "number", "tuple"])
@pytest.mark.parametrize("twice", [False, True], ids=["first engage", "re-engage"])
def test_a_malformed_status_is_unverified_and_never_raises_or_reports_flat(monkeypatch, status, twice):
    b = BookBroker(book={"source": "refreshed", "orders": [{"order_id": 1, "status": status}]})
    rec, _ = _reconciliation(monkeypatch, b, twice=twice)
    assert rec["flat"] is None and rec["orders_verified"] is False and rec["reason"] == "resting_orders_unverified"
    assert b.writes == []


@pytest.mark.parametrize("twice", [False, True], ids=["first engage", "re-engage"])
def test_an_inactive_order_is_not_resolved(monkeypatch, twice):
    b = BookBroker(book={"source": "refreshed", "orders": [{"order_id": 1, "status": "Inactive"}]})
    rec, _ = _reconciliation(monkeypatch, b, twice=twice)
    assert rec["flat"] is False and rec["resting_orders"] == 1 and rec["orders_verified"] is True


def test_the_flat_result_is_labelled_as_a_snapshot_not_account_wide_clearance(monkeypatch):
    rec, _ = _reconciliation(monkeypatch, BookBroker(book={"source": "refreshed", "orders": []}))
    assert rec["flat"] is True and rec["authoritative"] is False
    assert "not_account_wide_clearance" in rec["scope"]
    monkeypatch.setenv(wg.ENV_FLAG, "true")                                   # the earlier call switched writes off
    rec_on, _ = _reconciliation(monkeypatch, BookBroker(book={"source": "refreshed", "orders": []}), enabled=True)
    assert "authoritative" not in rec_on and "scope" not in rec_on            # enabled behaviour untouched


def test_a_broker_with_no_order_book_read_is_unknown_not_flat(monkeypatch):
    class NoBook:
        writes: list = []

        async def get_positions(self):
            return []
    b = NoBook()
    rec, _ = _reconciliation(monkeypatch, b)
    assert rec["flat"] is None and rec["orders_verified"] is False


def test_a_confirmed_empty_book_and_no_positions_is_flat(monkeypatch):
    b = BookBroker(book={"source": "refreshed", "orders": []})
    rec, _ = _reconciliation(monkeypatch, b)
    assert rec["flat"] is True and rec["orders_verified"] is True and rec["resting_orders"] == 0
    b2 = BookBroker(book={"source": "refreshed", "orders": [{"status": "Cancelled"}, {"status": "Filled"}, {"status": "ApiCancelled"}]})
    assert _reconciliation(monkeypatch, b2)[0]["flat"] is True        # ib_insync's done states are not resting


def test_positions_still_make_it_not_flat_even_with_a_clean_book(monkeypatch):
    b = BookBroker(positions=[MagicMock(symbol="X", quantity=5)], book={"source": "refreshed", "orders": []})
    rec, _ = _reconciliation(monkeypatch, b)
    assert rec["flat"] is False and rec["residual_positions"][0]["symbol"] == "X"


def test_with_writes_on_the_reconciliation_does_not_read_the_order_book(monkeypatch):
    b = BookBroker(book={"source": "refreshed", "orders": [RESTING]})
    rec, _ = _reconciliation(monkeypatch, b, enabled=True)
    assert "get_open_orders" not in b.reads and "orders_verified" not in rec


def test_the_already_engaged_shortcut_routes_keep_the_explicit_warning(monkeypatch):
    from app.api.routes import risk
    _off(monkeypatch)
    ks = KillSwitch()
    ks.configure(RecordingBroker(), MagicMock())
    _engage(ks)
    with patch.object(risk, "kill_switch_service", ks):
        for route in (risk.engage_kill_switch_ui, risk.trigger_kill_switch):
            body = asyncio.run(route())
            assert body["status"] == "already_engaged"
            assert body["cancel_and_flatten"] == UNAVAILABLE and body["broker_writes_enabled"] is False
            assert "UNAVAILABLE" in body["message"] and "no order was cancelled" in body["message"]
    monkeypatch.setenv(wg.ENV_FLAG, "true")
    with patch.object(risk, "kill_switch_service", ks):
        assert "cancel_and_flatten" not in asyncio.run(risk.engage_kill_switch_ui())      # enabled path unchanged


def test_the_trade_desk_reengage_reports_already_engaged_with_the_warning(monkeypatch):
    import app.api.routes.trade_desk as td
    _off(monkeypatch)
    ks = KillSwitch()
    ks.configure(BookBroker(book={"source": "refreshed", "orders": [RESTING]}), MagicMock())
    _engage(ks)
    with patch.object(td, "kill_switch_service", ks), patch("app.services.kill_switch.AsyncSessionLocal"):
        body = asyncio.run(td.set_kill_switch(td.KillSwitchRequest(engaged=True)))
    assert body["already_engaged"] is True and body["cancel_and_flatten"] == UNAVAILABLE and body["broker_writes_enabled"] is False


# ── T4: every human route that can write ────────────────────────────────────

WRITE_ROUTES = [
    ("POST", "/api/trade-desk/approve/sig-1", {}),
    ("POST", "/api/trade-desk/rotation-review/rev-1/approve", {}),
    ("POST", "/api/trade-desk/manual-trade", {"ticker": "AAA", "side": "BUY", "quantity": 1}),
    ("POST", "/api/trade-desk/close-position", {"trade_id": "t1"}),
    ("POST", "/api/trade-desk/close-untracked-position", {"ticker": "AAA"}),
    ("POST", "/api/portfolio/cancel-orders", {"order_ids": [1]}),
]


def _client(broker):
    from app.api import deps, rate_limit as rl, tier_deps
    from app.api.routes import portfolio, trade_desk
    app = FastAPI()
    app.include_router(trade_desk.router, prefix="/api/trade-desk")
    app.include_router(portfolio.router, prefix="/api/portfolio")
    for dep in (deps.require_api_key, rl.rate_limit, tier_deps.require_broker_access):
        app.dependency_overrides[dep] = lambda: None
    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize("method,path,body", WRITE_ROUTES, ids=[r[1] for r in WRITE_ROUTES])
def test_every_writing_route_answers_409_before_its_handler_runs_when_off(monkeypatch, method, path, body):
    _off(monkeypatch)
    broker = RecordingBroker()
    with patch("app.broker.broker_factory.get_broker", return_value=broker), \
         patch("app.api.routes.trade_desk._execute_signal", new=AsyncMock(side_effect=AssertionError("handler ran"))):
        res = _client(broker).request(method, path, json=body)
    assert res.status_code == 409, (path, res.status_code, res.text[:200])
    detail = res.json()["detail"]
    assert detail["error_code"] == "broker_writes_disabled" and "Nothing was sent" in detail["message"]
    assert broker.writes == [] and broker.reads == []


def test_the_route_gate_is_ordered_after_authentication(monkeypatch):
    """Unauthenticated callers must not learn deployment state from a 409: the gate is the LAST dependency."""
    import app.api.routes.trade_desk as td
    from app.api.broker_write_gate import require_broker_writes
    for route in td.router.routes:
        if getattr(route, "path", "") in ("/approve/{signal_id}", "/manual-trade", "/close-position", "/close-untracked-position"):
            deps = [d.call for d in route.dependant.dependencies]
            assert deps[-1] is require_broker_writes, route.path
            assert len(deps) >= 2


def _route_decorators(tree):
    for node in ast.walk(tree):
        if isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef)):
            for d in node.decorator_list:
                if isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute) and d.func.attr in ("post", "put", "delete", "patch"):
                    yield node, d


def test_no_route_that_can_reach_a_broker_write_lacks_the_gate():
    """AST completeness: any POST/PUT/DELETE/PATCH route whose body reaches a write-capable call must carry the gate (or be one of
    the reviewed exceptions below, each of which handles the setting itself)."""
    write_calls = {"_execute_signal", "close_equity_trade", "close_options_trade", "cancel_orders_by_id", "cancel_open_orders",
                   "cancel_all_open_orders", "place_order", "place_equity_order", "engage"}
    reviewed_exceptions = {"set_kill_switch", "trigger_kill_switch", "engage_kill_switch_ui"}      # report the unavailable flatten
    checked, missing = 0, []
    for rel in ("api/routes/trade_desk.py", "api/routes/portfolio.py", "api/routes/risk.py", "api/routes/paper_trade.py",
                "api/routes/rotation.py", "api/routes/options.py", "api/routes/equity.py", "api/routes/crypto.py"):
        tree = ast.parse((APP / rel).read_text())
        for fn, deco in _route_decorators(tree):
            body = ast.unparse(fn)
            names = {n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", "")
                     for n in ast.walk(fn) if isinstance(n, ast.Call)}
            if names & write_calls:
                checked += 1
                if fn.name not in reviewed_exceptions and "require_broker_writes" not in ast.unparse(deco):
                    missing.append(f"{rel}:{fn.name}")
    assert checked >= 8, "the scan must actually find the write routes"
    assert missing == [], missing


def test_a_gated_route_behaves_as_before_when_on(monkeypatch):
    """Writes on: the dependency is a no-op and the handler is reached."""
    from app.api.broker_write_gate import require_broker_writes
    assert asyncio.run(require_broker_writes()) is None


def test_the_hetzner_style_enabled_configuration_still_reaches_cancel_orders(monkeypatch):
    """BROKER_WRITES_ENABLED=true (Hetzner's explicit value) must leave the cancel route functional end to end."""
    broker = RecordingBroker()
    with patch("app.broker.broker_factory.get_broker", return_value=broker), \
         patch("app.api.routes.portfolio.get_broker", return_value=broker, create=True):
        res = _client(broker).post("/api/portfolio/cancel-orders", json={"order_ids": [1]})
    assert res.status_code != 409, res.text[:200]


@pytest.mark.parametrize("enabled", ["true", "false"])
def test_the_execution_mode_read_says_whether_orders_can_be_sent(monkeypatch, enabled):
    """The mode alone let the screen say "Auto-executing" while the host had trading off."""
    from app.api.routes.trade_desk import get_execution_mode
    monkeypatch.setenv("BROKER_WRITES_ENABLED", enabled)
    body = asyncio.run(get_execution_mode())
    assert body["broker_writes_enabled"] is (enabled == "true") and body["mode"]
