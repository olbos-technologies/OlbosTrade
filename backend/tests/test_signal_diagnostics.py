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
        assert d["partitions"]["overall"]["excess"] == pytest.approx(overall, abs=1e-12)
        assert set(d["partitions"]["tables"]) == {"direction_and_outcome", "direction", "outcome", "confidence", "regime", "month", "engine_version", "stop_distance",
                                                       "target_distance", "signal_time"}
        for name, groups in d["partitions"]["tables"].items():
            assert sum(g["contribution_bps"] for g in groups) == pytest.approx(overall * 1e4, abs=1e-8), name
            assert sum(g["signals"] for g in groups) == d["coverage"]["usable"], name
            assert sum(g["weight"] for g in groups) == pytest.approx(1), name
        assert d["partitions"]["reconciliation"]["ok"] and d["partitions"]["reconciliation"]["largest_gap_bps"] < 1e-6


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
    assert d["partitions"]["overall"]["excess"] == pytest.approx((first + second) / 2)
    buy, sell = d["partitions"]["tables"]["direction"]
    assert (buy["group"], buy["signals"], buy["trading_days"], buy["periods"]) == ("BUY", 54, 5, 1)
    assert buy["weight"] == pytest.approx(0.5) and sell["contribution_bps"] == pytest.approx(second / 2 * 1e4)
    assert buy["per_signal_excess"] == pytest.approx((50 * -0.10 + 4 * 0.10) / 54 - skill.COST)       # the original table's average


def test_a_short_block_has_no_weight_but_is_still_counted():
    days = _sessions(80)
    spy = {d: 100.0 for d in days}
    rows = [_row(days[i], days[i + 2]) for i in range(6)] + [_row(days[i], days[i + 2], action="SELL") for i in (20, 21)]
    d = skill.diagnose(rows, spy, total_recorded=len(rows))
    sell = d["partitions"]["tables"]["direction"][1]
    assert (sell["signals"], sell["weight"], sell["contribution_bps"], sell["excess"], sell["periods"]) == (2, 0, 0, None, 0)
    assert d["partitions"]["signals_without_weight"] == 2 and d["partitions"]["reconciliation"]["ok"]


def test_parts_of_the_result_and_other_costs_add_up():
    rows, spy = _world()
    a = skill.diagnose(rows, spy, total_recorded=len(rows))["partitions"]
    parts = a["components_bps"]
    assert parts["stock_move"] - parts["cost"] - parts["benchmark"] == pytest.approx(a["overall"]["excess"] * 1e4, abs=1e-8)
    assert parts["cost"] == pytest.approx(skill.COST * 1e4)
    by_cost = {round(c["round_trip_bps"]): c["excess"] for c in a["cost_scenarios"]}
    assert by_cost[10] == pytest.approx(a["overall"]["excess"]) and by_cost[0] - by_cost[30] == pytest.approx(0.0030)
    for g in a["tables"]["month"]:
        assert g["return"] - g["benchmark"] == pytest.approx(g["excess"])


def test_the_verdict_and_the_original_report_are_untouched():
    rows, spy = _world()
    d = skill.diagnose(rows, spy, total_recorded=len(rows))
    text = skill.diagnostics_text(d)
    assert d["baseline"]["beat_spy"]["answer"].startswith("TOO EARLY") and d["baseline"]["beat_spy"]["blocks"] == 4
    assert d["baseline"]["report"] == skill.report(rows, spy)
    assert text.startswith("\n".join(skill.report(rows, spy)))
    assert "EXPLORATORY" in text


def test_too_many_missing_results_still_refuse_a_verdict():
    rows, spy = _world(sessions=180)
    rows = [r | {"status": "pending"} if i % 5 == 0 else r for i, r in enumerate(rows)]
    assert skill.diagnose(rows, spy, total_recorded=len(rows))["baseline"]["beat_spy"]["answer"].startswith("NO VERDICT")


