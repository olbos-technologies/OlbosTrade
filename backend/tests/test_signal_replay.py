"""ML-1 PR 2: the replay must first repeat what was recorded, then change one thing at a time on the same signals."""
from __future__ import annotations

import gzip
import importlib.util
import json
import math
import pathlib
import sys
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

SCRIPTS = pathlib.Path(__file__).parents[1] / "scripts"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


replay = _load("signal_replay")
skill = replay.skill


def _sessions(n: int, first: date = date(2026, 1, 5)) -> list[date]:
    out, day = [], first
    while len(out) < n:
        if day.weekday() < 5:
            out.append(day)
        day += timedelta(days=1)
    return out


DAYS = _sessions(130)


def _flat(price: float = 100.0, days=DAYS) -> dict:
    """{day: [open, high, low, close, adjusted close]}, never moving."""
    return {d: [price] * 5 for d in days}


def _signal(i: int, ticker: str = "A", hour: int = 15, minute: int = 0, **over) -> dict:
    """Made on session i. By default nothing touches anything and it expires flat."""
    day = DAYS[i]
    row = {"id": f"{ticker}-{i}-{over.get('action', 'BUY')}", "ticker": ticker, "action": "BUY", "confidence": "0.5", "entry_price": "100", "exit_price": "100", "stop_price": "96", "target_price": "108",
           "status": "expired", "generated_at": datetime(day.year, day.month, day.day, hour, minute, tzinfo=timezone.utc).isoformat(),
           "resolved_at": datetime(DAYS[i + 20].year, DAYS[i + 20].month, DAYS[i + 20].day, 5, tzinfo=timezone.utc).isoformat(), "days_to_resolve": 20, "atr": "2",
           "max_favorable_pct": "0", "max_adverse_pct": "0", "mfe_full_pct": "0", "mae_full_pct": "0", "full_window_days": 20, "rsi": "50", "macd": "0", "bb_pct_b": "0.5",
           "volume_ratio": "1", "regime": "NORMAL", "signal_engine_version": "1.0.0"}
    return row | over


def _snapshot(signals: list[dict], bars: dict, spy: dict | None = None, **over) -> dict:
    prices = {"SPY": spy or _flat(500.0)} | bars
    last = DAYS[-1]
    snap = {"schema": replay.SCHEMA, "captured_at": datetime(last.year, last.month, last.day, 23, tzinfo=timezone.utc).isoformat(), "timezone": "America/New_York",
            "source": "made up", "price_basis": replay.PRICE_BASIS, "sessions": [d.isoformat() for d in DAYS], "signals": signals, "recorded": len(signals),
            "bars": {t: [[d.isoformat(), *b] for d, b in sorted(p.items())] for t, p in prices.items()}, "splits": {}, "failed": []}
    return snap | over


def _run(signals, bars, spy=None, **over) -> dict:
    return replay.study(replay.check(_snapshot(signals, bars, spy, **over)))


def _many(n: int = 8, **over) -> list[dict]:
    return [_signal(i, **over) for i in range(1, n + 1)]


# ── repeating the record ─────────────────────────────────────────────────────

def test_the_walk_is_the_trackers_own_on_random_paths():
    from app.services.signal_outcome_tracker import _resolve_one
    rng = np.random.default_rng(4)
    seen = set()
    for _ in range(400):
        side = 1 if rng.random() < 0.5 else -1
        close = 100 * np.exp(np.cumsum(rng.normal(0, 0.03, 25)))
        open_ = np.r_[100, close[:-1]] * np.exp(rng.normal(0, 0.01, 25))
        high, low = np.maximum(open_, close) * (1 + rng.uniform(0, 0.03, 25)), np.minimum(open_, close) * (1 - rng.uniform(0, 0.03, 25))
        stop, target = 100 - side * 5, 100 + side * 10
        row = SimpleNamespace(generated_at=datetime(2026, 1, 4, 15, tzinfo=timezone.utc), action="BUY" if side > 0 else "SELL", entry_price=100, stop_price=stop, target_price=target)
        hist = pd.DataFrame({"High": high, "Low": low, "Close": close}, index=pd.to_datetime(DAYS[:25]).tz_localize("America/New_York"))
        want = _resolve_one(row, hist, 20)
        got = replay.walk(list(zip(open_, high, low, close)), side, stop, target)
        assert (got["status"], got["price"], got["sessions"]) == (want[0], want[1], want[3])
        seen.add(got["status"])
    assert seen == {"stop_hit", "target_hit", "expired"}


