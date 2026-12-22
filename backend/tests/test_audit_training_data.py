"""The training-data audit counts unique, mature labels and never writes."""
import asyncio
import pathlib
import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))
import audit_training_data as a  # noqa: E402

NOW = datetime(2026, 12, 22, tzinfo=timezone.utc)


def signal(days_ago, status="stop_hit", ticker="AAA", hour=15, **extra):
    at = (NOW - timedelta(days=days_ago)).replace(hour=hour)
    row = dict(ticker=ticker, asset_type="equity", action="BUY", status=status, generated_at=at,
               resolved_at=None if status == "pending" else at + timedelta(days=5), days_to_resolve=5,
               confidence=0.7, rsi=50, macd=1, bb_pct_b=0.5, volume_ratio=1, atr=2, regime=None)
    return row | extra


def option(days_ago=10):
    return dict(ticker="SPY", strategy="bull_put_spread", short_strike=500, long_strike=495, expiration="2027-01-15",
                generated_at=NOW - timedelta(days=days_ago), credit_source="modeled", evidence=None)


def data(signals, options=None):
    return {"signal_outcomes": signals, "options_signal_history": [option()] if options is None else options,
            "options_scan_rejections": [dict(occurrences=3, first_seen_at=NOW, last_seen_at=NOW)],
            "trades": [dict(strategy="stock", entry_date=NOW, exit_date=None, pnl=None)]}


def report(*args, **kw):
    return "\n".join(a.audit(data(*args, **kw), NOW))


def test_duplicates_collapse_and_a_resolved_twin_wins():
    rows = [signal(100, "pending", hour=10), signal(100, "stop_hit", hour=11), signal(100, "pending", hour=12)]
    kept, conflicts = a.unique_signals(rows)
    assert [r["status"] for r in kept] == ["stop_hit"] and conflicts == 0
    assert "unique signal-days 1; duplicate rows 66.7%" in report(rows)
    _, conflicts = a.unique_signals(rows + [signal(100, "target_hit", hour=13)])
    assert conflicts == 1


def test_young_labels_are_not_counted_as_evidence():
    out = report([signal(5, "stop_hit"), signal(100, "target_hit")])
    assert "mature (older than 30 days): 1; of those resolved 1" in out
    assert "target_hit=100.0%" in out and "stop_hit=0.0%" in out


def test_readiness_needs_span_count_and_options_history():
    short = [signal(40 + i % 100, "stop_hit", ticker=f"T{i}") for i in range(200)]
    assert "NOT READY" in report(short) and "span 99 days" in report(short)
    long = [signal(40 + i, "stop_hit", ticker=f"T{i}") for i in range(200)]
    assert "MEETS THE DATA CONDITIONS" in report(long)
    assert "no options history" in report(long, options=[])
    assert "only 10 unique" in report(long[::20])


def test_an_unreadable_table_is_never_reported_as_empty_or_ready():
    long = [signal(40 + i, "stop_hit", ticker=f"T{i}") for i in range(200)]
    broken = data(long) | {"options_signal_history": None}
    out = "\n".join(a.audit(broken, NOW))
    assert "table unreadable" in out and "NOT READY: a required table could not be read" in out
    assert "table unreadable" in "\n".join(a.audit(data(long) | {"signal_outcomes": None}, NOW))


def test_leakage_checks_flag_impossible_timestamps_and_overlap():
    bad = signal(100, resolved_at=NOW - timedelta(days=200))
    overlap = [signal(100), signal(98)]
    assert "labels resolved before their signal: 1" in report([bad])
    assert "overlapping an earlier label on the same ticker: 50.0%" in report(overlap)


def test_every_query_runs_read_only_and_only_selects():
    seen = []

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def execute(self, statement):
            seen.append(str(statement))
            return []

        async def rollback(self):
            seen.append("ROLLBACK")

    database = SimpleNamespace(AsyncSessionLocal=Session)
    with patch.dict(sys.modules, {"app.core.database": database}):
        result = asyncio.run(a.collect())
    assert set(result) == set(a.QUERIES)
    for i in range(0, len(seen), 3):
        assert seen[i] == "SET TRANSACTION READ ONLY"
        assert seen[i + 1].startswith("SELECT ") and seen[i + 2] == "ROLLBACK"
    assert "commit" not in " ".join(seen).lower()


def test_the_queried_columns_exist_on_the_models():
    from app.models.options_scan_rejection import OptionsScanRejection
    from app.models.options_signal_history import OptionsSignalHistory
    from app.models.signal_outcome import SignalOutcome
    from app.models.trade import Trade

    for model in (SignalOutcome, OptionsSignalHistory, OptionsScanRejection, Trade):
        assert set(a.QUERIES[model.__tablename__]) <= set(model.__table__.columns.keys()), model.__name__