def test_nothing_usable_is_said_plainly_and_not_reported_as_zero():
    days = _sessions(60)
    d = skill.diagnose([_row(days[-2], days[-1])], {x: 100.0 for x in days}, total_recorded=1)
    assert d["partitions"] is None and d["coverage"]["usable"] == 0
    assert "nothing to attribute" in skill.diagnostics_text(d)
    few = skill.diagnose([_row(days[0], days[2])], {x: 100.0 for x in days}, total_recorded=1)
    assert few["partitions"]["overall"]["excess"] is None and few["partitions"]["reconciliation"]["ok"] is None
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
    gaps = {g["within"]: g for g in skill.diagnose(rows, spy, total_recorded=len(rows))["ranking"]["high_minus_low"]}
    assert gaps["everything"]["gap"] == pytest.approx(-0.04 / 3)
    assert gaps["direction"]["gap"] == pytest.approx(0, abs=1e-12) and gaps["direction"]["coverage"] == 1
    assert gaps["month"]["gap"] == pytest.approx(-0.04 / 3)
    assert gaps["everything"]["periods_behind"] == gaps["everything"]["periods"] == 4
    assert gaps["engine version"]["gap"] == pytest.approx(gaps["everything"]["gap"])
    short = rows + [_row(day, day + timedelta(days=1), ticker=f"S{t}", confidence=Decimal("0.8" if t else "0.3")) for day in sorted(spy)[81:83] for t in range(2)
                    if day + timedelta(days=1) in spy]
    assert skill.diagnose(short, spy, total_recorded=len(short))["ranking"]["high_minus_low"][0]["periods"] == 4      # two days are not a period


def test_a_gap_made_by_the_kind_of_setup_disappears_inside_it():
    days = _sessions(110)
    spy = {d: 100.0 for d in days}
    rows = [_row(days[i], days[i + 5], ticker=f"T{t}", status="expired", rsi=[Decimal("30"), Decimal("50"), Decimal("70"), None][t % 4],
                 exit_price=Decimal("95") if t % 4 == 0 else Decimal("102"), confidence=Decimal("0.8") if t in (0, 4, 1) else Decimal("0.3"))
            for i in range(80) for t in range(12)]
    gaps = {g["within"]: g for g in skill.diagnose(rows, spy, total_recorded=len(rows))["ranking"]["high_minus_low"]}
    assert gaps["everything"]["gap"] < -0.02 and gaps["setup (RSI zone)"]["gap"] == pytest.approx(0, abs=1e-12)


def test_a_gap_made_by_the_time_of_day_disappears_inside_it():
    days = _sessions(110)
    rows = [_row(days[i], days[i + 5], ticker=f"T{t}", status="expired", generated_at=_at(days[i], 0 if t < 6 else 15),
                 exit_price=Decimal("97") if t < 6 else Decimal("101"), confidence=Decimal("0.8") if t in (0, 1, 6) else Decimal("0.3"))
            for i in range(1, 80) for t in range(12)]
    gaps = {g["within"]: g for g in skill.diagnose(rows, _flat(days), total_recorded=len(rows))["ranking"]["high_minus_low"]}
    assert gaps["everything"]["gap"] == pytest.approx(-0.04 * (2 / 3 - 4 / 9)) and gaps["signal time"]["gap"] == pytest.approx(0, abs=1e-12)


def test_a_real_inverse_relationship_survives_every_control():
    rows, spy = _confounded()
    rows = [r | {"exit_price": Decimal(str(100 + (1 if r["action"] == "BUY" else -1) * (-5 if r["confidence"] > Decimal("0.5") else 5)))} for r in rows]
    for g in skill.diagnose(rows, spy, total_recorded=len(rows))["ranking"]["high_minus_low"]:
        assert g["gap"] is None or g["gap"] == pytest.approx(-0.10), g["within"]


def test_rank_agreement_is_the_originals_and_says_which_days_it_could_not_use():
    rows, spy = _world()
    c = skill.diagnose(rows, spy, total_recorded=len(rows))["ranking"]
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
    c = skill.diagnose(rows, spy, total_recorded=len(rows))["ranking"]
    assert c["ties"] == {"signals_sharing_a_score_that_day": 1.0, "distinct_scores_per_day_median": 2}
    assert sum(g["signals"] for g in c["groups"]) == len(skill.results(rows, spy)[0])
    # Cut at tied scores the thirds are not thirds, and the reader has to be told.
    assert any("not equal thirds" in note for note in c["limits"])