def test_a_record_that_repeats_is_counted_as_the_same():
    d = _run(_many(), {"A": _flat()})
    r = d["reproduction"]
    assert (r["compared"], r["same"], r["understood"], r["not_understood"]) == (8, 8, 0, 0)
    assert d["observed"]["official"]["signals"] == 8 and not d["exit_comparison_withheld"]


def test_an_expiry_priced_during_the_session_is_understood_and_another_outcome_is_not():
    bars = _flat()
    for d in DAYS[21:30]:
        bars[d] = [100, 103, 98, 101, 101]
    signals = _many()                                                   # recorded at 100, inside each last day's range; the day closed at 101
    signals[0] |= {"status": "target_hit", "exit_price": "108", "days_to_resolve": 4}
    r = _run(signals, {"A": bars})["reproduction"]
    assert (r["same"], r["understood"], r["not_understood"]) == (0, 7, 1)
    assert r["reasons"] == {"another outcome": 1, "expiry priced before the close": 7}


@pytest.mark.parametrize("change,reason", [
    ({"exit_price": "120"}, "same outcome and day, another price"), ({"days_to_resolve": 19}, "same outcome, another day"),
    ({"resolved_at": datetime(DAYS[24].year, DAYS[24].month, DAYS[24].day, 5, tzinfo=timezone.utc).isoformat()}, "same outcome, another day")])      # as many sessions, but it skipped one
def test_other_differences_are_named(change, reason):
    signals = _many()
    signals[2] |= change
    assert _run(signals, {"A": _flat()})["reproduction"]["reasons"] == {reason: 1}


def test_too_many_unexplained_differences_withhold_the_exit_comparison_only():
    signals = _many()
    signals[0] |= {"exit_price": "120"}
    d = _run(signals, {"A": _flat()})
    assert d["reproduction"]["not_understood_share"] == pytest.approx(1 / 8) and d["exit_comparison_withheld"]
    assert d["comparisons"]["entry_price"] is None and d["comparisons"]["exit_rules"] is None
    assert d["comparisons"]["one_session_later"] is not None and d["simulated"]["hold"]["20"] is not None
    assert "WITHHELD" in replay.text(d)


# ── entry at the next open ───────────────────────────────────────────────────

@pytest.mark.parametrize("hour,minute,expected", [(0, 15, 5), (13, 0, 5), (14, 29, 5), (14, 30, 6), (15, 0, 6), (22, 0, 6)])
def test_the_entry_is_the_first_open_after_the_signal(hour, minute, expected):
    moment = datetime(DAYS[5].year, DAYS[5].month, DAYS[5].day, hour, minute, tzinfo=timezone.utc)
    assert replay.entry_index(moment, DAYS) == expected


def test_a_friday_evening_signal_enters_on_monday():
    friday = next(i for i, d in enumerate(DAYS) if d.weekday() == 4)
    saturday_utc = datetime.combine(DAYS[friday] + timedelta(days=1), datetime.min.time(), tzinfo=timezone.utc)
    assert DAYS[replay.entry_index(saturday_utc, DAYS)].weekday() == 0
    assert replay.entry_index(datetime(2030, 1, 1, tzinfo=timezone.utc), DAYS) is None


def test_the_hold_result_by_hand():
    """Enter at the open at 100, end session 20 at 110. SPY opens at 500 and closes at 510. BUY: 10% - 2% - 0.10%."""
    bars, spy = _flat(), _flat(500.0)
    for i in range(1, 9):
        end = DAYS[i + 20]                                              # made at 15:00 UTC, after the open, so session 1 is the next day
        bars[end] = [100, 110, 100, 110, 110]
        spy[end] = [500, 510, 500, 510, 510]
    one = _run([_signal(1)] + [_signal(i, "B") for i in range(2, 9)], {"A": bars | {DAYS[k]: [100] * 5 for k in range(22, 30)}, "B": _flat()}, _flat(500.0) | {DAYS[21]: [500, 510, 500, 510, 510]})
    row = next(p for p in one["_paths"] if p["ticker"] == "A")
    assert row["hold"][20]["stock"] == pytest.approx(0.10) and row["hold"][20]["market"] == pytest.approx(0.02)
    assert row["hold"][20]["excess"] == pytest.approx(0.08 - skill.COST) and row["hold"][10]["excess"] == pytest.approx(-skill.COST)


