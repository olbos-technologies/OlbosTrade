"""The report must not find skill that is not there, must find skill that is, and must not answer early."""
from __future__ import annotations

import importlib.util
import pathlib
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import numpy as np
import pytest

SCRIPT = pathlib.Path(__file__).parents[1] / "scripts/signal_skill_report.py"
spec = importlib.util.spec_from_file_location("signal_skill_report", SCRIPT)
skill = importlib.util.module_from_spec(spec)
spec.loader.exec_module(skill)


def _sessions(n: int) -> list[date]:
    out, day = [], date(2026, 1, 5)
    while len(out) < n:
        if day.weekday() < 5:
            out.append(day)
        day += timedelta(days=1)
    return out


def _at(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, 16, tzinfo=timezone.utc)


def _world(seed: int, sessions: int = 190, tickers: int = 12, edge: float = 0.0, drift: float = 0.0):
    """Tickers share the market's moves and each has its own; results span several sessions, so neighbouring days overlap."""
    rng = np.random.default_rng(seed)
    days = _sessions(sessions)
    market = np.cumsum(rng.normal(0.0004, 0.01, sessions))
    own = np.cumsum(rng.normal(0, 0.02, (tickers, sessions)) + rng.normal(0, 0.006, sessions), axis=1)
    spy = {d: float(100 * np.exp(m)) for d, m in zip(days, market)}
    rows = []
    for i in range(sessions - 1):
        for t in range(tickers):
            end = min(i + int(rng.integers(2, 21)), sessions - 1)
            confidence = float(rng.uniform(0.3, 0.9))
            move = market[end] - market[i] + own[t, end] - own[t, i] + edge * (confidence - 0.6) + drift + skill.COST
            rows.append({"ticker": f"T{t}", "action": "BUY", "confidence": confidence, "entry_price": 100.0, "exit_price": 100 * float(np.exp(move)),
                         "status": "stop_hit", "generated_at": _at(days[i]), "resolved_at": _at(days[end])})
    return rows, spy


def _answers(rows, spy):
    kept, _ = skill.results(rows, spy)
    return [skill.interval(x) for x in skill.daily(kept)]


def test_no_skill_is_rarely_called_skill():
    wrong = np.zeros(2)
    for seed in range(120):
        for i, found in enumerate(_answers(*_world(seed))):
            assert found["blocks"] >= skill.MIN_BLOCKS
            wrong[i] += found["low"] > 0 or found["high"] < 0
    assert (wrong / 120 <= 0.12).all(), wrong / 120                  # 5% intended; a plain t-test over signals fails far more often


def test_real_skill_is_found():
    beats, _ = _answers(*_world(1, drift=0.04))
    _, ranks = _answers(*_world(1, edge=0.4))
    assert skill.answer(beats, 0) == skill.answer(ranks, 0) == "YES, on this history"
    worse, _ = _answers(*_world(1, drift=-0.04))
    assert skill.answer(worse, 0) == "NO, it did worse"


def test_a_short_history_or_missing_results_get_no_verdict():
    rows, spy = _world(1, sessions=90, drift=0.04)
    assert skill.answer(_answers(rows, spy)[0], 0).startswith("TOO EARLY")
    assert skill.answer({"blocks": 9, "low": 1.0, "high": 2.0}, 0.2).startswith("NO VERDICT")
    assert "nothing to measure" in skill.report([], spy)[-1]


def test_signals_without_their_full_time_are_left_out():
    """A recent signal that already has a result is a fast mover, which is not a fair sample."""
    rows, spy = _world(1)
    days = sorted(spy)
    kept, dropped = skill.results(rows, spy)
    assert max(k["day"] for k in kept) == days[-(skill.HOLD + 2)] and dropped["too recent"] == 12 * skill.HOLD
    pending = [r | {"status": "pending"} for r in rows]
    assert skill.results(pending, spy)[0] == []


@pytest.mark.parametrize("action,exit_price,expected", [("BUY", 110.0, 0.05), ("SELL", 90.0, 0.15), ("SELL", 110.0, -0.05)])
def test_a_result_is_after_costs_and_against_spy(action, exit_price, expected):
    days = _sessions(40)
    spy = {d: 100.0 for d in days} | {days[3]: 105.0}
    row = {"ticker": "A", "action": action, "confidence": 0.5, "entry_price": 100, "exit_price": exit_price, "status": "target_hit",
           "generated_at": _at(days[0]), "resolved_at": _at(days[3])}
    (kept,), _ = skill.results([row], spy)
    assert kept["excess"] == pytest.approx(expected - skill.COST)


def test_it_reads_one_signal_a_day_and_writes_nothing():
    source = SCRIPT.read_text()
    assert "SET TRANSACTION READ ONLY" in source and "DISTINCT ON (ticker, action" in skill.SQL
    assert not any(word in skill.SQL.upper() for word in ("INSERT", "UPDATE", "DELETE", "DROP"))
    from app.services.signal_outcome_tracker import DEFAULT_MAX_HOLD_DAYS
    assert skill.HOLD == DEFAULT_MAX_HOLD_DAYS


def test_a_result_with_a_blank_price_is_left_out_and_counted():
    """One NaN exit price turned every average into nan on the first real run."""
    rows, spy = _world(1)
    clean, _ = skill.results(rows, spy)
    rows[5] = rows[5] | {"exit_price": Decimal("NaN"), "status": "expired"}
    kept, dropped = skill.results(rows, spy)
    assert dropped["exit price is not a number"] == 1 and len(kept) == len(clean) - 1
    text = "\n".join(skill.report(rows, spy))
    assert "nan" not in text and "exit price is not a number 1" in text