def test_confidence_by_regime_keeps_the_missing_ones_apart():
    rows, spy = _world()
    by = {g["group"]: g for g in skill.diagnose(rows, spy, total_recorded=len(rows))["ranking"]["by_regime"]}
    assert set(by) == {"LOW_VOL", "HIGH_VOL", "not recorded"}
    assert all(0.28 <= g["p10"] <= g["median"] <= g["p90"] <= 0.9 for g in by.values())


# ── stops and targets ────────────────────────────────────────────────────────

def test_geometry_and_time_to_each_outcome():
    days = _sessions(80)
    rows = [_row(days[i], days[i + 2], days_to_resolve=n) for i, n in enumerate((1, 3, 9, None, 3, 3))]
    rows[5]["atr"] = None
    e = skill.diagnose(rows, {d: 100.0 for d in days}, total_recorded=len(rows))["geometry"]
    stop = e["days_to_outcome"][0]
    assert (stop["group"], stop["median"], stop["measured"], stop["missing"]) == ("stop_hit", 3, 5, 1)
    assert e["reward_to_risk"]["median"] == pytest.approx(2) and e["stop_in_atr"]["median"] == pytest.approx(2)
    assert e["target_in_atr"]["median"] == pytest.approx(4) and e["stop_in_atr"]["missing"] == 1


def test_censored_and_complete_excursions_are_never_mixed():
    days = _sessions(80)
    rows = [_row(days[i], days[i + 2]) for i in range(6)]
    rows[0] |= {"full_window_days": 3, "mfe_full_pct": Decimal("0.5")}         # a 3-day window is not a 20-session measurement
    rows[1] |= {"full_window_days": None, "mfe_full_pct": None, "mae_full_pct": None}
    e = skill.diagnose(rows, {d: 100.0 for d in days}, total_recorded=len(rows))["geometry"]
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
    x = skill.diagnose(rows, {d: 100.0 for d in days}, total_recorded=len(rows))["geometry"]["expired"]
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
    q = skill.diagnose(rows, spy, total_recorded=40, calendar=[d for d in days if d != days[20]])["coverage"]
    assert (q["recorded"], q["unique"], q["duplicates_excluded"]) == (40, 12, 28)
    assert q["excluded"] == {"exit price is not a number": 1, "no result recorded": 1, "not on a trading day": 2, "result incomplete": 2, "too recent": 1}
    assert q["usable"] + sum(q["excluded"].values()) == q["unique"]
    assert (q["on_a_weekend"], q["on_a_holiday"], q["on_a_session_without_spy"]) == (1, 0, 1)
    assert q["sessions_without_spy"] == [days[7].isoformat()]                  # a missing quote, not a holiday
    assert (q["missing_rate"]["missing"], q["missing_rate"]["measured"], q["missing_rate"]["limit"]) == (4, 5, 0.10)
    assert q["missing_in_usable"]["regime"] == 1 and q["missing_in_usable"]["atr"] == 1 and q["missing_in_usable"]["rsi"] == 0
    assert q["stop_or_target_on_the_wrong_side"] == 1


def test_where_the_blank_prices_are():
    days = _sessions(80)
    rows = [_row(days[i], days[i + 2]) for i in range(10)]
    rows += [_row(days[i], days[40], ticker=f"B{i}", action="SELL", exit_price=Decimal("NaN"), status="expired") for i in range(3)]
    b = skill.diagnose(rows, {d: 100.0 for d in days}, total_recorded=len(rows))["coverage"]["blank_prices"]
    assert (b["signals"], b["tickers"], b["resolution_days"], b["largest_share_on_one_resolution_day"]) == (3, 3, 1, 1.0)
    by = {g["group"]: g for g in b["by_direction"]}
    assert (by["BUY"]["missing"], by["BUY"]["share"], by["SELL"]["missing"], by["SELL"]["share"], by["SELL"]["over_limit"]) == (0, 0, 3, 1, True)
    assert [(g["group"], g["missing"]) for g in b["by_period"]] == [("1", 3)]


@pytest.mark.parametrize("bad", [{"stop_price": Decimal("NaN")}, {"atr": Decimal("0")}, {"atr": Decimal("NaN")}, {"days_to_resolve": None},
                                 {"max_favorable_pct": Decimal("NaN")}, {"signal_engine_version": ""}, {"generated_at": datetime(2026, 1, 5, 16)}])