def test_buy_and_sell_mirror_each_other_and_dividends_count():
    bars = _flat()
    for i, d in enumerate(DAYS):
        bars[d] = [100, 100, 100, 100, 99 if i < 15 else 100]            # a 1% dividend at session 15: earlier days are adjusted down
    d = _run([_signal(1), _signal(1, action="SELL", stop_price="104", target_price="92")] + [_signal(i, "B") for i in range(2, 8)], {"A": bars, "B": _flat()})
    buy, sell = (next(p for p in d["_paths"] if p["ticker"] == "A" and p["side"] == s) for s in ("BUY", "SELL"))
    assert buy["hold"][20]["stock"] == pytest.approx(100 / 99 - 1) and sell["hold"][20]["stock"] == pytest.approx(-(100 / 99 - 1))


# ── exits ────────────────────────────────────────────────────────────────────

BUY = dict(side=1, stop=96, target=108)


def test_a_gap_through_the_stop_fills_at_the_open_only_when_asked():
    path = [(100, 101, 99, 100), (90, 92, 88, 91), (100, 120, 100, 118)]
    assert replay.walk(path, **BUY)["price"] == 96
    worse = replay.walk(path, **BUY, fill="open")
    assert (worse["price"], worse["gapped"], worse["sessions"]) == (90, True, 2)
    better = replay.walk([(112, 115, 111, 113)], **BUY, fill="open")
    assert (better["status"], better["price"]) == ("target_hit", 112)


def test_a_bar_that_touches_both_is_bounded_and_the_open_settles_it_when_it_can():
    both = [(100, 110, 95, 100)]
    assert replay.walk(both, **BUY)["status"] == "stop_hit" and replay.walk(both, **BUY)["ambiguous"]
    assert replay.walk(both, **BUY, fill="open", first="target")["status"] == "target_hit"
    opened_above = replay.walk([(109, 110, 95, 100)], **BUY, fill="open")
    assert opened_above["status"] == "target_hit" and not opened_above["ambiguous"]
    opened_below = replay.walk([(95, 110, 94, 100)], **BUY, fill="open", first="target")
    assert opened_below["status"] == "stop_hit" and not opened_below["ambiguous"]


def test_a_recovery_after_a_stop_needs_a_later_day():
    same_day = [(100, 110, 95, 100)] + [(100, 101, 99, 100)] * 19
    later = [(100, 101, 95, 100)] + [(100, 101, 99, 100)] * 5 + [(100, 109, 99, 100)] + [(100, 101, 99, 100)] * 13
    assert not replay.recovered(same_day, replay.walk(same_day, **BUY), **BUY)
    assert replay.recovered(later, replay.walk(later, **BUY), **BUY)


def test_the_plan_keeps_its_dollar_distances_from_the_new_entry():
    """Recorded at 100 with a stop 4 under; the next open is 103, so the stop is 99 and a low of 98 hits it."""
    bars = _flat()
    for i in range(2, 60):
        bars[DAYS[i]] = [103, 103, 103, 103, 103]
    bars[DAYS[4]] = [103, 103, 98, 103, 103]
    d = _run([_signal(1, exit_price="103")] + [_signal(i, "B") for i in range(2, 8)], {"A": bars, "B": _flat()})
    p = next(p for p in d["_paths"] if p["ticker"] == "A")
    assert p["barrier"]["recorded rule"]["status"] == "stop_hit" and p["barrier"]["recorded rule"]["stock"] == pytest.approx(99 / 103 - 1)


