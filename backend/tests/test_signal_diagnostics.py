"""ML-1 PR 1: the diagnostics must explain the report's own number exactly, and must not turn missing data into evidence."""
from __future__ import annotations

import importlib.util
import json
import math
import pathlib
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import numpy as np
import pytest

SCRIPT = pathlib.Path(__file__).parents[1] / "scripts/signal_skill_report.py"
spec = importlib.util.spec_from_file_location("signal_skill_report", SCRIPT)
skill = importlib.util.module_from_spec(spec)
spec.loader.exec_module(skill)


def _sessions(n: int, first: date = date(2026, 1, 5)) -> list[date]:
    out, day = [], first
    while len(out) < n:
        if day.weekday() < 5:
            out.append(day)
        day += timedelta(days=1)
    return out


def _at(day: date, hour: int = 16, minute: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=timezone.utc)


def _row(day: date, end: date, **over) -> dict:
    row = {
        "ticker": "A", "action": "BUY", "confidence": Decimal("0.5"), "entry_price": Decimal("100"), "exit_price": Decimal("96"),
        "stop_price": Decimal("96"), "target_price": Decimal("108"), "status": "stop_hit", "generated_at": _at(day), "resolved_at": _at(end),
        "days_to_resolve": 3, "max_favorable_pct": Decimal("0.01"), "max_adverse_pct": Decimal("-0.04"), "mfe_full_pct": Decimal("0.09"),
        "mae_full_pct": Decimal("-0.05"), "full_window_days": 20, "rsi": Decimal("50"), "macd": Decimal("0.1"), "bb_pct_b": Decimal("0.5"),
        "volume_ratio": Decimal("1"), "atr": Decimal("2"), "regime": "NORMAL", "signal_engine_version": "1.0",
    }
    return row | over


def _world(seed: int = 3, sessions: int = 105) -> tuple[list[dict], dict]:
    """Unequal signals per day and per block, days with none, every outcome, both directions, gaps in the metadata."""
    rng = np.random.default_rng(seed)
    days = _sessions(sessions)
    spy = {d: float(p) for d, p in zip(days, 500 * np.exp(np.cumsum(rng.normal(0.0003, 0.01, sessions))))}
    rows = []
    for i in range(sessions - 1):
        if rng.random() < 0.1:
            continue
        for t in range(int(rng.integers(1, 30))):
            side = 1 if rng.random() < 0.55 else -1
            atr, entry = float(rng.uniform(1, 4)), float(rng.uniform(60, 200))
            stop, target = entry - side * 2 * atr, entry + side * 4 * atr
            status = ["stop_hit", "target_hit", "expired"][int(rng.choice(3, p=[0.5, 0.2, 0.3]))]
            held = 20 if status == "expired" else int(rng.integers(1, 20))
            exit_price = {"stop_hit": stop, "target_hit": target}.get(status, entry + float(rng.normal(0, atr)))
            rows.append(_row(days[i], days[min(i + held, sessions - 1)], ticker=f"T{t}", action="BUY" if side > 0 else "SELL",
                             confidence=Decimal(str(round(float(rng.uniform(0.28, 0.9)), 2))), entry_price=Decimal(str(round(entry, 4))),
                             stop_price=Decimal(str(round(stop, 4))), target_price=Decimal(str(round(target, 4))),
                             exit_price=Decimal(str(round(exit_price, 4))), atr=Decimal(str(round(atr, 4))), status=status, days_to_resolve=held,
                             regime=[None, "LOW_VOL", "HIGH_VOL"][int(rng.integers(0, 3))], signal_engine_version=["1.0", "1.1"][int(i > 50)],
                             full_window_days=int(rng.choice([20, 7])), generated_at=_at(days[i], int(rng.choice([0, 11, 15, 22])))))
    return rows, spy


def _official(rows, spy) -> float:
    return skill.interval(skill.daily(skill.results(rows, spy)[0])[0])["mean"]


