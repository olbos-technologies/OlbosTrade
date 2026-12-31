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

Why it came out that way (ML-1, exploratory)

    git show <commit>:backend/scripts/signal_skill_report.py | docker exec -i <backend container> python3 - --diagnostics [--format json]

  Prints the report above unchanged, then splits its number by direction, outcome, confidence and so on. Every split uses the report's own
  weights (signals into days, days into periods, periods into the result), so each one adds up to the result, and the script fails if not.
  It describes the past. It tests nothing: many groups are shown, some will look good or bad by luck, and no verdict changes because of them.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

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
# The same signals, with what is known about each one.
DIAGNOSTIC_SQL = SQL.replace("generated_at, resolved_at\n", """generated_at, resolved_at,
           stop_price, target_price, days_to_resolve, max_favorable_pct, max_adverse_pct, mfe_full_pct, mae_full_pct, full_window_days,
           rsi, macd, bb_pct_b, volume_ratio, atr, regime, signal_engine_version
""")
COUNT_SQL = "SELECT count(*) FROM signal_outcomes WHERE asset_type = 'equity' AND action IN ('BUY', 'SELL')"


def _day(moment: datetime) -> date:
    return (moment if moment.tzinfo is None else moment.astimezone(timezone.utc)).date()


def mature_days(sessions: list[date]) -> set[date]:
    """Sessions with HOLD finished sessions after them, plus one because the job that records results can run a day late."""
    return set(sessions[:-(HOLD + 1)])


def excluded(r: dict, index: dict[date, int], mature: set[date]) -> str | None:
    """Why a signal cannot be measured, or None when it can."""
    start = _day(r["generated_at"])
    if start not in index:
        return "not on a trading day"
    if start not in mature:
        return "too recent"
    if r["status"] not in DECIDED:
        return "no result recorded"
    if r["exit_price"] is None or r["resolved_at"] is None or not float(r["entry_price"]) > 0 or _day(r["resolved_at"]) not in index:
        return "result incomplete"
    if not math.isfinite(float(r["exit_price"])):             # a blank bar from the price source, stored as NaN; one spoils every average
        return "exit price is not a number"
    return None


def results(rows: list[dict], spy: dict[date, float]) -> tuple[list[dict], Counter]:
    sessions = sorted(spy)
    index = {d: i for i, d in enumerate(sessions)}
    mature = mature_days(sessions)
    kept, dropped = [], Counter()
    for r in rows:
        reason = excluded(r, index, mature)
        if reason:
            dropped[reason] += 1
            continue
        start = _day(r["generated_at"])
        side = 1 if r["action"] == "BUY" else -1
        own = side * (float(r["exit_price"]) / float(r["entry_price"]) - 1) - COST
        market = side * (spy[_day(r["resolved_at"])] / spy[start] - 1)
        kept.append({"day": start, "block": index[start], "side": r["action"], "status": r["status"], "confidence": float(r["confidence"]),
                     "own": own, "market": market, "excess": own - market, "ticker": r["ticker"], "row": r})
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


def confidence_cuts(kept: list[dict]) -> tuple[float, float]:
    low, high = np.quantile([k["confidence"] for k in kept], [1 / 3, 2 / 3])
    return float(low), float(high)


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
    low, high = confidence_cuts(kept)
    table("-- For description only --", {
        f"confidence to {low:.2f}": [k for k in kept if k["confidence"] <= low],
        "middle": [k for k in kept if low < k["confidence"] <= high],
        f"above {high:.2f}": [k for k in kept if k["confidence"] > high],
        "BUY": [k for k in kept if k["side"] == "BUY"], "SELL": [k for k in kept if k["side"] == "SELL"]})
    months = sorted({k["day"].strftime("%Y-%m") for k in kept})
    table("", {m: [k for k in kept if k["day"].strftime("%Y-%m") == m] for m in months})
    say(f"Costs are assumed at {COST:.2%} a round trip. This is a record of the past, not a forecast, and not approval to trade or sell signals.")
    return [line for line in out if line]


# ── diagnostics: where the result comes from ─────────────────────────────────

NY = ZoneInfo("America/New_York")
UNKNOWN = "not recorded"
METADATA = ("regime", "signal_engine_version", "rsi", "macd", "bb_pct_b", "volume_ratio", "atr")
COST_SCENARIOS = (0.0, 0.0005, 0.0010, 0.0020, 0.0030)
PRICED_EARLY = ("evening before", "before the open")
TOLERANCE_BPS = 1e-6


def _number(value) -> float | None:
    """A usable number, or None. Missing is never zero."""
    if value is None:
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def _positive(value) -> float | None:
    value = _number(value)
    return value if value is not None and value > 0 else None