def test_exit_rules_are_compared_on_the_same_signals_with_spy_to_each_own_exit():
    bars, spy = _flat(), {d: [500 + i] * 5 for i, d in enumerate(DAYS)}
    for i in range(1, 9):
        bars[DAYS[i + 1]] = [100, 100, 95, 100, 100]
    signals = [_signal(i, status="stop_hit", exit_price="96", days_to_resolve=1, resolved_at=datetime(DAYS[i + 1].year, DAYS[i + 1].month, DAYS[i + 1].day, 5, tzinfo=timezone.utc).isoformat()) for i in range(1, 9)]
    d = _run(signals, {"A": bars}, spy)
    x = d["comparisons"]["exit_rules"]
    assert x["signals"] == 8 and x["stock"] == pytest.approx(-0.04) and x["market"] < 0
    assert x["difference"]["mean"] == pytest.approx(x["stock"] - x["market"])
    s = d["simulated"]["stopped_then_target"]
    assert (s["stopped"], s["reached_target_later"], s["share"]) == (8, 0, 0)


# ── timing, repeats, coverage ────────────────────────────────────────────────

def test_one_session_later_shares_the_final_close_and_drops_nobody():
    bars = _flat()
    for i in range(3, 60):
        bars[DAYS[i]] = [110] * 5                                       # the jump comes on the day the later entry is made
    d = _run([_signal(1)] + [_signal(i, "B") for i in range(2, 8)], {"A": bars, "B": _flat()})
    p = next(p for p in d["_paths"] if p["ticker"] == "A")
    assert p["hold"][20]["stock"] == pytest.approx(0.10) and p["later"]["stock"] == pytest.approx(0)
    assert d["comparisons"]["one_session_later"]["signals"] == 7


def test_new_and_repeated_signals_are_told_apart():
    signals = [_signal(1), _signal(2), _signal(3), _signal(6), _signal(6, action="SELL", stop_price="104", target_price="92"), _signal(7, "B")]
    d = _run(signals, {"A": _flat(), "B": _flat()})
    kind = {(p["ticker"], p["side"], p["day"]): p["repeat"] for p in d["_paths"]}
    assert kind[("A", "BUY", DAYS[1])] == "not known"                    # nothing was recorded before it
    assert kind[("A", "BUY", DAYS[2])] == kind[("A", "BUY", DAYS[3])] == "repeat"
    assert kind[("A", "BUY", DAYS[6])] == kind[("A", "SELL", DAYS[6])] == kind[("B", "BUY", DAYS[7])] == "new"


def test_a_weekend_repeat_counts_for_monday():
    monday = next(i for i, d in enumerate(DAYS) if d.weekday() == 0 and i > 5)
    sunday = _signal(monday, id="w", generated_at=datetime.combine(DAYS[monday] - timedelta(days=1), datetime.min.time(), tzinfo=timezone.utc).isoformat())
    d = _run([_signal(1, "B"), sunday, _signal(monday)], {"A": _flat(), "B": _flat()})
    assert next(p for p in d["_paths"] if p["ticker"] == "A")["repeat"] == "repeat"


def test_every_measured_signal_is_replayed_or_has_a_reason():
    gone = {d: b for d, b in _flat().items() if d != DAYS[12]}
    signals = [_signal(1), _signal(2, "NOBARS"), _signal(3, "HOLE"), _signal(4, "SPLIT"), _signal(5, "OFF", entry_price="150", stop_price="140", target_price="170", exit_price="150"),
               _signal(6, stop_price=None), _signal(7), _signal(8)]
    d = _run(signals, {"A": _flat(), "HOLE": gone, "SPLIT": _flat(), "OFF": _flat()}, splits={"SPLIT": [[DAYS[9].isoformat(), 4.0]]}, failed=["NOBARS"])
    c = d["coverage"]
    assert c["not_replayed"] == {"a price is missing in the window": 1, "no prices for the stock": 1, "no usable stop or target": 1, "recorded price does not match the stock's prices": 1,
                                 "split since the signal": 1}
    assert c["replayed"] + sum(c["not_replayed"].values()) == c["measured"] == 8
    assert "WARNING: only 38% of the measured signals" in replay.text(d) and "WARNING" not in replay.text(_run(_many(), {"A": _flat()}))
    assert d["observed"]["official"]["signals"] == 8 and d["observed"]["same_signals"]["signals"] == 3


def test_an_old_split_is_no_problem():
    d = _run(_many(), {"A": _flat()}, splits={"A": [[DAYS[0].isoformat(), 2.0]]})
    assert d["coverage"]["replayed"] == 8


