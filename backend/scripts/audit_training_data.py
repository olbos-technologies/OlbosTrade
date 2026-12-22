"""
Read-only audit of the data an ML signal model could be trained on.

Prints counts, dates and ratios only. It runs every query inside a READ ONLY transaction, writes nothing, and needs no new
code in the running image, so it can be piped into the backend container without a deploy:

    docker compose -f docker-compose.hetzner.yml exec -T backend python - < backend/scripts/audit_training_data.py

"Unique" means one signal per (ticker, asset type, action, UTC day), keeping a resolved row over a pending twin, the same rule
as dedupe_signal_outcomes.py. A label is "mature" only when its signal is old enough that every outcome had time to happen;
counting younger ones would over-state whatever resolves fastest (stops).

The readiness verdict applies the recorded decision (AUDIT_2026-09.md): at least 6 months of resolved, uncensored labels and
non-zero options history. It is a data check, not evidence that any model will work.
"""

from __future__ import annotations

import asyncio
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

sys.path.insert(0, "/app")

MATURITY_DAYS = 30          # longer than the 20-bar horizon, in calendar days
MIN_LABEL_SPAN_DAYS = 183   # "at least 6 months"
MIN_UNIQUE_MATURE = 150     # the evaluator's own floor for any conclusion
DECIDED = ("target_hit", "stop_hit", "expired")
FEATURES = ("rsi", "macd", "bb_pct_b", "volume_ratio", "atr", "regime")

QUERIES = {
    "signal_outcomes": ("ticker", "asset_type", "action", "status", "generated_at", "resolved_at", "days_to_resolve",
                        "confidence") + FEATURES,
    "options_signal_history": ("ticker", "strategy", "short_strike", "long_strike", "expiration", "generated_at",
                               "credit_source", "evidence"),
    "options_scan_rejections": ("occurrences", "first_seen_at", "last_seen_at"),
    "trades": ("strategy", "entry_date", "exit_date", "pnl"),
}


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
    """(one row per signal-day, number of signal-days whose duplicates disagree on a decided label)."""
    groups = defaultdict(list)
    for r in rows:
        groups[(r["ticker"], r["asset_type"], r["action"], _utc(r["generated_at"]).date())].append(r)
    kept, conflicts = [], 0
    for members in groups.values():
        decided = {m["status"] for m in members if m["status"] in DECIDED}
        conflicts += len(decided) > 1
        rank = {"target_hit": 3, "stop_hit": 3, "expired": 2}
        kept.append(max(members, key=lambda m: (rank.get(m["status"], 1), -_utc(m["generated_at"]).timestamp())))
    return kept, conflicts


def audit(data: dict[str, list[dict] | None], now: datetime) -> list[str]:
    out: list[str] = []
    say = out.append
    cutoff = now - timedelta(days=MATURITY_DAYS)

    signals = data.get("signal_outcomes")
    mature_labels: list[dict] = []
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
                mature_labels = labelled
            say(f"-- {asset}: {len(rows)} unique; tickers {len({r['ticker'] for r in rows})}; {_span(r['generated_at'] for r in rows)}")
            say("   status (unique): " + ", ".join(f"{k}={status[k]}" for k in sorted(status)))
            say(f"   mature (older than {MATURITY_DAYS} days): {len(mature)}; of those resolved {len(labelled)}, "
                f"still pending {len(mature) - len(labelled)}")
            labels = Counter(r["status"] for r in labelled)
            say("   mature label mix: " + (", ".join(f"{k}={_pct(labels[k], len(labelled))}" for k in DECIDED) if labelled else "none"))
            for action in sorted({r["action"] for r in labelled}):
                part = [r for r in labelled if r["action"] == action]
                say(f"     {action}: {len(part)} labels, target hit {_pct(sum(r['status'] == 'target_hit' for r in part), len(part))}")
            say("   missing features (unique): " + ", ".join(
                f"{f}={_pct(sum(r[f] is None for r in rows), len(rows))}" for f in FEATURES))

        say("== Leakage and bias checks ==")
        backwards = sum(1 for r in signals if r["resolved_at"] is not None and _utc(r["resolved_at"]) < _utc(r["generated_at"]))
        future = sum(1 for r in signals if _utc(r["generated_at"]) > now)
        say(f"labels resolved before their signal: {backwards}; signals dated in the future: {future}")
        per_day = Counter(_utc(r["generated_at"]).date() for r in mature_labels)
        say(f"mature equity labels fall on {len(per_day)} distinct days; busiest day holds {_pct(max(per_day.values(), default=0), len(mature_labels))}"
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
        say(f"missing evidence: {_pct(sum(not r['evidence'] for r in options), len(options))}")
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

    say("== Readiness (equity swing model) ==")
    reasons = []
    if signals is None or options is None:
        reasons.append("a required table could not be read")
    moments = sorted(_utc(r["generated_at"]) for r in mature_labels)
    span = (moments[-1] - moments[0]).days if moments else 0
    if span < MIN_LABEL_SPAN_DAYS:
        reasons.append(f"mature resolved equity labels span {span} days (need {MIN_LABEL_SPAN_DAYS})")
    if len(mature_labels) < MIN_UNIQUE_MATURE:
        reasons.append(f"only {len(mature_labels)} unique mature equity labels (need {MIN_UNIQUE_MATURE})")
    if not options:
        reasons.append("no options history (required by the recorded decision)")
    say("NOT READY: " + "; ".join(reasons) if reasons else
        "MEETS THE DATA CONDITIONS. This says nothing about whether a model will have skill.")
    return out


async def collect() -> dict[str, list[dict] | None]:
    from sqlalchemy import text

    from app.core.database import AsyncSessionLocal

    data: dict[str, list[dict] | None] = {}
    for table, columns in QUERIES.items():
        try:
            async with AsyncSessionLocal() as session:
                await session.execute(text("SET TRANSACTION READ ONLY"))
                result = await session.execute(text(f"SELECT {', '.join(columns)} FROM {table}"))
                data[table] = [dict(r._mapping) for r in result]
                await session.rollback()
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
