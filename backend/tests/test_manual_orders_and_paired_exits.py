"""Three gaps found by the first paper test on the new server (2026-12-29).

* A close was refused for every position held across a reconnect: IBKR no longer reported the take-profit's parent link, so
  it looked like a close already resting. IBKR still pairs it with its stop in a one-cancels-the-other group.
* The manual trade form's market orders carried no price, so the risk gate refused every one; its limit orders were silently
  repriced to the live quote, away from the price the person typed.
* One timed-out order read made full account reads refuse until someone restarted the Gateway.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app.api.routes import trade_desk as td
from app.api.routes.trade_desk import ManualTradeRequest, manual_trade
from app.services import position_rotation as pr
from app.services import reference_price
from app.services.execution_portfolio_gate import evaluate_portfolio_gates
from test_close_retry_safety import _broker, _close, _order
from test_equity_limit_repricing import _equity_signal, _quote, _run
from test_execution_portfolio_gate import _portfolio
from test_ibkr_execution import _make_client, _OrderStatus


@pytest.fixture(autouse=True)
def _clean_guards():
    pr._reset_close_guards_for_tests()
    yield
    pr._reset_close_guards_for_tests()


# ── closing a position whose take-profit lost its parent link ────────────────

ACCT = "DU1234567"


def _exits(tp=None, stop=None, **both):
    """A short position's bracket as IBKR lists it after a reconnect: no parent, one shared group."""
    shared = {"account": ACCT, "con_id": 9, "sec_type": "STK", "oca_group": "g1", "oca_type": 3, **both}
    return [{**_order(order_type="LMT", status="Submitted"), "order_id": 11, "limit_price": 40.0, "stop_price": None, **shared, **(tp or {})},
            {**_order(order_type="STP", protective=True), "order_id": 12, "limit_price": None, "stop_price": 60.0, **shared, **(stop or {})}]


def _held(orders, qty=-5, account=ACCT, con_id=9):
    broker = _broker(orders=orders)
    broker.get_equity_positions.return_value = [SimpleNamespace(symbol="FER", quantity=qty, account=account, con_id=con_id)]
    return broker


