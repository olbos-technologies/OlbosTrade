"""Which open positions have a stop at the broker that would really close them.

Read-only and pure: it compares rows already read, and never places, changes or cancels an order.

`symbol` on a broker order is the underlying for options too, so sharing a ticker proves nothing. A stop protects a stock
position only when it is a working STK order on the closing side, and the shares still to fill cover the whole position.
Anything else is reported as a gap, with the reason:

  none         no stop on this ticker could close the position
  partial      stops exist, but for fewer shares than are held
  unconfirmed  a stop exists on the ticker, but this data cannot prove it belongs to the position. Always so for options:
               a trade row does not record the broker's contract id, and an order does not carry the strike.
"""
from __future__ import annotations

from typing import Any, Iterable

WORKING = frozenset({"PreSubmitted", "Submitted"})   # active at the broker; PendingCancel, Inactive and the rest are not
CLOSING_SIDE = {"equity_long": "SELL", "equity_short": "BUY"}
OPTION_TYPES = frozenset({"OPT", "BAG", "FOP"})
TOLERANCE = 1e-6


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _shares(stops: Iterable[dict]) -> float:
    """Shares the stops can still close. Stops in one one-cancels-the-other group share the same shares, so only the largest counts."""
    groups: dict[Any, float] = {}
    for i, o in enumerate(stops):
        key = o.get("oca_group") or i
        groups[key] = max(groups.get(key, 0.0), float(o["remaining"]))
    return sum(groups.values())


def stop_gaps(trades: Iterable[Any], orders: Iterable[dict]) -> tuple[list[dict], list[str]]:
    """(positions whose stop is missing, partial or unconfirmed; tickers whose every open position is fully covered)."""
    working = [o for o in orders
               if o.get("is_protective") and (o.get("remaining") or 0) > 0 and _text(o.get("status")) in WORKING]

    # Several rows can make up one holding, and the broker's stops cover the holding, not a row.
    holdings: dict[tuple[str, str], list[Any]] = {}
    for t in trades:
        ticker = _text(t.underlying).upper()
        if ticker:
            holdings.setdefault((ticker, _text(t.spread_type).lower()), []).append(t)

    gaps: list[dict] = []
    covered: dict[str, bool] = {}
    for (ticker, spread_type), rows in holdings.items():
        is_stock = spread_type.startswith("equity")
        types = {"STK"} if is_stock else OPTION_TYPES
        stops = [o for o in working
                 if _text(o.get("symbol")).upper() == ticker and _text(o.get("sec_type")).upper() in types]
        held = sum(abs(t.quantity or 0) for t in rows)
        side = CLOSING_SIDE.get(spread_type)
        shares = None
        if side and held:
            stops = [o for o in stops if _text(o.get("action")).upper() == side]
            shares = _shares(stops)
        if not stops:
            reason = "none"
        elif shares is None:
            reason = "unconfirmed"
        else:
            reason = "partial" if shares < held - TOLERANCE else None
        covered[ticker] = covered.get(ticker, True) and reason is None
        if reason:
            gaps += [{
                "ticker": ticker,
                "asset_type": "equity" if is_stock else "options",
                "reason": reason,
                "quantity": t.quantity,
                "spread_type": t.spread_type,
                # Adopted positions never had a bracket submitted for them, which explains the gap rather than leaving it
                # looking like a lost order.
                "adopted_from_broker": (t.strategy or "") == "adopted_untracked",
            } for t in rows]
    return gaps, sorted(k for k, ok in covered.items() if ok)