def _spread(values: list) -> dict:
    seen = [v for v in values if v is not None]
    p10, median, p90 = (float(q) for q in np.quantile(seen, [0.1, 0.5, 0.9])) if seen else (None, None, None)
    return {"measured": len(seen), "missing": len(values) - len(seen), "p10": p10, "median": median, "p90": p90}


def _mean(values: list) -> float | None:
    return float(np.mean(values)) if values else None


def _share(values: list) -> float | None:
    return float(np.mean([bool(v) for v in values])) if values else None


def _grouped(items: list, key) -> dict:
    groups = defaultdict(list)
    for x in items:
        groups[key(x)].append(x)
    return {k: groups[k] for k in sorted(groups, key=lambda g: (g == UNKNOWN, g))}


def signal_time(moment: datetime) -> str:
    """When the signal was made, by the clock in New York."""
    utc = moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
    here = utc.astimezone(NY)
    if here.date() < utc.astimezone(timezone.utc).date():
        return "evening before"
    return "before the open" if here.time() < time(9, 30) else "market hours" if here.time() < time(16) else "after the close"


def geometry(r: dict) -> dict:
    """Stop and target distances. None when a price is missing or on the wrong side of the entry."""
    side = 1 if r["action"] == "BUY" else -1
    entry, stop, target, atr = (_positive(r[k]) for k in ("entry_price", "stop_price", "target_price", "atr"))
    risk = side * (entry - stop) if entry and stop else None
    reward = side * (target - entry) if entry and target else None
    wrong = (risk is not None and risk <= 0) or (reward is not None and reward <= 0)
    risk, reward = (x if x is not None and x > 0 else None for x in (risk, reward))
    return {"risk": risk / entry if risk else None, "reward": reward / entry if reward else None, "wrong_side": wrong,
            "stop_atr": risk / atr if risk and atr else None, "target_atr": reward / atr if reward and atr else None,
            "reward_to_risk": reward / risk if risk and reward else None}


def _atr_band(value: float | None) -> str:
    return UNKNOWN if value is None else "10+ ATR" if value >= 10 else f"{round(value * 2) / 2:4.1f} ATR"


def weights(kept: list[dict]) -> list[float]:
    """Each signal's share of the reported average: equal periods, equal days inside a period, equal signals inside a day."""
    per_day = Counter(k["day"] for k in kept)
    days = defaultdict(set)
    for k in kept:
        days[k["block"]].add(k["day"])
    counted = {b for b, d in days.items() if len(d) >= MIN_DAYS_IN_BLOCK}
    return [1 / (len(counted) * len(days[k["block"]]) * per_day[k["day"]]) if k["block"] in counted else 0.0 for k in kept]


def _group(name: str, part: list[dict]) -> dict:
    """One line of a breakdown. Averages use the report's weights; `per_signal_excess` is the plain average in its last table."""
    total = math.fsum(k["w"] for k in part)
    periods = _grouped([k for k in part if k["w"]], lambda k: k["block"])
    behind = sum(math.fsum(k["w"] * k["excess"] for k in p) < 0 for p in periods.values())

    def average(field: str) -> float | None:
        return math.fsum(k["w"] * k[field] for k in part) / total if total else None
    return {"group": name, "signals": len(part), "trading_days": len({k["day"] for k in part}), "periods": len(periods), "periods_behind": behind,
            "weight": total, "return": average("own"), "benchmark": average("market"), "excess": average("excess"),
            "contribution_bps": 1e4 * math.fsum(k["w"] * k["excess"] for k in part), "per_signal_excess": _mean([k["excess"] for k in part])}


def _confidence_group(k: dict, cuts: tuple[float, float]) -> str:
    return "1 low" if k["confidence"] <= cuts[0] else "3 high" if k["confidence"] > cuts[1] else "2 middle"


def attribution(kept: list[dict], cuts: tuple[float, float]) -> dict:
    splits = {
        "direction": lambda k: k["side"], "outcome": lambda k: k["status"], "confidence": lambda k: _confidence_group(k, cuts),
        "regime": lambda k: k["row"]["regime"] or UNKNOWN, "month": lambda k: k["day"].strftime("%Y-%m"),
        "engine_version": lambda k: k["row"]["signal_engine_version"] or UNKNOWN,
        "stop_distance": lambda k: _atr_band(k["geometry"]["stop_atr"]), "target_distance": lambda k: _atr_band(k["geometry"]["target_atr"]),
        "signal_time": lambda k: signal_time(k["row"]["generated_at"]),
    }
    overall = _group("all", kept)
    official = interval(daily(kept)[0])

    def part_bps(value) -> float | None:
        return 1e4 * math.fsum(k["w"] * value(k) for k in kept) if overall["weight"] else None
    return {
        "overall": overall,
        "signals_without_weight": sum(not k["w"] for k in kept),
        "components_bps": {"stock_move": part_bps(lambda k: k["own"] + COST), "cost": part_bps(lambda k: COST), "benchmark": part_bps(lambda k: k["market"])},
        "cost_scenarios": [{"round_trip_bps": c * 1e4, "assumed_in_report": c == COST, "excess": official["mean"] + COST - c,
                            "low": official["low"] + COST - c, "high": official["high"] + COST - c} for c in COST_SCENARIOS],
        "breakdowns": {name: [_group(g, part) for g, part in _grouped(kept, key).items()] for name, key in splits.items()},
    }


