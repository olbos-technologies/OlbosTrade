"""ML-1 PR 3: one rule, fixed before its first signal, judged once. These tests pin the rule and keep the result out of sight until the end."""
from __future__ import annotations

import gzip
import importlib.util
import json
import pathlib
from datetime import date, datetime, timedelta, timezone

import numpy as np
import pytest

SCRIPTS = pathlib.Path(__file__).parents[1] / "scripts"
spec = importlib.util.spec_from_file_location("signal_forward_test", SCRIPTS / "signal_forward_test.py")
forward = importlib.util.module_from_spec(spec)
spec.loader.exec_module(forward)
replay, skill = forward.replay, forward.skill

HOLIDAYS = {date(2027, 1, 18), date(2027, 2, 15), date(2027, 3, 26), date(2027, 5, 31), date(2027, 6, 18), date(2027, 7, 5)}


def _sessions(n: int, first: date) -> list[date]:
    out = []
    while len(out) < n:
        if first.weekday() < 5 and first not in HOLIDAYS:
            out.append(first)
        first += timedelta(days=1)
    return out


START = date(2027, 1, 11)
BEFORE = [d for d in _sessions(20, date(2026, 12, 14)) if d < START]
TEST = _sessions(145, START)
S0 = len(BEFORE)
DAYS = BEFORE + TEST
END = 141                       # sessions from the start until every signal has had its time


def _signal(day: date, ticker: str = "A", action: str = "BUY", hour: int = 15, **over) -> dict:
    return {"id": f"{ticker}-{day}-{action}", "ticker": ticker, "action": action, "confidence": "0.5", "entry_price": "100", "exit_price": "100", "stop_price": "96", "target_price": "108",
            "status": "expired", "generated_at": datetime(day.year, day.month, day.day, hour, tzinfo=timezone.utc).isoformat(),
            "resolved_at": datetime(day.year, day.month, day.day, 23, tzinfo=timezone.utc).isoformat(), "days_to_resolve": 20, "atr": "2", "max_favorable_pct": "0", "max_adverse_pct": "0",
            "mfe_full_pct": "0", "mae_full_pct": "0", "full_window_days": 20, "rsi": "50", "macd": "0", "bb_pct_b": "0.5", "volume_ratio": "1", "regime": "NORMAL",
            "signal_engine_version": "1.0.0"} | over


def _bars(drift: float = 0.0, days=DAYS, seed: int | None = None) -> dict:
    """Prices that rise by `drift` a session, with a little noise when seeded."""
    rng, price, out = np.random.default_rng(seed), 100.0, {}
    for d in days:
        o = price
        price = o * (1 + drift + (rng.normal(0, 0.002) if seed is not None else 0.0))
        out[d] = [o, max(o, price), min(o, price), price, price]
    return out


def _snapshot(signals: list[dict], bars: dict, upto: int = END, **over) -> dict:
    """What would have been captured after `upto` sessions of the test."""
    days = DAYS[:S0 + upto]
    last = days[-1]
    prices = {"SPY": _bars()} | bars
    return {"schema": replay.SCHEMA, "captured_at": datetime(last.year, last.month, last.day, 23, tzinfo=timezone.utc).isoformat(), "timezone": "America/New_York", "source": "made up",
            "price_basis": replay.PRICE_BASIS, "sessions": [d.isoformat() for d in days], "signals": [s for s in signals if s["generated_at"][:10] <= last.isoformat()], "recorded": len(signals),
            "bars": {t: [[d.isoformat(), *b] for d, b in p.items() if d <= last] for t, p in prices.items()}, "splits": {}, "failed": []} | over


def _run(signals, bars, upto: int = END, **over) -> dict:
    return forward.study(replay.check(_snapshot(signals, bars, upto, **over)))


def _filler(days=DAYS) -> list[dict]:
    """A stock recorded every day, as in life, so that the scanner is known to have run."""
    return [_signal(d, "Z") for d in days]


def _fresh(days=TEST[:120], tickers: str = "AB", **over) -> list[dict]:
    """New signals every day: each stock is recorded every other day."""
    return [_signal(d, t, **over) for i, d in enumerate(days) for k, t in enumerate(tickers) if (i + k) % 2 == 0]


