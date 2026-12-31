"""
Replay the recorded equity signals on frozen daily prices, to separate which stocks were chosen, when they were entered and how they were left.

ML-1, PR 2. Offline: it reads one snapshot file and nothing else. Run it in a container with no network:

    docker run --rm -i --network none -v <folder with these scripts>:/work:ro --entrypoint python3 <backend image> /work/signal_replay.py - < snapshot.json.gz

The snapshot comes from signal_replay_snapshot.py. It names stocks, so it stays on the server. What this prints is totals only.

What it does, in order
  1. Repeats the outcome tracker on the same prices and compares every signal with its record. A difference it can explain is named. The
     comparisons that rest on the recorded plan use only signals it can repeat, and are withheld if too many cannot be explained.
  2. Entry at a price someone could have had: the first open after the signal, for the stock and for SPY. Held to the close of session 1, 5, 10
     and 20 with no stop and no target. Session 20 was chosen in advance as the one that counts.
  3. The same entry with the recorded stop and target distances, against the plain 20-session hold.
  4. The same final close, entered one session later.

  Every comparison is between two versions of the same signals, on the report's own days and periods. Those left out are counted, and the
  official number is shown for exactly the signals used.

What it does not do: look for a better stop, target or score. Nothing is searched. Everything here is history that has been looked at before, so
anything it suggests has to be frozen and tested on signals made afterwards.

Known limits: daily bars do not say what came first inside a day. A stock left at its stop during a session is compared with SPY's close that day.
Prices are the source's own later record and can differ from what the tracker saw. Short selling is free here, which it is not.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import math
import pathlib
import sys
from bisect import bisect_left, bisect_right
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import signal_skill_report as skill  # noqa: E402  (the official sample, weights, interval and verdict)

SCHEMA = "signal-replay-snapshot/1"
PRICE_BASIS = "split-adjusted, dividends not removed, with a dividend-adjusted close"
HOLD, COST = skill.HOLD, skill.COST
HORIZONS = (1, 5, 10, 20)
PRIMARY = 20
MIN_REPLAYED = 0.8              # under this the replayed signals may not stand for the rest
MAX_NOT_UNDERSTOOD = 0.05       # above this the exit and entry-price comparisons are withheld
SAME_PRICE = 0.001              # a recorded entry this close to a close came from it
WRONG_BASIS = 0.05              # further than this from anything traded that day, the two prices are not in the same units
RULES = {"recorded rule": {}, "gaps fill at the open": {"fill": "open"}, "gaps at the open, target first in doubt": {"fill": "open", "first": "target"}}
NOT_ANSWERED = (
    "Whether any of this holds on new signals. Every number here comes from history that was already looked at.",
    "Whether another stop, target or score would do better. Nothing else was tried, on purpose.",
    "What happened inside a day. That needs quotes from the time of each signal.",
    "What it would cost to borrow a stock to sell it, or what a real order would have got.",
)


class BadSnapshot(ValueError):
    """The input cannot be used, so there is no answer. Better than an answer to another question."""


# ── the snapshot ─────────────────────────────────────────────────────────────

def _need(ok: bool, message: str) -> None:
    if not ok:
        raise BadSnapshot(message)


def _moment(text: str) -> datetime:
    value = datetime.fromisoformat(text)
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _bar(values: list) -> tuple | None:
    """(open, high, low, close, adjusted close), or None when it cannot be a real day. The source rounds, hence the hair of room."""
    if len(values) != 5 or not all(isinstance(v, (int, float)) and math.isfinite(v) and v > 0 for v in values):
        return None
    o, h, l, c, _ = values
    room = h * 1e-6
    return tuple(float(v) for v in values) if l <= min(o, c) + room and max(o, c) <= h + room else None


DECIMALS = ("confidence", "entry_price", "exit_price", "stop_price", "target_price", "max_favorable_pct", "max_adverse_pct", "mfe_full_pct", "mae_full_pct", "rsi", "macd",
            "bb_pct_b", "volume_ratio", "atr")


def check(snap: dict) -> dict:
    """The snapshot with real types, or BadSnapshot. A bad bar becomes a missing one. Nothing is filled in."""
    _need(snap.get("schema") == SCHEMA, f"the schema is not {SCHEMA}")
    _need(snap.get("price_basis") == PRICE_BASIS, "the price basis is not the one this replay expects")
    _need(snap.get("timezone") == "America/New_York", "the time zone is not New York")
    _need(bool(snap.get("signals")), "there are no signals")
    captured = _moment(snap["captured_at"])
    sessions = sorted({date.fromisoformat(d) for d in snap["sessions"]})
    bars, bad = {}, 0
    for ticker, lines in snap["bars"].items():
        good = {}
        for day, *values in lines:
            bar = _bar(values)
            if bar:
                good[date.fromisoformat(day)] = bar
            else:
                bad += 1
        bars[ticker] = good
    spy = bars.get("SPY") or {}
    _need(bool(spy), "there are no SPY prices")
    _need(max(spy) <= captured.astimezone(skill.NY).date(), "it holds prices from after it was captured")
    # One late session is normal for the source. Weekends and a holiday fit inside five days.
    _need(sum(d > max(spy) for d in sessions) <= 1 and (captured.date() - max(spy)).days <= 5, f"SPY prices end on {max(spy)}, too long before it was captured")
    rows = [r | {k: Decimal(str(r[k])) if r[k] is not None else None for k in DECIMALS}
            | {k: _moment(r[k]) if r[k] else None for k in ("generated_at", "resolved_at")} for r in snap["signals"]]
    text = json.dumps({k: snap[k] for k in ("sessions", "bars", "splits")} | {"signals": sorted(snap["signals"], key=lambda r: str(r["id"]))}, sort_keys=True)
    return {"rows": rows, "recorded": snap["recorded"], "bars": bars, "bad_bars": bad, "sessions": sessions, "captured_at": captured, "source": snap["source"],
            "spy_close": {d: b[4] for d, b in spy.items()}, "failed": set(snap["failed"]), "sha256": hashlib.sha256(text.encode()).hexdigest(),
            "splits": {t: [(date.fromisoformat(d), ratio) for d, ratio in s] for t, s in snap["splits"].items()}}


# ── one signal ───────────────────────────────────────────────────────────────

def _at(day: date, clock: time) -> datetime:
    return datetime.combine(day, clock, tzinfo=skill.NY)


def entry_index(moment: datetime, sessions: list[date]) -> int | None:
    """The first session that opens after the signal."""
    i = bisect_left(sessions, moment.astimezone(skill.NY).date())
    if i < len(sessions) and _at(sessions[i], time(9, 30)) <= moment:
        i += 1
    return i if i < len(sessions) else None


def walk(bars: list[tuple], side: int, stop: float, target: float, fill: str = "barrier", first: str = "stop") -> dict:
    """Follow (open, high, low, close) bars to the stop, the target or the last allowed session.

    With the defaults this is the tracker's rule: the stop wins a day that touches both, and either is filled at its own price. `fill="open"` fills a
    gap at the open instead, and lets an open beyond a level settle which came first. `first` decides only the days that nothing can settle.
    """
    for n, (o, h, l, c, *_) in enumerate(bars[:HOLD], 1):
        stopped, reached = (l <= stop, h >= target) if side > 0 else (h >= stop, l <= target)
        gap_stop, gap_target = side * (o - stop) <= 0, side * (o - target) >= 0
        settled = fill == "open" and (gap_stop or gap_target)
        ambiguous = stopped and reached and not settled
        if stopped and reached:
            stopped = gap_stop if settled else first == "stop"
            reached = not stopped
        if stopped or reached:
            level, gapped = (stop, gap_stop) if stopped else (target, gap_target)
            return {"status": "stop_hit" if stopped else "target_hit", "price": o if gapped and fill == "open" else level, "sessions": n, "gapped": gapped, "ambiguous": ambiguous}
        if n == HOLD:
            return {"status": "expired", "price": c, "sessions": n, "gapped": False, "ambiguous": False}
    return {"status": "unfinished", "price": None, "sessions": len(bars), "gapped": False, "ambiguous": False}


def recovered(bars: list[tuple], found: dict, side: int, stop: float, target: float) -> bool:
    """After a stop, did the target trade on a strictly later day of the window? The same day cannot say."""
    return any((h >= target) if side > 0 else (l <= target) for _, h, l, *_ in bars[found["sessions"]:HOLD])


def _against_record(k: dict, bars: dict, side: int, plan: dict) -> str:
    """'same', or the name of the difference between the tracker's record and the same rule on these prices."""
    r = k["row"]
    later = [(d, b) for d, b in sorted(bars.items()) if d > k["day"]]
    again = walk([b for _, b in later], side, plan["stop"], plan["target"])
    if again["status"] != r["status"]:
        return "another outcome"
    if again["sessions"] != r["days_to_resolve"] or later[again["sessions"] - 1][0] != skill._day(r["resolved_at"]):       # the official SPY return ends on that date
        return "same outcome, another day"
    if abs(round(again["price"], 4) - float(r["exit_price"])) < 1e-9:
        return "same"
    _, high, low, *_ = later[again["sessions"] - 1][1]
    if again["status"] == "expired" and low * (1 - SAME_PRICE) <= float(r["exit_price"]) <= high * (1 + SAME_PRICE):
        return "expiry priced before the close"          # the tracker also runs while the market is open, and then reads an unfinished day
    return "same outcome and day, another price"