def test_a_bad_value_is_left_out_of_its_own_measure_only(bad):
    days = _sessions(80)
    rows = [_row(days[i], days[i + 2]) for i in range(8)]
    rows[0] |= bad
    d = skill.diagnose(rows, {x: 100.0 for x in days}, total_recorded=len(rows))
    assert d["coverage"]["usable"] == 8 and d["partitions"]["reconciliation"]["ok"]
    json.dumps(d, allow_nan=False)


# ── when the signal was made ─────────────────────────────────────────────────

def test_an_evening_signal_is_priced_a_session_before_spy_starts():
    """00:15 UTC on Wednesday is Tuesday evening in New York: the entry is Tuesday's close, the report starts SPY at Wednesday's."""
    days = _sessions(80)
    spy = {d: 100.0 for d in days[:3]} | {d: 110.0 for d in days[3:]}
    rows = [_row(days[i], days[i + 4], generated_at=_at(days[i], 0, 15)) for i in range(1, 7)] + \
           [_row(days[i], days[i + 4], ticker="B", generated_at=_at(days[i], 15)) for i in range(1, 7)]
    d = skill.diagnose(rows, spy, total_recorded=len(rows))
    t = d["benchmark_timing"]
    assert t["signals_priced_a_session_early"] == 6
    kept, _ = skill.results(rows, spy)
    start = {k["day"]: days.index(k["day"]) - 1 for k in kept}
    want = [k["own"] - (spy[days[days.index(k["day"]) + 4]] / spy[days[start[k["day"]]]] - 1) if k["row"]["generated_at"].hour == 0 else k["excess"] for k in kept]
    assert t["aligned_excess"] == pytest.approx(np.mean(want)) and t["official_excess"] == pytest.approx(d["partitions"]["overall"]["excess"])
    assert {g["group"] for g in d["partitions"]["tables"]["signal_time"]} == {"evening before", "market hours"}


def test_the_timing_comparison_is_withheld_when_the_close_before_is_not_known():
    """The next best close is another day's price. Using it would look like an answer to the question asked."""
    days = _sessions(80)
    rows = [_row(days[i], days[i + 4], generated_at=_at(days[i], 0, 15)) for i in range(1, 9)]
    whole = skill.diagnose(rows, _flat(days), total_recorded=8, calendar=days)["benchmark_timing"]
    assert whole["previous_close_unknown"] == 0 and whole["aligned_excess"] is not None
    gap = {d: p for d, p in _flat(days).items() if d != days[3]}                   # the close before days[4]
    first = [_row(days[0], days[4], generated_at=_at(days[0], 0, 15))] + rows       # nothing at all before days[0]
    for signals, spy, calendar, unknown in ((rows, gap, days, 1), (first, _flat(days), days, 1), (first, _flat(days), None, 1)):
        d = skill.diagnose(signals, spy, total_recorded=9, calendar=calendar)
        t = d["benchmark_timing"]
        assert (t["previous_close_unknown"], t["aligned_excess"], t["aligned_low"], t["aligned_high"]) == (unknown, None, None, None)
        assert t["official_excess"] == d["partitions"]["overall"]["excess"] and d["trusted"]
        assert "cannot be compared" in skill.diagnostics_text(d)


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
    assert {"provenance", "coverage", "baseline", "partitions", "ranking", "geometry", "limitations", "units"} <= set(parsed)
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


# ── the implementation brief's own cases ─────────────────────────────────────

NOW = datetime(2026, 12, 31, 20, tzinfo=timezone.utc)


def _flat(days):
    return {d: 100.0 for d in days}


def _with_excess(day, end, bps, **over):
    """A BUY whose result after the 10 bp cost, against a flat SPY, is `bps`."""
    return _row(day, end, exit_price=Decimal(100) * (1 + Decimal(bps + 10) / 10000), **over)