async def _is_refused(broker):
    with pytest.raises(pr.ClosePending) as refusal:
        await _close(broker)
    broker.cancel_open_orders.assert_not_awaited()
    broker.place_equity_order.assert_not_awaited()
    return str(refusal.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("orders,qty", [
    (_exits(), -5),
    (_exits(tp={"action": "SELL", "limit_price": 70.0}, stop={"action": "SELL"}), 5),                   # a long position
    (_exits(oca_group=None, parent_id=77), -5),                                                       # linked to its filled entry
    (_exits(remaining=2.0) + _exits(remaining=3.0, oca_group="g2"), -5),                              # two entries, two brackets
])
async def test_a_proven_take_profit_does_not_block_a_close(orders, qty):
    broker = _held(orders, qty)
    await _close(broker)
    broker.cancel_open_orders.assert_awaited_once()
    broker.place_equity_order.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("orders", [
    # the order itself
    _exits(tp={"order_type": "MKT", "limit_price": None}),               # a market order inside the group is a close
    _exits(tp={"order_type": "MOC"}),
    _exits(tp={"status": "PendingCancel"}),
    _exits(tp={"limit_price": None}),
    _exits(tp={"limit_price": float("nan")}),
    _exits(tp={"limit_price": 65.0}),                                    # on the loss side of the stop
    # its stop
    _exits(stop={"status": "PendingCancel"}),                            # an earlier close is already taking the bracket down
    _exits(stop={"status": "PendingSubmit"}),
    _exits(stop={"status": "Inactive"}),
    _exits(stop={"status": None}),
    _exits(stop={"remaining": 0.0}),
    _exits(stop={"stop_price": None}),
    _exits()[:1],                                                        # no stop at all
    # the pairing
    _exits(oca_group=None),
    _exits(tp={"oca_group": "other"}),
    _exits(tp={"oca_type": 1}),
    _exits(oca_type=0),
    [*_exits(), {**_exits()[0], "order_id": 13}],                        # three in the group
    [*_exits(), {**_exits()[1], "order_id": 13, "symbol": "NVDA", "con_id": 5}],      # a group spanning contracts
    _exits(parent_id=77) + [{**_order(symbol="FER", action="SELL"), "order_id": 77}],     # the entry has not filled
    # account, contract, side, quantity
    _exits(tp={"account": "DU7654321"}),
    _exits(account="DU7654321"),
    _exits(account=None),
    _exits(tp={"con_id": 5}),
    _exits(con_id=5),
    _exits(sec_type="OPT"),
    _exits(stop={"action": "SELL"}),
    _exits(tp={"remaining": 4.0}),
    _exits(remaining=6.0),                                               # more than the position
    _exits() + _exits(oca_group="g2"),                                   # two pairs together exceed it
    # a real close beside a good bracket
    [*_exits(), {**_order(), "order_id": 13}],
])
async def test_anything_unproven_on_the_closing_side_still_blocks(orders):
    assert "Nothing was cancelled or sent" in await _is_refused(_held(orders))


@pytest.mark.asyncio
@pytest.mark.parametrize("identity", [{"account": None}, {"con_id": None}, {"account": "DU7654321"}, {"con_id": 5}])
async def test_a_position_that_cannot_be_matched_to_the_orders_blocks(identity):
    await _is_refused(_held(_exits(), **identity))


@pytest.mark.asyncio
async def test_the_position_carries_its_account_and_contract_but_never_serialises_them():
    client = _make_client([])
    client._require_connection = lambda: None
    client.ib.portfolio = lambda: [SimpleNamespace(
        contract=SimpleNamespace(secType="STK", symbol="AAA", conId=9), marketPrice=1.0, unrealizedPNL=0.0, position=3,
        averageCost=1.0, account=ACCT)]
    for held in ((await client.get_positions())[0], (await client.get_equity_positions())[0]):
        assert (held.account, held.con_id) == (ACCT, 9)
        assert ACCT not in held.model_dump_json() and ACCT not in repr(held)


@pytest.mark.asyncio
async def test_the_broker_client_reports_the_group():
    client = _make_client([])
    client._require_connection = lambda: None
    client.ib.openTrades = lambda: [SimpleNamespace(
        order=SimpleNamespace(orderId=5, ocaGroup="123", ocaType=3, orderType="LMT"), contract=SimpleNamespace(symbol="AAA", conId=9),
        orderStatus=SimpleNamespace(status="Submitted", remaining=1))]
    order = (await client.get_open_orders(refresh=False))["orders"][0]
    assert (order["oca_group"], order["oca_type"], order["con_id"]) == ("123", 3, 9)


# ── manual market orders ─────────────────────────────────────────────────────

NOW = 1_800_000_000.0


def _meta(**change):
    return {"symbol": "SPY", "currency": "USD", "regularMarketPrice": 735.0, "regularMarketTime": NOW - 5, **change}


async def _signal_from(req, *, meta=None, error=None, source=None):
    """The signal manual_trade hands to the pipeline, with the price source answering `meta` over the wire."""
    def answer(request):
        if source is not None:
            source.append(request.url.path)
        if error:
            raise error
        return httpx.Response(200, json={"chart": {"result": [{"meta": meta}]}})
    pipeline = AsyncMock(return_value={"result": "submitted"})
    real = httpx.AsyncClient
    broker = MagicMock(get_latest_quote=AsyncMock(return_value=_quote(1.0, 1.0)))
    with patch.object(reference_price.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(answer), **kw)), \
         patch.object(reference_price.time, "time", lambda: NOW), patch.object(td, "_execute_signal", pipeline), \
         patch("app.broker.broker_factory.get_broker", return_value=broker), patch.object(td, "_log_execution", AsyncMock()):
        await manual_trade(req, MagicMock())
    broker.get_latest_quote.assert_not_awaited()        # its timestamp is when we asked, so it can never size an order
    return pipeline.await_args.args[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("age", [-60, 0, 300])
async def test_a_market_order_is_sized_from_a_fresh_trade_price(age):
    signal = await _signal_from(ManualTradeRequest(ticker="spy", action="buy", shares=2), meta=_meta(regularMarketTime=NOW - age))
    assert signal["trade_plan"]["entry_price"] == 735.0 and signal["order_type"] == "market"
    result = evaluate_portfolio_gates(signal, _portfolio())
    assert result.allowed and result.proposed_risk_dollars == 1470.0


@pytest.mark.asyncio
@pytest.mark.parametrize("meta", [
    _meta(regularMarketTime=NOW - 301), _meta(regularMarketTime=NOW - 900), _meta(regularMarketTime=NOW - 86400),      # stale
    _meta(regularMarketTime=NOW + 61),                                                                             # from the future
    _meta(regularMarketTime=None), _meta(regularMarketTime="2027-01-15"), _meta(regularMarketTime=True),              # no usable time
    _meta(regularMarketPrice=None), _meta(regularMarketPrice=0), _meta(regularMarketPrice=-1), _meta(regularMarketPrice="735"),
    _meta(symbol="SPYX"), _meta(currency="GBp"), {}, None,
])
async def test_a_stale_or_unverifiable_price_refuses_the_order(meta):
    signal = await _signal_from(ManualTradeRequest(ticker="SPY", action="BUY"), meta=meta)
    assert signal["trade_plan"]["entry_price"] is None
    refused = evaluate_portfolio_gates(signal, _portfolio())
    assert not refused.allowed and refused.flags == ["risk_unknown"]


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [httpx.ConnectError("down"), httpx.ReadTimeout("slow")])
async def test_no_answer_refuses_instead_of_falling_back(error):
    signal = await _signal_from(ManualTradeRequest(ticker="SPY", action="SELL"), error=error)
    assert signal["trade_plan"]["entry_price"] is None


@pytest.mark.parametrize("value", [float("nan"), float("inf")])
def test_non_finite_numbers_are_not_a_price_or_a_time(value):
    assert reference_price.judge(_meta(regularMarketPrice=value), "SPY", NOW)[0] is None
    assert reference_price.judge(_meta(regularMarketTime=value), "SPY", NOW)[0] is None


