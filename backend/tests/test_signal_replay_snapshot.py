"""The capture step: read-only, complete or honest about what is missing, and nothing but the file on standard output."""
from __future__ import annotations

import asyncio
import gzip
import importlib.util
import io
import json
import pathlib
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pandas as pd
import pytest

SCRIPTS = pathlib.Path(__file__).parents[1] / "scripts"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


capture = _load("signal_replay_snapshot")
replay = _load("signal_replay")
NOW = datetime(2026, 6, 10, 23, tzinfo=timezone.utc)


def test_it_reads_the_same_signals_as_the_report():
    assert " ".join(capture.SQL.split()) == " ".join(replay.skill.DIAGNOSTIC_SQL.split())
    assert " ".join(capture.COUNT_SQL.split()) == " ".join(replay.skill.COUNT_SQL.split())
    assert (capture.SCHEMA, capture.PRICE_BASIS) == (replay.SCHEMA, replay.PRICE_BASIS)


def _history(days, price=100.0, split=None):
    n = len(days)
    return pd.DataFrame({"Open": [price] * n, "High": [price + 1] * n, "Low": [price - 1] * n, "Close": [price] * n, "Adj Close": [price] * n, "Volume": [1] * n,
                         "Dividends": [0.0] * n, "Stock Splits": [split if split and i == 30 else 0.0 for i in range(n)]}, index=pd.to_datetime(days).tz_localize("America/New_York"))


@pytest.fixture
def run(monkeypatch, capsys):
    import app.core.database as database
    from app.services.spy_scorecard import finished_sessions
    days = finished_sessions(date(2026, 1, 1), NOW)
    log, asked = [], []
    made = datetime(2026, 1, 12, 15, tzinfo=timezone.utc)
    rows = [{"ticker": t, "action": "BUY", "confidence": Decimal("0.5"), "entry_price": Decimal("100"), "exit_price": Decimal("NaN") if t == "C" else Decimal("100"), "status": "expired",
             "generated_at": made, "resolved_at": made + timedelta(days=28), "id": t, "stop_price": Decimal("90"), "target_price": Decimal("120"), "days_to_resolve": 20, "max_favorable_pct": None,
             "max_adverse_pct": None, "mfe_full_pct": None, "mae_full_pct": None, "full_window_days": 20, "rsi": None, "macd": None, "bb_pct_b": None, "volume_ratio": None, "atr": None,
             "regime": None, "signal_engine_version": None} for t in ("A", "B", "C")]

    class Session:
        async def __aenter__(self): return self
        async def __aexit__(self, *_): return False
        async def rollback(self): log.append("ROLLBACK")

        async def execute(self, statement):
            sql = str(statement)
            log.append(sql)
            if "count(*)" in sql:
                return SimpleNamespace(scalar=lambda: 30)
            return [SimpleNamespace(_mapping=r) for r in rows] if "SELECT" in sql else None

    def go(broken=(), split=None, unfinished=False):
        def ticker(name):
            def history(**kwargs):
                asked.append((name, kwargs))
                if name in broken:
                    raise OSError("https://user:secret@example is down")
                extra = [days[-1] + timedelta(days=1)] if unfinished else []
                return _history(days + extra, split=split if name == "A" else None)
            return SimpleNamespace(history=history)
        monkeypatch.setattr(database, "AsyncSessionLocal", Session)
        monkeypatch.setattr(capture, "_ticker", ticker)
        monkeypatch.setattr(capture, "PAUSE", 0)
        out = io.BytesIO()
        code = asyncio.run(capture.main(out, NOW))
        return code, out.getvalue(), capsys.readouterr(), log, asked
    return go


def test_the_file_can_be_replayed_and_the_database_is_only_read(run):
    code, raw, shown, log, asked = run(split=4.0)
    assert code == 0 and shown.out == ""
    snap = json.loads(gzip.decompress(raw))
    assert log[0] == "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY" and log[-1] == "ROLLBACK"
    assert not any(w in sql.upper().split() for sql in log for w in ("INSERT", "UPDATE", "DELETE", "DROP"))
    assert sorted(snap["bars"]) == ["A", "B", "C", "SPY"] and snap["splits"] == {"A": [["2026-02-17", 4.0]]}
    assert all(k["auto_adjust"] is False and k["actions"] is True for _, k in asked)
    checked = replay.check(snap)
    assert checked["rows"][0]["entry_price"] == Decimal("100") and snap["recorded"] == 30
    assert replay.study(checked)["coverage"]["not_replayed"] == {"split since the signal": 1}


def test_a_stock_that_cannot_be_read_is_named_after_a_second_try_and_spy_is_required(run):
    code, raw, shown, _, asked = run(broken=("B",))
    snap = json.loads(gzip.decompress(raw))
    assert code == 0 and snap["failed"] == ["B"] and "B" not in snap["bars"] and sum(n == "B" for n, _ in asked) == 2
    assert "secret" not in shown.err
    code, raw, shown, _, _ = run(broken=("SPY",))
    assert code == 1 and raw == b"" and "SPY" in shown.err


def test_todays_unfinished_bar_is_left_out(run):
    _, raw, _, _, _ = run(unfinished=True)
    snap = json.loads(gzip.decompress(raw))
    assert snap["bars"]["A"][-1][0] == snap["sessions"][-1] == "2026-06-10"


def test_an_empty_history_is_a_failure_and_a_long_run_says_how_far_it_is(run, monkeypatch, capsys):
    from app.services.spy_scorecard import finished_sessions
    monkeypatch.setattr(capture, "_ticker", lambda _name: SimpleNamespace(history=lambda **_: _history([])))
    with pytest.raises(ValueError, match="no prices"):
        capture._prices("A", date(2026, 1, 2), finished_sessions(date(2026, 1, 1), NOW))

    async def many():
        return [{"ticker": f"T{i}", "generated_at": "2026-05-04T15:00:00+00:00"} for i in range(30)], 30
    monkeypatch.setattr(capture, "_signals", many)
    monkeypatch.setattr(capture, "_prices", lambda *_: ([["2026-05-04", 1, 1, 1, 1, 1]], []))
    monkeypatch.setattr(capture, "PAUSE", 0)
    snap = asyncio.run(capture.capture(NOW))
    assert len(snap["bars"]) == 31 and "25 of 31" in capsys.readouterr().err


def test_the_price_source_is_the_one_the_app_uses():
    assert type(capture._ticker("SPY")).__module__.startswith("yfinance")


def test_a_failed_read_leaves_no_file(run, monkeypatch):
    monkeypatch.setattr(capture, "SQL", None)
    code, raw, shown, _, _ = run()
    assert code == 1 and raw == b"" and "snapshot failed" in shown.err
