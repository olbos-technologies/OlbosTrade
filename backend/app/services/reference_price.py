"""A current price whose age is known, for sizing the risk of an order that carries none.

The price and its trade time come from one record of one source, so a price cannot be paired with somebody else's clock.
Broker quotes are not used: IBKR's snapshot carries no trade time in this client (`Quote.timestamp` is when we asked), and the
account's delayed-frozen data can be yesterday's close. Anything missing, malformed, for another symbol or currency, too old or
from the future is None, and the caller must refuse rather than guess.
"""
from __future__ import annotations

import math
import time
from typing import Any, Optional
from urllib.parse import quote

import httpx

from app.utils.logger import get_logger

logger = get_logger(__name__)

MAX_AGE_SECONDS = 300          # a feed delayed by the usual 15 minutes is refused, not trusted
MAX_AHEAD_SECONDS = 60         # clock difference between the source and this host
TIMEOUT_SECONDS = 10.0
_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{}?range=1d&interval=1d"


def _number(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) and value > 0 else None


def judge(meta: Any, symbol: str, now: float) -> tuple[Optional[float], str]:
    """(price, why): the price only when it is this symbol's, in dollars, and was traded recently enough."""
    if not isinstance(meta, dict) or meta.get("symbol") != symbol or meta.get("currency") != "USD":
        return None, "not a dollar price for this symbol"
    price, traded_at = _number(meta.get("regularMarketPrice")), _number(meta.get("regularMarketTime"))
    if price is None or traded_at is None:
        return None, "no price with a trade time"
    age = now - traded_at
    if not -MAX_AHEAD_SECONDS <= age <= MAX_AGE_SECONDS:
        return None, f"trade time is {age:.0f}s old"
    return price, f"{age:.0f}s old"


async def fresh_reference_price(ticker: str) -> Optional[float]:
    """The last trade price of a US-listed stock, or None when it cannot be shown to be fresh."""
    symbol = ticker.strip().upper().replace(".", "-")         # the source writes share classes as BRK-B
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS, headers={"User-Agent": "Mozilla/5.0"}) as client:
            reply = await client.get(_URL.format(quote(symbol, safe="")))
            reply.raise_for_status()
            meta = reply.json()["chart"]["result"][0]["meta"]
    except Exception as exc:
        logger.warning("Reference price for %s: unavailable (%s)", ticker, type(exc).__name__)
        return None
    price, why = judge(meta, symbol, time.time())
    if price is None:
        logger.warning("Reference price for %s refused: %s", ticker, why)
    else:
        logger.info("Reference price for %s: %s", ticker, why)
    return price