def test_the_hand_calculation():
    days = _sessions(80)
    rows = [_with_excess(days[0], days[2], -100, ticker=f"T{i}") for i in range(9)]
    rows += [_with_excess(days[i], days[i + 2], 25, status="target_hit") for i in range(1, 5)]
    d = skill.diagnose(rows, _flat(days), total_recorded=len(rows))
    p = d["partitions"]
    assert p["overall"]["contribution_bps"] == pytest.approx(0, abs=1e-9)
    assert p["overall"]["per_signal_excess"] * 1e4 == pytest.approx(-800 / 13)
    assert {g["group"]: g["contribution_bps"] for g in p["tables"]["direction_and_outcome"]} == pytest.approx({"BUY stop_hit": -20, "BUY target_hit": 20})
    assert d["baseline"]["beat_spy"]["answer"].startswith("TOO EARLY")


def test_the_hand_calculation_with_unequal_days_in_two_periods():
    """Period one: 5 days at +50. Period two: 10 days at -20, one of them with 4 signals. The average is (50 - 20) / 2."""
    days = _sessions(80)
    rows = [_with_excess(days[i], days[i + 2], 50) for i in range(5)]
    rows += [_with_excess(days[20 + i], days[22 + i], -20, action="BUY", ticker=f"T{t}") for i in range(10) for t in range(4 if i == 0 else 1)]
    months = skill.diagnose(rows, _flat(days), total_recorded=len(rows))["partitions"]
    assert months["overall"]["contribution_bps"] == pytest.approx(15)
    assert months["overall"]["periods"] == 2 and months["overall"]["periods_behind"] == 1


def test_buy_and_sell_mirror_each_other_and_cost_is_taken_once():
    days = _sessions(80)
    spy = {d: 100.0 + i for i, d in enumerate(days)}
    buy = [_row(days[i], days[i + 3], exit_price=Decimal("103"), status="expired") for i in range(5)]
    sell = [r | {"action": "SELL", "stop_price": Decimal("104"), "target_price": Decimal("92")} for r in buy]
    a, b = (skill.diagnose(r, spy, total_recorded=5)["partitions"]["overall"] for r in (buy, sell))
    assert a["stock_bps"] == pytest.approx(-b["stock_bps"]) and a["spy_bps"] == pytest.approx(-b["spy_bps"]) and a["cost_bps"] == b["cost_bps"] == pytest.approx(10)
    for x in (a, b):
        assert x["stock_bps"] - x["spy_bps"] - x["cost_bps"] == pytest.approx(x["contribution_bps"])


def test_inputs_are_identified_and_their_order_does_not_matter():
    rows, spy = _world()
    for i, r in enumerate(rows):
        r["id"] = f"{i:08d}"
    one = skill.diagnostics_json(skill.diagnose(rows, spy, total_recorded=len(rows), now=NOW))
    shuffled = [rows[i] for i in np.random.default_rng(0).permutation(len(rows))]
    assert skill.diagnostics_json(skill.diagnose(shuffled, dict(reversed(spy.items())), total_recorded=len(rows), now=NOW)) == one
    p = json.loads(one)["provenance"]
    assert p["cutoff"] == NOW.isoformat() and p["source_revision"] is None and len(p["rows_sha256"]) == len(p["spy_sha256"]) == 64
    changed = [rows[0] | {"exit_price": rows[0]["exit_price"] + Decimal("0.0001")}] + rows[1:]
    q = skill.diagnose(changed, spy, total_recorded=len(rows), now=NOW)["provenance"]
    assert q["rows_sha256"] != p["rows_sha256"] and q["spy_sha256"] == p["spy_sha256"]


@pytest.mark.parametrize("bad,problem", [
    ({"exit_price": Decimal("0")}, "exit price not positive"), ({"exit_price": Decimal("-3")}, "exit price not positive"),
    ({"resolved_at": _at(_sessions(1)[0])}, "resolved before it was made"), ({"entry_price": Decimal("Infinity")}, "entry price not finite"),
    ({"action": "HOLD"}, "unknown direction"), ({"generated_at": _at(_sessions(80)[3]), "status": "won"}, "unknown outcome")])
