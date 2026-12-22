"""
Read-only audit of the data an ML signal model could be trained on.

Prints counts, dates and ratios only. It runs every query inside a READ ONLY transaction, writes nothing, and needs no new
code in the running image, so it can be piped into the backend container without a deploy:

    docker compose -f docker-compose.hetzner.yml exec -T backend python - < backend/scripts/audit_training_data.py

"Unique" means one observation per (ticker, asset type, action, UTC day): the EARLIEST one, chosen without looking at what
happened next. A label is eligible only if that observation is decided, has a resolution time between its signal and now, has
every required feature, is old enough to have matured, and no later duplicate of the day disagrees with it.

"Mature" is approximated as 30 calendar days; the script does not count market sessions.

It never says a model is ready. It lists what blocks training; an empty list means only that these floors are met, and a
person still has to review balance, concentration and the data itself. The floors are conservative defaults chosen for this
audit, not an agreed release gate. Options are reported separately: their history records no outcomes.

Exit status 0 means every table was read, not that anything is ready. Each query has a time limit and a row limit; hitting
either counts as a failed read.
"""

from __future__ import annotations

import asyncio
import math
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

sys.path.insert(0, "/app")

MATURITY_DAYS = 30            # approximates the 20-bar horizon in calendar days
MIN_LABEL_SPAN_DAYS = 183     # the recorded decision: at least 6 months
MIN_ELIGIBLE = 150
MIN_MARKET_DATES = 100        # enough distinct days for five chronological folds of 20
MAX_ONE_DAY_SHARE = 0.10
MAX_UNRESOLVED_SHARE = 0.20
MIN_PER_CLASS = 30            # target hits and stop hits each
MAX_ROWS = 500_000
STATEMENT_TIMEOUT_MS = 60_000
TOTAL_TIMEOUT_S = 300
DECIDED = ("target_hit", "stop_hit", "expired")
FEATURES = ("rsi", "macd", "bb_pct_b", "volume_ratio", "atr")     # required; regime is reported only

# (column names returned, SQL select list). Evidence is reduced to a flag so the JSON never leaves the database.
QUERIES = {
    "signal_outcomes": ("ticker", "asset_type", "action", "status", "generated_at", "resolved_at") + FEATURES + ("regime",),
    "options_signal_history": ("ticker", "strategy", "short_strike", "long_strike", "expiration", "generated_at",
                               "credit_source", "has_evidence"),
    "options_scan_rejections": ("occurrences",),
    "trades": ("strategy", "entry_date", "exit_date", "pnl"),
}
EXPRESSIONS = {"has_evidence": "(evidence IS NOT NULL AND CAST(evidence AS text) NOT IN ('null', '{}')) AS has_evidence"}


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _span(moments) -> str:
    moments = sorted(_utc(m) for m in moments if m is not None)
    if not moments:
        return "none"
    days = {m.date() for m in moments}
    return f"{moments[0].date()} to {moments[-1].date()} ({len(days)} distinct days)"


def _pct(part: int, whole: int) -> str:
    return f"{100 * part / whole:.1f}%" if whole else "n/a"


def unique_signals(rows: list[dict]) -> tuple[list[dict], int]:
    """(earliest observation per signal-day, number of days whose duplicates disagree on a decided label).

    Each kept row carries ``conflict``; the choice never looks at the outcome.
    """
    groups = defaultdict(list)
    for r in rows:
        groups[(r["ticker"], r["asset_type"], r["action"], _utc(r["generated_at"]).date())].append(r)
    kept, conflicts = [], 0
    for members in groups.values():
        decided = {m["status"] for m in members if m["status"] in DECIDED}
        conflict = len(decided) > 1
        conflicts += conflict
        first = min(members, key=lambda m: (_utc(m["generated_at"]), tuple(str(m.get(f)) for f in FEATURES)))
        later = any(m["status"] in DECIDED for m in members)
        kept.append(first | {"conflict": conflict, "only_later_resolved": first["status"] not in DECIDED and later})
    return kept, conflicts


def _finite(value) -> bool:
    if value is None:
        return False
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def ineligible_reason(row: dict, now: datetime) -> str | None:
    start = _utc(row["generated_at"])
    if start > now:
        return "signal dated in the future"
    if row["conflict"]:
        return "duplicates disagree on the label"
    if row["status"] not in DECIDED:
        return "unresolved"
    if row["resolved_at"] is None:
        return "no resolution time"
    if not start <= _utc(row["resolved_at"]) <= now:
        return "resolution time before the signal or in the future"
    if not all(_finite(row[f]) for f in FEATURES):
        return "missing or non-finite feature"
    return None


