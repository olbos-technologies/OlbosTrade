"""Has OlbosTrade done better than the same money held in SPY?

OlbosTrade's side is the broker's own figure for the whole account, recorded every ten minutes in ``portfolio_snapshots`` (measured
values only, see guardrail_snapshot.py). Its change contains everything that really happened: open positions, commissions, slippage,
financing, inherited positions. It is not a sum of closed trades, which would leave out losses that are still open.

SPY's side is the adjusted close, so dividends are included. Both start with the same money (the desk's capital base) at the same close.

The account usually holds more than the desk may use. The desk is meant to be the only trader in it, so the rest is idle cash and adds
nothing but interest. How much was paid is not recorded, so the most it can have been is worked out and shown, and "ahead" has to hold
after taking all of it away, "behind" without taking any.

What this refuses to do: fill in a day that was not measured, compare against a price it could not read or an old one, or call a short or
lucky stretch a result. Cash movements are not recorded either. A live account can have them at any size, so it never gets a verdict. A
paper account cannot be paid into, only reset; a jump that large withholds the verdict and is named.

It only reads. It also runs by itself, without a deployment: ``docker exec -i <backend> python3 - < backend/app/services/spy_scorecard.py``
"""
from __future__ import annotations

import math
import time as _time
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Iterable, Optional
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
CLOSE = time(16, 0)
CLOSE_WINDOW = timedelta(minutes=30)       # a snapshot further from the close than this is not that day's value
SPY_SETTLED = time(16, 30)                 # before this the source's last daily bar can still be moving

MIN_SESSIONS = 60                          # about three months
MIN_CLOSED_TRADES = 30
MIN_T = 2.0                                # daily difference against its own noise; below this it is not told apart from luck
JUMP = 0.10                                # of the capital base, between two measured closes: an account reset until shown otherwise
IDLE_RATE = 0.05                           # a year; above what a broker paid on idle dollars in 2026, so the deduction is not too small
MAX_SESSIONS_BEHIND = 3                    # older than this is history, not a current result

_SPY_URL = "https://query1.finance.yahoo.com/v8/finance/chart/SPY?range=2y&interval=1d"
_SPY_TTL_SECONDS = 900
_spy_cache: tuple[float, dict[date, float]] = (0.0, {})


# ── pure ─────────────────────────────────────────────────────────────────────

def closing_values(rows: Iterable[tuple[datetime, Any, int]], sessions: Iterable[date]) -> tuple[dict[date, float], list[date]]:
    """({day: account value at the close}, days left out because the value looks frozen).

    `rows` are (timestamp, total_value, open_position_count); only days in `sessions` (when the market traded) count. The broker's account feed can die while reads keep succeeding; a value equal
    to the cent to the previous day's while positions were open is that, not a flat day.
    """
    sessions = set(sessions)
    nearest: dict[date, tuple[timedelta, float, int]] = {}
    for stamp, value, positions in rows:
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        et, value = stamp.astimezone(ET), float(value)
        gap = abs(et - datetime.combine(et.date(), CLOSE, tzinfo=ET))
        if et.date() in sessions and gap <= CLOSE_WINDOW and math.isfinite(value) and value > 0 and (et.date() not in nearest or gap < nearest[et.date()][0]):
            nearest[et.date()] = (gap, value, int(positions or 0))
    values, frozen, previous = {}, [], None
    for day in sorted(nearest):
        _gap, value, positions = nearest[day]
        if previous is not None and value == previous and positions > 0:
            frozen.append(day)
            continue
        values[day], previous = value, value
    return values, frozen


def finished_sessions(after: date, now: datetime) -> list[date]:
    """Exchange sessions later than `after` whose closing price is settled, from the calendar and not from any price source."""
    from app.utils.market_hours import _MARKET_HOLIDAYS

    et = now.astimezone(ET)
    last = et.date() if et.time() >= SPY_SETTLED else et.date() - timedelta(days=1)
    days = (after + timedelta(days=i) for i in range(1, (last - after).days + 1))
    return [d for d in days if d.weekday() < 5 and d.isoformat() not in _MARKET_HOLIDAYS]