def _by_hand(rows, spy) -> float:
    """The original estimator written out again: signals -> day -> block -> overall."""
    kept, _ = skill.results(rows, spy)
    tree = defaultdict(lambda: defaultdict(list))
    for k in kept:
        tree[k["block"]][k["day"]].append(k["excess"])
    blocks = [np.mean([np.mean(v) for v in days.values()]) for days in tree.values() if len(days) >= skill.MIN_DAYS_IN_BLOCK]
    return float(np.mean(blocks))


# ── attribution ──────────────────────────────────────────────────────────────

def test_every_breakdown_adds_up_to_the_reports_own_number():
    for seed in range(6):
        rows, spy = _world(seed)
        d = skill.diagnose(rows, spy, total_recorded=len(rows))
        overall = _official(rows, spy)
        assert overall == pytest.approx(_by_hand(rows, spy), abs=1e-14)
        assert d["attribution"]["overall"]["excess"] == pytest.approx(overall, abs=1e-12)
        assert set(d["attribution"]["breakdowns"]) == {"direction", "outcome", "confidence", "regime", "month", "engine_version", "stop_distance",
                                                       "target_distance", "signal_time"}
        for name, groups in d["attribution"]["breakdowns"].items():
            assert sum(g["contribution_bps"] for g in groups) == pytest.approx(overall * 1e4, abs=1e-8), name
            assert sum(g["signals"] for g in groups) == d["data_quality"]["usable"], name
            assert sum(g["weight"] for g in groups) == pytest.approx(1), name
        assert d["reconciliation"]["ok"] and d["reconciliation"]["largest_gap_bps"] < 1e-6


def test_weights_are_the_originals_not_one_per_signal():
    """Two days in a block count the same however many signals they hold, and so do two blocks."""
    days = _sessions(80)
    spy = {d: 100.0 for d in days}
    rows = [_row(days[0], days[2], ticker=f"T{i}", exit_price=Decimal("90")) for i in range(50)]
    rows += [_row(days[i], days[i + 2], exit_price=Decimal("110")) for i in range(1, 5)]
    rows += [_row(days[i], days[i + 2], exit_price=Decimal("110"), action="SELL") for i in range(20, 25)]
    d = skill.diagnose(rows, spy, total_recorded=len(rows))
    first = (-0.10 + 4 * 0.10) / 5 - skill.COST
    second = -0.10 - skill.COST
    assert d["attribution"]["overall"]["excess"] == pytest.approx((first + second) / 2)
    buy, sell = d["attribution"]["breakdowns"]["direction"]
    assert (buy["group"], buy["signals"], buy["trading_days"], buy["periods"]) == ("BUY", 54, 5, 1)
    assert buy["weight"] == pytest.approx(0.5) and sell["contribution_bps"] == pytest.approx(second / 2 * 1e4)
    assert buy["per_signal_excess"] == pytest.approx((50 * -0.10 + 4 * 0.10) / 54 - skill.COST)       # the original table's average


def test_a_short_block_has_no_weight_but_is_still_counted():
    days = _sessions(80)
    spy = {d: 100.0 for d in days}
    rows = [_row(days[i], days[i + 2]) for i in range(6)] + [_row(days[i], days[i + 2], action="SELL") for i in (20, 21)]
    d = skill.diagnose(rows, spy, total_recorded=len(rows))
    sell = d["attribution"]["breakdowns"]["direction"][1]
    assert (sell["signals"], sell["weight"], sell["contribution_bps"], sell["excess"], sell["periods"]) == (2, 0, 0, None, 0)
    assert d["attribution"]["signals_without_weight"] == 2 and d["reconciliation"]["ok"]