def audit(data: dict[str, list[dict] | None], now: datetime) -> list[str]:
    out: list[str] = []
    say = out.append
    cutoff = now - timedelta(days=MATURITY_DAYS)

    signals = data.get("signal_outcomes")
    mature_labels: list[dict] = []
    mature_equity, rejected = 0, Counter()
    say("== Signal outcomes (scanner signals, not trades) ==")
    if signals is None:
        say("table unreadable")
    else:
        unique, conflicts = unique_signals(signals)
        say(f"rows {len(signals)}; unique signal-days {len(unique)}; duplicate rows {_pct(len(signals) - len(unique), len(signals))}")
        say(f"signal-days whose duplicates disagree on the label: {conflicts}")
        for asset in sorted({r["asset_type"] for r in unique}):
            rows = [r for r in unique if r["asset_type"] == asset]
            status = Counter(r["status"] for r in rows)
            mature = [r for r in rows if _utc(r["generated_at"]) <= cutoff]
            labelled = [r for r in mature if r["status"] in DECIDED]
            if asset == "equity":
                mature_equity = len(mature)
                reasons_by_row = [(r, ineligible_reason(r, now)) for r in mature]
                mature_labels = [r for r, why in reasons_by_row if why is None]
                rejected = Counter(why for _, why in reasons_by_row if why is not None)
            say(f"-- {asset}: {len(rows)} unique; tickers {len({r['ticker'] for r in rows})}; {_span(r['generated_at'] for r in rows)}")
            say("   status (unique): " + ", ".join(f"{k}={status[k]}" for k in sorted(status)))
            say(f"   mature (older than {MATURITY_DAYS} days): {len(mature)}; of those resolved {len(labelled)}, "
                f"still pending {len(mature) - len(labelled)}")
            say(f"   days where only a later duplicate resolved: {sum(r['only_later_resolved'] for r in rows)}")
            labels = Counter(r["status"] for r in labelled)
            say("   mature label mix: " + (", ".join(f"{k}={_pct(labels[k], len(labelled))}" for k in DECIDED) if labelled else "none"))
            for action in sorted({r["action"] for r in labelled}):
                part = [r for r in labelled if r["action"] == action]
                say(f"     {action}: {len(part)} labels, target hit {_pct(sum(r['status'] == 'target_hit' for r in part), len(part))}")
            say("   missing features (unique): " + ", ".join(
                f"{f}={_pct(sum(not _finite(r[f]) for r in rows), len(rows))}" for f in FEATURES)
                + f", regime={_pct(sum(r['regime'] is None for r in rows), len(rows))}")
        say(f"eligible equity labels: {len(mature_labels)} of {mature_equity} mature; excluded: "
            + (", ".join(f"{k}={v}" for k, v in sorted(rejected.items())) or "none"))

        say("== Leakage and bias checks ==")
        backwards = sum(1 for r in signals if r["resolved_at"] is not None and _utc(r["resolved_at"]) < _utc(r["generated_at"]))
        future = sum(1 for r in signals if _utc(r["generated_at"]) > now)
        say(f"labels resolved before their signal: {backwards}; signals dated in the future: {future}")
        per_day = Counter(_utc(r["generated_at"]).date() for r in mature_labels)
        say(f"eligible equity labels fall on {len(per_day)} distinct days; busiest day holds {_pct(max(per_day.values(), default=0), len(mature_labels))}"
            " (same-day signals are not independent: split by date, never at random)")
        windows = defaultdict(list)
        for r in mature_labels:
            windows[r["ticker"]].append((_utc(r["generated_at"]), _utc(r["resolved_at"] or r["generated_at"])))
        overlapping = 0
        for spans in windows.values():
            spans.sort()
            end = None
            for start, stop in spans:
                overlapping += end is not None and start < end
                end = stop if end is None else max(end, stop)
        say(f"labels overlapping an earlier label on the same ticker: {_pct(overlapping, len(mature_labels))} (needs purge and embargo)")
        say("never use as features (known only afterwards): status, resolved_at, exit_price, days_to_resolve, max_favorable_pct, "
            "max_adverse_pct, mfe_full_pct, mae_full_pct")
        say("selection bias: only signals the current scanner emitted are recorded")

    options = data.get("options_signal_history")
    say("== Options signals ==")
    if options is None:
        say("table unreadable")
    else:
        keys = {(r["ticker"], r["strategy"], r["short_strike"], r["long_strike"], r["expiration"], _utc(r["generated_at"]).date())
                for r in options}
        say(f"rows {len(options)}; unique spread-days {len(keys)}; {_span(r['generated_at'] for r in options)}")
        say("credit source: " + (", ".join(f"{k}={v}" for k, v in sorted(Counter(r['credit_source'] for r in options).items())) or "none"))
        say(f"missing evidence: {_pct(sum(not r['has_evidence'] for r in options), len(options))}")
        say("outcome labels on these signals: none (the table records no result)")

    rejections = data.get("options_scan_rejections")
    say("== Options scan rejections (not training labels) ==")
    say("table unreadable" if rejections is None else
        f"rows {len(rejections)}; occurrences {sum(r['occurrences'] for r in rejections)}")

    trades = data.get("trades")
    say("== Trades ==")
    closed = []
    if trades is None:
        say("table unreadable")
    else:
        closed = [r for r in trades if r["exit_date"] is not None and r["pnl"] is not None]
        say(f"rows {len(trades)}; closed with P&L {len(closed)}; {_span(r['entry_date'] for r in trades)}")
        say("closed by strategy: " + (", ".join(f"{k}={v}" for k, v in sorted(Counter(r['strategy'] for r in closed).items())) or "none"))

    say("== Equity swing: what blocks training ==")
    reasons = []
    if any(data.get(table) is None for table in QUERIES):
        reasons.append("a table could not be read")
    moments = sorted(_utc(r["generated_at"]) for r in mature_labels)
    span = (moments[-1] - moments[0]).days if moments else 0
    dates = Counter(m.date() for m in moments)
    classes = Counter(r["status"] for r in mature_labels)
    if span < MIN_LABEL_SPAN_DAYS:
        reasons.append(f"eligible labels span {span} days (need {MIN_LABEL_SPAN_DAYS})")
    if len(mature_labels) < MIN_ELIGIBLE:
        reasons.append(f"only {len(mature_labels)} eligible labels (need {MIN_ELIGIBLE})")
    if len(dates) < MIN_MARKET_DATES:
        reasons.append(f"eligible labels fall on {len(dates)} distinct days (need {MIN_MARKET_DATES})")
    if moments and max(dates.values()) / len(moments) > MAX_ONE_DAY_SHARE:
        reasons.append("one day holds more than 10% of the eligible labels")
    for name in ("target_hit", "stop_hit"):
        if classes[name] < MIN_PER_CLASS:
            reasons.append(f"only {classes[name]} eligible {name} labels (need {MIN_PER_CLASS})")
    unresolved = rejected["unresolved"]
    if mature_equity and unresolved / mature_equity > MAX_UNRESOLVED_SHARE:
        reasons.append(f"{_pct(unresolved, mature_equity)} of mature signals are unresolved (limit 20%)")
    say("NOT READY: " + "; ".join(reasons) if reasons else
        "These floors are met. This is NOT a training approval or evidence of skill; a person must review the data.")

    say("== Options: what blocks training ==")
    with_pnl = len(closed)
    say("NOT READY: options signals record no outcome and no executable historical quotes are verified "
        f"(closed trades with P&L, all strategies: {with_pnl})")
    say(f"recorded policy checklist, options history present: {'yes' if options else 'no'} (not a usable sample or release gate)")
    return out


