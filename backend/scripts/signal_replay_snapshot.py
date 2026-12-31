"""
Save the recorded equity signals and daily prices in one file, so signal_replay.py can study them without a database or a network.

ML-1, PR 2. Run it in the backend container and send its output to a private file. It only reads:

    docker exec -i <backend container> python3 - < signal_replay_snapshot.py > snapshot.json.gz

One read-only transaction for the signals (the same ones as signal_skill_report.py), then the public daily price history of each stock and SPY.
The file names stocks and signals. Keep it on the server and out of any repository. Nothing about accounts, positions or orders is read.

A stock whose prices cannot be read is listed in the file, never guessed. Without SPY there is no file.
"""
from __future__ import annotations

import asyncio
import gzip
import json
import math
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone


sys.path.insert(0, "/app")

SCHEMA = "signal-replay-snapshot/1"
PRICE_BASIS = "split-adjusted, dividends not removed, with a dividend-adjusted close"
COLUMNS = ("Open", "High", "Low", "Close", "Adj Close")
PAUSE = 0.2                    # seconds between stocks, to be polite to the source

# The same two reads as signal_skill_report.py --diagnostics. A test keeps them equal.
SQL = """
    SELECT DISTINCT ON (ticker, action, (generated_at AT TIME ZONE 'UTC')::date)
           ticker, action, confidence, entry_price, exit_price, status, generated_at, resolved_at,
           id, stop_price, target_price, days_to_resolve, max_favorable_pct, max_adverse_pct, mfe_full_pct, mae_full_pct, full_window_days,
           rsi, macd, bb_pct_b, volume_ratio, atr, regime, signal_engine_version
    FROM signal_outcomes
    WHERE asset_type = 'equity' AND action IN ('BUY', 'SELL')
    ORDER BY ticker, action, (generated_at AT TIME ZONE 'UTC')::date, generated_at, id
"""
COUNT_SQL = "SELECT count(*) FROM signal_outcomes WHERE asset_type = 'equity' AND action IN ('BUY', 'SELL')"


def _ticker(name: str):
    import yfinance as yf
    return yf.Ticker(name)


def _plain(value):
    if isinstance(value, datetime):
        return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat()
    if value is None or isinstance(value, (int, str)):
        return value
    return str(value)          # decimals and ids: exact, and NaN stays the word NaN


def _prices(name: str, first: date, sessions: list[date]) -> tuple[list, list]:
    """Finished sessions only: today's bar is still moving while the market is open."""
    frame = _ticker(name).history(start=first.isoformat(), end=(sessions[-1] + timedelta(days=1)).isoformat(), auto_adjust=False, actions=True)
    finished, bars, splits = set(sessions), [], []
    for stamp, row in frame.iterrows():
        day = stamp.date()
        if row["Stock Splits"]:
            splits.append([day.isoformat(), float(row["Stock Splits"])])
        values = [float(row[c]) for c in COLUMNS]
        if day in finished and all(math.isfinite(v) for v in values):
            bars.append([day.isoformat(), *values])
    if not bars:
        raise ValueError("no prices")
    return bars, splits


async def _signals() -> tuple[list[dict], int]:
    from sqlalchemy import text

    from app.core.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        try:
            await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
            await session.execute(text("SET LOCAL statement_timeout = 60000"))
            rows = [{k: _plain(v) for k, v in r._mapping.items()} for r in await session.execute(text(SQL))]
            return rows, int((await session.execute(text(COUNT_SQL))).scalar())
        finally:
            await session.rollback()


async def capture(now: datetime) -> dict:
    from app.services.spy_scorecard import finished_sessions

    signals, recorded = await _signals()
    first = min(date.fromisoformat(r["generated_at"][:10]) for r in signals) - timedelta(days=10)
    sessions = finished_sessions(first, now)
    names = ["SPY"] + sorted({r["ticker"] for r in signals} - {"SPY"})
    bars, splits, failed = {}, {}, []
    for n, name in enumerate(names, 1):
        for attempt in (1, 2):
            try:
                bars[name], found = await asyncio.to_thread(_prices, name, first, sessions)
                if found:
                    splits[name] = found
                break
            except Exception as exc:          # the kind only: a network error can carry an address
                if attempt == 1:
                    time.sleep(PAUSE * 10)
                    continue
                if name == "SPY":
                    raise ValueError("SPY could not be read") from None
                failed.append(name)
                print(f"no prices for one stock ({type(exc).__name__})", file=sys.stderr)
        time.sleep(PAUSE)
        if n % 25 == 0:
            print(f"{n} of {len(names)} price histories read", file=sys.stderr)
    return {"schema": SCHEMA, "captured_at": now.isoformat(), "timezone": "America/New_York", "source": "Yahoo Finance daily bars", "price_basis": PRICE_BASIS,
            "sessions": [d.isoformat() for d in sessions], "signals": signals, "recorded": recorded, "bars": bars, "splits": splits, "failed": failed}


async def main(out, now: datetime | None = None) -> int:
    try:
        snap = await capture(now or datetime.now(timezone.utc))
        data = gzip.compress(json.dumps(snap, allow_nan=False).encode(), mtime=0)
    except Exception as exc:
        reason = str(exc) if str(exc) == "SPY could not be read" else type(exc).__name__
        print(f"signal snapshot failed: {reason}. No file was written and nothing was changed.", file=sys.stderr)
        return 1
    out.write(data)
    out.flush()
    print(f"saved {len(snap['signals'])} signals and {len(snap['bars'])} price histories, {len(snap['failed'])} could not be read, {len(data) // 1024} KB", file=sys.stderr)
    return 0


if __name__ == "__main__":
    # Standard output carries the file, so anything else that prints goes to standard error.
    raw = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    sys.exit(asyncio.run(main(raw)))
