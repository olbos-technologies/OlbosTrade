"""Authoritative, strictly read-only reconciliation (services/authoritative_reconciliation.py + IBKRClient.read_account_snapshot
+ GET /api/risk/reconciliation/authoritative).

The invariant: ``flat`` is True only for a fresh, complete, well-formed snapshot of exactly the expected paper account that
holds nothing and has nothing resting; every doubt is ``authoritative: False, flat: None`` with a stable reason, and nothing here
can write to the broker.
"""
from __future__ import annotations

import ast
import asyncio
import copy
import pathlib
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.broker import write_guard as wg
from app.services import authoritative_reconciliation as ar

APP = pathlib.Path(__file__).resolve().parents[1] / "app"
ACCT = "DU1234567"


def pos(symbol="AAA", qty=100.0, sec="STK", account=ACCT, **kw):
    return {"account": account, "symbol": symbol, "sec_type": sec, "con_id": kw.get("con_id", 1), "quantity": qty,
            "avg_cost": kw.get("avg_cost", 10.0)}


def order(symbol="AAA", action="SELL", otype="STP", qty=100.0, remaining=None, status="Submitted", **kw):
    return {"order_id": kw.get("order_id", 1), "perm_id": kw.get("perm_id", 11), "parent_id": None, "account": kw.get("account", ACCT),
            "symbol": symbol, "sec_type": kw.get("sec", "STK"), "action": action, "order_type": otype, "quantity": qty,
            "remaining": qty if remaining is None else remaining, "limit_price": None, "stop_price": 9.0, "status": status}


def snap(positions=(), orders=(), **over):
    s = {"connected": True, "managed_accounts": [ACCT], "positions_source": "refreshed", "orders_source": "refreshed",
         "positions": list(positions), "orders": list(orders)}
    s.update(over)
    return s


# ── a good snapshot ─────────────────────────────────────────────────────────

def test_an_empty_fresh_snapshot_of_the_expected_account_is_authoritative_and_flat():
    v = ar.assess(snap(), ACCT)
    assert v.authoritative and v.flat is True and v.reasons == [] and v.positions == 0 and v.resting_orders == 0
    assert v.account_suffix == "4567" and v.fingerprint


def test_a_position_is_not_flat_and_an_unstopped_one_is_listed():
    v = ar.assess(snap([pos()], []), ACCT)
    assert v.authoritative and v.flat is False
    assert v.unprotected_positions == [{"symbol": "AAA", "sec_type": "STK", "quantity": 100.0, "covered_quantity": 0.0}]


def test_a_protective_stop_covers_a_long_and_a_buy_stop_covers_a_short():
    assert ar.assess(snap([pos(qty=100)], [order(action="SELL", otype="STP")]), ACCT).unprotected_positions == []
    assert ar.assess(snap([pos(qty=-50)], [order(action="BUY", otype="STP LMT", qty=50)]), ACCT).unprotected_positions == []
    assert ar.assess(snap([pos(qty=100)], [order(action="BUY", otype="STP")]), ACCT).unprotected_positions       # wrong side
    assert ar.assess(snap([pos(qty=100)], [order(action="SELL", otype="LMT")]), ACCT).unprotected_positions       # a limit is no stop
    assert ar.assess(snap([pos(qty=100)], [order(action="SELL", otype="STP", qty=60)]), ACCT).unprotected_positions[0]["covered_quantity"] == 60.0
    two = [order(qty=60, order_id=1, perm_id=1), order(qty=40, order_id=2, perm_id=2)]
    assert ar.assess(snap([pos(qty=100)], two), ACCT).unprotected_positions == []                                  # partial stops add up
    assert ar.assess(snap([pos(qty=100)], [order(status="Cancelled")]), ACCT).unprotected_positions                # done is not protection


def test_protection_is_matched_by_symbol_and_security_type():
    assert ar.assess(snap([pos("AAA")], [order("BBB")]), ACCT).unprotected_positions
    assert ar.assess(snap([pos("AAA", sec="OPT")], [order("AAA", sec="STK")]), ACCT).unprotected_positions