NO_USABLE_RESULT = ("no result recorded", "result incomplete", "exit price is not a number")        # old enough, as the report counts them
UNDERSTOOD = ("same", "expiry priced before the close")


def _entry_source(k: dict, bars: dict, sessions: list[date]) -> str:
    moment, price = k["row"]["generated_at"], float(k["row"]["entry_price"])
    here = moment.astimezone(skill.NY)
    done = bisect_right(sessions, here.date()) - 1
    if done >= 0 and _at(sessions[done], time(16)) > moment:
        done -= 1
    before = bars.get(sessions[done]) if done >= 0 else None
    today = bars.get(here.date())
    if skill.signal_time(moment) == "market hours" and today and today[2] * (1 - SAME_PRICE) <= price <= today[1] * (1 + SAME_PRICE):
        return "inside that day's range"
    if before and abs(price / before[3] - 1) <= SAME_PRICE:
        return "the close before"
    near = [b[3] for b in (before, today) if b]
    return "near, but neither" if near and min(abs(price / c - 1) for c in near) <= WRONG_BASIS else "wrong basis"


def _repeat(k: dict, seen: dict, first: date, sessions: list[date]) -> str:
    """Was the same stock and direction already recorded on the session before, or on the days between?"""
    i = bisect_left(sessions, k["day"])
    before = sessions[i - 1] if i else None
    if before is None or before < first:
        return "not known"
    return "repeat" if any(before <= d < k["day"] for d in seen[(k["ticker"], k["side"])]) else "new"


