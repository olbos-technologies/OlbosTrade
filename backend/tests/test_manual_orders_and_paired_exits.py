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

import pytest

from app.api.routes import trade_desk as td
from app.api.routes.trade_desk import ManualTradeRequest, manual_trade
from app.services import position_rotation as pr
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

def _exits(group="g1", **stop):
    tp = {**_order(order_type="LMT", status="Submitted"), "oca_group": group}
    sl = {**_order(order_type="STP", protective=True), "oca_group": "g1", **stop}
    return [tp, sl]


@pytest.mark.asyncio
async def test_a_take_profit_paired_with_its_stop_does_not_block_a_close():
    broker = _broker(orders=_exits())
    await _close(broker)
    broker.cancel_open_orders.assert_awaited_once()
    broker.place_equity_order.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("orders", [
    _exits(group=None),                                  # not paired with anything
    _exits(group="other"),                               # a group without a stop
    _exits(symbol="NVDA"),                               # the stop protects another symbol
    _exits(action="SELL"),                               # the stop is on the other side
    _exits(remaining=0.0),                               # the stop is no longer working
    [*_exits(), {**_order(), "oca_group": None}],        # a real close rests beside the bracket
])
async def test_anything_else_on_the_closing_side_still_blocks(orders):
    broker = _broker(orders=orders)
    with pytest.raises(pr.ClosePending):
        await _close(broker)
    broker.cancel_open_orders.assert_not_awaited()
    broker.place_equity_order.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_broker_client_reports_the_group():
    client = _make_client([])
    client._require_connection = lambda: None
    client.ib.openTrades = lambda: [SimpleNamespace(
        order=SimpleNamespace(orderId=5, ocaGroup="123", orderType="LMT"), contract=SimpleNamespace(symbol="AAA"),
        orderStatus=SimpleNamespace(status="Submitted", remaining=1))]
    assert (await client.get_open_orders(refresh=False))["orders"][0]["oca_group"] == "123"


# ── manual market orders ─────────────────────────────────────────────────────

async def _signal_from(req, *, quote=None, spot=None):
    """The signal manual_trade hands to the pipeline."""
    broker = MagicMock()
    broker.get_latest_quote = AsyncMock(return_value=quote, side_effect=None if quote else RuntimeError("no data"))
    pipeline = AsyncMock(return_value={"result": "submitted"})
    with patch("app.broker.broker_factory.get_broker", return_value=broker), patch.object(td, "_execute_signal", pipeline), \
         patch.object(td, "_log_execution", AsyncMock()), \
         patch("app.api.routes.risk._fetch_spot", AsyncMock(return_value=spot, side_effect=None if spot else ValueError("none"))):
        await manual_trade(req, MagicMock())
    return pipeline.await_args.args[0], broker


@pytest.mark.asyncio
@pytest.mark.parametrize("action,price", [("buy", 151.0), ("sell", 150.0)])
async def test_a_market_order_is_sized_from_the_side_it_trades_at(action, price):
    signal, _ = await _signal_from(ManualTradeRequest(ticker="spy", action=action, shares=2), quote=_quote(150, 151))
    assert signal["trade_plan"]["entry_price"] == price and signal["order_type"] == "market"
    result = evaluate_portfolio_gates(signal, _portfolio())
    assert result.allowed and result.proposed_risk_dollars == 2 * price


@pytest.mark.asyncio
@pytest.mark.parametrize("quote", [None, _quote(-1, -1), _quote(0, 0), _quote(float("nan"), float("nan"))])
async def test_without_a_usable_quote_the_last_public_price_is_used_and_without_that_it_is_refused(quote):
    req = ManualTradeRequest(ticker="SPY", action="BUY")
    signal, _ = await _signal_from(req, quote=quote, spot=735.0)
    assert signal["trade_plan"]["entry_price"] == 735.0
    signal, _ = await _signal_from(req, quote=quote, spot=None)
    assert signal["trade_plan"]["entry_price"] is None
    assert evaluate_portfolio_gates(signal, _portfolio()).flags == ["risk_unknown"]


@pytest.mark.asyncio
async def test_an_oversized_market_order_is_now_caught_by_the_dollar_risk_check():
    signal, _ = await _signal_from(ManualTradeRequest(ticker="SPY", action="BUY", shares=5000), quote=_quote(735, 736))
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
    await _run({**base, **signal, "trade_plan": {**base["trade_plan"], **signal["trade_plan"]}}, broker)
    return broker.place_equity_order.call_args.kwargs


@pytest.mark.asyncio
async def test_a_manual_limit_reaches_the_broker_exactly_as_typed(stub_position_claim):
    signal, quoted = await _signal_from(ManualTradeRequest(ticker="AAPL", action="BUY", order_type="limit", limit_price=150.0))
    quoted.get_latest_quote.assert_not_awaited()
    sent = await _through_the_pipeline(signal, _pipeline_broker())
    assert (sent["order_type"], sent["limit_price"], sent["exact_limit"]) == ("limit", 150.0, True)


@pytest.mark.asyncio
async def test_a_manual_market_order_stays_a_market_order(stub_position_claim):
    signal, _ = await _signal_from(ManualTradeRequest(ticker="AAPL", action="BUY"), quote=_quote(159.9, 160))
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