def parse_spy(payload: Any, now: datetime) -> dict[date, float]:
    """{day: adjusted close} for finished sessions. Raises ValueError on anything that is not current SPY in dollars."""
    try:
        result = payload["chart"]["result"][0]
        meta, stamps = result["meta"], result["timestamp"]
        closes = result["indicators"]["adjclose"][0]["adjclose"]
    except (KeyError, IndexError, TypeError):
        raise ValueError("no SPY history in the answer") from None
    if meta.get("symbol") != "SPY" or meta.get("currency") != "USD" or len(stamps) != len(closes):
        raise ValueError("not SPY in dollars")
    et = now.astimezone(ET)
    last = et.date() if et.time() >= SPY_SETTLED else et.date() - timedelta(days=1)
    out = {}
    for stamp, close in zip(stamps, closes):
        day = datetime.fromtimestamp(stamp, ET).date()
        if day <= last and isinstance(close, (int, float)) and math.isfinite(close) and close > 0:
            out[day] = float(close)
    if not out:
        raise ValueError("no finished SPY session in the answer")
    if len(finished_sessions(max(out), now)) > 1:              # one is allowed: the source can be late with the newest bar
        raise ValueError(f"the SPY history ends on {max(out)}")
    return out


def _worst_fall(profits: list[float], base: float) -> float:
    """Largest fall from an earlier high, as a share of that high."""
    peak, worst = base, 0.0
    for profit in profits:
        equity = base + profit
        peak = max(peak, equity)
        worst = max(worst, 1 - equity / peak)
    return worst


def _t_statistic(desk: list[float], spy: list[float], base: float) -> Optional[float]:
    """Mean daily difference in return over its standard error; None when it cannot be computed."""
    diffs = []
    for i in range(1, len(desk)):
        before, before_spy = base + desk[i - 1], base + spy[i - 1]
        if before <= 0 or before_spy <= 0:
            return None
        diffs.append((desk[i] - desk[i - 1]) / before - (spy[i] - spy[i - 1]) / before_spy)
    if len(diffs) < 2:
        return None
    mean = sum(diffs) / len(diffs)
    spread = math.sqrt(sum((d - mean) ** 2 for d in diffs) / (len(diffs) - 1))
    return mean / (spread / math.sqrt(len(diffs))) if spread > 1e-12 else None


def build(values: dict[date, float], spy: dict[date, float], base: float, closed_trades: int, *, paper: bool, now: datetime,
          frozen: Iterable[date] = ()) -> dict:
    """The scorecard. `status` is not_started | cash_flows_unknown | out_of_date | unreliable | too_early | not_proven | ahead | behind."""
    if not (math.isfinite(base) and base > 0):
        raise ValueError("the capital base must be positive")
    days = sorted(set(values) & set(spy))
    if len(days) < 2:
        return {"status": "not_started", "sessions": len(days), "base": base, "closed_trades": closed_trades}
    first, last = days[0], days[-1]
    desk = [values[d] - values[first] for d in days]
    held = [base * (spy[d] / spy[first] - 1) for d in days]
    jumps = [d for before, now, d in zip(desk, desk[1:], days[1:]) if abs(now - before) > JUMP * base]
    expected = [d for d in spy if first <= d <= last]
    lead = desk[-1] - held[-1]
    idle = max(values[first] - base, 0.0)
    interest = [idle * IDLE_RATE * (d - first).days / 365 for d in days]
    t = _t_statistic(desk, held, base)
    t_least = _t_statistic([p - i for p, i in zip(desk, interest)], held, base)
    waiting = len(finished_sessions(last, now))
    if not paper:
        status = "cash_flows_unknown"
    elif jumps:
        status = "unreliable"
    elif waiting > MAX_SESSIONS_BEHIND:
        status = "out_of_date"
    elif len(days) < MIN_SESSIONS or closed_trades < MIN_CLOSED_TRADES:
        status = "too_early"
    elif t_least is not None and t_least >= MIN_T:
        status = "ahead"
    elif t is not None and t <= -MIN_T:
        status = "behind"
    else:
        status = "not_proven"
    return {
        "status": status, "base": base, "first_day": first.isoformat(), "last_day": last.isoformat(),
        "sessions": len(days), "sessions_missing": len(expected) - len(days), "sessions_behind": waiting,
        "frozen_days": [d.isoformat() for d in frozen if first <= d <= last], "jump_days": [d.isoformat() for d in jumps],
        "closed_trades": closed_trades, "min_sessions": MIN_SESSIONS, "min_closed_trades": MIN_CLOSED_TRADES,
        "desk": {"profit": round(desk[-1], 2), "return_pct": round(desk[-1] / base * 100, 2), "worst_fall_pct": round(_worst_fall(desk, base) * 100, 2)},
        "spy": {"profit": round(held[-1], 2), "return_pct": round(held[-1] / base * 100, 2), "worst_fall_pct": round(_worst_fall(held, base) * 100, 2)},
        "lead": round(lead, 2), "interest_up_to": round(interest[-1], 2), "t_statistic": round(t, 2) if t is not None else None,
        "curve": [{"day": d.isoformat(), "desk": round(a, 2), "spy": round(b, 2)} for d, a, b in zip(days, desk, held)],
    }