def test_orders_with_no_position_are_orphans_and_done_orders_are_not_counted():
    v = ar.assess(snap([], [order("ORPH"), order("DONE", status="Filled", order_id=2, perm_id=2)]), ACCT)
    assert v.authoritative and v.flat is False and v.resting_orders == 1
    assert [o["symbol"] for o in v.orphan_orders] == ["ORPH"]
    assert ar.assess(snap([], [order(status="Cancelled"), order(status="ApiCancelled", order_id=3, perm_id=3)]), ACCT).flat is True


def test_inactive_and_pending_cancel_are_resting_not_resolved():
    for status in ("Inactive", "PendingCancel", "PreSubmitted", "PendingSubmit", "ApiPending"):
        v = ar.assess(snap([], [order(status=status)]), ACCT)
        assert v.flat is False and v.resting_orders == 1, status


def test_zero_quantity_position_rows_do_not_count_as_holdings():
    v = ar.assess(snap([pos(qty=0.0)], []), ACCT)
    assert v.flat is True and v.positions == 0


# ── every doubt is non-authoritative and never flat ─────────────────────────

BAD = {
    "not connected": (lambda s: s.update(connected=False), "broker_session_not_connected"),
    "connected is truthy not true": (lambda s: s.update(connected=1), "broker_session_not_connected"),
    "two accounts": (lambda s: s.update(managed_accounts=[ACCT, "DU7654321"]), "managed_accounts_do_not_equal_the_expected_single_account"),
    "other account": (lambda s: s.update(managed_accounts=["DU7654321"]), "managed_accounts_do_not_equal_the_expected_single_account"),
    "no accounts": (lambda s: s.update(managed_accounts=[]), "managed_accounts_do_not_equal_the_expected_single_account"),
    "accounts not a list": (lambda s: s.update(managed_accounts=ACCT), "managed_accounts_do_not_equal_the_expected_single_account"),
    "positions failed": (lambda s: s.update(positions_source="failed:TimeoutError"), "positions_not_freshly_read"),
    "positions not requested": (lambda s: s.update(positions_source="not_requested"), "positions_not_freshly_read"),
    "orders cache": (lambda s: s.update(orders_source="cache"), "orders_not_freshly_read"),
    "orders failed": (lambda s: s.update(orders_source="failed:ConnectionError"), "orders_not_freshly_read"),
    "positions missing": (lambda s: s.pop("positions"), "positions_missing_or_not_a_list"),
    "positions not a list": (lambda s: s.update(positions="x"), "positions_missing_or_not_a_list"),
    "orders missing": (lambda s: s.pop("orders"), "orders_missing_or_not_a_list"),
    "orders not a list": (lambda s: s.update(orders={}), "orders_missing_or_not_a_list"),
    "position not a dict": (lambda s: s.update(positions=[1]), "malformed_position_row"),
    "position quantity bool": (lambda s: s.update(positions=[pos(qty=True)]), "malformed_position_row"),
    "position quantity string": (lambda s: s.update(positions=[pos(qty="5")]), "malformed_position_row"),
    "position quantity nan": (lambda s: s.update(positions=[pos(qty=float("nan"))]), "malformed_position_row"),
    "position quantity inf": (lambda s: s.update(positions=[pos(qty=float("inf"))]), "malformed_position_row"),
    "position quantity absurd": (lambda s: s.update(positions=[pos(qty=1e30)]), "malformed_position_row"),
    "position no symbol": (lambda s: s.update(positions=[pos(symbol="")]), "malformed_position_row"),
    "position symbol too long": (lambda s: s.update(positions=[pos(symbol="X" * 65)]), "malformed_position_row"),
    "position no sec type": (lambda s: s.update(positions=[pos(sec=None)]), "malformed_position_row"),
    "position no account": (lambda s: s.update(positions=[pos(account=None)]), "malformed_position_row"),
    "position other account": (lambda s: s.update(positions=[pos(account="DU7654321")]), "position_belongs_to_another_account"),
    "order not a dict": (lambda s: s.update(orders=["x"]), "malformed_order_row"),
    "order bad action": (lambda s: s.update(orders=[order(action="HOLD")]), "malformed_order_row"),
    "order no type": (lambda s: s.update(orders=[order(otype="")]), "malformed_order_row"),
    "order qty nan": (lambda s: s.update(orders=[order(qty=float("nan"))]), "malformed_order_row"),
    "order remaining none": (lambda s: s.update(orders=[dict(order(), remaining=None)]), "malformed_order_row"),
    "order status list": (lambda s: s.update(orders=[order(status=["Submitted"])]), "malformed_order_row"),
    "order status missing": (lambda s: s.update(orders=[dict(order(), status=None)]), "malformed_order_row"),
    "order unknown status": (lambda s: s.update(orders=[order(status="Teleporting")]), "unknown_order_status"),
    "order other account": (lambda s: s.update(orders=[order(account="DU7654321")]), "order_belongs_to_another_account"),
    "duplicate order": (lambda s: s.update(orders=[order(), order()]), "duplicate_order_identity"),
}