def move(series: list[tuple], side: int, begin: int = 0, n: int = HOLD, price: float | None = None) -> float:
    """From the open of session `begin` to `price` or the close of session n, dividends included, for someone on this side."""
    (o, _, _, c, a), (_, _, _, cn, an) = series[begin], series[n - 1]
    return side * (((cn if price is None else price) * an / cn) / (o * a / c) - 1)


def follow(k: dict, snap: dict, seen: dict, first: date) -> dict | str:
    """Every version of one signal, or the reason it cannot be replayed."""
    sessions, bars, spy = snap["sessions"], snap["bars"].get(k["ticker"]), snap["bars"]["SPY"]
    if not bars or k["ticker"] in snap["failed"]:
        return "no prices for the stock"
    if any(d > k["day"] for d, _ in snap["splits"].get(k["ticker"], [])):
        return "split since the signal"
    start = entry_index(k["row"]["generated_at"], sessions)
    window = sessions[start:start + HOLD] if start is not None else []
    if len(window) < HOLD or not all(d in bars and d in spy for d in window):
        return "a price is missing in the window"
    shape = skill.geometry(k["row"])
    if shape["risk"] is None or shape["reward"] is None:
        return "no usable stop or target"
    source = _entry_source(k, bars, sessions)
    if source == "wrong basis":
        return "recorded price does not match the stock's prices"

    side = 1 if k["side"] == "BUY" else -1
    path, market = [bars[d] for d in window], [spy[d] for d in window]

    def result(n: int, price: float | None = None, begin: int = 0) -> dict:
        stock, spy_move = move(path, side, begin, n, price), move(market, side, begin, n)
        return {"stock": stock, "market": spy_move, "excess": stock - spy_move - COST}

    entry, recorded = path[0][0], float(k["row"]["entry_price"])
    plan = {"stop": float(k["row"]["stop_price"]), "target": float(k["row"]["target_price"])}
    moved = {name: level + entry - recorded for name, level in plan.items()}        # the same dollars away from the new entry
    barrier = {}
    for name, rule in RULES.items():
        w = walk(path, side, moved["stop"], moved["target"], **rule)
        barrier[name] = w | result(w["sessions"], w["price"])
    return {
        "ticker": k["ticker"], "side": k["side"], "day": k["day"], "block": k["block"], "confidence": k["confidence"], "row": k["row"], "official": k["excess"],
        "record": _against_record(k, bars, side, plan), "entry_source": source, "repeat": _repeat(k, seen, first, sessions), "time": skill.signal_time(k["row"]["generated_at"]),
        "hold": {h: result(h) for h in HORIZONS}, "later": result(HOLD, begin=1), "barrier": barrier,
        "recovered": barrier["recorded rule"]["status"] == "stop_hit" and recovered(path, barrier["recorded rule"], side, **moved),
    }