@pytest.mark.asyncio
async def test_a_share_class_is_asked_for_in_the_sources_own_spelling():
    asked = []
    signal = await _signal_from(ManualTradeRequest(ticker="brk.b", action="BUY"), meta=_meta(symbol="BRK-B"), source=asked)
    assert asked == ["/v8/finance/chart/BRK-B"] and signal["ticker"] == "BRK.B" and signal["trade_plan"]["entry_price"] == 735.0


@pytest.mark.asyncio
async def test_an_oversized_market_order_is_now_caught_by_the_dollar_risk_check():
    signal = await _signal_from(ManualTradeRequest(ticker="SPY", action="BUY", shares=5000), meta=_meta())
    assert not evaluate_portfolio_gates(signal, _portfolio()).allowed


# ── a person's own limit price ───────────────────────────────────────────────

def _pipeline_broker():
    broker = MagicMock()
    broker.get_positions = AsyncMock(return_value=[])
    broker.get_latest_quote = AsyncMock(return_value=_quote(bid=159.90, ask=160.00))
    broker.get_account_summary = AsyncMock(return_value=MagicMock(net_liquidation=100_000.0))
    broker.place_equity_order = AsyncMock(return_value=MagicMock(order_id="o1", status="submitted"))
    return broker


async def _through_the_pipeline(signal, broker):
    base = _equity_signal()                              # _run enters as autopilot, whose filter wants a reward ratio
    with patch("app.utils.market_hours.is_market_open", return_value=True):      # or it passes only while the US market is open
        await _run({**base, **signal, "trade_plan": {**base["trade_plan"], **signal["trade_plan"]}}, broker)
    return broker.place_equity_order.call_args.kwargs


@pytest.mark.asyncio
async def test_a_manual_limit_reaches_the_broker_exactly_as_typed(stub_position_claim):
    asked = []
    signal = await _signal_from(ManualTradeRequest(ticker="AAPL", action="BUY", order_type="limit", limit_price=150.0), source=asked)
    assert asked == []
    sent = await _through_the_pipeline(signal, _pipeline_broker())
    assert (sent["order_type"], sent["limit_price"], sent["exact_limit"]) == ("limit", 150.0, True)


@pytest.mark.asyncio
async def test_a_manual_market_order_stays_a_market_order(stub_position_claim):
    signal = await _signal_from(ManualTradeRequest(ticker="AAPL", action="BUY"), meta=_meta(symbol="AAPL", regularMarketPrice=160.0))
    sent = await _through_the_pipeline(signal, _pipeline_broker())
    assert sent["order_type"] == "market" and "exact_limit" not in sent


@pytest.mark.asyncio
async def test_an_exact_limit_is_sent_once_and_cancelled_when_unfilled():
    with patch("app.broker.ibkr_client._fill_timeout", return_value=0), patch("app.broker.ibkr_client._max_retries", return_value=2):
        client = _make_client([_OrderStatus("Submitted", 0, 0.0)] * 3)
        result = await client.place_equity_order("SPY", 1, "BUY", order_type="limit", limit_price=700.0, exact_limit=True)
    assert result.status == "cancelled"
    assert [o.lmtPrice for _, o in client.ib.placed] == [700.0] and len(client.ib.cancelled) == 1


# ── a new session after a timed-out read ─────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("needed,writes,renewed", [(True, False, True), (True, True, False), (False, False, False)])
async def test_the_session_is_renewed_only_when_needed_and_never_while_trading_is_on(needed, writes, renewed):
    from app.main import _renew_session_after_read_timeout
    broker = SimpleNamespace(reads_need_new_session=lambda: needed, disconnect=AsyncMock(), connect=AsyncMock())
    with patch("app.broker.write_guard.writes_enabled", return_value=writes):
        assert await _renew_session_after_read_timeout(broker) is renewed
    assert broker.disconnect.await_count == broker.connect.await_count == int(renewed)


@pytest.mark.asyncio
async def test_a_broker_without_sessions_is_left_alone():
    from app.main import _renew_session_after_read_timeout
    broker = SimpleNamespace(disconnect=AsyncMock(), connect=AsyncMock())
    with patch("app.broker.write_guard.writes_enabled", return_value=False):
        assert await _renew_session_after_read_timeout(broker) is False
    broker.disconnect.assert_not_awaited()


def test_a_timed_out_read_asks_for_a_new_session_until_there_is_one(monkeypatch):
    import asyncio

    import app.broker.ibkr_client as mod
    from test_authoritative_reconciliation import FakeIB, client
    monkeypatch.setattr(mod, "OPEN_ORDERS_TIMEOUT_SECONDS", 0.02)

    class Stuck(FakeIB):
        async def reqPositionsAsync(self):
            await asyncio.sleep(1)

    c = client(Stuck())
    assert c.reads_need_new_session() is False
    asyncio.run(c.read_account_snapshot())
    assert c.reads_need_new_session() is True
    c.ib.client._startTime += 1
    assert c.reads_need_new_session() is False