@pytest.mark.parametrize("name", list(BAD))
def test_every_doubt_is_non_authoritative_and_flat_stays_unknown(name):
    mutate, reason = BAD[name]
    s = snap([pos()], [order()])
    mutate(s)
    v = ar.assess(s, ACCT)
    assert v.authoritative is False and v.flat is None, name
    assert reason in v.reasons, (name, v.reasons)
    assert v.fingerprint is None and v.positions == 0


@pytest.mark.parametrize("account", ["", "DU", "DUabc", "U1234567", "du1234567", None, 5, "DU1234567 "])
def test_only_a_well_formed_paper_account_can_be_expected(account):
    v = ar.assess(snap(), account)
    assert v.authoritative is False and v.reasons == ["expected_account_not_a_paper_account"]


@pytest.mark.parametrize("junk", [None, [], "x", 5, 1.5, ()])
def test_a_snapshot_that_is_not_a_mapping_never_raises(junk):
    v = ar.assess(junk, ACCT)
    assert v.authoritative is False and v.flat is None and v.reasons == ["snapshot_not_a_mapping"]


def test_an_empty_dict_is_non_authoritative_with_every_blocking_reason():
    v = ar.assess({}, ACCT)
    assert v.authoritative is False and "broker_session_not_connected" in v.reasons and "positions_not_freshly_read" in v.reasons


def test_a_hostile_snapshot_with_a_huge_symbol_or_nested_junk_does_not_raise():
    s = snap([pos(symbol="Z" * 100_000)], [dict(order(), symbol={"a": 1})])
    assert ar.assess(s, ACCT).authoritative is False


def test_the_verdict_dict_is_labelled_with_its_scope_and_masks_the_account():
    d = ar.assess(snap(), ACCT).as_dict()
    assert d["scope"] == "whole_account_all_security_types_fresh_read_this_snapshot_only" and d["account_suffix"] == "4567"
    assert ACCT not in str(d)


# ── fingerprint, matching, ledger ───────────────────────────────────────────

def test_the_fingerprint_is_stable_and_changes_with_the_account():
    a = ar.assess(snap([pos()], [order()]), ACCT)
    assert ar.assess(snap([pos()], [order()]), ACCT).fingerprint == a.fingerprint
    assert ar.assess(snap([pos()], [order()], connected=True), ACCT).fingerprint == a.fingerprint
    for changed in (snap([pos(qty=101)], [order()]), snap([pos()], []), snap([pos()], [order(remaining=50)]),
                    snap([pos("BBB")], [order()]), snap([pos()], [order(status="PreSubmitted")]),
                    snap([pos()], [order(order_id=2)]), snap([pos(), pos("CCC", sec="OPT")], [order()])):
        assert ar.assess(changed, ACCT).fingerprint != a.fingerprint


def test_done_orders_and_zero_rows_do_not_change_the_fingerprint():
    base = ar.assess(snap([pos()], [order()]), ACCT).fingerprint
    extra = snap([pos(), pos("ZERO", qty=0.0)], [order(), order(status="Cancelled", order_id=9, perm_id=9)])
    assert ar.assess(extra, ACCT).fingerprint == base


