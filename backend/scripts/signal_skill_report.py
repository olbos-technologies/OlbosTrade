"""
Did the equity scanner's signals do better than SPY, and did a higher confidence mean a better result?

Read-only: one READ ONLY query plus SPY's public price history. It prints totals only, and needs no new code in the running image:

    git show <commit>:backend/scripts/signal_skill_report.py | docker exec -i <backend container> python3 -

What it counts
  * One signal per ticker, direction and UTC day: the earliest, chosen without looking at what followed.
  * Only signals old enough that all of them have had their full 20 sessions. Newer ones that already have a result are the fast movers,
    and stops are nearer than targets, so counting them would make the signals look worse than they are.
  * A signal's result after COST, less what SPY did over the same sessions (the opposite for a SELL). Beating a rising market by being in it
    is not skill.

How sure it is
  Signals on one day move together, and a result spans up to 20 sessions, so neither signals nor days are independent. The history is cut
  into blocks of 20 sessions and only the block averages are compared (a t interval). Under MIN_BLOCKS blocks there is no verdict, whatever
  the numbers say. On simulated signals with no skill at all, question 1 still answered wrongly about 9 times in 100 (either way) and
  question 2 about 5, so one YES is a reason to look further, not proof. Two questions are asked, fixed in advance; the tables below them are description, not evidence.

Known to flatter: a stop is recorded as filled at its price even when the market gapped past it. Known to blur: prices are daily bars, SPY
is measured from the close of the signal's day, and the threshold for recording a signal has changed over time.
"""
from __future__ import annotations

import asyncio
import math
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timezone

import numpy as np
from scipy import stats

sys.path.insert(0, "/app")

HOLD = 20                      # signal_outcome_tracker.DEFAULT_MAX_HOLD_DAYS
COST = 0.0010                  # round trip, as a share of the price. An assumption, not a measurement.
MIN_BLOCKS = 6                 # about six months
MIN_DAYS_IN_BLOCK = 5
MIN_SIGNALS_TO_RANK = 5        # in one day
MAX_UNRESOLVED = 0.10
DECIDED = ("target_hit", "stop_hit", "expired")

SQL = """
    SELECT DISTINCT ON (ticker, action, (generated_at AT TIME ZONE 'UTC')::date)
           ticker, action, confidence, entry_price, exit_price, status, generated_at, resolved_at
    FROM signal_outcomes
    WHERE asset_type = 'equity' AND action IN ('BUY', 'SELL')
    ORDER BY ticker, action, (generated_at AT TIME ZONE 'UTC')::date, generated_at, id
"""


def _day(moment: datetime) -> date:
    return (moment if moment.tzinfo is None else moment.astimezone(timezone.utc)).date()


def mature_days(sessions: list[date]) -> set[date]:
    """Sessions with HOLD finished sessions after them, plus one because the job that records results can run a day late."""
    return set(sessions[:-(HOLD + 1)])


def results(rows: list[dict], spy: dict[date, float]) -> tuple[list[dict], Counter]:
    sessions = sorted(spy)
    index = {d: i for i, d in enumerate(sessions)}
    mature = mature_days(sessions)
    kept, dropped = [], Counter()
    for r in rows:
        start = _day(r["generated_at"])
        if start not in index:
            dropped["not on a trading day"] += 1
        elif start not in mature:
            dropped["too recent"] += 1
        elif r["status"] not in DECIDED:
            dropped["no result recorded"] += 1
        elif r["exit_price"] is None or r["resolved_at"] is None or not float(r["entry_price"]) > 0 or _day(r["resolved_at"]) not in index:
            dropped["result incomplete"] += 1
        elif not math.isfinite(float(r["exit_price"])):       # a blank bar from the price source, stored as NaN; one spoils every average
            dropped["exit price is not a number"] += 1
        else:
            side = 1 if r["action"] == "BUY" else -1
            own = side * (float(r["exit_price"]) / float(r["entry_price"]) - 1) - COST
            market = side * (spy[_day(r["resolved_at"])] / spy[start] - 1)
            kept.append({"day": start, "block": index[start], "side": r["action"], "status": r["status"], "confidence": float(r["confidence"]),
                         "own": own, "excess": own - market, "ticker": r["ticker"]})
    first = min((k["block"] for k in kept), default=0)
    for k in kept:
        k["block"] = (k["block"] - first) // HOLD
    return kept, dropped


def daily(kept: list[dict]) -> tuple[dict, dict]:
    """Per day: (block, average excess) and (block, rank agreement between confidence and excess)."""
    by_day = defaultdict(list)
    for k in kept:
        by_day[k["day"]].append(k)
    excess, agreement = {}, {}
    for day, group in by_day.items():
        values = [k["excess"] for k in group]
        excess[day] = (group[0]["block"], float(np.mean(values)))
        scores = [k["confidence"] for k in group]
        if len(group) >= MIN_SIGNALS_TO_RANK and len(set(scores)) > 1 and len(set(values)) > 1:
            agreement[day] = (group[0]["block"], float(np.corrcoef(stats.rankdata(scores), stats.rankdata(values))[0, 1]))
    return excess, agreement