# ── many signals ─────────────────────────────────────────────────────────────

def estimate(items: list[dict], due: int, level: bool = False) -> dict:
    """The report's own average and range for `excess`, and what is left of it without each period in turn.

    `due` is every signal old enough to have a result. When too many of them are not in `items`, there is no verdict, as in the report.
    """
    found = skill.interval(skill.daily(items)[0])
    out = {"signals": len(items), "days": len({k["day"] for k in items}), "periods": found["blocks"], "mean": found["mean"], "low": found["low"], "high": found["high"]}
    whole = [b for b in sorted({k["block"] for k in items}) if len({k["day"] for k in items if k["block"] == b}) >= skill.MIN_DAYS_IN_BLOCK]
    rest = [skill.interval(skill.daily([k for k in items if k["block"] != b])[0])["mean"] for b in whole] if len(whole) > 1 else []
    out |= {"without_each_period": rest, "fragile": any(x * found["mean"] <= 0 for x in rest), "answer": skill.answer(found, (due - len(items)) / due if due else 0.0)}
    if level:
        out["at_20_bps"] = found["mean"] + COST - 0.0020
    return out


def _as(paths: list[dict], value) -> list[dict]:
    return [{"day": p["day"], "block": p["block"], "confidence": p["confidence"], "excess": value(p)} for p in paths]


def compare(paths: list[dict], due: int, old, new) -> dict:
    """`new` less `old` for each signal. Costs are the same on both sides, so they drop out of the difference."""
    def part(field: str) -> float:
        return skill.interval(skill.daily(_as(paths, lambda p: new(p)[field] - old(p)[field]))[0])["mean"]
    return {"signals": len(paths), "from": estimate(_as(paths, lambda p: old(p)["excess"]), due, level=True), "to": estimate(_as(paths, lambda p: new(p)["excess"]), due, level=True),
            "difference": estimate(_as(paths, lambda p: new(p)["excess"] - old(p)["excess"]), due), "stock": part("stock"), "market": part("market")}


