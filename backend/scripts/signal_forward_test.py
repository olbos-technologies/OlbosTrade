"""
One rule, fixed before its first signal and judged once: do NEW signals beat SPY after costs, when repeats are left out?

ML-1, PR 3. The rule came from looking at old signals, so old signals cannot test it. Only signals made from 11 January 2027 on count. Offline, on
the file that signal_replay_snapshot.py saves:

    docker run --rm -i --network none -v <folder with these scripts>:/work:ro --entrypoint python3 <backend image> /work/signal_forward_test.py - < snapshot.json.gz

The rule (RULE below; a test holds it still)
  * New: the same stock and direction was not recorded on the session before, nor on the days between. If nothing at all was recorded on the session
    before, nobody can tell, so the signal is counted and left out. As in the report, a signal is the first of its stock, direction and UTC day, and
    one made on a day without trading is left out.
  * Result: bought or sold at the next open, held to the close of session 20, less the same in SPY, less the assumed cost. No stop, no target.
  * 120 sessions, in six periods of 20, with the report's own averages and 95% range. It ends when the last signal has had its 20 sessions.
  * PASS only if the whole range is above zero. FAIL if it is all below. NOT SHOWN otherwise. No verdict if more than 10% of the new signals have no
    price, if the signal engine's version changed, or if a period has fewer than five days with a new signal.
  * One look. Until the end it prints counts only, so that a lucky stretch cannot end the test early.

How much it can see: on simulated signals with no skill it passed about 3 times in 100. With a true edge of 0.5% a signal it passed about half the
time, and with 1% nearly always. So NOT SHOWN does not mean that there is no edge, and it is still the end of this rule.

The second rule (RULES["5-day"], run with --rule 5-day) uses the same signals and was also fixed before they were made: held to the close of session 5, in twelve periods
of 10, with a 99% range because two tests give luck two chances. It ends about three weeks sooner. Each rule has its own verdict, neither can rescue the
other, and whatever the second one says, the first runs to its end. On simulated signals with no skill it passed less than 1 time in 100; with a true edge
of 0.25% a signal about 1 time in 3, and with 0.5% nearly always.

What would spoil them: changing signal scoring, the lowest confidence that is recorded, or the list of stocks. Paper and live mode record from different
lowest confidences, so moving between them counts too. The engine version is checked. A jump in the lowest recorded confidence gives a warning. A
change to the list of stocks cannot be seen from here. After any of them both tests start again, with new ids and a start date in the future.

A PASS is a reason to look further. It is not proof, not a forecast and not approval to trade, change a setting or make a claim.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import pathlib
import sys
from bisect import bisect_left
from collections import Counter
from datetime import date

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import signal_replay as replay  # noqa: E402  (the snapshot's checks, the next open and the held result)

skill = replay.skill            # the averages, the range and what counts as a period

RULE = {
    "id": "ml1-new-signals/1", "question": "Do new signals beat SPY after costs, when repeats are left out?", "start": "2027-01-11", "sessions": 120, "sessions_in_a_period": 20,
    "hold_sessions": 20, "round_trip_cost_bps": 10, "min_days_in_a_period": 5, "max_missing": 0.10, "engine": "1.0.0",
}
RULES = {"20-day": RULE, "5-day": RULE | {
    "id": "ml1-new-signals-5d/1", "question": "Do new signals beat SPY after costs when held for 5 sessions, when repeats are left out?", "sessions_in_a_period": 10, "hold_sessions": 5, "range": 0.99,
}}
CONFIDENCE_SHIFT = 0.03         # a warning only
ENOUGH_TO_COMPARE = 20          # signals in a period, before its lowest confidence means anything
UNKNOWN = "not known, nothing was recorded the session before"
NO_SESSION = "not on a trading day"
LIMITS = (
    "A PASS is a reason to look further. It is not proof, and it is not approval to trade, change a setting or make a claim.",
    "Selling short is free here, which it is not. Prices are daily, and a real order would not have got the open exactly.",
    "A change to the list of stocks, or part of a day with the scanner down, cannot be seen from here.",
)


def fingerprint(rule: dict = RULE) -> str:
    return hashlib.sha256(json.dumps(rule, sort_keys=True).encode()).hexdigest()


def _periods(rule: dict) -> int:
    return rule["sessions"] // rule["sessions_in_a_period"]


def _unchanged() -> None:
    """The averages and the range come from the official report. If its numbers moved, this would be another test."""
    ours = (RULE["hold_sessions"], RULE["round_trip_cost_bps"] / 1e4, RULE["min_days_in_a_period"], _periods(RULE), RULE["max_missing"])
    theirs = (skill.HOLD, skill.COST, skill.MIN_DAYS_IN_BLOCK, skill.MIN_BLOCKS, skill.MAX_UNRESOLVED)
    if ours != theirs:
        raise replay.BadSnapshot("a number that was fixed for this test has been changed in the official report")


def _kind(row: dict, day: date, sessions: list[date], seen: dict, recorded: set[date]) -> str:
    i = bisect_left(sessions, day)
    if i == len(sessions) or sessions[i] != day:
        return NO_SESSION
    before = sessions[i - 1] if i else None
    if before not in recorded:
        return UNKNOWN
    return "repeat" if any(before <= d < day for d in seen[(row["ticker"], row["action"])]) else "new"


def _held(row: dict, snap: dict, sessions: list[date], rule: dict) -> float | None:
    """Against SPY after costs, or None when a price is missing. Nothing is filled in."""
    bars, spy = snap["bars"].get(row["ticker"], {}), snap["bars"]["SPY"]
    start = replay.entry_index(row["generated_at"], sessions)
    window = sessions[start:start + rule["hold_sessions"]]
    if row["ticker"] in snap["failed"] or not all(d in bars and d in spy for d in window):
        return None
    side = 1 if row["action"] == "BUY" else -1
    n = rule["hold_sessions"]
    return replay.move([bars[d] for d in window], side, n=n) - replay.move([spy[d] for d in window], side, n=n) - rule["round_trip_cost_bps"] / 1e4


def _average(items: list[dict], rule: dict) -> dict:
    found = skill.interval(skill.daily(items)[0])
    if "range" in rule and found["blocks"] >= 2:          # the report's range is 95%; the same t range, wider
        t = skill.stats.t.ppf
        half = (found["high"] - found["mean"]) * float(t((1 + rule["range"]) / 2, found["blocks"] - 1) / t(0.975, found["blocks"] - 1))
        found |= {"low": found["mean"] - half, "high": found["mean"] + half}
    return {"signals": len(items), "days": len({k["day"] for k in items}), "periods": found["blocks"], "mean": found["mean"], "low": found["low"], "high": found["high"]}


def _warnings(rows: list[dict], versions: Counter) -> list[str]:
    out = []
    if versions:
        out.append(f"The signal scoring changed during the test: {sum(versions.values())} signals are not from version {RULE['engine']}. The test has to start again.")
    lowest: dict[int, list[float]] = {}
    for r in rows:
        lowest.setdefault(r["period"], []).append(float(r["confidence"]))
    floors = [min(v) for _, v in sorted(lowest.items()) if len(v) >= ENOUGH_TO_COMPARE]
    if floors and max(floors) - min(floors) > CONFIDENCE_SHIFT:
        out.append(f"The lowest recorded confidence moved between periods ({', '.join(f'{f:.2f}' for f in floors)}). If a setting or the paper or live mode changed, the test has to start again.")
    return out


def study(snap: dict, rule: dict = RULE) -> dict:
    _unchanged()
    first_day, periods = date.fromisoformat(rule["start"]), _periods(rule)
    days = [skill._day(r["generated_at"]) for r in snap["rows"]]
    replay._need(all(r["generated_at"] <= snap["captured_at"] for r in snap["rows"]), "it holds a signal made after it was captured")
    replay._need(len({(r["ticker"], r["action"], d) for r, d in zip(snap["rows"], days)}) == len(days), "it holds the same signal twice in a day")
    last_price = max(snap["bars"]["SPY"])
    sessions = [d for d in snap["sessions"] if d <= last_price]
    since = [d for d in sessions if d >= first_day]
    test = since[:rule["sessions"]]
    # One session more than the last signal needs, as in the report.
    complete = len(since) >= rule["sessions"] + rule["hold_sessions"] + 1
    old_enough = set(since[:-(rule["hold_sessions"] + 1)])

    seen: dict = {}
    for r, d in zip(snap["rows"], days):
        seen.setdefault((r["ticker"], r["action"]), []).append(d)
    recorded, rows = set(days), []
    for r, d in zip(snap["rows"], days):
        if test and first_day <= d <= test[-1]:
            rows.append(r | {"day": d, "period": bisect_left(test, d) // rule["sessions_in_a_period"], "kind": _kind(r, d, sessions, seen, recorded)})
    versions = Counter(r["signal_engine_version"] for r in rows if r["signal_engine_version"] != rule["engine"])

    due = [r | {"held": _held(r, snap, sessions, rule)} for r in rows if r["kind"] in ("new", "repeat") and r["day"] in old_enough]
    new = [r for r in due if r["kind"] == "new"]
    gone = sum(r["held"] is None for r in new)
    share = gone / len(new) if new else None

    def results(kind: str) -> list[dict]:
        return [{"day": r["day"], "block": r["period"], "confidence": float(r["confidence"]), "excess": r["held"]} for r in due if r["kind"] == kind and r["held"] is not None]

    out = {
        "schema": "signal-forward-test/1", "rule": rule, "rule_sha256": fingerprint(rule), "limitations": list(LIMITS),
        "provenance": {"snapshot_sha256": snap["sha256"], "captured_at": snap["captured_at"].isoformat(), "source": snap["source"], "last_price_day": last_price.isoformat()},
        "sessions_so_far": len(test), "sessions_after_the_last_signal_day": len(since) - len(test), "complete": complete,
        "signals": {k: sum(r["kind"] == k for r in rows) for k in ("new", "repeat", UNKNOWN, NO_SESSION)},
        "missing": {"new_signals_old_enough": len(new), "without_prices": gone, "share": share, "limit": rule["max_missing"]},
        "warnings": _warnings(rows, versions), "verdict": "NOT YET: no result is shown before the end", "result": None,
    }
    if not complete:
        return out
    main = _average(results("new"), rule)
    if versions:
        out["verdict"] = "NO VERDICT: the signal scoring changed during the test"
    elif share is not None and share > rule["max_missing"]:
        out["verdict"] = "NO VERDICT: too many prices are missing"
    elif main["periods"] < periods:
        out["verdict"] = "NO VERDICT: a period has too few days with a new signal"
    else:
        out["verdict"] = ("PASS: the whole range is above zero" if main["low"] > 0 else "FAIL: the whole range is below zero" if main["high"] < 0
                          else "NOT SHOWN: this could be luck either way")
        out["result"] = {"new": main, "for_information": {"repeats, measured the same way": _average(results("repeat"), rule)}}
        if rule["hold_sessions"] == skill.HOLD:           # the tracker's own results are for its own 20 sessions
            ids = {r["id"] for r in new}
            official = [k | {"block": bisect_left(test, k["day"]) // rule["sessions_in_a_period"]} for k in skill.results(snap["rows"], snap["spy_close"])[0] if k["row"]["id"] in ids]
            out["result"]["for_information"]["new, as the tracker recorded them with stops and targets"] = _average(official, rule)
    return out


def text(d: dict) -> str:
    out: list[str] = []
    say, show, r, m, p = out.append, skill._show, d["rule"], d["missing"], d["provenance"]
    start, wide = date.fromisoformat(r["start"]), f"{r['range']:.0%} range" if "range" in r else "range"
    say(f"== FORWARD TEST {r['id']}: {r['question']} ==")
    say(f"rule {d['rule_sha256'][:12]}, signals from {start.day} {start:%B %Y}, {r['sessions']} sessions in {_periods(r)} periods, next open to the close of session {r['hold_sessions']}, cost {r['round_trip_cost_bps']} bps")
    say(f"snapshot {p['snapshot_sha256'][:12]}, captured {p['captured_at']}, {p['source']}, prices to {p['last_price_day']}")
    say(f"-- VERDICT: {d['verdict']} --")
    if not d["complete"]:
        left = r["sessions"] + r["hold_sessions"] + 1 - d["sessions_so_far"] - d["sessions_after_the_last_signal_day"]
        say(f"   {d['sessions_so_far']} of {r['sessions']} sessions so far, {left} more until every signal has had its time")
    say("   signals in the test: " + ", ".join(f"{k} {n}" for k, n in d["signals"].items()))
    say(f"   new signals old enough: {m['new_signals_old_enough']}, without prices {m['without_prices']} ({'-' if m['share'] is None else show(m['share'], 'share')}, limit {show(m['limit'], 'share')})")
    out.extend(f"   WARNING: {w}" for w in d["warnings"])
    if d["result"]:
        def line(name: str, x: dict) -> str:
            return f"   {name:<58}{x['signals']:>6}  against SPY {show(x['mean'])}, {wide} {show(x['low'])} to {show(x['high'])}, {x['periods']} periods"
        say(line("new signals", d["result"]["new"]))
        say("-- For information, not part of the verdict --")
        out.extend(line(name, x) for name, x in d["result"]["for_information"].items())
    out.extend(f"   {note}" for note in d["limitations"])
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="signal_forward_test", description="Judge one fixed rule on signals made after it was fixed. Reads one file, writes nothing.")
    parser.add_argument("snapshot", help="the file from signal_replay_snapshot.py, or - for standard input")
    parser.add_argument("--format", choices=("text", "json"), default="text")
    parser.add_argument("--rule", choices=tuple(RULES), default="20-day")
    args = parser.parse_args(argv)
    try:
        raw = sys.stdin.buffer.read() if args.snapshot == "-" else pathlib.Path(args.snapshot).read_bytes()
        found = study(replay.check(json.loads(gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw)), RULES[args.rule])
    except replay.BadSnapshot as exc:
        print(f"forward test failed: {exc}. Nothing was reported.", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"forward test failed: the snapshot could not be read ({type(exc).__name__}). Nothing was reported.", file=sys.stderr)
        return 1
    print(replay.as_json(found) if args.format == "json" else text(skill._clean(found)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