def reconcile(kept: list[dict], found: dict) -> dict:
    """Every breakdown must rebuild the number the report itself computed, before any rounding."""
    official = interval(daily(kept)[0])["mean"]
    if not math.isfinite(official):
        return {"ok": None, "official_excess": None, "largest_gap_bps": None, "tolerance_bps": TOLERANCE_BPS}
    sums = [math.fsum(g["contribution_bps"] for g in groups) for groups in found["breakdowns"].values()]
    parts = found["components_bps"]
    sums += [found["overall"]["contribution_bps"], parts["stock_move"] - parts["cost"] - parts["benchmark"]]
    gap = max(abs(x - official * 1e4) for x in sums)
    counted = all(sum(g["signals"] for g in groups) == len(kept) for groups in found["breakdowns"].values())
    return {"ok": gap <= TOLERANCE_BPS and counted, "official_excess": official, "largest_gap_bps": gap, "tolerance_bps": TOLERANCE_BPS}


# ── diagnostics: confidence ──────────────────────────────────────────────────

def _rsi_zone(value) -> str:
    """The scoring engine's own RSI zones: buying an oversold stock is a different setup from buying a rising one."""
    value = _number(value)
    return UNKNOWN if value is None else "oversold" if value < 35 else "overbought" if value > 65 else "between"


def _gap(kept: list[dict], cuts: tuple[float, float], key) -> dict:
    """High less low confidence, compared only inside groups that hold both, and weighted by how much each group can say."""
    ends = [k for k in kept if _confidence_group(k, cuts) != "2 middle"]
    total, weight, used = 0.0, 0.0, 0
    for part in _grouped(ends, key).values():
        high = [k["excess"] for k in part if _confidence_group(k, cuts) == "3 high"]
        low = [k["excess"] for k in part if _confidence_group(k, cuts) == "1 low"]
        if high and low:
            w = len(high) * len(low) / (len(high) + len(low))
            total, weight, used = total + w * (float(np.mean(high)) - float(np.mean(low))), weight + w, used + len(part)
    return {"gap": total / weight if weight else None, "coverage": used / len(ends) if ends else 0.0}


def _ranking(kept: list[dict]) -> dict:
    found = interval(daily(kept)[1])
    ranked = few = flat = 0
    for part in _grouped(kept, lambda k: k["day"]).values():
        if len(part) < MIN_SIGNALS_TO_RANK:
            few += 1
        elif len({k["confidence"] for k in part}) < 2 or len({k["excess"] for k in part}) < 2:
            flat += 1
        else:
            ranked += 1
    return found | {"days_ranked": ranked, "days_too_few_signals": few, "days_nothing_to_rank": flat}