def test_an_impossible_value_withholds_the_conclusions_instead_of_being_cleaned_away(bad, problem):
    days = _sessions(80)
    rows = [_row(days[i], days[i + 2]) for i in range(2, 9)]
    rows[1] |= bad
    d = skill.diagnose(rows, _flat(days), total_recorded=len(rows))
    assert d["baseline"]["problems"] == {problem: 1} and d["trusted"] is False
    assert d["partitions"] is d["ranking"] is d["geometry"] is None and d["baseline"]["report"] == skill.report(rows, _flat(days))
    assert problem in skill.diagnostics_text(d) and "withheld" in skill.diagnostics_text(d)


def test_a_signal_from_after_the_cutoff_is_a_problem_too():
    days = _sessions(80)
    rows = [_row(days[i], days[i + 2]) for i in range(8)]
    d = skill.diagnose(rows, _flat(days), total_recorded=8, now=_at(days[7], 1))
    assert d["baseline"]["problems"] == {"made after the cutoff": 1}


@pytest.mark.parametrize("score", [Decimal("NaN"), Decimal("1.2")])
def test_a_bad_confidence_withholds_only_the_confidence_findings(score):
    days = _sessions(80)
    rows = [_row(days[i], days[i + 2]) for i in range(8)]
    rows[0]["confidence"] = score
    d = skill.diagnose(rows, _flat(days), total_recorded=8)
    assert d["trusted"] and d["ranking"] is None and "confidence" not in d["partitions"]["tables"] and d["partitions"]["reconciliation"]["ok"]
    assert "Confidence: withheld" in skill.diagnostics_text(d)
    json.dumps(d, allow_nan=False)


def test_an_infinite_exit_is_missing_and_a_same_day_result_is_not_backwards():
    days = _sessions(80)
    rows = [_row(days[i], days[i + 2]) for i in range(8)] + [_row(days[9], days[11], exit_price=Decimal("Infinity"))]
    d = skill.diagnose(rows, _flat(days), total_recorded=9)
    assert d["trusted"] and d["coverage"]["excluded"] == {"exit price is not a number": 1}


def test_all_scores_tied_and_no_metadata_at_all():
    days = _sessions(80)
    blank = {k: None for k in ("regime", "signal_engine_version", "atr", "stop_price", "target_price", "mfe_full_pct", "mae_full_pct", "full_window_days",
                               "max_favorable_pct", "max_adverse_pct", "days_to_resolve", "rsi")}
    rows = [_row(days[i], days[i + 2], ticker=f"T{t}", **blank) for i in range(8) for t in range(6)]
    d = skill.diagnose(rows, _flat(days), total_recorded=len(rows))
    a = d["ranking"]["rank_agreement"]["all"]
    assert (a["days_ranked"], a["days_nothing_to_rank"], a["mean"]) == (0, 8, None)
    assert [g["group"] for g in d["partitions"]["tables"]["regime"]] == ["not recorded"] and d["partitions"]["reconciliation"]["ok"]
    assert d["geometry"]["excursions_full_window"][0]["coverage"] == 0 and d["geometry"]["reward_to_risk"]["median"] is None
    text = skill.diagnostics_text(d).split("EXPLORATORY")[1]
    assert "nan" not in text.lower() and "None" not in text


@pytest.mark.parametrize("periods,early", [(4, True), (5, True), (6, False)])
def test_the_six_period_rule(periods, early):
    days = _sessions(160)
    rows = [_with_excess(days[b * 20 + i], days[b * 20 + i + 2], 30 + b) for b in range(periods) for i in range(5)]
    d = skill.diagnose(rows, _flat(days), total_recorded=len(rows))
    assert d["baseline"]["beat_spy"]["answer"].startswith("TOO EARLY") is early
    assert "grants no permission to trade" in " ".join(d["limitations"])


@pytest.mark.parametrize("missing,refused", [(12, False), (14, True)])
def test_the_ten_percent_rule_is_strictly_more_than(missing, refused):
    days = _sessions(160)
    rows = [_with_excess(days[b * 20 + i], days[b * 20 + i + 2], 30, ticker=f"T{t}") for b in range(6) for i in range(6) for t in range(3)]
    rows += [_row(days[i], days[i + 2], ticker=f"M{i}", status="pending") for i in range(missing)]
    d = skill.diagnose(rows, _flat(days), total_recorded=len(rows))
    assert d["coverage"]["missing_rate"]["rate"] == pytest.approx(missing / (missing + 108))
    assert d["baseline"]["beat_spy"]["answer"].startswith("NO VERDICT") is refused