def test_snapshots_match_only_when_both_are_authoritative_and_equal():
    a, b = ar.assess(snap([pos()]), ACCT), ar.assess(snap([pos()]), ACCT)
    assert ar.snapshots_match(a, b) is True
    assert ar.snapshots_match(a, ar.assess(snap([pos(qty=1)]), ACCT)) is False
    bad = ar.assess(snap(connected=False), ACCT)
    assert ar.snapshots_match(bad, bad) is False and ar.snapshots_match(a, bad) is False


def test_ledger_comparison_reports_each_kind_of_difference_and_refuses_unverified_input():
    s = snap([pos("AAA", 100), pos("BBB", 5), pos("EQ", 7)])
    v = ar.assess(s, ACCT)
    out = ar.compare_with_ledger(v, s, [{"symbol": "AAA", "quantity": 100}, {"symbol": "CCC", "quantity": 3}, {"symbol": "EQ", "quantity": 6}])
    assert out == {"compared": True, "in_broker_not_in_ledger": ["BBB"], "in_ledger_not_at_broker": ["CCC"], "quantity_mismatch": ["EQ"]}
    assert ar.compare_with_ledger(ar.assess(snap(connected=False), ACCT), s, [])["reason"] == "snapshot_not_authoritative"
    assert ar.compare_with_ledger(v, s, [{"symbol": "", "quantity": 1}])["reason"] == "malformed_ledger_row"
    assert ar.compare_with_ledger(v, s, [{"symbol": "A", "quantity": "x"}])["reason"] == "malformed_ledger_row"
    assert ar.compare_with_ledger(v, s, ["row"])["reason"] == "malformed_ledger_row"


# ── take_and_assess ─────────────────────────────────────────────────────────

def test_a_broker_without_the_read_is_non_authoritative():
    v, snap_ = asyncio.run(ar.take_and_assess(object(), ACCT))
    assert v.authoritative is False and v.flat is None and v.reasons == ["broker_has_no_authoritative_snapshot_read"] and snap_ is None


def test_a_raising_read_is_non_authoritative_and_reports_only_the_exception_type():
    class Broker:
        async def read_account_snapshot(self):
            raise RuntimeError("sk-secret-do-not-print")
    v, snap_ = asyncio.run(ar.take_and_assess(Broker(), ACCT))
    assert v.reasons == ["snapshot_read_failed:RuntimeError"] and "secret" not in str(v.as_dict()) and snap_ is None


def test_a_good_read_is_judged_and_a_non_mapping_read_is_not_authoritative():
    class Good:
        async def read_account_snapshot(self):
            return snap()
    v, s = asyncio.run(ar.take_and_assess(Good(), ACCT))
    assert v.authoritative and s is not None

    class Junk:
        async def read_account_snapshot(self):
            return "nope"
    v, s = asyncio.run(ar.take_and_assess(Junk(), ACCT))
    assert v.authoritative is False and s is None


# ── IBKRClient.read_account_snapshot against a fake ib ──────────────────────

class FakeIB:
    def __init__(self, positions=(), trades=(), pos_error=None, ord_error=None, accounts=(ACCT,), connected=True):
        self._positions, self._trades, self._pe, self._oe = list(positions), list(trades), pos_error, ord_error
        self._accounts, self._connected, self.calls = accounts, connected, []

    def isConnected(self):
        return self._connected

    def managedAccounts(self):
        if self._accounts is None:
            raise RuntimeError("no accounts")
        return self._accounts

    async def reqPositionsAsync(self):
        self.calls.append("reqPositionsAsync")
        if self._pe:
            raise self._pe
        return self._positions

    async def reqAllOpenOrdersAsync(self):
        self.calls.append("reqAllOpenOrdersAsync")
        if self._oe:
            raise self._oe
        return None

    def openTrades(self):
        return self._trades

    def __getattr__(self, name):                       # any other attribute use is a bug in a READ-ONLY method
        raise AssertionError(f"read_account_snapshot touched ib.{name}")