def _market(drift: float, tickers: str = "AB") -> dict:
    return {"Z": _bars()} | {t: _bars(drift, seed=n) for n, t in enumerate(tickers)}


# ── the rule is fixed ────────────────────────────────────────────────────────

def test_the_rule_is_the_one_that_was_approved():
    """Changing any of this ends the test. A new rule needs a new id, a new start date in the future and the owner's approval."""
    assert forward.RULE == {"id": "ml1-new-signals/1", "question": "Do new signals beat SPY after costs, when repeats are left out?", "start": "2027-01-11", "sessions": 120,
                            "sessions_in_a_period": 20, "hold_sessions": 20, "round_trip_cost_bps": 10, "min_days_in_a_period": 5, "max_missing": 0.10, "engine": "1.0.0"}


@pytest.mark.parametrize("name,value", [("HOLD", 10), ("COST", 0.002), ("MIN_DAYS_IN_BLOCK", 1), ("MIN_BLOCKS", 3), ("MAX_UNRESOLVED", 0.5)])
def test_a_shared_number_that_moved_stops_the_report(monkeypatch, name, value):
    monkeypatch.setattr(skill, name, value)
    with pytest.raises(replay.BadSnapshot, match="fixed"):
        _run(_filler(), _market(0))


def test_the_engine_in_use_is_the_one_the_rule_names():
    from app.services.equity_signal_engine import EQUITY_SCORING_VERSION
    assert EQUITY_SCORING_VERSION == forward.RULE["engine"], "Signal scoring changed. The ML-1 forward test has to be restarted with a new rule and start date."


# ── new, repeat, not known ───────────────────────────────────────────────────

def _kinds(signals, upto=30) -> dict:
    return _run(signals, _market(0), upto)["signals"]


def test_new_means_not_recorded_the_session_before():
    a, b, c = TEST[0], TEST[1], TEST[3]
    assert _kinds(_filler() + [_signal(a), _signal(b), _signal(c)])["new"] == 2                                      # a and c, b repeats a
    assert _kinds(_filler() + [_signal(a), _signal(b, action="SELL")])["new"] == 2                                   # the other direction is another signal


def test_a_record_from_before_the_start_still_makes_a_repeat():
    assert _kinds(_filler() + [_signal(BEFORE[-1]), _signal(TEST[0])])["new"] == 0


def test_a_weekend_record_makes_monday_a_repeat_and_is_not_itself_counted():
    saturday = date(2027, 1, 23)
    k = _kinds(_filler() + [_signal(saturday), _signal(date(2027, 1, 25))])
    assert k["new"] == 0 and k["not on a trading day"] == 1


def test_a_day_after_a_silent_day_is_not_known():
    silent = TEST[4]
    k = _kinds([s for s in _filler() if s["generated_at"][:10] != silent.isoformat()] + [_signal(TEST[5])])
    assert k["new"] == 0 and k["not known, nothing was recorded the session before"] == 2


def test_nothing_from_outside_the_test_is_counted():
    signals = _filler() + [_signal(BEFORE[5]), _signal(TEST[0], "B", hour=0), _signal(TEST[120], "C"), _signal(TEST[119], "D")]
    k = _run(signals, _market(0, "ABCD"))["signals"]
    assert k["new"] == 2 and sum(k.values()) == 122                    # B on the first day and D on the last, with the filler's 120


# ── nothing is shown early ───────────────────────────────────────────────────

@pytest.mark.parametrize("upto", [30, 120, END - 1])
def test_before_the_end_there_are_counts_and_no_result(upto):
    good, bad = (_run(_filler() + _fresh(), _market(x), upto) for x in (0.004, -0.004))
    for d in (good, bad):
        assert d["complete"] is False and d["result"] is None and d["verdict"].startswith("NOT YET")
        d["provenance"].pop("snapshot_sha256")
    assert forward.replay.as_json(good) == forward.replay.as_json(bad)                       # the prices make no difference to anything printed
    assert "against SPY" not in forward.text(good | {"provenance": good["provenance"] | {"snapshot_sha256": "x" * 64}})


def test_before_the_start_it_says_so():
    d = forward.study(replay.check(_snapshot(_filler(), _market(0), 0)))
    assert d["sessions_so_far"] == 0 and d["verdict"].startswith("NOT YET") and "11 January 2027" in forward.text(d)