def confidence_view(kept: list[dict], cuts: tuple[float, float]) -> dict:
    controls = {
        "everything": lambda k: "", "direction": lambda k: k["side"], "month": lambda k: k["day"].strftime("%Y-%m"),
        "regime": lambda k: k["row"]["regime"] or UNKNOWN, "same day": lambda k: k["day"].isoformat(),
        "direction and month": lambda k: k["side"] + k["day"].strftime("%Y-%m"), "direction and same day": lambda k: k["side"] + k["day"].isoformat(),
        "same stock": lambda k: k["ticker"], "engine version": lambda k: k["row"]["signal_engine_version"] or UNKNOWN,
        "setup (RSI zone)": lambda k: k["side"] + _rsi_zone(k["row"]["rsi"]), "stop size": None,
    }
    sizes = [k["geometry"]["risk"] for k in kept if k["geometry"]["risk"]]
    edges = np.quantile(sizes, [0.25, 0.5, 0.75]) if sizes else np.array([])
    controls["stop size"] = lambda k: str(int(np.searchsorted(edges, k["geometry"]["risk"]))) if k["geometry"]["risk"] else UNKNOWN
    gaps = [{"within": name} | _gap(kept, cuts, key) for name, key in controls.items()]
    by_period = [g for p in _grouped([k for k in kept if k["w"]], lambda k: k["block"]).values() if (g := _gap(p, cuts, lambda k: "")["gap"]) is not None]
    raw = gaps[0]["gap"]
    for g in gaps:
        g["share_left"] = g["gap"] / raw if g["gap"] is not None and raw else None
    gaps[0] |= {"periods": len(by_period), "periods_behind": sum(g < 0 for g in by_period), "by_period": by_period}

    days = _grouped(kept, lambda k: k["day"])
    same = sum(n for part in days.values() for n in Counter(k["confidence"] for k in part).values() if n > 1)
    groups = []
    for name, part in _grouped(kept, lambda k: _confidence_group(k, cuts)).items():
        risk = [k["geometry"]["risk"] for k in part]
        groups.append({
            "group": name, "signals": len(part), "trading_days": len({k["day"] for k in part}), "buy_share": _share([k["side"] == "BUY" for k in part]),
            "stop_hit": _share([k["status"] == "stop_hit" for k in part]), "target_hit": _share([k["status"] == "target_hit" for k in part]),
            "stop_distance_median": _spread(risk)["median"], "result_in_r": _mean([k["own"] / r for k, r in zip(part, risk) if r]),
            "per_signal_excess": _mean([k["excess"] for k in part])})

    def scores(key) -> list[dict]:
        out = []
        for name, part in _grouped(kept, key).items():
            values = [k["confidence"] for k in part]
            labels = Counter(_confidence_group(k, cuts) for k in part)
            out.append({"group": name, "signals": len(part), "lowest": min(values), "highest": max(values), "low_share": labels["1 low"] / len(part),
                        "high_share": labels["3 high"] / len(part)} | {q: v for q, v in _spread(values).items() if q in ("p10", "median", "p90")})
        return out
    limits = [
        "The score is a share of points for and against, not a measured chance of success. It adds trend points (price against its averages, MACD) "
        "and reversal points (oversold or overbought), so a high score does not mean one kind of setup.",
        "The minimum score for recording a signal is a setting (0.28, 0.45 or 0.62 by mode) and is not stored with the signal. A change shows only "
        "as a jump in the lowest score by month.",
        "The order-flow part of the score and the points behind each signal are not stored, so the score cannot be rebuilt or taken apart here.",
        "The engine version changes only when someone raises it, so one version can cover more than one behaviour.",
        "Nothing about signals under the recording threshold is known. The low group is the lowest recorded, not the lowest scored.",
    ]
    biggest, smallest = max(g["signals"] for g in groups), min(g["signals"] for g in groups)
    if len(groups) < 3 or biggest > 1.1 * smallest:
        limits.insert(0, "Tied scores fall on the cut points, so the groups are not equal thirds.")
    return {
        "cuts": {"low_up_to": cuts[0], "high_above": cuts[1]}, "groups": groups, "high_minus_low": gaps,
        "rank_agreement": {"all": _ranking(kept)} | {side: _ranking([k for k in kept if k["side"] == side]) for side in ("BUY", "SELL")},
        "ties": {"signals_sharing_a_score_that_day": same / len(kept),
                 "distinct_scores_per_day_median": float(np.median([len({k["confidence"] for k in p}) for p in days.values()]))},
        "by_regime": scores(lambda k: k["row"]["regime"] or UNKNOWN), "by_month": scores(lambda k: k["day"].strftime("%Y-%m")),
        "by_engine_version": scores(lambda k: k["row"]["signal_engine_version"] or UNKNOWN), "limits": limits,
    }


# ── diagnostics: stops, targets, data ────────────────────────────────────────

def _excursions(kept: list[dict], up: str, down: str, complete: bool) -> list[dict]:
    out = []
    for name, part in _grouped(kept, lambda k: k["status"]).items():
        rows = [(k, _number(k["row"][up]), _number(k["row"][down])) for k in part
                if not complete or (_number(k["row"]["full_window_days"]) or 0) >= HOLD]
        rows = [(k["geometry"], u, d) for k, u, d in rows if u is not None and d is not None]
        line = {"group": name, "signals": len(part), "measured": len(rows), "coverage": len(rows) / len(part), "mfe_median": _spread([u for _, u, _ in rows])["median"],
                "mae_median": _spread([d for _, _, d in rows])["median"], "mfe_in_r_median": _spread([u / g["risk"] for g, u, _ in rows if g["risk"]])["median"],
                "mae_in_r_median": _spread([d / g["risk"] for g, _, d in rows if g["risk"]])["median"]}
        if complete:                       # both compared a hair inside the level, because the stored moves are rounded to 0.01%
            line |= {"reached_target_distance": _share([u >= g["reward"] - 5e-5 for g, u, _ in rows if g["reward"]]),
                     "reached_stop_distance": _share([-d >= g["risk"] - 5e-5 for g, _, d in rows if g["risk"]])}
        out.append(line)
    return out