class _O:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def ib_position(symbol="AAA", qty=10, sec="STK", account=ACCT):
    return _O(account=account, contract=_O(symbol=symbol, secType=sec, conId=7), position=qty, avgCost=5.0)


def ib_trade(symbol="AAA", status="Submitted", otype="STP", action="SELL"):
    return _O(order=_O(orderId=3, permId=33, parentId=0, account=ACCT, action=action, orderType=otype, totalQuantity=10.0,
                       lmtPrice=0.0, auxPrice=9.5),
              contract=_O(symbol=symbol, secType="STK"), orderStatus=_O(status=status, remaining=10.0))


def client(ib):
    from app.broker.ibkr_client import IBKRClient
    c = IBKRClient.__new__(IBKRClient)
    c.ib, c._connected = ib, True
    return c


def test_the_broker_snapshot_collects_everything_and_judges_authoritative():
    ib = FakeIB([ib_position(), ib_position("OPTX", 2, sec="OPT")], [ib_trade()])
    s = asyncio.run(client(ib).read_account_snapshot())
    assert s["positions_source"] == s["orders_source"] == "refreshed" and len(s["positions"]) == 2 and len(s["orders"]) == 1
    assert {p["sec_type"] for p in s["positions"]} == {"STK", "OPT"}                 # nothing is filtered out
    assert ib.calls == ["reqPositionsAsync", "reqAllOpenOrdersAsync"]
    v = ar.assess(s, ACCT)
    assert v.authoritative and v.positions == 2 and [u["symbol"] for u in v.unprotected_positions] == ["OPTX"]


def test_a_failed_positions_or_orders_request_is_recorded_and_never_raises():
    s = asyncio.run(client(FakeIB(pos_error=TimeoutError())).read_account_snapshot())
    assert s["positions_source"] == "failed:TimeoutError" and s["orders_source"] == "refreshed"
    assert ar.assess(s, ACCT).flat is None
    s = asyncio.run(client(FakeIB(ord_error=ConnectionError())).read_account_snapshot())
    assert s["orders_source"] == "failed:ConnectionError" and ar.assess(s, ACCT).flat is None


def test_a_disconnected_or_unreadable_session_makes_no_request():
    ib = FakeIB(connected=False)
    s = asyncio.run(client(ib).read_account_snapshot())
    assert s["connected"] is False and ib.calls == [] and ar.assess(s, ACCT).flat is None
    s = asyncio.run(client(FakeIB(accounts=None)).read_account_snapshot())
    assert s["error"] == "RuntimeError" and s["connected"] is True and ar.assess(s, ACCT).flat is None
    c = client(FakeIB())
    c._connected = False
    assert asyncio.run(c.read_account_snapshot())["connected"] is False


def test_a_snapshot_with_no_rows_reads_as_a_flat_account():
    s = asyncio.run(client(FakeIB()).read_account_snapshot())
    assert ar.assess(s, ACCT).flat is True


# ── read-only proof ─────────────────────────────────────────────────────────

WRITE_NAMES = {"placeOrder", "cancelOrder", "reqGlobalCancel", "modifyOrder", "exerciseOptions", "replaceFA", "reqAutoOpenOrders",
               "place_order", "place_equity_order", "cancel_all_open_orders", "cancel_open_orders", "cancel_orders_by_id", "sendMsg"}