def test_where_the_recorded_entry_came_from():
    bars = _flat()
    for i, d in enumerate(DAYS):
        bars[d] = [100 + i, 101 + i, 99 + i, 100 + i, 100 + i]
    before = _signal(5, hour=0, minute=15, entry_price=str(100 + 4), stop_price="100", target_price="112")            # the close of the session before
    inside = _signal(5, "B", entry_price="105.5", stop_price="101", target_price="113")
    d = _run([before, inside], {"A": bars, "B": bars})
    assert d["coverage"]["recorded_entry"] == {"the close before": 1, "inside that day's range": 1}


# ── statistics and honesty ───────────────────────────────────────────────────

def _noisy(seed: int = 1, periods: int = 4):
    rng = np.random.default_rng(seed)
    tickers = {f"T{t}": {} for t in range(12)}
    for bars in tickers.values():
        price = 100.0
        for d in DAYS:
            o = price * math.exp(rng.normal(0, 0.004))
            c = o * math.exp(rng.normal(0, 0.015))
            bars[d] = [o, max(o, c) * 1.006, min(o, c) * 0.994, c, c]
            price = c
    signals = []
    for i in range(1, periods * 20 + 1):
        for t, bars in tickers.items():
            if rng.random() < 0.5:
                continue
            side, entry = (1 if rng.random() < 0.5 else -1), bars[DAYS[i]][3]
            stop, target = entry * (1 - side * 0.04), entry * (1 + side * 0.08)
            w = replay.walk([tuple(bars[DAYS[k]][:4]) for k in range(i + 1, i + 21)], side, stop, target)
            end = DAYS[i + w["sessions"]]
            signals.append(_signal(i, t, hour=int(rng.choice([15, 22])), action="BUY" if side > 0 else "SELL", confidence=str(round(float(rng.uniform(0.3, 0.9)), 2)), entry_price=repr(entry),
                                   stop_price=repr(stop), target_price=repr(target), exit_price=repr(round(w["price"], 4)), status=w["status"], days_to_resolve=w["sessions"],
                                   resolved_at=datetime(end.year, end.month, end.day, 5, tzinfo=timezone.utc).isoformat()))
    return signals, tickers


def test_the_steps_from_the_record_to_the_plain_hold_add_up():
    signals, bars = _noisy()
    d = _run(signals, bars)
    c, s = d["comparisons"], d["simulated"]
    assert d["reproduction"]["not_understood"] == 0
    assert c["entry_price"]["from"]["mean"] + c["entry_price"]["difference"]["mean"] == pytest.approx(c["entry_price"]["to"]["mean"])
    assert c["exit_rules"]["difference"]["mean"] == pytest.approx(s["barrier"]["recorded rule"]["mean"] - s["hold"]["20"]["mean"])
    assert c["entry_price"]["from"]["mean"] == pytest.approx(d["observed"]["same_signals"]["mean"])
    for name, groups in s["hold_by_group"].items():
        assert sum(g["contribution_bps"] for g in groups) == pytest.approx(s["hold"]["20"]["mean"] * 1e4, abs=1e-6), name


def test_a_few_unexplained_records_are_left_out_and_said():
    signals, bars = _noisy()
    signals[7] |= {"exit_price": "1"}
    d = _run(signals, bars)
    assert d["reproduction"]["not_understood"] == 1 and not d["exit_comparison_withheld"]
    assert d["comparisons"]["exit_rules"]["signals"] == d["coverage"]["replayed"] - 1 == d["comparisons"]["one_session_later"]["signals"] - 1
    assert "left out of everything" in replay.text(d)


def test_the_official_number_is_the_reports_own():
    signals, bars = _noisy()
    snap = replay.check(_snapshot(signals, bars))
    kept, _ = skill.results(snap["rows"], snap["spy_close"])
    assert replay.study(snap)["observed"]["official"]["mean"] == pytest.approx(skill.interval(skill.daily(kept)[0])["mean"])


def test_signals_that_are_all_too_recent_are_said_to_be_so():
    late = _signal(1, generated_at=datetime(DAYS[-2].year, DAYS[-2].month, DAYS[-2].day, 15, tzinfo=timezone.utc).isoformat(), status="pending", resolved_at=None, exit_price=None)
    d = _run([late], {"A": _flat(100.0)})
    assert d["coverage"]["measured"] == 0 and d["coverage"]["excluded_by_the_report"] == {"too recent": 1}
    assert "NO VERDICT" not in replay.text(d) and "nothing to replay" in replay.text(d).lower() and replay.as_json(d)


