"""Manual-close retry safety (2026-12-15 incident).

Three manual closes of one ticker each timed out in the app (HTTP 500) while the
broker call kept running and completed. Each retry cancelled the previous close
and sent another, stripping the position's protective stop on the way, and a
race between two could have submitted two orders that fill as a net long.

These tests pin: a second close is refused (409) while one is resting, in
flight, or unconfirmed after a timeout; a timeout is reported as outcome
unknown (504) rather than a bare failure; stale or failed order reads refuse
instead of guessing; and nothing is cancelled or placed on a refusal.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.services import position_rotation as pr
from app.services.position_rotation import (
    ClosePending,
    CloseOutcomeUnknown,
    close_equity_trade,
)


@pytest.fixture(autouse=True)
def _clean_guards():
    pr._reset_close_guards_for_tests()
    yield
    pr._reset_close_guards_for_tests()


def _trade(ticker="FER", spread_type="equity_short"):
    return SimpleNamespace(
        id="dddddddd-dddd-dddd-dddd-ddddddddddd1",
        underlying=ticker, spread_type=spread_type, quantity=5,
    )


def _order(symbol="FER", action="BUY", order_type="MKT", remaining=5.0,
           parent_id=None, protective=False, status="PreSubmitted"):
    return {
        "order_id": 1, "parent_id": parent_id, "symbol": symbol,
        "action": action, "order_type": order_type, "remaining": remaining,
        "is_protective": protective, "status": status,
    }


def _broker(orders=None, source="refreshed", qty=-5, ticker="FER"):
    b = MagicMock()
    b.get_equity_positions = AsyncMock(
        return_value=[SimpleNamespace(symbol=ticker, quantity=qty)]
    )
    b.get_open_orders = AsyncMock(
        return_value={"source": source, "orders": orders or []}
    )
    b.cancel_open_orders = AsyncMock(return_value=0)
    b.place_equity_order = AsyncMock(return_value=MagicMock(
        status="submitted", order_id="ord-1", fill_price=None,
    ))
    return b


async def _close(broker, ticker="FER"):
    return await close_equity_trade(_trade(ticker), broker=broker, closed_by="manual")


# ── resting close at the broker ──────────────────────────────────────────────

@pytest.mark.asyncio
async def test_resting_close_order_refuses_and_touches_nothing():
    broker = _broker(orders=[_order()])
    with pytest.raises(ClosePending) as ei:
        await _close(broker)
    assert "already resting" in str(ei.value)
    broker.cancel_open_orders.assert_not_awaited()
    broker.place_equity_order.assert_not_awaited()


@pytest.mark.asyncio
async def test_bracket_children_do_not_count_as_a_resting_close():
    """A bracket's take-profit and stop, still linked to their filled entry, are
    what a close replaces. They must not block it."""
    both = {"parent_id": 77, "account": "DU1234567", "con_id": 9, "sec_type": "STK"}
    broker = _broker(orders=[
        {**_order(order_type="LMT"), **both, "order_id": 78, "limit_price": 40.0},
        {**_order(order_type="STP", protective=True), **both, "order_id": 79, "stop_price": 60.0},
    ])
    broker.get_equity_positions.return_value = [
        SimpleNamespace(symbol="FER", quantity=-5, account="DU1234567", con_id=9)]
    out = await _close(broker)
    broker.cancel_open_orders.assert_awaited_once()
    broker.place_equity_order.assert_awaited_once()
    assert out["order_id"] == "ord-1"


@pytest.mark.asyncio
async def test_resting_order_for_another_ticker_or_side_does_not_block():
    broker = _broker(orders=[
        _order(symbol="NVDA"),
        _order(action="SELL"),          # wrong side for covering a short
        _order(remaining=0.0),          # nothing left to fill
    ])
    await _close(broker)
    broker.place_equity_order.assert_awaited_once()


# ── order read unavailable or stale: fail closed ─────────────────────────────

@pytest.mark.asyncio
async def test_stale_order_list_refuses():
    broker = _broker(source="cache_after_refresh_failed")
    with pytest.raises(ClosePending) as ei:
        await _close(broker)
    assert "not a fresh read" in str(ei.value)
    broker.place_equity_order.assert_not_awaited()
    broker.cancel_open_orders.assert_not_awaited()


@pytest.mark.asyncio
async def test_failed_order_read_refuses():
    broker = _broker()
    broker.get_open_orders = AsyncMock(side_effect=ConnectionError("gateway down"))
    with pytest.raises(ClosePending) as ei:
        await _close(broker)
    assert "ConnectionError" in str(ei.value)
    broker.place_equity_order.assert_not_awaited()


@pytest.mark.asyncio
async def test_broker_without_async_order_book_skips_the_check():
    """Simulators / non-IBKR brokers have no order book to read; the existing
    close behaviour is unchanged for them."""
    broker = MagicMock()
    broker.get_equity_positions = AsyncMock(
        return_value=[SimpleNamespace(symbol="FER", quantity=-5)]
    )
    broker.cancel_open_orders = AsyncMock(return_value=0)
    broker.place_equity_order = AsyncMock(return_value=MagicMock(
        status="submitted", order_id="ord-2", fill_price=None,
    ))
    await _close(broker)
    broker.place_equity_order.assert_awaited_once()


# ── timeout: outcome unknown, then a retry window ────────────────────────────

@pytest.mark.asyncio
async def test_timeout_is_reported_as_outcome_unknown_and_blocks_retries():
    broker = _broker()
    timeout = asyncio.TimeoutError("IBKR request timed out after 30s")
    with patch("app.broker.ibkr_coordinator.ibkr_coordinator.submit",
               new=AsyncMock(side_effect=[
                   {"source": "refreshed", "orders": []},   # the order-book read
                   timeout,                                  # the PLACE_ORDER
               ])):
        with pytest.raises(CloseOutcomeUnknown) as ei:
            await _close(broker)
    assert "do not click Close twice" in str(ei.value)

    # The very next click must not cancel the first close and send another.
    broker2 = _broker()
    with pytest.raises(ClosePending) as ei2:
        await _close(broker2)
    assert "outcome is unconfirmed" in str(ei2.value)
    broker2.cancel_open_orders.assert_not_awaited()
    broker2.place_equity_order.assert_not_awaited()


@pytest.mark.asyncio
async def test_unconfirmed_window_expires():
    pr._unconfirmed_closes["FER"] = 0.0     # monotonic origin: long ago
    broker = _broker()
    await _close(broker)
    broker.place_equity_order.assert_awaited_once()
    assert "FER" not in pr._unconfirmed_closes


@pytest.mark.asyncio
async def test_unconfirmed_window_is_per_ticker():
    import time
    pr._unconfirmed_closes["FER"] = time.monotonic()
    broker = _broker(ticker="NVDA", qty=-65)
    await close_equity_trade(_trade("NVDA"), broker=broker, closed_by="manual")
    broker.place_equity_order.assert_awaited_once()


# ── concurrent clicks ────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_overlapping_close_of_same_ticker_is_refused_while_first_is_in_flight():
    gate = asyncio.Event()
    broker = _broker()

    async def slow_place(**kwargs):
        await gate.wait()
        return MagicMock(status="submitted", order_id="ord-3", fill_price=None)

    broker.place_equity_order = AsyncMock(side_effect=slow_place)

    first = asyncio.create_task(_close(broker))
    for _ in range(50):                      # let the first reach the broker call
        await asyncio.sleep(0)
        if "FER" in pr._closes_in_flight:
            break

    with pytest.raises(ClosePending) as ei:
        await _close(_broker())
    assert "already being submitted" in str(ei.value)

    gate.set()
    await first
    assert broker.place_equity_order.await_count == 1
    assert "FER" not in pr._closes_in_flight


@pytest.mark.asyncio
async def test_guard_is_released_after_a_normal_failure():
    broker = _broker()
    broker.place_equity_order = AsyncMock(
        return_value=MagicMock(status="rejected", order_id=None, fill_price=None)
    )
    with pytest.raises(RuntimeError):
        await _close(broker)
    assert "FER" not in pr._closes_in_flight
    # A rejected close is not "unconfirmed": the operator may try again.
    assert "FER" not in pr._unconfirmed_closes


# ── HTTP mapping on the route ────────────────────────────────────────────────

def test_route_maps_pending_to_409_and_unknown_to_504():
    import inspect

    from app.api.routes import trade_desk

    src = inspect.getsource(trade_desk.close_position)
    assert "except ClosePending" in src and "409" in src
    assert "except CloseOutcomeUnknown" in src and "504" in src
    # ClosePending subclasses RuntimeError, so it must be caught before the
    # generic RuntimeError -> 502 branch or the mapping would never fire.
    assert src.index("except ClosePending") < src.index("except RuntimeError")


def test_untracked_close_route_uses_the_same_guard():
    import inspect

    from app.api.routes import trade_desk

    src = inspect.getsource(trade_desk.close_untracked_position)
    assert "close_submission_guard" in src
    assert "except ClosePending" in src and "except CloseOutcomeUnknown" in src


def test_close_exceptions_subclass_runtimeerror_for_existing_callers():
    """position_rotation and other callers catch RuntimeError from a close;
    the new exceptions must not escape those handlers."""
    assert issubclass(ClosePending, RuntimeError)
    assert issubclass(CloseOutcomeUnknown, RuntimeError)