# ── reads ────────────────────────────────────────────────────────────────────

async def fetch_spy(now: datetime) -> dict[date, float]:
    global _spy_cache
    import httpx

    read_at, cached = _spy_cache
    if cached and _time.monotonic() - read_at < _SPY_TTL_SECONDS:
        return cached
    async with httpx.AsyncClient(timeout=15.0, headers={"User-Agent": "Mozilla/5.0"}) as client:
        reply = await client.get(_SPY_URL)
        reply.raise_for_status()
        history = parse_spy(reply.json(), now)
    _spy_cache = (_time.monotonic(), history)
    return history


async def load(session, org_id) -> dict:
    """Read the account history and the closed trades, fetch SPY, and compare. Raises when either side cannot be read."""
    from sqlalchemy import Time, cast, func, select

    from app.core.config import settings
    from app.models.risk_state import PortfolioSnapshot
    from app.models.trade import Trade
    from app.services.trade_attribution import ADOPTED_STRATEGY
    from app.services.trade_scope import owned_by

    at = cast(func.timezone("America/New_York", PortfolioSnapshot.timestamp), Time)
    rows = (await session.execute(
        select(PortfolioSnapshot.timestamp, PortfolioSnapshot.total_value, PortfolioSnapshot.open_position_count)
        .where(at.between(time(15, 30), time(16, 30)))
    )).all()
    now = datetime.now(timezone.utc)
    spy = await fetch_spy(now)
    values, frozen = closing_values((tuple(r) for r in rows), spy)
    closed = 0
    if values:
        since = datetime.combine(min(values), CLOSE, tzinfo=ET)
        closed = int((await session.execute(
            select(func.count(Trade.id)).where(owned_by(org_id), Trade.status == "closed", Trade.exit_date > since,
                                          Trade.strategy != ADOPTED_STRATEGY)      # inherited positions were nobody's decision
        )).scalar() or 0)
    base = float(settings.effective_trading_capital_base or settings.starting_capital)
    return build(values, spy, base, closed, paper=settings.is_paper_trading, now=now, frozen=frozen)


# ── by itself, on the server ─────────────────────────────────────────────────

VERDICT = {
    "not_started": "Not enough measured days to compare yet.",
    "cash_flows_unknown": "NO VERDICT: this is a live account, and deposits and withdrawals are not recorded.",
    "out_of_date": "NO VERDICT: the account history stopped too long ago.",
    "unreliable": "NO VERDICT: the account value jumped on the days below. An account reset looks like this.",
    "too_early": "TOO EARLY TO TELL.",
    "not_proven": "NOT PROVEN: the difference is no larger than ordinary luck.",
    "ahead": "AHEAD OF SPY, by more than ordinary luck explains so far.",
    "behind": "BEHIND SPY, by more than ordinary luck explains so far.",
}


def as_text(card: dict) -> str:
    out = [VERDICT[card["status"]]]
    if card["status"] == "not_started":
        return "\n".join(out + [f"measured days: {card['sessions']}"])
    money = lambda v: f"{'-' if v < 0 else '+'}${abs(v):,.2f}"
    out.append(f"{card['first_day']} to {card['last_day']}, starting with ${card['base']:,.0f}")
    for name, side in (("OlbosTrade", card["desk"]), ("SPY held", card["spy"])):
        out.append(f"  {name:<11} {money(side['profit']):>14}  {side['return_pct']:+.2f}%  worst fall {side['worst_fall_pct']:.2f}%")
    out.append(f"  difference  {money(card['lead']):>14}")
    if card["interest_up_to"]:
        out.append(f"  of OlbosTrade's result, up to ${card['interest_up_to']:,.2f} could be interest on money it does not use")
    out.append(f"trading days measured: {card['sessions']} ({card['min_sessions']} needed); missing {card['sessions_missing']}, "
               f"frozen {len(card['frozen_days'])}, not yet recorded {card['sessions_behind']}")
    out.append(f"closed trades: {card['closed_trades']} ({card['min_closed_trades']} needed); t = {card['t_statistic']}")
    if card["jump_days"]:
        out.append("jumps: " + ", ".join(card["jump_days"]))
    return "\n".join(out)


async def _main() -> None:
    from app.core.database import AsyncSessionLocal
    from app.services.trade_scope import designated_operator_id

    async with AsyncSessionLocal() as session:
        print(as_text(await load(session, designated_operator_id())))


if __name__ == "__main__":
    import asyncio
    asyncio.run(_main())