def exits_view(kept: list[dict]) -> dict:
    expired = [k for k in kept if k["status"] == "expired"]
    stops, targets = (sum(k["status"] == s for k in kept) for s in ("stop_hit", "target_hit"))
    ratio = _spread([k["geometry"]["reward_to_risk"] for k in kept])
    return {
        "days_to_outcome": [{"group": s, "signals": len(part)} | _spread([_number(k["row"]["days_to_resolve"]) for k in part])
                            for s, part in sorted(_grouped(kept, lambda k: k["status"]).items(), key=lambda x: ("stop_hit", "target_hit", "expired").index(x[0]))],
        "reward_to_risk": ratio, "stop_in_atr": _spread([k["geometry"]["stop_atr"] for k in kept]), "target_in_atr": _spread([k["geometry"]["target_atr"] for k in kept]),
        "stop_distance": _spread([k["geometry"]["risk"] for k in kept]),
        "target_first_share": targets / (stops + targets) if stops + targets else None,
        "target_first_needed": 1 / (1 + ratio["median"]) if ratio["median"] else None,
        "expired": {"signals": len(expired), "made_money": _share([k["own"] > 0 for k in expired]), "return": _mean([k["own"] for k in expired]),
                    "excess": _mean([k["excess"] for k in expired])},
        "excursions_until_resolved": _excursions(kept, "max_favorable_pct", "max_adverse_pct", complete=False),
        "excursions_full_window": _excursions(kept, "mfe_full_pct", "mae_full_pct", complete=True),
    }


def timing_view(kept: list[dict], spy: dict[date, float]) -> dict:
    """A signal made before the open is priced at the previous close, but the report starts SPY at the close that follows. Measure what that does."""
    sessions = sorted(spy)
    index = {d: i for i, d in enumerate(sessions)}
    moved, early = [], 0
    for k in kept:
        excess = k["excess"]
        if signal_time(k["row"]["generated_at"]) in PRICED_EARLY:
            early += 1
            start, end, side = sessions[max(index[k["day"]] - 1, 0)], _day(k["row"]["resolved_at"]), 1 if k["side"] == "BUY" else -1
            excess = k["own"] - side * (spy[end] / spy[start] - 1)
        moved.append(k | {"excess": excess})
    official, aligned = interval(daily(kept)[0]), interval(daily(moved)[0])
    return {"signals_priced_a_session_early": early, "share": early / len(kept), "official_excess": official["mean"], "aligned_excess": aligned["mean"],
            "aligned_low": aligned["low"], "aligned_high": aligned["high"]}


def data_view(rows: list[dict], spy: dict[date, float], kept: list[dict], dropped: Counter, total_recorded: int) -> dict:
    index = {d: i for i, d in enumerate(sorted(spy))}
    mature = mature_days(sorted(spy))
    off = [_day(r["generated_at"]) for r in rows if _day(r["generated_at"]) not in index]
    first, last = min(_day(r["generated_at"]) for r in rows), max(spy)
    weekdays = (first + timedelta(days=i) for i in range((last - first).days + 1))
    judged = [(r, excluded(r, index, mature)) for r in rows]
    blank = [r for r, why in judged if why == "exit price is not a number"]
    finished = [r for r, why in judged if why in (None, "exit price is not a number")]

    def where(key) -> list[dict]:
        return [{"group": g, "blank": (n := sum(not math.isfinite(float(r["exit_price"])) for r in part)), "finished": len(part), "share": n / len(part)}
                for g, part in _grouped(finished, key).items()]
    landed = Counter(_day(r["resolved_at"]) for r in blank)
    return {
        "recorded": total_recorded, "unique": len(rows), "duplicates_excluded": total_recorded - len(rows), "excluded": dict(sorted(dropped.items())), "usable": len(kept),
        "on_a_weekend": sum(d.weekday() >= 5 for d in off), "on_a_weekday_without_spy": sum(d.weekday() < 5 and d <= last for d in off),
        "newer_than_spy": sum(d.weekday() < 5 and d > last for d in off),
        "weekdays_without_spy": [d.isoformat() for d in weekdays if d.weekday() < 5 and d not in index],
        "missing_in_usable": {f: sum((not k["row"][f]) if f in ("regime", "signal_engine_version") else _number(k["row"][f]) is None for k in kept) for f in METADATA},
        "stop_or_target_missing": sum(k["geometry"]["risk"] is None or k["geometry"]["reward"] is None for k in kept) - sum(k["geometry"]["wrong_side"] for k in kept),
        "stop_or_target_on_the_wrong_side": sum(k["geometry"]["wrong_side"] for k in kept),
        "exit_price_not_positive": sum(float(k["row"]["exit_price"]) <= 0 for k in kept),
        "resolved_before_made": sum(_day(k["row"]["resolved_at"]) < k["day"] for k in kept),
        "blank_prices": {
            "signals": len(blank), "tickers": len({r["ticker"] for r in blank}), "signal_days": len({_day(r["generated_at"]) for r in blank}),
            "resolution_days": len(landed), "largest_share_on_one_resolution_day": max(landed.values()) / len(blank) if blank else None,
            "by_month": where(lambda r: _day(r["generated_at"]).strftime("%Y-%m")), "by_direction": where(lambda r: r["action"]), "by_outcome": where(lambda r: r["status"]),
        },
    }