def test_missing_results_withhold_the_verdict_as_the_report_does():
    signals, bars = _noisy()
    for r in signals[::5]:
        r["status"] = "pending"
    snap = replay.check(_snapshot(signals, bars))
    d = replay.study(snap)
    official = d["observed"]["official"]["answer"]
    assert official.startswith("NO VERDICT") and any(line.endswith(official) for line in skill.report(snap["rows"], snap["spy_close"]) if line.startswith("-- 1."))
    assert d["simulated"]["hold"]["20"]["answer"].startswith("NO VERDICT") and d["comparisons"]["exit_rules"]["difference"]["answer"].startswith("NO VERDICT")


def test_signals_that_cannot_be_replayed_withhold_the_replays_verdict_only():
    signals, bars = _noisy()
    bars = {t: b for t, b in bars.items() if t not in ("T0", "T1", "T2")}
    d = _run(signals, bars, failed=["T0", "T1", "T2"])
    assert d["observed"]["official"]["answer"].startswith("TOO EARLY") and d["simulated"]["hold"]["20"]["answer"].startswith("NO VERDICT")
    assert "NO VERDICT: too many signals are missing from the replay" in replay.text(d)


def test_periods_stay_where_the_report_put_them_when_signals_are_left_out():
    signals, bars = _noisy()
    first = {s["ticker"] for s in signals if s["generated_at"][:10] == DAYS[1].isoformat()}
    d = _run(signals, bars, splits={t: [[DAYS[-1].isoformat(), 2.0]] for t in first})
    full = {(p["ticker"], p["side"], p["day"]): p["block"] for p in _run(signals, bars)["_paths"]}
    assert all(full[(p["ticker"], p["side"], p["day"])] == p["block"] for p in d["_paths"])


def test_a_result_that_flips_without_one_period_is_called_fragile():
    assert replay.estimate([{"day": DAYS[b * 20 + i], "block": b, "confidence": 0.5, "excess": v} for b, v in enumerate((0.05, -0.01, -0.01, -0.01)) for i in range(5)], 20)["fragile"]
    steady = replay.estimate([{"day": DAYS[b * 20 + i], "block": b, "confidence": 0.5, "excess": 0.01} for b in range(4) for i in range(5)], 20)
    assert not steady["fragile"] and steady["answer"].startswith("TOO EARLY") and len(steady["without_each_period"]) == 4


def test_the_patterns_are_the_briefs_and_only_what_the_numbers_show():
    def number(mean, fragile=False):
        return {"mean": mean, "fragile": fragile}

    def said(hold, barrier, gaps=None, fragile=False):
        rules = {"recorded rule": number(barrier), "gaps fill at the open": number(barrier if gaps is None else gaps)}
        d = {"simulated": {"hold": {"20": number(hold)}, "barrier": rules}, "comparisons": {"exit_rules": {"from": number(hold), "to": number(barrier), "difference": number(0.0, fragile)}, "entry_price": None}}
        return " ".join(replay.patterns(d))
    assert "which stocks are chosen" in said(-0.01, -0.02)
    assert "One exit rule at a time" in said(0.01, -0.02)
    assert said(0.01, 0.02) == "" and said(None, None) == ""
    assert "single period" in said(0.01, 0.02, fragile=True) and "fill on a gap" in said(0.01, 0.02, gaps=-0.01)
    short = replay.walk([(100, 101, 99, 100)] * 3, 1, 90, 120)
    assert (short["status"], short["price"]) == ("unfinished", None)


def test_the_exit_suggestion_compares_the_same_signals():
    def number(mean):
        return {"mean": mean, "fragile": False}

    def notes(everyone, paired):
        exits = {"from": number(paired), "to": number(-0.01), "difference": number(-0.01 - paired)}
        rules = {name: number(-0.01) for name in replay.RULES}
        return replay.patterns({"simulated": {"hold": {"20": number(everyone)}, "barrier": rules}, "comparisons": {"exit_rules": exits}})
    assert not any("One exit rule" in n for n in notes(0.01, -0.02))         # ahead only because of signals the exit result leaves out
    assert any("One exit rule" in n for n in notes(0.01, 0.01))


