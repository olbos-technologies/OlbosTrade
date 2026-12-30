"""The desk against SPY: only measured days, the same starting money, and no verdict from a short, lucky or broken record."""
from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException

from app.api.routes import analytics
from app.services import spy_scorecard as sc
from app.services.trade_scope import AmbiguousOwner

ET = ZoneInfo("America/New_York")
BASE = 125_000.0


def at(day, hour, minute=0):
    return datetime(2026, 11, day, hour, minute, tzinfo=ET).astimezone(timezone.utc)


def sessions(n, start=date(2026, 11, 2)):
    out, day = [], start
    while len(out) < n:
        if day.weekday() < 5:
            out.append(day)
        day += timedelta(days=1)
    return out


def card(desk, spy, trades=100, start=BASE, late=0, **kw):
    """From daily profits in dollars and SPY prices, asked for `late` calendar days after the last one."""
    days = sessions(len(desk))
    now = datetime.combine(days[-1] + timedelta(days=late), datetime.min.time(), tzinfo=ET) + timedelta(hours=17)
    return sc.build({d: start + p for d, p in zip(days, desk)}, dict(zip(days, spy)), BASE, trades, **{"paper": True, "now": now, **kw})


# ── which value is a day's value ─────────────────────────────────────────────

def test_the_value_nearest_the_close_is_used_and_nothing_else_stands_in():
    rows = [(at(2, 15, 40), 10.0, 1), (at(2, 16, 5), 11.0, 1), (at(2, 16, 25), 12.0, 1), (at(3, 12), 99.0, 1), (at(4, 16), 13.0, 1)]
    values, frozen = sc.closing_values(rows, {date(2026, 11, d) for d in (2, 3, 4)})
    assert values == {date(2026, 11, 2): 11.0, date(2026, 11, 4): 13.0} and frozen == []       # the 3rd was not measured


def test_a_value_that_did_not_move_while_positions_were_open_is_left_out():
    rows = [(at(2, 16), 10.0, 4), (at(3, 16), 10.0, 4), (at(4, 16), 11.0, 4), (at(5, 16), 11.0, 0)]
    values, frozen = sc.closing_values(rows, {date(2026, 11, d) for d in (2, 3, 4, 5)})
    assert frozen == [date(2026, 11, 3)] and date(2026, 11, 5) in values                        # with no positions a flat day is real


def test_days_without_a_market_and_impossible_values_are_ignored():
    rows = [(at(7, 16), 10.0, 1), (at(9, 16), 0, 1), (at(10, 16), float("nan"), 1)]
    assert sc.closing_values(rows, {date(2026, 11, 9), date(2026, 11, 10)}) == ({}, [])


# ── SPY ──────────────────────────────────────────────────────────────────────

def payload(days, closes, symbol="SPY", currency="USD"):
    stamps = [int(datetime(d.year, d.month, d.day, 9, 30, tzinfo=ET).timestamp()) for d in days]
    return {"chart": {"result": [{"meta": {"symbol": symbol, "currency": currency}, "timestamp": stamps,
                                  "indicators": {"adjclose": [{"adjclose": closes}], "quote": [{"close": [1.0] * len(days)}]}}]}}


def test_dividends_are_included_and_an_unfinished_day_is_not():
    days = sessions(3)
    data = payload(days, [100.0, None, 102.0])
    assert sc.parse_spy(data, at(4, 15)) == {days[0]: 100.0}                                     # adjusted close, not the quote's
    with pytest.raises(ValueError, match="ends on 2026-11-04"):                                  # a stale answer is not today's comparison
        sc.parse_spy(data, at(9, 17))
    assert max(sc.parse_spy(data, at(5, 17))) == days[2]                                         # the newest bar may be late once
    assert sc.parse_spy(data, at(4, 16, 30)) == {days[0]: 100.0, days[2]: 102.0}


@pytest.mark.parametrize("bad", [{}, {"chart": {"result": None}}, payload(sessions(1), [1.0], symbol="QQQ"), payload(sessions(1), [1.0], currency="EUR"),
                                 payload(sessions(1), [None])])
def test_an_answer_that_is_not_spy_raises(bad):
    with pytest.raises(ValueError):
        sc.parse_spy(bad, at(9, 17))


# ── the comparison ───────────────────────────────────────────────────────────

def test_both_sides_start_with_the_same_money():
    out = card([0, 500, 1250], [100, 110, 102])
    assert out["desk"] == {"profit": 1250.0, "return_pct": 1.0, "worst_fall_pct": 0.0}
    assert out["spy"]["profit"] == 2500.0 and out["spy"]["return_pct"] == 2.0 and out["spy"]["worst_fall_pct"] == pytest.approx(7.27)
    assert out["lead"] == -1250.0 and out["status"] == "too_early"
    assert out["curve"][0] == {"day": "2026-11-02", "desk": 0.0, "spy": 0.0}


def test_missing_days_are_counted_not_filled():
    days = sessions(4)
    out = sc.build({days[0]: 1e6, days[2]: 1e6 + 10}, dict(zip(days, [100, 101, 102, 103])), BASE, 0, paper=True, now=at(5, 17))
    assert (out["sessions"], out["sessions_missing"], out["sessions_behind"]) == (2, 1, 1)
    assert [p["day"] for p in out["curve"]] == [days[0].isoformat(), days[2].isoformat()]