def test_parts_of_the_result_and_other_costs_add_up():
    rows, spy = _world()
    a = skill.diagnose(rows, spy, total_recorded=len(rows))["attribution"]
    parts = a["components_bps"]
    assert parts["stock_move"] - parts["cost"] - parts["benchmark"] == pytest.approx(a["overall"]["excess"] * 1e4, abs=1e-8)
    assert parts["cost"] == pytest.approx(skill.COST * 1e4)
    by_cost = {round(c["round_trip_bps"]): c["excess"] for c in a["cost_scenarios"]}
    assert by_cost[10] == pytest.approx(a["overall"]["excess"]) and by_cost[0] - by_cost[30] == pytest.approx(0.0030)
    for g in a["breakdowns"]["month"]:
        assert g["return"] - g["benchmark"] == pytest.approx(g["excess"])


def test_the_verdict_and_the_original_report_are_untouched():
    rows, spy = _world()
    d = skill.diagnose(rows, spy, total_recorded=len(rows))
    text = skill.diagnostics_text(d)
    assert d["original"]["beat_spy"]["answer"].startswith("TOO EARLY") and d["original"]["beat_spy"]["blocks"] == 4
    assert d["original"]["report"] == skill.report(rows, spy)
    assert text.startswith("\n".join(skill.report(rows, spy)))
    assert "EXPLORATORY" in text


def test_too_many_missing_results_still_refuse_a_verdict():
    rows, spy = _world(sessions=180)
    rows = [r | {"status": "pending"} if i % 5 == 0 else r for i, r in enumerate(rows)]
    assert skill.diagnose(rows, spy, total_recorded=len(rows))["original"]["beat_spy"]["answer"].startswith("NO VERDICT")


def test_nothing_usable_is_said_plainly_and_not_reported_as_zero():
    days = _sessions(60)
    d = skill.diagnose([_row(days[-2], days[-1])], {x: 100.0 for x in days}, total_recorded=1)
    assert d["attribution"] is None and d["data_quality"]["usable"] == 0 and d["reconciliation"]["ok"] is None
    assert "nothing to attribute" in skill.diagnostics_text(d)
    few = skill.diagnose([_row(days[0], days[2])], {x: 100.0 for x in days}, total_recorded=1)
    assert few["attribution"]["overall"]["excess"] is None and few["reconciliation"]["ok"] is None
    added = skill.diagnostics_text(few).split("EXPLORATORY")[1]                  # the report above it is left exactly as it was
    assert "nan" not in added.lower() and "not possible" in added


# ── confidence ───────────────────────────────────────────────────────────────

def _confounded():
    """High confidence is only ever a BUY and the market only falls; inside each direction confidence means nothing."""
    days = _sessions(110)
    spy = {d: 100.0 for d in days}
    rows = []
    for i in range(80):
        for t in range(12):
            buy = t < 6
            rows.append(_row(days[i], days[i + 5], ticker=f"T{t}", action="BUY" if buy else "SELL", exit_price=Decimal("97"), status="expired",
                             confidence=Decimal("0.8") if t in (0, 1, 6) else Decimal("0.3")))
    return rows, spy


def test_a_gap_made_by_direction_disappears_inside_each_direction():
    rows, spy = _confounded()
    gaps = {g["within"]: g for g in skill.diagnose(rows, spy, total_recorded=len(rows))["confidence"]["high_minus_low"]}
    assert gaps["everything"]["gap"] == pytest.approx(-0.04 / 3)
    assert gaps["direction"]["gap"] == pytest.approx(0, abs=1e-12) and gaps["direction"]["coverage"] == 1
    assert gaps["month"]["gap"] == pytest.approx(-0.04 / 3)
    assert gaps["everything"]["periods_behind"] == gaps["everything"]["periods"] == 4
    assert gaps["engine version"]["gap"] == pytest.approx(gaps["everything"]["gap"])
    short = rows + [_row(day, day + timedelta(days=1), ticker=f"S{t}", confidence=Decimal("0.8" if t else "0.3")) for day in sorted(spy)[81:83] for t in range(2)
                    if day + timedelta(days=1) in spy]
    assert skill.diagnose(short, spy, total_recorded=len(short))["confidence"]["high_minus_low"][0]["periods"] == 4      # two days are not a period


