## Unreleased — the signal report can show where its result comes from

- `signal_skill_report.py --diagnostics` splits the result against SPY by direction, outcome, confidence, regime, month, engine version, stop and target distance, and the time of day the signal was made. Each split uses the report's own weights and must add up to its number, or the script fails.
- It also checks whether high confidence really does worse once like is compared with like, how stops and targets behaved, what happens when SPY starts from the price the signal used, and which data is missing. `--format json` gives the same as totals only.
- Read-only and exploratory. Without the option the report is unchanged. Scoring, stops, targets, trading and the database are not touched.