def _clean(x):
    """NaN has no place in JSON, and the last bits of a float are noise."""
    if isinstance(x, dict):
        return {k: _clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_clean(v) for v in x]
    if isinstance(x, float):
        return round(x, 12) if math.isfinite(x) else None
    return x


def diagnose(rows: list[dict], spy: dict[date, float], total_recorded: int) -> dict:
    kept, dropped = results(rows, spy)
    for k, w in zip(kept, weights(kept)):
        k |= {"w": w, "geometry": geometry(k["row"])}
    out = {"schema": "signal-diagnostics/1", "exploratory": True,
           "method": {"hold_sessions": HOLD, "round_trip_cost_bps": COST * 1e4, "min_periods": MIN_BLOCKS, "min_days_in_period": MIN_DAYS_IN_BLOCK,
                      "max_unresolved": MAX_UNRESOLVED, "spy_last_session": max(spy).isoformat()},
           "data_quality": data_view(rows, spy, kept, dropped, total_recorded) if rows else {"recorded": total_recorded, "unique": 0, "usable": 0}}
    if not kept:
        return _clean(out | {"original": {"report": report(rows, spy)}, "attribution": None, "reconciliation": {"ok": None}})
    missing = dropped["no result recorded"] + dropped["result incomplete"] + dropped["exit price is not a number"]
    unresolved = missing / (missing + len(kept))
    excess, agreement = (interval(x) for x in daily(kept))
    cuts = confidence_cuts(kept)
    found = attribution(kept, cuts)
    return _clean(out | {
        "original": {"report": report(rows, spy), "beat_spy": excess | {"answer": answer(excess, unresolved)},
                     "confidence_ranks_results": agreement | {"answer": answer(agreement, unresolved)}},
        "attribution": found, "reconciliation": reconcile(kept, found), "confidence": confidence_view(kept, cuts), "exits": exits_view(kept),
        "benchmark_timing": timing_view(kept, spy)})


def diagnostics_json(d: dict) -> str:
    return json.dumps(d, indent=2, sort_keys=True, allow_nan=False)


def _show(value, kind: str = "%") -> str:
    if value is None:
        return "-"
    return {"%": f"{value:+.2%}", "share": f"{value:.0%}", "x": f"{value:.2f}", "bps": f"{value:+.1f}", "n": f"{value:.0f}"}[kind]