def test_a_gap_made_by_the_kind_of_setup_disappears_inside_it():
    days = _sessions(110)
    spy = {d: 100.0 for d in days}
    rows = [_row(days[i], days[i + 5], ticker=f"T{t}", status="expired", rsi=[Decimal("30"), Decimal("50"), Decimal("70"), None][t % 4],
                 exit_price=Decimal("95") if t % 4 == 0 else Decimal("102"), confidence=Decimal("0.8") if t in (0, 4, 1) else Decimal("0.3"))
            for i in range(80) for t in range(12)]
    gaps = {g["within"]: g for g in skill.diagnose(rows, spy, total_recorded=len(rows))["confidence"]["high_minus_low"]}
    assert gaps["everything"]["gap"] < -0.02 and gaps["setup (RSI zone)"]["gap"] == pytest.approx(0, abs=1e-12)


def test_a_real_inverse_relationship_survives_every_control():
    rows, spy = _confounded()
    rows = [r | {"exit_price": Decimal(str(100 + (1 if r["action"] == "BUY" else -1) * (-5 if r["confidence"] > Decimal("0.5") else 5)))} for r in rows]
    for g in skill.diagnose(rows, spy, total_recorded=len(rows))["confidence"]["high_minus_low"]:
        assert g["gap"] is None or g["gap"] == pytest.approx(-0.10), g["within"]


def test_rank_agreement_is_the_originals_and_says_which_days_it_could_not_use():
    rows, spy = _world()
    c = skill.diagnose(rows, spy, total_recorded=len(rows))["confidence"]
    kept, _ = skill.results(rows, spy)
    agreement = skill.interval(skill.daily(kept)[1])
    assert c["rank_agreement"]["all"]["mean"] == pytest.approx(agreement["mean"])
    for side in ("BUY", "SELL"):
        part = skill.interval(skill.daily([k for k in kept if k["side"] == side])[1])
        assert c["rank_agreement"][side]["mean"] == pytest.approx(part["mean"])
    a = c["rank_agreement"]["all"]
    assert a["days_ranked"] + a["days_too_few_signals"] + a["days_nothing_to_rank"] == len({k["day"] for k in kept})
    assert a["days_too_few_signals"] > 0


def test_ties_and_group_sizes_are_reported():
    rows, spy = _confounded()
    c = skill.diagnose(rows, spy, total_recorded=len(rows))["confidence"]
    assert c["ties"] == {"signals_sharing_a_score_that_day": 1.0, "distinct_scores_per_day_median": 2}
    assert sum(g["signals"] for g in c["groups"]) == len(skill.results(rows, spy)[0])
    # Cut at tied scores the thirds are not thirds, and the reader has to be told.
    assert any("not equal thirds" in note for note in c["limits"])


def test_confidence_by_regime_keeps_the_missing_ones_apart():
    rows, spy = _world()
    by = {g["group"]: g for g in skill.diagnose(rows, spy, total_recorded=len(rows))["confidence"]["by_regime"]}
    assert set(by) == {"LOW_VOL", "HIGH_VOL", "not recorded"}
    assert all(0.28 <= g["p10"] <= g["median"] <= g["p90"] <= 0.9 for g in by.values())


# ── stops and targets ────────────────────────────────────────────────────────

def test_geometry_and_time_to_each_outcome():
    days = _sessions(80)
    rows = [_row(days[i], days[i + 2], days_to_resolve=n) for i, n in enumerate((1, 3, 9, None, 3, 3))]
    rows[5]["atr"] = None
    e = skill.diagnose(rows, {d: 100.0 for d in days}, total_recorded=len(rows))["exits"]
    stop = e["days_to_outcome"][0]
    assert (stop["group"], stop["median"], stop["measured"], stop["missing"]) == ("stop_hit", 3, 5, 1)
    assert e["reward_to_risk"]["median"] == pytest.approx(2) and e["stop_in_atr"]["median"] == pytest.approx(2)
    assert e["target_in_atr"]["median"] == pytest.approx(4) and e["stop_in_atr"]["missing"] == 1