def test_warnings_come_before_the_findings():
    days = _sessions(80)
    rows = [_row(days[i], days[i + 2], regime=None, full_window_days=5, generated_at=_at(days[i], 0, 10)) for i in range(8)]
    rows += [_row(days[i], days[i + 2], ticker=f"M{i}", action="SELL", status="pending") for i in range(3)]
    d = skill.diagnose(rows, _flat(days), total_recorded=len(rows), calendar=days + [days[-1] + timedelta(days=1)])
    text = skill.diagnostics_text(d)
    warned = " ".join(d["warnings"])
    assert d["coverage"]["sessions_without_spy"] == [] and d["coverage"]["sessions_after_the_last_spy"] == 1       # late is not missing
    for words in ("1 of 6 periods", "SELL", "regime", "20-session", "previous close"):
        assert words in warned, words
    assert text.index(d["warnings"][0]) < text.index("Direction and outcome") < text.index("Confidence") < text.index("Not answered here")


def test_many_missing_quotes_are_counted_and_warned_about():
    days = _sessions(80)
    spy = {d: 100.0 for d in days if d not in days[30:42]}
    d = skill.diagnose([_row(days[i], days[i + 2]) for i in range(8)] + [_row(days[31], days[50])], spy, total_recorded=9, calendar=days)
    text = skill.diagnostics_text(d)
    assert len(d["coverage"]["sessions_without_spy"]) == 12 and "and 2 more" in text and "SPY has no price for 12 exchange sessions" in text
    assert d["coverage"]["on_a_session_without_spy"] == 1


def test_a_stop_on_the_wrong_side_is_a_warning_not_a_dropped_signal():
    days = _sessions(80)
    rows = [_row(days[i], days[i + 2]) for i in range(8)]
    rows[0]["stop_price"] = rows[0]["entry_price"]                                # no distance at all
    d = skill.diagnose(rows, _flat(days), total_recorded=8)
    assert d["coverage"]["usable"] == 8 and any("wrong side" in w for w in d["warnings"])


def test_nothing_in_the_application_reads_the_report():
    app = pathlib.Path(__file__).parents[1] / "app"
    files = list(app.rglob("*.py"))
    assert len(files) > 100
    assert not [f.name for f in files if "signal_skill_report" in f.read_text() or "signal-diagnostics" in f.read_text()]


def test_a_failed_read_is_an_error_with_no_report(run, monkeypatch, capsys):
    import asyncio
    import app.services.spy_scorecard as spy_scorecard

    async def down(_now):
        raise ValueError("postgresql://user:secret@host is not SPY")
    run("--diagnostics")
    monkeypatch.setattr(spy_scorecard, "fetch_spy", down)
    assert asyncio.run(skill.main(["--diagnostics", "--format", "json"])) == 1
    shown = capsys.readouterr()
    assert shown.out == "" and "ValueError" in shown.err and "secret" not in shown.err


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
        assert json.loads(out)["coverage"]["duplicates_excluded"] == len(run.rows) * 2
    else:
        assert out.startswith("== Equity signals against SPY ==") and "Every table rebuilds" in out


def test_json_alone_is_refused_rather_than_ignored(run):
    with pytest.raises(SystemExit) as stop:
        run("--format", "json")
    assert stop.value.code == 2


def test_a_result_that_does_not_reconcile_is_an_error(run, monkeypatch):
    real = skill.weights
    monkeypatch.setattr(skill, "weights", lambda kept: [w * 1.01 for w in real(kept)])
    code, out, _ = run("--diagnostics")
    assert code == 1 and "do not add up" in out and "Direction and outcome" not in out


def test_the_diagnostic_query_picks_the_same_signals_as_the_original():
    def core(sql):
        return " ".join(sql.split("FROM", 1)[1].split()), " ".join(sql.split("ticker, action, confidence", 1)[0].split())
    assert core(skill.SQL) == core(skill.DIAGNOSTIC_SQL)
    source = SCRIPT.read_text()
    assert not any(name in source for name in ("get_broker", "ibkr", "trade_desk", "session.commit"))