def wavy(n, daily, swing):
    total, out = 0.0, []
    for i in range(n):
        out.append(total)
        total += daily + (swing if i % 2 else -swing)
    return out


FLAT = [100.0] * 80


@pytest.mark.parametrize("n,trades,daily,swing,status", [
    (59, 100, 300, 50, "too_early"), (80, 29, 300, 50, "too_early"),            # good numbers do not shorten the wait
    (80, 100, 20, 900, "not_proven"), (80, 100, 300, 50, "ahead"), (80, 100, -300, 50, "behind"), (80, 100, 0, 0, "not_proven")])
def test_the_verdict_needs_time_trades_and_more_than_luck(n, trades, daily, swing, status):
    assert card(wavy(n, daily, swing), FLAT[:n], trades)["status"] == status


def test_interest_on_unused_money_cannot_win_the_comparison():
    growth = [8 * i for i in range(80)]                      # steady and small: could all be interest on the other 875,000
    noisy = [g + (3 if i % 2 else -3) for i, g in enumerate(growth)]
    assert card(noisy, FLAT)["status"] == "ahead"            # an account no larger than the desk has no such money
    big = card(noisy, FLAT, start=1_000_000.0)
    assert big["status"] == "not_proven" and big["interest_up_to"] == pytest.approx(875_000 * 0.05 * 109 / 365, abs=1)
    assert "could be interest" in sc.as_text(big)
    assert card(wavy(80, 600, 50), FLAT, start=1_000_000.0)["status"] == "ahead"                 # more than interest explains
    assert card(wavy(80, -300, 50), FLAT, start=1_000_000.0)["status"] == "behind"


def test_a_live_account_gets_no_verdict_because_cash_movements_are_not_recorded():
    deposits = [100 * i + (1 if i % 2 else 0) for i in range(80)]
    assert card(deposits, FLAT, paper=False)["status"] == "cash_flows_unknown"


def test_an_old_record_is_not_a_current_result():
    assert card(wavy(80, 300, 50), FLAT, late=3)["status"] == "ahead"
    out = card(wavy(80, 300, 50), FLAT, late=14)
    assert out["status"] == "out_of_date" and out["sessions_behind"] > 3 and "stopped too long ago" in sc.as_text(out)


def test_the_calendar_knows_weekends_and_holidays():
    assert sc.finished_sessions(date(2026, 12, 23), datetime(2026, 12, 28, 17, tzinfo=ET)) == [date(2026, 12, 24), date(2026, 12, 28)]


@pytest.mark.parametrize("move", [15_000, -15_000])
def test_a_reset_withholds_the_verdict_and_is_named(move):
    profits = wavy(80, 300, 50)
    profits = profits[:40] + [p + move for p in profits[40:]]
    out = card(profits, FLAT)
    assert out["status"] == "unreliable" and out["jump_days"] == [sessions(80)[40].isoformat()]
    assert "NO VERDICT" in sc.as_text(out) and out["jump_days"][0] in sc.as_text(out)


def test_one_measured_day_is_not_a_result():
    out = card([0], [100])
    assert out["status"] == "not_started" and "desk" not in out and "Not enough" in sc.as_text(out)
    with pytest.raises(ValueError):
        sc.build({}, {}, 0, 0, paper=True, now=at(2, 17))


def test_the_printed_version_never_shows_the_account_value():
    text = sc.as_text(card([0, 500, 1250], [100, 110, 102], start=1_000_000.0))
    assert "+$1,250.00" in text and "TOO EARLY" in text and "1,001,250" not in text and "1,000,000" not in text


# ── who may see it ───────────────────────────────────────────────────────────

async def _ask(caller, operator, load):
    session = MagicMock(__aenter__=AsyncMock(return_value=MagicMock()), __aexit__=AsyncMock(return_value=False))
    owner = AsyncMock(side_effect=operator) if isinstance(operator, Exception) else AsyncMock(return_value=operator)
    with patch.object(analytics, "AsyncSessionLocal", return_value=session), patch.object(analytics, "scope_or_401", AsyncMock(return_value=caller)), \
         patch("app.services.trade_scope.autonomous_scope", owner), patch.object(sc, "load", load):
        return await analytics.get_spy_scorecard(MagicMock())


@pytest.mark.asyncio
async def test_only_the_accounts_operator_sees_it():
    me, load = uuid.uuid4(), AsyncMock(return_value={"status": "too_early"})
    assert await _ask(me, me, load) == {"status": "too_early"}
    assert await _ask(None, None, load) == {"status": "too_early"}               # sign-in switched off: one operator
    load.reset_mock()
    for operator in (uuid.uuid4(), AmbiguousOwner("two")):
        with pytest.raises(HTTPException) as refused:
            await _ask(me, operator, load)
        assert refused.value.status_code == 403
    load.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_failed_read_is_an_error_not_a_flat_line():
    with pytest.raises(HTTPException) as failed:
        await _ask(None, None, AsyncMock(side_effect=RuntimeError("secret detail")))
    assert failed.value.status_code == 503 and "secret" not in failed.value.detail