def by_group(paths: list[dict], value, cuts: tuple[float, float]) -> dict:
    """The primary result split a few ways that were chosen before looking, with the report's weights, so each split adds up to it."""
    items = [value(p) | {"own": value(p)["stock"] - COST, "path": p} | {k: p[k] for k in ("day", "block", "side", "confidence", "row")} for p in paths]
    for k, w in zip(items, skill.weights(items)):
        k["w"] = w
    splits = {
        "when it was made": lambda k: k["path"]["time"], "new or repeated": lambda k: k["path"]["repeat"], "new or repeated, and when": lambda k: f"{k['path']['repeat']}, {k['path']['time']}",
        "direction": lambda k: k["side"], "confidence": lambda k: skill._confidence_group(k, cuts), "regime": lambda k: k["row"]["regime"] or skill.UNKNOWN,
    }
    return {name: [skill._group(g, part) for g, part in skill._grouped(items, key).items()] for name, key in splits.items()}


def _holding(results: list[dict], sessions: list[int]) -> dict:
    """How long money was in use, and how bad the bad ones were, on the stock alone after costs."""
    net = sorted(r["stock"] - COST for r in results)
    worst = net[:max(1, math.ceil(len(net) * 0.05))]
    return {"sessions_held": float(np.mean(sessions)), "fifth_percentile": float(np.quantile(net, 0.05)), "worst_5_percent_average": float(np.mean(worst))}


def patterns(d: dict) -> list[str]:
    """What the brief said each pattern would suggest looking at next. Not findings."""
    out, s, c = [], d["simulated"], d["comparisons"]
    hold = s["hold"][str(PRIMARY)]
    barrier = s["barrier"]["recorded rule"] if s["barrier"] else None
    exits = c["exit_rules"]
    if hold["mean"] is not None:
        if hold["mean"] <= 0:
            out.append("Held for 20 sessions with no stop or target, the signals still do not beat SPY. Look at which stocks are chosen before changing exits.")
        elif exits and None not in (exits["from"]["mean"], exits["to"]["mean"]) and exits["to"]["mean"] <= 0 < exits["from"]["mean"]:      # the same signals on both sides
            out.append("Held for 20 sessions the signals are ahead, and with the stops and targets they are not. One exit rule at a time is worth isolating, at equal risk.")
    if any(x and x["difference"]["fragile"] for x in c.values()) or hold["fragile"]:
        out.append("At least one result changes sign when a single period is left out. Treat it as fragile.")
    if barrier and barrier["mean"] is not None and barrier["mean"] * s["barrier"]["gaps fill at the open"]["mean"] <= 0:
        out.append("The result with stops changes sign with the assumed fill on a gap. Treat it as fragile.")
    return out