def test_neither_the_module_nor_the_broker_read_names_any_write_call():
    tree = ast.parse((APP / "services" / "authoritative_reconciliation.py").read_text())
    names = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)} | {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    assert not names & WRITE_NAMES
    broker = ast.parse((APP / "broker" / "ibkr_client.py").read_text())
    method = next(n for n in ast.walk(broker) if isinstance(n, ast.AsyncFunctionDef) and n.name == "read_account_snapshot")
    used = {n.attr for n in ast.walk(method) if isinstance(n, ast.Attribute)}
    assert not used & WRITE_NAMES and "reqPositionsAsync" in used and "reqAllOpenOrdersAsync" in used


def test_the_two_requests_it_makes_are_on_the_wire_allowlist_and_pass_with_writes_off(monkeypatch):
    """Runtime: the real ib_insync Client, a recording wire, writes OFF — reqPositions (61) and reqAllOpenOrders (16) reach it."""
    from ib_insync import IB
    from ib_insync.client import Client
    monkeypatch.setenv(wg.ENV_FLAG, "false")
    wg.reset_refused_count_for_tests()
    ib = IB()
    sent = []
    ib.client.conn = MagicMock(sendMsg=lambda d: sent.append(bytes(d)), numBytesSent=0, numMsgSent=0)
    ib.client.connState = Client.CONNECTED
    ib.client._apiReady, ib.client._startTime = True, 0
    ib.client.reqPositions()
    ib.client.reqAllOpenOrders()
    assert [int(m[4:].split(b"\0", 1)[0]) for m in sent] == [61, 16] and wg.refused_count() == 0


def test_the_whole_read_runs_through_a_guarded_ib_with_writes_off_and_sends_nothing_refused(monkeypatch):
    monkeypatch.setenv(wg.ENV_FLAG, "false")
    wg.reset_refused_count_for_tests()
    ib = wg.make_guarded_ib()
    ib.isConnected = lambda: True
    ib.managedAccounts = lambda: [ACCT]
    ib.reqPositionsAsync = AsyncMock(return_value=[ib_position()])
    ib.reqAllOpenOrdersAsync = AsyncMock(return_value=None)
    ib.openTrades = lambda: [ib_trade()]
    s = asyncio.run(client(ib).read_account_snapshot())
    assert ar.assess(s, ACCT).authoritative and wg.refused_count() == 0


# ── the route ───────────────────────────────────────────────────────────────

def _app(broker):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.api import deps, rate_limit as rl
    from app.api.routes import risk
    app = FastAPI()
    app.include_router(risk.router, prefix="/api/risk")
    for dep in (deps.require_api_key, rl.rate_limit):
        app.dependency_overrides[dep] = lambda: None
    return TestClient(app, raise_server_exceptions=False)


class RouteBroker:
    def __init__(self, s):
        self.s = s
        self.writes = []

    async def read_account_snapshot(self):
        return copy.deepcopy(self.s)

    def __getattr__(self, name):
        if name.startswith(("place", "cancel")):
            raise AssertionError(f"route touched {name}")
        raise AttributeError(name)


@pytest.mark.parametrize("writes", ["false", "true"])
def test_the_route_is_read_only_and_works_with_writes_off(monkeypatch, writes):
    monkeypatch.setenv(wg.ENV_FLAG, writes)
    broker = RouteBroker(snap([pos()], [order("ORPH")]))
    with patch("app.broker.broker_factory.get_broker", return_value=broker):
        res = _app(broker).get("/api/risk/reconciliation/authoritative", params={"expected_account": ACCT})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["authoritative"] is True and body["flat"] is False and body["account_suffix"] == "4567"
    assert body["positions_detail"] == [{"symbol": "AAA", "sec_type": "STK", "quantity": 100.0}]
    assert body["orders_detail"][0]["symbol"] == "ORPH" and ACCT not in res.text


def test_the_route_reports_unknown_not_flat_when_the_snapshot_is_not_authoritative(monkeypatch):
    monkeypatch.setenv(wg.ENV_FLAG, "false")
    broker = RouteBroker(snap(orders_source="cache"))
    with patch("app.broker.broker_factory.get_broker", return_value=broker):
        body = _app(broker).get("/api/risk/reconciliation/authoritative", params={"expected_account": ACCT}).json()
    assert body["authoritative"] is False and body["flat"] is None and "orders_not_freshly_read" in body["reasons"]
    assert "positions_detail" not in body and "orders_detail" not in body


@pytest.mark.parametrize("account", ["U1234567", "DU", "live", "DUx"])
def test_the_route_refuses_anything_but_a_paper_account(account):
    res = _app(object()).get("/api/risk/reconciliation/authoritative", params={"expected_account": account})
    assert res.status_code == 422 and res.json()["detail"]["error_code"] == "expected_account_must_be_a_paper_account"


def test_the_route_requires_the_expected_account():
    assert _app(object()).get("/api/risk/reconciliation/authoritative").status_code == 422