def test_censored_and_complete_excursions_are_never_mixed():
    days = _sessions(80)
    rows = [_row(days[i], days[i + 2]) for i in range(6)]
    rows[0] |= {"full_window_days": 3, "mfe_full_pct": Decimal("0.5")}         # a 3-day window is not a 20-session measurement
    rows[1] |= {"full_window_days": None, "mfe_full_pct": None, "mae_full_pct": None}
    e = skill.diagnose(rows, {d: 100.0 for d in days}, total_recorded=len(rows))["exits"]
    until = e["excursions_until_resolved"][0]
    full = e["excursions_full_window"][0]
    assert (until["measured"], until["mfe_median"], until["mae_median"]) == (6, pytest.approx(0.01), pytest.approx(-0.04))
    assert (full["measured"], full["coverage"], full["mfe_median"]) == (4, pytest.approx(4 / 6), pytest.approx(0.09))
    assert full["reached_target_distance"] == 1.0
    text = skill.diagnostics_text(skill.diagnose(rows, {d: 100.0 for d in days}, total_recorded=len(rows)))
    assert "do not say which came first" in text and "needs a replay" in text


def test_expired_signals_are_judged_after_costs():
    days = _sessions(80)
    rows = [_row(days[i], days[i + 2], status="expired", exit_price=Decimal(p)) for i, p in enumerate(("100.05", "102", "98", "104", "97"))]
    x = skill.diagnose(rows, {d: 100.0 for d in days}, total_recorded=len(rows))["exits"]["expired"]
    assert x["signals"] == 5 and x["made_money"] == pytest.approx(2 / 5)       # +0.05% does not cover the 0.10% cost


# ── data quality ─────────────────────────────────────────────────────────────

def test_every_signal_is_accounted_for_and_missing_is_not_zero():
    days = _sessions(80)
    spy = {d: 100.0 for d in days if d != days[7]}
    rows = [_row(days[i], days[i + 2]) for i in range(5)]
    rows += [_row(days[10], days[12], exit_price=Decimal("NaN"), status="expired"), _row(days[11], days[13], status="pending"),
             _row(days[7], days[9], ticker="NOSPY"), _row(days[79], days[79]), _row(days[4] + timedelta(days=1), days[8], ticker="SAT"),
             _row(days[12], days[14], resolved_at=None), _row(days[13], days[15], entry_price=Decimal("0"))]
    rows[0] |= {"regime": None, "atr": None}
    rows[1] |= {"stop_price": Decimal("104")}                                   # above the entry of a BUY
    q = skill.diagnose(rows, spy, total_recorded=40)["data_quality"]
    assert (q["recorded"], q["unique"], q["duplicates_excluded"]) == (40, 12, 28)
    assert q["excluded"] == {"exit price is not a number": 1, "no result recorded": 1, "not on a trading day": 2, "result incomplete": 2, "too recent": 1}
    assert q["usable"] + sum(q["excluded"].values()) == q["unique"]
    assert (q["on_a_weekend"], q["on_a_weekday_without_spy"]) == (1, 1)
    assert q["weekdays_without_spy"] == [days[7].isoformat()]
    assert q["missing_in_usable"]["regime"] == 1 and q["missing_in_usable"]["atr"] == 1 and q["missing_in_usable"]["rsi"] == 0
    assert q["stop_or_target_on_the_wrong_side"] == 1