def interval(per_day: dict) -> dict:
    blocks = defaultdict(list)
    for block, value in per_day.values():
        blocks[block].append(value)
    means = [float(np.mean(v)) for v in blocks.values() if len(v) >= MIN_DAYS_IN_BLOCK]
    n = len(means)
    out = {"blocks": n, "mean": float(np.mean(means)) if n else math.nan, "low": math.nan, "high": math.nan}
    if n >= 2:
        half = float(stats.t.ppf(0.975, n - 1)) * float(np.std(means, ddof=1)) / math.sqrt(n)
        out |= {"low": out["mean"] - half, "high": out["mean"] + half}
    return out


def answer(found: dict, unresolved: float) -> str:
    if unresolved > MAX_UNRESOLVED:
        return "NO VERDICT: too many signals have no result recorded"
    if found["blocks"] < MIN_BLOCKS:
        return f"TOO EARLY: {found['blocks']} of {MIN_BLOCKS} separate periods"
    if found["low"] > 0:
        return "YES, on this history"
    if found["high"] < 0:
        return "NO, it did worse"
    return "NOT SHOWN: could be luck either way"


def report(rows: list[dict], spy: dict[date, float]) -> list[str]:
    kept, dropped = results(rows, spy)
    out = ["== Equity signals against SPY ==", f"signals, one per ticker, direction and day: {len(rows)}"]
    say = out.append
    say("left out: " + (", ".join(f"{k} {v}" for k, v in sorted(dropped.items())) or "none"))
    if not kept:
        return out + ["No signal old enough has a result, so there is nothing to measure."]
    missing = dropped["no result recorded"] + dropped["result incomplete"] + dropped["exit price is not a number"]
    unresolved = missing / (missing + len(kept))
    days = {k["day"] for k in kept}
    say(f"measured: {len(kept)} signals on {len(days)} days, {min(days)} to {max(days)}, {len({k['ticker'] for k in kept})} tickers")
    say(f"old enough but without a usable result: {unresolved:.1%}")
    say("results: " + ", ".join(f"{s} {n}" for s, n in sorted(Counter(k["status"] for k in kept).items())))

    excess, agreement = (interval(x) for x in daily(kept))
    say(f"-- 1. After costs, did the signals beat SPY?  {answer(excess, unresolved)}")
    say(f"   average per signal-day {excess['mean']:+.2%}, 95% range {excess['low']:+.2%} to {excess['high']:+.2%}, {excess['blocks']} periods")
    say(f"-- 2. Did a higher confidence mean a better result?  {answer(agreement, unresolved)}")
    say(f"   agreement {agreement['mean']:+.3f} (0 is none, 1 is perfect), 95% range {agreement['low']:+.3f} to {agreement['high']:+.3f}, "
        f"{agreement['blocks']} periods")

    def table(title: str, groups: dict) -> None:
        say(title)
        for name, part in groups.items():
            if part:
                say(f"   {name:<22} {len(part):>6} signals  made money {np.mean([k['own'] > 0 for k in part]):>4.0%}  "
                    f"average {np.mean([k['own'] for k in part]):+.2%}  against SPY {np.mean([k['excess'] for k in part]):+.2%}")
    low, high = np.quantile([k["confidence"] for k in kept], [1 / 3, 2 / 3])
    table("-- For description only --", {
        f"confidence to {low:.2f}": [k for k in kept if k["confidence"] <= low],
        "middle": [k for k in kept if low < k["confidence"] <= high],
        f"above {high:.2f}": [k for k in kept if k["confidence"] > high],
        "BUY": [k for k in kept if k["side"] == "BUY"], "SELL": [k for k in kept if k["side"] == "SELL"]})
    months = sorted({k["day"].strftime("%Y-%m") for k in kept})
    table("", {m: [k for k in kept if k["day"].strftime("%Y-%m") == m] for m in months})
    say(f"Costs are assumed at {COST:.2%} a round trip. This is a record of the past, not a forecast, and not approval to trade or sell signals.")
    return [line for line in out if line]


async def main() -> int:
    from sqlalchemy import text

    from app.core.database import AsyncSessionLocal
    from app.services.spy_scorecard import fetch_spy

    async with AsyncSessionLocal() as session:
        await session.execute(text("SET TRANSACTION READ ONLY"))
        await session.execute(text("SET LOCAL statement_timeout = 60000"))
        rows = [dict(r._mapping) for r in await session.execute(text(SQL))]
        await session.rollback()
    print("\n".join(report(rows, await fetch_spy(datetime.now(timezone.utc)))))
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