# ── the end ──────────────────────────────────────────────────────────────────

def test_it_ends_when_every_signal_has_had_its_time():
    assert TEST[119] == date(2027, 7, 2) and TEST[END - 1] == date(2027, 8, 3)
    assert not _run(_filler() + _fresh(), _market(0.001), END - 1)["complete"] and _run(_filler() + _fresh(), _market(0.001))["complete"]


@pytest.mark.parametrize("drift,action,expected", [(0.002, "BUY", "PASS"), (-0.002, "BUY", "FAIL"), (-0.002, "SELL", "PASS"), (0.002, "SELL", "FAIL")])
def test_a_clear_edge_passes_and_a_clear_loss_fails(drift, action, expected):
    d = _run(_filler() + _fresh(action=action), _market(drift))
    assert d["verdict"].startswith(expected) and d["result"]["new"]["periods"] == 6 and d["result"]["new"]["signals"] == 120


def test_no_edge_is_not_shown_and_only_a_range_above_zero_passes():
    d = _run(_filler() + _fresh(), _market(0.00005))                   # 0.1% in 20 sessions, which the assumed cost takes away
    assert d["verdict"].startswith("NOT SHOWN") and d["result"]["new"]["low"] <= 0 <= d["result"]["new"]["high"]


def test_the_result_is_the_replays_own_hold_from_the_next_open():
    bars = _market(0.001)
    near = {(t, d): p[d][3] for t, p in bars.items() for d in p}
    signals = [s | {k: repr(near[(s["ticker"], date.fromisoformat(s["generated_at"][:10]))] * x) for k, x in (("entry_price", 1), ("stop_price", 0.96), ("target_price", 1.08))} for s in _filler() + _fresh()]
    snap = replay.check(_snapshot(signals, bars, 145))
    paths = replay.study(snap)["_paths"]
    fresh = {(s["ticker"], s["generated_at"][:10]) for s in _fresh()}
    by_hand = skill.interval({p["day"]: (TEST.index(p["day"]) // 20, p["hold"][20]["excess"]) for p in paths if (p["ticker"], p["day"].isoformat()) in fresh})
    assert forward.study(snap)["result"]["new"]["mean"] == pytest.approx(by_hand["mean"]) and by_hand["blocks"] == 6


def test_a_later_snapshot_gives_the_same_answer():
    signals = _filler() + _fresh(TEST)
    first, later = (_run(signals, _market(0.001), n) for n in (END, 145))
    assert first["result"] == later["result"] and first["signals"] == later["signals"]


def test_the_other_numbers_cannot_change_the_verdict():
    signals, bars = _filler() + _fresh(), _market(0.002)
    good = _run(signals, bars)
    spoiled = _run([s | {"exit_price": "50"} if s["ticker"] != "Z" else s for s in signals], bars | {"Z": _bars(0.01)})
    assert good["verdict"] == spoiled["verdict"] and good["result"]["new"] == spoiled["result"]["new"]
    assert good["result"]["for_information"] != spoiled["result"]["for_information"]


# ── when there is no verdict ─────────────────────────────────────────────────

def _no_verdict(d: dict, why: str) -> None:
    assert d["complete"] and d["result"] is None and d["verdict"].startswith("NO VERDICT") and why in d["verdict"] and "against SPY" not in forward.text(d)


def test_too_many_missing_prices():
    signals = _filler() + _fresh(tickers="ABCDEFGH")
    bars = _market(0.002, "ABCDEFGH")
    _no_verdict(_run(signals, bars, failed=["C"]), "prices are missing")
    signals, bars = _filler() + _fresh(tickers="ABCDEFGHIJKL"), _market(0.002, "ABCDEFGHIJKL")
    few = _run(signals, bars, failed=["C"])
    assert few["verdict"].startswith("PASS") and few["missing"] == {"new_signals_old_enough": 720, "without_prices": 60, "share": pytest.approx(60 / 720), "limit": 0.10}


def test_a_gap_inside_the_holding_time_is_missing_never_filled_in():
    bars = _market(0.002)
    del bars["A"][TEST[60]]
    assert _run(_filler() + _fresh(), bars)["missing"]["without_prices"] == 10         # every A signal that was held over that day


def test_another_engine_version_ends_the_test():
    signals = _filler() + _fresh()
    signals[S0 + 50] |= {"signal_engine_version": "1.1.0"}
    _no_verdict(_run(signals, _market(0.002)), "scoring changed")
    assert "scoring changed" in " ".join(_run(signals, _market(0.002), 80)["warnings"])                      # said as soon as it is seen


def test_a_change_before_the_start_does_not_matter():
    signals = _filler() + _fresh()
    signals[0] |= {"signal_engine_version": None}
    assert _run(signals, _market(0.002))["verdict"].startswith("PASS")


def test_a_period_with_too_few_days():
    _no_verdict(_run(_filler() + _fresh([d for i, d in enumerate(TEST[:120]) if not 40 <= i < 60]), _market(0.002)), "too few days")


def test_a_shift_in_the_lowest_confidence_is_pointed_out():
    raised = [s | {"confidence": "0.8"} if s["generated_at"][:10] >= TEST[40].isoformat() else s for s in _filler() + _fresh()]
    assert "lowest recorded confidence" in " ".join(_run(raised, _market(0.0), 70)["warnings"])
    assert _run(_filler() + _fresh(), _market(0.0), 70)["warnings"] == []


# ── input and output ─────────────────────────────────────────────────────────

def test_records_from_the_future_or_twice_are_refused():
    snap = _snapshot(_filler(), _market(0), 30)
    snap["signals"].append(_signal(TEST[40]))
    with pytest.raises(replay.BadSnapshot, match="after it was captured"):
        forward.study(replay.check(snap))
    with pytest.raises(replay.BadSnapshot, match="twice"):
        _run(_filler() + [_signal(TEST[0], "Z", hour=16)], _market(0), 30)


def test_the_output_names_no_stock_and_says_what_it_is():
    d = _run([s | {"ticker": "SECRET"} if s["ticker"] == "A" else s for s in _filler() + _fresh()], _market(0.002) | {"SECRET": _bars(0.002, seed=1)})
    said = forward.text(d)
    assert "SECRET" not in said + forward.replay.as_json(d) and d["rule"]["id"] in said and forward.fingerprint()[:12] in said
    assert "not approval to trade" in said and "not part of the verdict" in said


def test_it_reads_one_file_and_prints_or_refuses(tmp_path, capsys):
    path = tmp_path / "snap.gz"
    path.write_bytes(gzip.compress(json.dumps(_snapshot(_filler(), _market(0), 30)).encode()))
    assert forward.main([str(path)]) == 0 and "NOT YET" in capsys.readouterr().out
    assert forward.main([str(path), "--format", "json"]) == 0 and json.loads(capsys.readouterr().out)["complete"] is False
    path.write_text("{}")
    assert forward.main([str(path)]) == 1 and "Nothing was reported" in capsys.readouterr().err
    path.write_text("not json")
    assert forward.main([str(path)]) == 1 and "could not be read" in capsys.readouterr().err


# ── the second rule: the same signals, held for five sessions ────────────────

WEEK = 126                      # sessions from the start until the last signal has had its five, plus one


def _run5(signals, bars, upto: int = WEEK, **over) -> dict:
    return forward.study(replay.check(_snapshot(signals, bars, upto, **over)), forward.RULES["5-day"])


def test_the_second_rule_is_the_one_that_was_approved_and_the_first_did_not_move():
    """Changing any of this ends the test. A new rule needs a new id, a new start date in the future and the owner's approval."""
    assert forward.RULES["5-day"] == {"id": "ml1-new-signals-5d/1", "question": "Do new signals beat SPY after costs when held for 5 sessions, when repeats are left out?", "start": "2027-01-11",
                                      "sessions": 120, "sessions_in_a_period": 10, "hold_sessions": 5, "round_trip_cost_bps": 10, "min_days_in_a_period": 5, "max_missing": 0.10, "engine": "1.0.0",
                                      "range": 0.99}
    assert forward.RULES["20-day"] is forward.RULE and forward.fingerprint().startswith("e0e068d75dac")            # as merged before the start


@pytest.mark.parametrize("upto", [30, 120, WEEK - 1])
def test_the_second_rule_shows_nothing_early_either(upto):
    good, bad = (_run5(_filler() + _fresh(), _market(x), upto) for x in (0.004, -0.004))
    for d in (good, bad):
        assert d["complete"] is False and d["result"] is None and d["verdict"].startswith("NOT YET")
        d["provenance"].pop("snapshot_sha256")
    assert replay.as_json(good) == replay.as_json(bad)


def test_the_second_rule_ends_in_july_and_leaves_the_first_one_closed():
    signals, bars = _filler() + _fresh(), _market(0.002)
    assert TEST[WEEK - 1] == date(2027, 7, 13)
    d = _run5(signals, bars)
    assert d["verdict"].startswith("PASS") and d["result"]["new"]["periods"] == 12 and d["result"]["new"]["signals"] == 120
    assert _run(signals, bars, WEEK)["result"] is None
    assert _run5(signals, bars, 145)["result"] == d["result"]


@pytest.mark.parametrize("drift,action,expected", [(-0.002, "BUY", "FAIL"), (-0.002, "SELL", "PASS"), (0.0002, "BUY", "NOT SHOWN")])
def test_the_second_rules_verdicts(drift, action, expected):
    assert _run5(_filler() + _fresh(action=action), _market(drift))["verdict"].startswith(expected)


def test_the_second_result_is_the_replays_own_five_session_hold_with_a_99_percent_range():
    from scipy import stats
    bars = _market(0.001)
    near = {(t, d): p[d][3] for t, p in bars.items() for d in p}
    signals = [s | {k: repr(near[(s["ticker"], date.fromisoformat(s["generated_at"][:10]))] * x) for k, x in (("entry_price", 1), ("stop_price", 0.96), ("target_price", 1.08))} for s in _filler() + _fresh()]
    snap = replay.check(_snapshot(signals, bars, 145))
    fresh = {(s["ticker"], s["generated_at"][:10]) for s in _fresh()}
    days: dict = {}
    for p in replay.study(snap)["_paths"]:
        if (p["ticker"], p["day"].isoformat()) in fresh:
            days.setdefault(TEST.index(p["day"]) // 10, []).append(p["hold"][5]["excess"])
    means = [np.mean(v) for v in days.values()]
    low, high = stats.t.interval(0.99, 11, np.mean(means), stats.sem(means))
    new = forward.study(snap, forward.RULES["5-day"])["result"]["new"]
    assert len(means) == 12 and (new["mean"], new["low"], new["high"]) == pytest.approx((np.mean(means), low, high))


def test_a_result_that_only_the_wider_mark_would_pass_is_not_shown(monkeypatch):
    found = {"blocks": 12, "mean": 0.01, "low": 0.001, "high": 0.019}                 # above zero at 95%, not at 99%
    monkeypatch.setattr(skill, "interval", lambda per_day: dict(found))
    assert _run5(_filler() + _fresh(), _market(0))["verdict"].startswith("NOT SHOWN")


def test_the_second_rule_gives_no_verdict_for_the_same_reasons():
    bars = _market(0.002)
    changed = _filler() + _fresh()
    changed[S0 + 50] |= {"signal_engine_version": "1.1.0"}
    assert "scoring changed" in _run5(changed, bars)["verdict"]
    assert "too few days" in _run5(_filler() + _fresh([d for i, d in enumerate(TEST[:120]) if not 40 <= i < 50]), bars)["verdict"]
    many = "ABCDEFGH"
    assert "prices are missing" in _run5(_filler() + _fresh(tickers=many), _market(0.002, many), failed=["C"])["verdict"]


def test_the_second_rule_says_which_one_it_is(tmp_path, capsys):
    path = tmp_path / "snap.json"
    path.write_text(json.dumps(_snapshot(_filler() + _fresh(), _market(0.002), WEEK)))
    assert forward.main([str(path), "--rule", "5-day"]) == 0
    said = capsys.readouterr().out
    assert "ml1-new-signals-5d/1" in said and "close of session 5" in said and "99% range" in said and "PASS" in said and "stops and targets" not in said
    assert forward.main([str(path)]) == 0
    assert "ml1-new-signals/1" in (said := capsys.readouterr().out) and "NOT YET" in said
