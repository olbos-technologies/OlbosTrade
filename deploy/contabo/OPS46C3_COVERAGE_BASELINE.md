# OPS-4.6C.3 — Historical coverage and opening baseline

This contract defines the first offline acceptance slice. Use the existing 0047 evidence batches and coverage attestations and 0048 sealed baseline headers, position lines, and cash lines. Migration 0049 provides order evidence and diagnostic runs for later consumers. The first implementation should be a read-only evaluator over synthetic evidence.

## Coverage

Evaluate a requested UTC interval and explicit set of event categories within one canonical organization and brokerage account. Normalize to half-open intervals [start, end) only after defining each source's boundary convention. Compute a separate union and list of gaps for each category. An interval from one category cannot fill a gap in another category. Preserve source IDs and declared limitations in the result. Overlapping intervals may extend declared coverage but do not establish agreement on the underlying records.

Only use sealed or complete inputs as applicable to the relevant record type. Missing scope, unsupported boundaries, incomplete or rejected batches, and ambiguous conflicts yield an incomplete or unavailable result with the reason preserved. A complete union of synthetic intervals means the declared intervals span the request. Keep history verification and execution authorization false.

## Opening baseline

Select a sealed baseline for the same account at the requested opening boundary. Select its revision as known at the evaluation cutoff using the recorded timestamp and supersession chain. Reject ambiguity and distinguish an unavailable baseline from an empty baseline. Treat a missing position or cash line as unknown. A zero is known only when supplied by an explicit supported source representation. If the existing schema cannot represent that distinction for a requested field, return unknown and record the schema limitation.

Keep cash categories and currencies separate. Identify positions by canonical instrument identity. Record the opening boundary convention and block any future replay that cannot determine whether an event exactly at the boundary is already included in the baseline.

## Acceptance fixtures

| Scenario | Expected result |
| --- | --- |
| Adjacent declared intervals in the same category | No artificial gap at the shared boundary. History verification stays false. |
| A gap in executions with continuous cash coverage | Report the execution gap without borrowing cash coverage. |
| Overlapping intervals with incompatible evidence | Surface the conflict or mark comparison unavailable. |
| Another account or tenant has the missing interval | Exclude it and retain the gap. |
| Incomplete or rejected source batch | Exclude it from supported declared coverage and report why. |
| Unknown versus explicit zero for cash or a position | Preserve the difference or report unsupported zero representation. |
| Baseline correction recorded after the cutoff | Retain the revision visible at the cutoff. |
| Missing, unsealed, or wrong-boundary baseline | Opening state unavailable. |
| Event at the opening boundary with unknown inclusion | Replay ineligible. |
| Otherwise complete synthetic inputs | Preserve false verification and execution authorization. |

Authoritative source authentication, ingestion, economic replay, and reconciliation belong to later implementation steps. Production migration and execution activation require their existing separate approvals.