def study(snap: dict) -> dict:
    kept, dropped = skill.results(snap["rows"], snap["spy_close"])
    wrong = skill._problems(snap["rows"], kept, snap["captured_at"])
    _need(not wrong, "it holds records that cannot be true: " + ", ".join(f"{name} {n}" for name, n in wrong.items()))
    kept.sort(key=lambda k: (k["day"], k["ticker"], k["side"]))
    seen: dict = {}
    for r in snap["rows"]:
        seen.setdefault((r["ticker"], r["action"]), []).append(skill._day(r["generated_at"]))
    first = min(skill._day(r["generated_at"]) for r in snap["rows"])
    followed = [follow(k, snap, seen, first) for k in kept]
    paths = [p for p in followed if isinstance(p, dict)]
    record = Counter(p["record"] for p in paths)
    unknown = sum(n for name, n in record.items() if name not in UNDERSTOOD)
    share = unknown / len(paths) if paths else None
    due = len(kept) + sum(dropped[reason] for reason in NO_USABLE_RESULT)
    withheld = share is not None and share > MAX_NOT_UNDERSTOOD
    out = {
        "schema": "signal-replay/1", "exploratory": True, "limitations": [skill.AUTHORITY, *NOT_ANSWERED],
        "provenance": {"snapshot_sha256": snap["sha256"], "captured_at": snap["captured_at"].isoformat(), "source": snap["source"], "price_basis": PRICE_BASIS,
                       "estimator_version": skill.ESTIMATOR_VERSION, "spy_dates": [min(snap["spy_close"]).isoformat(), max(snap["spy_close"]).isoformat()],
                       "parameters": {"horizons": list(HORIZONS), "primary": PRIMARY, "hold_sessions": HOLD, "round_trip_cost_bps": COST * 1e4, "max_not_understood": MAX_NOT_UNDERSTOOD, "min_replayed": MIN_REPLAYED,
                                      "same_price": SAME_PRICE, "wrong_basis": WRONG_BASIS}},
        "coverage": {"recorded": snap["recorded"], "unique": len(snap["rows"]), "excluded_by_the_report": dict(sorted(dropped.items())), "measured": len(kept), "replayed": len(paths),
                     "not_replayed": dict(sorted(Counter(p for p in followed if isinstance(p, str)).items())), "bad_bars": snap["bad_bars"], "stocks_not_read": len(snap["failed"]),
                     "recorded_entry": dict(sorted(Counter(p["entry_source"] for p in paths).items()))},
        "observed": {"official": estimate(kept, due, level=True), "same_signals": estimate(_as(paths, lambda p: p["official"]), due, level=True)},
        "reproduction": {"compared": len(paths), "same": record["same"], "understood": sum(record[u] for u in UNDERSTOOD[1:]), "not_understood": unknown, "not_understood_share": share,
                         "limit": MAX_NOT_UNDERSTOOD, "reasons": {name: n for name, n in sorted(record.items()) if name != "same"}},
        "exit_comparison_withheld": withheld, "simulated": None, "comparisons": None, "patterns": [], "_paths": paths,
    }
    if not paths:
        return out
    cuts = skill.confidence_cuts(kept)
    known = [p for p in paths if p["record"] in UNDERSTOOD]
    use = known if known and not withheld else []

    def hold(p: dict) -> dict:
        return p["hold"][PRIMARY]

    def rule(p: dict) -> dict:
        return p["barrier"]["recorded rule"]
    stopped = [p for p in use if rule(p)["status"] == "stop_hit"]
    out["simulated"] = {
        "hold": {str(h): estimate(_as(paths, lambda p: p["hold"][h]["excess"]), due, level=True) for h in HORIZONS},
        "hold_by_group": by_group(paths, hold, cuts),
        "hold_rank_agreement": {name: skill._ranking(_as([p for p in paths if name in ("all", p["side"])], lambda p: hold(p)["excess"])) for name in ("all", "BUY", "SELL")},
        "barrier": {name: estimate(_as(use, lambda p: p["barrier"][name]["excess"]), due, level=True) for name in RULES} if use else None,
        "holding": {"hold": _holding([hold(p) for p in paths], [PRIMARY] * len(paths))} | ({name: _holding([p["barrier"][name] for p in use], [p["barrier"][name]["sessions"] for p in use]) for name in RULES} if use else {}),
        "outcomes": dict(sorted(Counter(rule(p)["status"] for p in use).items())),
        "gapped_through_the_stop": {"stopped": len(stopped), "at_the_open": sum(rule(p)["gapped"] for p in stopped), "share": sum(rule(p)["gapped"] for p in stopped) / len(stopped) if stopped else None},
        "days_that_touched_both": sum(rule(p)["ambiguous"] for p in use),
        "stopped_then_target": {"stopped": len(stopped), "reached_target_later": sum(p["recovered"] for p in stopped), "share": sum(p["recovered"] for p in stopped) / len(stopped) if stopped else None},
    }
    out["comparisons"] = {
        "entry_price": compare(use, due, lambda p: {"excess": p["official"], "stock": _recorded(p)[0], "market": _recorded(p)[1]}, rule) if use else None,
        "exit_rules": compare(use, due, hold, rule) if use else None,
        "one_session_later": compare(paths, due, hold, lambda p: p["later"]),
    }
    out["patterns"] = patterns(out)
    return out


