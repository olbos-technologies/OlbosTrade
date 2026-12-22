"""The training-data audit counts unique, mature labels and never writes."""
import asyncio
import pathlib
import sys
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pytest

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
                generated_at=NOW - timedelta(days=days_ago), credit_source="modeled", has_evidence=False)


def data(signals, options=None):
    return {"signal_outcomes": signals, "options_signal_history": [option()] if options is None else options,
            "options_scan_rejections": [dict(occurrences=3)],
            "trades": [dict(strategy="stock", entry_date=NOW, exit_date=None, pnl=None)]}


def report(*args, **kw):
    return "\n".join(a.audit(data(*args, **kw), NOW))


def good(n=240, **extra):
    """n eligible labels on distinct days spanning n days, one in four a target hit."""
    return [signal(40 + i, "target_hit" if i % 4 == 0 else "stop_hit", ticker=f"T{i}", **extra) for i in range(n)]


def equity_verdict(out):
    return out.split("== Equity swing: what blocks training ==")[1].split("==")[0].strip()


def test_the_earliest_observation_is_kept_whatever_happened_later():
    rows = [signal(100, "stop_hit", hour=12, rsi=70), signal(100, "pending", hour=10, rsi=30)]
    kept, conflicts = a.unique_signals(rows)
    assert kept[0]["status"] == "pending" and kept[0]["rsi"] == 30 and conflicts == 0
    assert kept[0]["only_later_resolved"] is True
    kept, conflicts = a.unique_signals(rows + [signal(100, "target_hit", hour=13)])
    assert conflicts == 1 and a.ineligible_reason(kept[0], NOW) == "duplicates disagree on the label"
    out = report(rows)
    assert "unique signal-days 1; duplicate rows 50.0%" in out and "eligible equity labels: 0 of 1" in out


def test_young_labels_are_not_counted_as_evidence():
    out = report([signal(5, "stop_hit"), signal(100, "target_hit")])
    assert "mature (older than 30 days): 1; of those resolved 1" in out


def test_floors_met_is_never_called_ready():
    out = report(good())
    assert equity_verdict(out).startswith("These floors are met. This is NOT a training approval")
    assert "READY" not in equity_verdict(out) and "MEETS THE DATA CONDITIONS" not in out
    assert "Options: what blocks training ==\nNOT READY" in out
    assert "floors are met" in equity_verdict(report(good(), options=[]))     # equity does not depend on options


def test_the_reviewers_counterexample_is_refused():
    blank = dict(rsi=None, macd=None, bb_pct_b=None, volume_ratio=None, atr=None)
    rows = []
    for i in range(150):
        row = signal(40 if i % 2 else 225, "stop_hit", ticker=f"T{i}", **blank)
        row["resolved_at"] = row["generated_at"] - timedelta(days=1)
        rows.append(row)
    out = report(rows)
    assert equity_verdict(out).startswith("NOT READY") and "only 0 eligible labels" in out


@pytest.mark.parametrize("change,expected", [
    (dict(rsi=None), "missing or non-finite feature=240"),
    (dict(atr=float("nan")), "missing or non-finite feature=240"),
    (dict(resolved_at=None), "no resolution time=240"),
    (dict(resolved_at=NOW + timedelta(days=1)), "resolution time before the signal or in the future=240"),
])
def test_invalid_rows_are_not_eligible(change, expected):
    out = report(good(**change))
    assert expected in out and equity_verdict(out).startswith("NOT READY")


def test_each_floor_blocks_on_its_own():
    one_day = good() + [signal(300, "stop_hit", ticker=f"D{i}") for i in range(40)]
    assert "one day holds more than 10%" in equity_verdict(report(one_day))
    assert "distinct days" in equity_verdict(report([signal(40 + i % 50, ticker=f"T{i}") for i in range(200)]))
    assert "eligible target_hit labels" in equity_verdict(report([signal(40 + i, ticker=f"T{i}") for i in range(240)]))
    assert "unresolved (limit 20%)" in equity_verdict(report(good() + [signal(50 + i, "pending", ticker=f"P{i}") for i in range(100)]))
    assert "span" in equity_verdict(report(good(160)))


@pytest.mark.parametrize("table", sorted(a.QUERIES))
def test_any_failed_read_refuses_the_verdict(table):
    out = "\n".join(a.audit(data(good()) | {table: None}, NOW))
    assert "a table could not be read" in equity_verdict(out)


def test_leakage_checks_flag_impossible_timestamps_and_overlap():
    bad = signal(100, resolved_at=NOW - timedelta(days=200))
    assert "labels resolved before their signal: 1" in report([bad])
    assert "overlapping an earlier label on the same ticker: 50.0%" in report([signal(100), signal(98)])


class FakeSession:
    seen: list = []
    rows: list = []
    delay = 0.0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def execute(self, statement):
        self.seen.append(str(statement))
        await asyncio.sleep(self.delay)
        return self.rows if str(statement).startswith("SELECT") else []

    async def rollback(self):
        self.seen.append("ROLLBACK")


def collect_with(**settings):
    FakeSession.seen, FakeSession.rows, FakeSession.delay = [], settings.pop("rows", []), settings.pop("delay", 0.0)
    database = SimpleNamespace(AsyncSessionLocal=FakeSession)
    with patch.dict(sys.modules, {"app.core.database": database}), patch.multiple(a, **settings) if settings else nullcontext():
        return asyncio.run(a.collect())


def test_every_query_is_read_only_bounded_and_only_selects():
    result = collect_with()
    assert set(result) == set(a.QUERIES) and all(v == [] for v in result.values())
    seen = FakeSession.seen
    for i in range(0, len(seen), 4):
        assert seen[i] == "SET TRANSACTION READ ONLY" and seen[i + 1].startswith("SET LOCAL statement_timeout")
        assert seen[i + 2].startswith("SELECT ") and seen[i + 2].endswith(f"LIMIT {a.MAX_ROWS + 1}")
        assert seen[i + 3] == "ROLLBACK"
    assert "commit" not in " ".join(seen).lower() and "SELECT ticker, strategy" in " ".join(seen)
    assert " evidence," not in " ".join(seen)


def test_row_and_time_limits_are_failed_reads():
    row = SimpleNamespace(_mapping={"occurrences": 1})
    assert all(v is None for v in collect_with(rows=[row, row], MAX_ROWS=1).values())
    assert all(v is None for v in collect_with(delay=0.2, TOTAL_TIMEOUT_S=0.05).values())


def test_the_queried_columns_exist_on_the_models():
    from app.models.options_scan_rejection import OptionsScanRejection
    from app.models.options_signal_history import OptionsSignalHistory
    from app.models.signal_outcome import SignalOutcome
    from app.models.trade import Trade

    for model in (SignalOutcome, OptionsSignalHistory, OptionsScanRejection, Trade):
        wanted = set(a.QUERIES[model.__tablename__]) - set(a.EXPRESSIONS)
        assert wanted <= set(model.__table__.columns.keys()), model.__name__