def test_costs_turnover_and_tail_are_shown():
    signals, bars = _noisy()
    s = _run(signals, bars)["simulated"]
    twenty = s["hold"]["20"]
    assert twenty["at_20_bps"] == pytest.approx(twenty["mean"] - 0.001)
    assert s["holding"]["hold"]["sessions_held"] == 20 and s["holding"]["recorded rule"]["sessions_held"] < 20
    assert s["holding"]["hold"]["worst_5_percent_average"] <= s["holding"]["hold"]["fifth_percentile"] < 0


def test_the_output_is_repeatable_aggregate_only_and_says_what_it_is():
    signals, bars = _noisy()
    one, two = (replay.as_json(_run(x, bars)) for x in (signals, signals[::-1]))
    assert one == two and "_paths" not in one and '"T3"' not in one
    json.loads(one, parse_constant=lambda c: pytest.fail(c))
    said = replay.text(_run(signals, bars))
    for words in ("SIMULATED", "TOO EARLY", "SPY's close", "no permission to trade", "Not answered here"):
        assert words in said, words
    assert "nan" not in said.lower() and "None" not in said


def test_nothing_to_replay_is_said_plainly():
    d = _run(_many(), {}, failed=["A"])
    assert d["coverage"]["replayed"] == 0 and d["simulated"] is None and "nothing to replay" in replay.text(d).lower()


# ── the snapshot is checked, not trusted ─────────────────────────────────────

@pytest.mark.parametrize("over,message", [
    ({"schema": "something/2"}, "schema"), ({"price_basis": "fully adjusted"}, "price basis"), ({"timezone": "UTC"}, "time zone"), ({"signals": []}, "no signals"),
    ({"captured_at": "2027-03-01T00:00:00+00:00"}, "SPY prices end"), ({"captured_at": "2026-01-01T00:00:00+00:00"}, "after it was captured")])
def test_a_wrong_snapshot_is_refused(over, message):
    with pytest.raises(replay.BadSnapshot, match=message):
        replay.check(_snapshot(_many(), {"A": _flat()}) | over)


@pytest.mark.parametrize("bad", [[100, 90, 110, 100, 100], [0, 1, 1, 1, 1], [100, 101, 99, float("nan"), 100], [100, 101, 99, 100, 0]])
def test_an_impossible_bar_is_missing_never_filled_in(bad):
    bars = _flat() | {DAYS[10]: bad}
    d = _run(_many(), {"A": bars})
    assert d["coverage"]["bad_bars"] == 1 and d["coverage"]["not_replayed"]["a price is missing in the window"] == 8


def test_impossible_records_stop_the_study():
    with pytest.raises(replay.BadSnapshot, match="resolved before"):
        _run([_signal(5, resolved_at=datetime(2026, 1, 5, tzinfo=timezone.utc).isoformat())] + _many(3), {"A": _flat()})


def test_it_reads_a_file_and_touches_nothing_else(tmp_path, capsys, monkeypatch):
    signals, bars = _noisy()
    snap = tmp_path / "s.json.gz"
    snap.write_bytes(gzip.compress(json.dumps(_snapshot(signals, bars)).encode()))
    assert replay.main([str(snap)]) == 0
    text = capsys.readouterr().out
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=snap.open("rb")))
    assert replay.main(["-", "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["schema"] == "signal-replay/1" and "SIMULATED" in text
    snap.write_bytes(b"not gzip")
    assert replay.main([str(snap)]) == 1
    shown = capsys.readouterr()
    assert shown.out == "" and "replay failed" in shown.err
    snap.write_text(json.dumps(_snapshot(signals, bars) | {"schema": "old"}))                     # plain JSON is read too, and refused for its own reason
    assert replay.main([str(snap)]) == 1 and "schema" in capsys.readouterr().err
    snap.write_text(json.dumps(_snapshot(_many(), {"A": _flat()}, )))
    assert replay.main([str(snap)]) == 0 and "Nothing the brief described" not in capsys.readouterr().out
    source = (SCRIPTS / "signal_replay.py").read_text()
    assert not any(word in source for word in ("sqlalchemy", "httpx", "yfinance", "requests", "socket", "from app", "import app"))