async def _read(table: str, columns: tuple) -> list[dict]:
    from sqlalchemy import text

    from app.core.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        await session.execute(text("SET TRANSACTION READ ONLY"))
        await session.execute(text(f"SET LOCAL statement_timeout = {int(STATEMENT_TIMEOUT_MS)}"))
        selected = ", ".join(EXPRESSIONS.get(c, c) for c in columns)
        result = await session.execute(text(f"SELECT {selected} FROM {table} LIMIT {MAX_ROWS + 1}"))
        rows = [dict(r._mapping) for r in result]
        await session.rollback()
    if len(rows) > MAX_ROWS:
        raise RuntimeError("row limit exceeded")
    return rows


async def collect() -> dict[str, list[dict] | None]:
    data: dict[str, list[dict] | None] = {}
    loop = asyncio.get_running_loop()
    deadline = loop.time() + TOTAL_TIMEOUT_S
    for table, columns in QUERIES.items():
        try:
            data[table] = await asyncio.wait_for(_read(table, columns), max(0.0, deadline - loop.time()))
        except Exception as exc:                                  # noqa: BLE001 - report it, never guess
            print(f"could not read {table}: {type(exc).__name__}", file=sys.stderr)
            data[table] = None
    return data


def main() -> int:
    data = asyncio.run(collect())
    print("\n".join(audit(data, datetime.now(timezone.utc))))
    return 0 if all(v is not None for v in data.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