def diagnostics_text(d: dict) -> str:
    out = list(d["original"]["report"])
    say = out.append
    q, a = d["data_quality"], d["attribution"]
    say("")
    say("== EXPLORATORY DIAGNOSTICS: where the result comes from. Not a verdict, and not a reason to trade ==")
    if a is None:
        say("There is nothing to attribute: no signal can be measured yet.")
        return "\n".join(out)
    r = d["reconciliation"]
    say("Reconciliation: " + ("not possible, no period has enough days" if r["ok"] is None else
                              f"{'OK' if r['ok'] else 'FAILED'}, every breakdown rebuilds {_show(r['official_excess'])} (largest gap {r['largest_gap_bps']:.1e} bps)"))
    say(f"{a['signals_without_weight']} signals are in periods with under {MIN_DAYS_IN_BLOCK} days. They are counted but carry no weight, as in the report.")

    p = a["components_bps"]
    say("-- What the result is made of, in bps --")
    say(f"   the stocks' moves {_show(p['stock_move'], 'bps')}, less assumed cost {_show(p['cost'], 'bps')}, less SPY {_show(p['benchmark'], 'bps')} = {_show(a['overall']['contribution_bps'], 'bps')}")
    say("-- If a round trip cost something else --")
    for c in a["cost_scenarios"]:
        say(f"   {c['round_trip_bps']:>4.0f} bps: {_show(c['excess'])}, range {_show(c['low'])} to {_show(c['high'])}{'  (assumed in the report)' if c['assumed_in_report'] else ''}")

    say("-- Breakdowns. Averages use the report's weights; bps add up to the total; 'plain' is the unweighted average per signal --")
    say(f"   {'':<22}{'signals':>8}{'days':>6}{'periods':>8}{'behind':>7}{'weight':>8}{'return':>9}{'SPY':>9}{'excess':>9}{'bps':>8}{'plain':>9}")
    for name, groups in a["breakdowns"].items():
        say(f"  {name.replace('_', ' ')}")
        for g in groups:
            say(f"   {g['group']:<22}{g['signals']:>8}{g['trading_days']:>6}{g['periods']:>8}{g['periods_behind']:>7}{_show(g['weight'], 'share'):>8}{_show(g['return']):>9}"
                f"{_show(g['benchmark']):>9}{_show(g['excess']):>9}{_show(g['contribution_bps'], 'bps'):>8}{_show(g['per_signal_excess']):>9}")

    c = d["confidence"]
    say(f"-- Confidence: low is up to {c['cuts']['low_up_to']:.2f}, high is above {c['cuts']['high_above']:.2f} --")
    for g in c["groups"]:
        say(f"   {g['group']:<9}{g['signals']:>6} signals on {g['trading_days']} days, BUY {_show(g['buy_share'], 'share')}, stop hit {_show(g['stop_hit'], 'share')}, target hit "
            f"{_show(g['target_hit'], 'share')}, stop distance {_show(g['stop_distance_median'])}, average {_show(g['result_in_r'], 'x')} R, against SPY {_show(g['per_signal_excess'])}")
    first = c["high_minus_low"][0]
    say(f"   High less low, against SPY. High was behind in {first['periods_behind']} of {first['periods']} periods: {', '.join(_show(x) for x in first['by_period'])}")
    for g in c["high_minus_low"]:
        say(f"     compared within {g['within']:<24}{_show(g['gap']):>8}  ({_show(g['share_left'], 'share')} of the gap left, uses {_show(g['coverage'], 'share')} of the signals)")
    for name, x in c["rank_agreement"].items():
        mean = "-" if x["mean"] is None else f"{x['mean']:+.3f}"
        band = "-" if x["low"] is None else f"{x['low']:+.3f} to {x['high']:+.3f}"
        say(f"   rank agreement within a day, {name:<5}{mean}, range {band}, {x['blocks']} periods; {x['days_ranked']} days ranked, {x['days_too_few_signals']} with under "
            f"{MIN_SIGNALS_TO_RANK} signals, {x['days_nothing_to_rank']} with nothing to rank")
    say(f"   {_show(c['ties']['signals_sharing_a_score_that_day'], 'share')} of signals share their score with another that day; a day has {c['ties']['distinct_scores_per_day_median']:.0f} different scores (median)")
    for title, key in (("regime", "by_regime"), ("month", "by_month"), ("engine version", "by_engine_version")):
        say(f"   scores by {title}")
        for g in c[key]:
            say(f"     {g['group']:<22}{g['signals']:>6}  lowest {g['lowest']:.2f}  p10 {g['p10']:.2f}  median {g['median']:.2f}  p90 {g['p90']:.2f}  highest {g['highest']:.2f}  "
                f"low group {_show(g['low_share'], 'share')}, high group {_show(g['high_share'], 'share')}")
    out.extend(f"   limit: {note}" for note in c["limits"])

    e = d["exits"]
    say("-- Stops and targets --")
    for g in e["days_to_outcome"]:
        say(f"   {g['group']:<11}{g['signals']:>6} signals, sessions to get there: median {_show(g['median'], 'n')}, p10 {_show(g['p10'], 'n')}, p90 {_show(g['p90'], 'n')} ({g['missing']} not recorded)")
    for title, key, kind in (("reward to risk", "reward_to_risk", "x"), ("stop distance in ATR", "stop_in_atr", "x"), ("target distance in ATR", "target_in_atr", "x"), ("stop distance", "stop_distance", "%")):
        g = e[key]
        say(f"   {title}: median {_show(g['median'], kind)}, p10 {_show(g['p10'], kind)}, p90 {_show(g['p90'], kind)} ({g['missing']} cannot be measured)")
    say(f"   Of signals that reached either one, {_show(e['target_first_share'], 'share')} reached the target first; {_show(e['target_first_needed'], 'share')} is break-even before costs at the median ratio. "
        "The nearer stop has a head start inside 20 sessions, so a shortfall is not by itself proof of bad signals.")
    x = e["expired"]
    say(f"   expired: {x['signals']} signals, made money after costs {_show(x['made_money'], 'share')}, average {_show(x['return'])}, against SPY {_show(x['excess'])}")
    for title, key in (("Best and worst move UNTIL IT RESOLVED (cut off at the stop or target)", "excursions_until_resolved"), (f"Best and worst move over ALL {HOLD} SESSIONS (complete measurements only)", "excursions_full_window")):
        say(f"   {title}")
        for g in e[key]:
            extra = "" if "reached_target_distance" not in g else (f"; reached the target distance {_show(g['reached_target_distance'], 'share')}, the stop distance {_show(g['reached_stop_distance'], 'share')}")
            say(f"     {g['group']:<11}{g['measured']:>6} measured ({_show(g['coverage'], 'share')}), best {_show(g['mfe_median'])} ({_show(g['mfe_in_r_median'], 'x')} R), worst {_show(g['mae_median'])} "
                f"({_show(g['mae_in_r_median'], 'x')} R){extra}")
    say("   These are the best and worst points. They do not say which came first, so they cannot show that a wider stop would have done better: that needs a replay.")

    t = d["benchmark_timing"]
    say("-- When the signal was made, and where SPY starts --")
    say(f"   {t['signals_priced_a_session_early']} signals ({_show(t['share'], 'share')}) were made before the open and are priced at the previous close, while the report starts SPY a session later.")
    say(f"   Starting SPY at the previous close for those: {_show(t['aligned_excess'])}, range {_show(t['aligned_low'])} to {_show(t['aligned_high'])}. The report says {_show(t['official_excess'])}, and that stays the official number.")
    say("   For those signals the first session's move is in the price but was never checked against the stop or target, so some stops were really passed a day earlier.")

    say("-- Data --")
    say(f"   recorded {q['recorded']}, repeats of the same stock, direction and day {q['duplicates_excluded']}, unique {q['unique']}, usable {q['usable']}")
    say("   left out: " + (", ".join(f"{k} {v}" for k, v in q["excluded"].items()) or "none"))
    say(f"   made on a weekend {q['on_a_weekend']}, on a weekday without SPY {q['on_a_weekday_without_spy']}, newer than the last SPY session {q['newer_than_spy']}; "
        f"weekdays without SPY: {', '.join(q['weekdays_without_spy']) or 'none'}")
    say("   missing in usable signals: " + ", ".join(f"{k} {v}" for k, v in q["missing_in_usable"].items()))
    say(f"   stop or target missing {q['stop_or_target_missing']}, on the wrong side {q['stop_or_target_on_the_wrong_side']}; exit price not positive {q['exit_price_not_positive']}; "
        f"resolved before it was made {q['resolved_before_made']}")
    b = q["blank_prices"]
    say(f"   blank exit prices: {b['signals']} signals in {b['tickers']} stocks, made on {b['signal_days']} days, ending on {b['resolution_days']} days; "
        f"the busiest of those holds {_show(b['largest_share_on_one_resolution_day'], 'share')}")
    for key in ("by_month", "by_direction", "by_outcome"):
        say("     " + ", ".join(f"{g['group']} {g['blank']} of {g['finished']} ({g['share']:.1%})" for g in b[key]))
    say("Many groups are shown, so some will look good or bad by luck. Anything found here has to be tested on signals made after today.")
    return "\n".join(out)


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="signal_skill_report", description="Did the equity signals beat SPY? Read-only.")
    parser.add_argument("--diagnostics", action="store_true", help="also show where the result comes from (exploratory)")
    parser.add_argument("--format", choices=("text", "json"), default="text", help="json needs --diagnostics")
    args = parser.parse_args(argv)
    if args.format == "json" and not args.diagnostics:
        parser.error("--format json needs --diagnostics")

    from sqlalchemy import text

    from app.core.database import AsyncSessionLocal
    from app.services.spy_scorecard import fetch_spy

    async with AsyncSessionLocal() as session:
        await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY" if args.diagnostics else "SET TRANSACTION READ ONLY"))
        await session.execute(text("SET LOCAL statement_timeout = 60000"))
        rows = [dict(r._mapping) for r in await session.execute(text(DIAGNOSTIC_SQL if args.diagnostics else SQL))]
        recorded = int((await session.execute(text(COUNT_SQL))).scalar()) if args.diagnostics else 0
        await session.rollback()
    spy = await fetch_spy(datetime.now(timezone.utc))
    if not args.diagnostics:
        print("\n".join(report(rows, spy)))
        return 0
    found = diagnose(rows, spy, recorded)
    print(diagnostics_json(found) if args.format == "json" else diagnostics_text(found))
    return 1 if found["reconciliation"]["ok"] is False else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