def _recorded(p: dict) -> tuple[float, float]:
    """The recorded stock move and, from the official result, the SPY move that went with it."""
    side = 1 if p["side"] == "BUY" else -1
    stock = side * (float(p["row"]["exit_price"]) / float(p["row"]["entry_price"]) - 1)
    return stock, stock - COST - p["official"]


# ── output ───────────────────────────────────────────────────────────────────

def _public(d: dict) -> dict:
    return skill._clean({k: v for k, v in d.items() if not k.startswith("_")})


def as_json(d: dict) -> str:
    return json.dumps(_public(d), indent=2, sort_keys=True, allow_nan=False)


def _line(name: str, x: dict) -> str:
    show = skill._show
    return (f"   {name:<44}{x['signals']:>6}  {show(x['mean']):>7}  range {show(x['low'])} to {show(x['high'])}"
            + (f"  at 20 bps {show(x['at_20_bps'])}" if "at_20_bps" in x else "") + ("  FRAGILE" if x["fragile"] else ""))


def text(d: dict) -> str:
    d = _public(d)
    show = skill._show
    out: list[str] = []
    say = out.append
    c, r, o, p = d["coverage"], d["reproduction"], d["observed"], d["provenance"]
    say("== EXPLORATORY REPLAY on frozen daily prices. Not a verdict, and not a reason to trade ==")
    say(f"snapshot {p['snapshot_sha256'][:12]}, captured {p['captured_at']}, {p['source']}, SPY to {p['spy_dates'][1]}")
    say("-- What was recorded --")
    say(_line("the report's own number, all signals", o["official"]))
    say(_line("the same, for the signals replayed here", o["same_signals"]))
    say(f"   {o['official']['answer']}")
    say(f"   measured {c['measured']}, replayed {c['replayed']}; not replayed: " + (", ".join(f"{k} {n}" for k, n in c["not_replayed"].items()) or "none"))
    if c["measured"] and c["replayed"] / c["measured"] < MIN_REPLAYED:
        say(f"   WARNING: only {show(c['replayed'] / c['measured'], 'share')} of the measured signals could be replayed. They may not stand for the rest.")
    say(f"   bars that could not be real {c['bad_bars']}, stocks with no prices {c['stocks_not_read']}")
    say("   the recorded entry price was: " + (", ".join(f"{k} {n}" for k, n in c["recorded_entry"].items()) or "-"))
    if d["simulated"] is None:
        say("There is nothing to replay.")
        return "\n".join(out)
    say("-- Does the replay repeat the record? --")
    say(f"   {r['same']} of {r['compared']} exactly, {r['understood']} with a known reason, {r['not_understood']} not explained ({show(r['not_understood_share'], 'share')}, limit {show(r['limit'], 'share')})")
    for name, n in r["reasons"].items():
        say(f"     {name}: {n}")
    if d["exit_comparison_withheld"]:
        say("   WITHHELD: too many records cannot be explained, so nothing that rests on the recorded stops and targets is shown.")
    elif r["not_understood"]:
        say("   The signals not explained are left out of everything that rests on the recorded stops and targets.")

    s, x = d["simulated"], d["comparisons"]
    say("== SIMULATED. Entry at the first open after the signal, for the stock and for SPY. Against SPY, after the assumed cost ==")
    say("-- 1. Which stocks: held to the close, no stop, no target --")
    for h in HORIZONS:
        say(_line(f"session {h}" + (" (chosen in advance)" if h == PRIMARY else ""), s["hold"][str(h)]))
    say(f"   {s['hold'][str(PRIMARY)]['answer'].replace('have no result recorded', 'are missing from the replay')}")
    say(f"   Session {PRIMARY}, split. Each split adds up to the result in bps; 'behind' counts periods")
    for name, groups in s["hold_by_group"].items():
        say(f"    {name}")
        for g in groups:
            say(f"     {g['group']:<30}{g['signals']:>6}  behind {g['periods_behind']} of {g['periods']}  weight {show(g['weight'], 'share'):>4}  against SPY {show(g['excess']):>7}  {show(g['contribution_bps'], 'bps'):>7} bps")
    for name, k in s["hold_rank_agreement"].items():
        mean, low, high = ("-" if k[v] is None else f"{k[v]:+.3f}" for v in ("mean", "low", "high"))
        say(f"   does a higher score rank better within a day, {name}: {mean}, range {low} to {high}")
    if x["exit_rules"]:
        say("-- 2. How they were left: the recorded stop and target distances, from the new entry --")
        for name in RULES:
            say(_line(name, s["barrier"][name]))
        e = x["exit_rules"]
        say(_line("the plain 20-session hold, same signals", e["from"]))
        say(_line("stops and targets less the plain hold", e["difference"]))
        say(f"     of which the stocks {show(e['stock'])}, less SPY {show(e['market'])}, because SPY is held for a different time. A stop inside a day is matched with SPY's close that day.")
        g, t = s["gapped_through_the_stop"], s["stopped_then_target"]
        say(f"   outcomes: {', '.join(f'{k} {n}' for k, n in s['outcomes'].items())}; days that touched both levels {s['days_that_touched_both']}")
        say(f"   stops passed at the open: {g['at_the_open']} of {g['stopped']} ({show(g['share'], 'share')})")
        say(f"   stopped, then reached the target on a later day by session {HOLD}: {t['reached_target_later']} of {t['stopped']} ({show(t['share'], 'share')}). This alone does not show that a wider stop is better.")
        e = x["entry_price"]
        say("-- 3. The entry price: the record, then the same rule from the next open --")
        say(_line("as recorded", e["from"]))
        say(_line("the same rule from the next open", e["to"]))
        say(_line("difference", e["difference"]))
    e = x["one_session_later"]
    say("-- 4. One session later, same final close --")
    say(_line("entered one session later", e["to"]))
    say(_line("difference from the next open", e["difference"]))
    say(f"     of which the stocks {show(e['stock'])}, less SPY {show(e['market'])}. The later entry is in the market for one session less.")
    say("-- Money at work and bad results, on the stock alone after costs --")
    for name, h in s["holding"].items():
        say(f"   {name:<44}held {h['sessions_held']:.1f} sessions, worst 1 in 20 at or below {show(h['fifth_percentile'])}, their average {show(h['worst_5_percent_average'])}")
    say("-- What these patterns suggest looking at next --")
    out.extend(f"   {note}" for note in d["patterns"] or ["Nothing the brief described."])
    say("-- Not answered here --")
    out.extend(f"   {note}" for note in NOT_ANSWERED)
    say(skill.AUTHORITY)
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="signal_replay", description="Replay recorded signals on frozen prices. Reads one file, writes nothing.")
    parser.add_argument("snapshot", help="the file from signal_replay_snapshot.py, or - for standard input")
    parser.add_argument("--format", choices=("text", "json"), default="text")
    args = parser.parse_args(argv)
    try:
        raw = sys.stdin.buffer.read() if args.snapshot == "-" else pathlib.Path(args.snapshot).read_bytes()
        found = study(check(json.loads(gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw)))
    except BadSnapshot as exc:
        print(f"signal replay failed: {exc}. Nothing was reported.", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"signal replay failed: the snapshot could not be read ({type(exc).__name__}). Nothing was reported.", file=sys.stderr)
        return 1
    print(as_json(found) if args.format == "json" else text(found))
    return 0


if __name__ == "__main__":
    sys.exit(main())