def test_where_the_blank_prices_are():
    days = _sessions(80)
    rows = [_row(days[i], days[i + 2]) for i in range(10)]
    rows += [_row(days[i], days[40], ticker=f"B{i}", action="SELL", exit_price=Decimal("NaN"), status="expired") for i in range(3)]
    b = skill.diagnose(rows, {d: 100.0 for d in days}, total_recorded=len(rows))["data_quality"]["blank_prices"]
    assert (b["signals"], b["tickers"], b["resolution_days"], b["largest_share_on_one_resolution_day"]) == (3, 3, 1, 1.0)
    by = {g["group"]: g for g in b["by_direction"]}
    assert (by["BUY"]["blank"], by["BUY"]["share"], by["SELL"]["blank"], by["SELL"]["share"]) == (0, 0, 3, 1)


@pytest.mark.parametrize("bad", [{"stop_price": Decimal("NaN")}, {"atr": Decimal("0")}, {"atr": Decimal("NaN")}, {"days_to_resolve": None},
                                 {"max_favorable_pct": Decimal("NaN")}, {"signal_engine_version": ""}, {"generated_at": datetime(2026, 1, 5, 16)}])
def test_a_bad_value_is_left_out_of_its_own_measure_only(bad):
    days = _sessions(80)
    rows = [_row(days[i], days[i + 2]) for i in range(8)]
    rows[0] |= bad
    d = skill.diagnose(rows, {x: 100.0 for x in days}, total_recorded=len(rows))
    assert d["data_quality"]["usable"] == 8 and d["reconciliation"]["ok"]
    json.dumps(d, allow_nan=False)


# ── when the signal was made ─────────────────────────────────────────────────

def test_an_evening_signal_is_priced_a_session_before_spy_starts():
    """00:15 UTC on Wednesday is Tuesday evening in New York: the entry is Tuesday's close, the report starts SPY at Wednesday's."""
    days = _sessions(80)
    spy = {d: 100.0 for d in days[:3]} | {d: 110.0 for d in days[3:]}
    rows = [_row(days[i], days[i + 4], generated_at=_at(days[i], 0, 15)) for i in range(6)] + \
           [_row(days[i], days[i + 4], ticker="B", generated_at=_at(days[i], 15)) for i in range(6)]
    d = skill.diagnose(rows, spy, total_recorded=len(rows))
    t = d["benchmark_timing"]
    assert t["signals_priced_a_session_early"] == 6
    kept, _ = skill.results(rows, spy)
    start = {k["day"]: max(days.index(k["day"]) - 1, 0) for k in kept}
    want = [k["own"] - (spy[days[days.index(k["day"]) + 4]] / spy[days[start[k["day"]]]] - 1) if k["row"]["generated_at"].hour == 0 else k["excess"] for k in kept]
    assert t["aligned_excess"] == pytest.approx(np.mean(want)) and t["official_excess"] == pytest.approx(d["attribution"]["overall"]["excess"])
    assert {g["group"] for g in d["attribution"]["breakdowns"]["signal_time"]} == {"evening before", "market hours"}


@pytest.mark.parametrize("when,label", [
    (datetime(2026, 1, 7, 0, 15, tzinfo=timezone.utc), "evening before"), (datetime(2026, 1, 7, 13, 0, tzinfo=timezone.utc), "before the open"),
    (datetime(2026, 1, 7, 14, 30, tzinfo=timezone.utc), "market hours"), (datetime(2026, 1, 7, 21, 0, tzinfo=timezone.utc), "after the close"),
    (datetime(2026, 7, 8, 13, 30, tzinfo=timezone.utc), "market hours"), (datetime(2026, 7, 8, 13, 29, tzinfo=timezone.utc), "before the open")])
def test_new_york_time_follows_summer_time(when, label):
    assert skill.signal_time(when) == label


# ── output and safety ────────────────────────────────────────────────────────

def test_the_output_is_deterministic_aggregate_only_and_valid_json():
    rows, spy = _world()
    one = skill.diagnostics_json(skill.diagnose(rows, spy, total_recorded=len(rows)))
    two = skill.diagnostics_json(skill.diagnose([dict(r) for r in rows], dict(spy), total_recorded=len(rows)))
    assert one == two
    parsed = json.loads(one, parse_constant=lambda c: pytest.fail(f"{c} in the JSON"))
    assert parsed["schema"] == "signal-diagnostics/1" and parsed["exploratory"] is True
    secret = [r | {"ticker": "ZZSECRET"} if i == 0 else r for i, r in enumerate(rows)]
    d = skill.diagnose(secret, spy, total_recorded=len(rows))
    assert "ZZSECRET" not in skill.diagnostics_json(d) + skill.diagnostics_text(d)
    assert not any(isinstance(v, float) and not math.isfinite(v) for v in _leaves(parsed))


def _leaves(x):
    if isinstance(x, dict):
        x = list(x.values())
    if isinstance(x, list):
        for v in x:
            yield from _leaves(v)
    else:
        yield x


class _Session:
    """Records each statement and answers the two reads."""
    def __init__(self, rows, log):
        self.rows, self.log = rows, log

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    async def execute(self, statement):
        sql = str(statement)
        self.log.append(sql)
        if "count(*)" in sql.lower():
            return type("R", (), {"scalar": lambda _self: len(self.rows) * 3})()
        return [type("Row", (), {"_mapping": r})() for r in self.rows] if "SELECT" in sql else None

    async def rollback(self):
        self.log.append("ROLLBACK")


@pytest.fixture
def run(monkeypatch, capsys):
    import asyncio
    import app.core.database as database
    import app.services.spy_scorecard as spy_scorecard
    rows, spy = _world()

    async def fetch(_now):
        return spy

    def go(*argv):
        log = []
        monkeypatch.setattr(database, "AsyncSessionLocal", lambda: _Session(rows, log))
        monkeypatch.setattr(spy_scorecard, "fetch_spy", fetch)
        code = asyncio.run(skill.main(list(argv)))
        return code, capsys.readouterr().out, log
    go.rows, go.spy = rows, spy
    return go


def test_without_arguments_the_report_is_exactly_what_it_was(run):
    code, out, log = run()
    assert code == 0 and out == "\n".join(skill.report(run.rows, run.spy)) + "\n"
    assert log == ["SET TRANSACTION READ ONLY", "SET LOCAL statement_timeout = 60000", skill.SQL, "ROLLBACK"]


@pytest.mark.parametrize("argv", [("--diagnostics",), ("--diagnostics", "--format", "text"), ("--diagnostics", "--format", "json")])
def test_diagnostics_only_read_from_one_snapshot(run, argv):
    code, out, log = run(*argv)
    assert code == 0 and log[0] == "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY" and log[-1] == "ROLLBACK"
    assert not any(w in sql.upper().split() for sql in log for w in ("INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "CREATE", "TRUNCATE"))
    if "json" in argv:
        assert json.loads(out)["data_quality"]["duplicates_excluded"] == len(run.rows) * 2
    else:
        assert out.startswith("== Equity signals against SPY ==") and "Reconciliation: OK" in out


def test_json_alone_is_refused_rather_than_ignored(run):
    with pytest.raises(SystemExit) as stop:
        run("--format", "json")
    assert stop.value.code == 2


def test_a_result_that_does_not_reconcile_is_an_error(run, monkeypatch):
    real = skill.weights
    monkeypatch.setattr(skill, "weights", lambda kept: [w * 1.01 for w in real(kept)])
    code, out, _ = run("--diagnostics")
    assert code == 1 and "Reconciliation: FAILED" in out


def test_the_diagnostic_query_picks_the_same_signals_as_the_original():
    def core(sql):
        return " ".join(sql.split("FROM", 1)[1].split()), " ".join(sql.split("ticker, action, confidence", 1)[0].split())
    assert core(skill.SQL) == core(skill.DIAGNOSTIC_SQL)
    source = SCRIPT.read_text()
    assert not any(name in source for name in ("get_broker", "ibkr", "trade_desk", "session.commit"))
