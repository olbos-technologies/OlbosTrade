# OlbosTrade Master Upgrade Plan v2.1
**Updated:** 2026-11-28
**Status:** controlled implementation roadmap, not certification of completion.
**v2.1 amendment (2026-11-28):** adds an evidence-based institutional readiness rubric with
mandatory veto gates, four additive milestones (IR-0, SEC-1, DATA-1, OPS-1), a selective-redesign
policy and a prioritised backlog. **No existing milestone ID, status, safety boundary, architecture
decision or handoff rule is changed**, and nothing here changes trading behaviour or deploys anything.
**Applies to:** human contributors, GitHub Copilot, Cursor, Claude Code, Codex, and other coding agents.

## Authority and precedence
1. The current code, CI results, and broker responses establish **actual behavior**; do not presume documentation is implemented.
2. `docs/MASTER_ARCHITECTURE.md` governs architecture, domain boundaries, and trading safety invariants.
3. `docs/trade-desk-2.0/MASTER_SPEC.md` governs Trade Desk workflows where compatible with the master architecture.
4. This document governs **upgrade sequencing, acceptance gates, and cross-agent coordination**.
5. `docs/ui-ux-phase1-4/PLAN.md` remains historical UI detail; reconcile old task statuses before reusing it.
6. `AGENTS.md` defines tool-independent working rules; Claude, Cursor and Copilot entry points must link to it.
If instructions conflict, do not silently override safety invariants; document the conflict in the PR and request a decision.

## Historical baseline — 2026-10-25
The bullets in this section preserve the original review context. For current
status use the evidence snapshot immediately below; do not treat old open-PR
or proposed-branch statements as today's GitHub state.
- Frontend React/TypeScript/Vite; backend Python/FastAPI; PostgreSQL and broker adapters. Preserve working interfaces.
- Onboarding PR #123 merged into `main` at `8dee8245adb0`: experience-level **welcome guidance only**; this is not three application-wide UX modes.
- Audit PR #124 is separate and may not be merged. Check its current status.
- At reviewed main `f4bdf746ee04`, database-load failure already refuses entries (`PortfolioStateUnavailable`); the old DB fail-open finding is resolved in code. Broker position-read failure still fell back to database-only counts. The R1 follow-up on `codex/r1-broker-portfolio-fail-closed` removes that fallback; it is a proposal until merged and separately paper-validated.
- Open PRs #148 and #149 contain entry-history/authorization proposals; #149 is explicitly WIP and deny-all. Do not overwrite those branches or treat them as completed R2 work. PRs #124, #129 and #151 also remain open at this review.
- Code, migrations, dependency versions, and agent rules may evolve. Validate `main` before work; update this ledger in each related PR.

### Current evidence snapshot — 2026-11-12

This snapshot reviews GitHub `main` at `f03a395`; it supersedes the dated
*status* in the October 25 ledger below, not that ledger's historical handoffs.
The latest main CI run passed backend, frontend, and browser jobs
([run 42884424770](https://github.com/olbos-technologies/OlbosTrade/actions/runs/42884424770)).
Merged code and CI do not establish what is deployed, connected to a broker,
or successful in a paper drill. No production deployment was inspected here.

| Track | Implemented on reviewed main | Deployment / operational validation | Next evidence gate |
| --- | --- | --- | --- |
| R0/R1 | Fail-closed portfolio work and operational preflight exist | Current production SHA and full fault-drill record unverified in this review | Record broker/account identity, paper lifecycle, disconnect/reconnect, ambiguous submit, authorized exit, and isolated restore |
| R2 | Reconciliation and authorization components exist | One non-bypassable, account-bound path across every order source not certified | Source-by-source inventory plus paper fill/cancel/restart and broker reconciliation evidence |
| UX-1/3/5 | Chart, Signals, Positions, mobile refinements and explanations merged through #277 | CI browser coverage exists; actual-device and production verification unverified | Test synchronized Pro workflow at 320/390/768/1440px, stale/empty/error states, iOS/Android accessibility |
| UX-2/4 | Onboarding preference and research/education surfaces exist | App-wide presentation parity and guided paper journey unverified | Same data and permissions in Beginner/Intermediate/Pro; reversible preference and paper walkthrough |
| ML-1 | Heuristic/ML plumbing, outcome and score-band reports exist | Predictive skill not established; #279 reported zero closed options trades in its 90-day server check | Cost-inclusive walk-forward baseline and forward paper sample before a predictive claim or promotion |
| SaaS-1 | Auth, tenant and broker-connection groundwork exists | Customer/live-capital release not certified | Independent route/tenant/security review, data rights, broker approvals, operating-model decision |

Use `docs/PAPER_PILOT_READINESS.md` for the internal paper go/no-go, and §22
of `MASTER_ARCHITECTURE.md` for later institutional production criteria. Update
this snapshot with dated evidence, not UI impressions or a green health probe.

## Non-negotiable product boundaries
- Manual, Copilot and Autopilot are **execution permissions/workflows**, never presentation modes.
- Beginner, Intermediate and Pro are **presentation preferences only**; never increase order, risk or brokerage permissions.
- 0DTE: research and read-only evidence are acceptable; do not enable automated execution or live orders as part of UX or architecture work.
- Unknown portfolio state, ambiguous orders, stale quotes and unsynced broker positions must be made visible, not represented as safe zero exposure. Proposed safety changes must preserve appropriately authorized risk-reducing exits.
- No secrets in repository, logs, screenshots, or PR descriptions. No unattended merge or production deployment without authorized release process.

## Institutional readiness rubric (IR)

**Purpose.** Make "how close are we" a question with a checkable answer, without letting a number stand
in for safety. This rubric measures progress toward `MASTER_ARCHITECTURE.md` §22 and
`PAPER_PILOT_READINESS.md`; it does not replace them and it does not certify anything.

### Rules of evidence
1. **A requirement earns credit only when it is Verified**: a dated, redacted evidence link, the commit SHA
   it was checked at, the verifier, and an expiry. Code presence, a green unit test, a health `200` or a
   UI label is not evidence by itself. Partial credit is not given; a requirement is Verified, Not verified,
   Failed, or Not applicable (with a written reason). **Unknown scores zero.**
2. **Evidence expires** 90 days after it was recorded, or sooner when the subsystem it covers changes
   materially. Expired evidence scores zero until re-verified.
3. **Critical gates veto.** A failed or unverified critical gate (below) caps the readiness label no matter
   what the aggregate is. A high aggregate never overrides a failed critical gate.
4. **Scores track progress; gates grant labels.** No score above or below any value authorises live
   capital, customer access or the word "institutional". Only §22 complete, all critical gates passed, and
   an independent assessment may do that.
5. **No score is recorded until IR-0 produces the first assessment.** Earlier figures in discussion were
   estimates and must not be quoted.

### Categories and weights
| Category | Weight | Requirements (each is one Verified / Not verified item) |
| --- | --- | --- |
| Execution integrity | 20% | **E1** every broker-submit source mapped to one intent → risk → approval → OMS path (extends `test_order_submission_inventory.py`); **E2** idempotency and ambiguous-submit handling demonstrated in a paper drill; **E3** partial fill, cancel, bracket and multi-leg reconciliation walked in paper; **E4** paper/live and account identity confirmed at the broker, not by a UI label; **E5** restart recovery reconciles against the broker; **E6** durable order, fill and position records with an audit trail |
| Risk management | 15% | **K1** one risk gateway for every order source; **K2** unknown portfolio state refuses new risk-increasing orders (R1); **K3** server-side limits with negative tests (loss, position, concentration, duplicates); **K4** kill switch verified under injected failure; **K5** risk-reducing exits preserved and independently authorised; **K6** per-account capital limits |
| Market data integrity | 15% | **D1** real-time entitlement verified and recorded per feed (market-data type, timestamp), not assumed; **D2** provenance and freshness stored on every decision snapshot; **D3** stale or delayed data fails closed for entries; **D4** missing, duplicate and invalid observations detected; **D5** one documented corporate-action adjustment standard; **D6** provider disagreement detected when two sources exist; **D7** reproducible historical store with replay; **D8** research data kept separate from execution-quality data |
| Cybersecurity | 15% | **S1** no unresolved critical/high dependency finding without a recorded, expiring exception, and the CI audit is release-blocking; **S2** MFA / step-up for privileged users; **S3** RBAC and cross-tenant denial tested, then externally reviewed; **S4** secrets rotated per `credential_rotation_runbook.md` and absent from logs and telemetry; **S5** session management reviewed; **S6** security monitoring and incident response exist; **S7** independent security review |
| Quantitative and ML validation | 10% | **Q1** strategy registry with pre-registered hypotheses (the Edge Lab ledger is the start); **Q2** point-in-time, net-of-cost walk-forward; **Q3** multiple-testing control; **Q4** forward-paper sample of stated size; **Q5** drift monitoring; **Q6** promotion criteria applied by someone other than the author; ML kept separate from hard risk controls |
| Testing and engineering quality | 10% | **T1** CI green including the named 95% critical-module gates; **T2** whole-backend coverage ratchet rising; **T3** real-browser and real-device matrix with recorded results; **T4** release and rollback procedure rehearsed; **T5** pinned, reproducible builds; **T6** architecture docs match the code |
| Operational resilience | 10% | **O1** encrypted off-site backup verified by retrieval; **O2** isolated restore drill with measured RPO/RTO and broker reconciliation; **O3** monitoring and alerting with a named owner; **O4** incident runbook exercised; **O5** fault injection across broker, database and worker; **O6** recovery and availability objectives defined and observed |
| Governance | 5% | **G1** operating model reviewed by qualified counsel; **G2** broker and market-data licensing confirmed; **G3** model-risk policy; **G4** change control for limits and strategy promotion; **G5** performance and capability claims are truthful and sourced |

Category score = weight × (Verified requirements ÷ applicable requirements). A requirement marked Not
applicable leaves the denominator only with a written reason reviewed by a second person.

### Critical gates (veto)
Any of these failed or unverified caps the label at "internal paper pilot, not expanded" regardless of score:
**CG1** the single order path (E1) is unverified; **CG2** ambiguous-submit handling not demonstrated (E2);
**CG3** broker account or paper/live environment cannot be confirmed at the broker (E4); **CG4** kill switch
unverified (K4); **CG5** stale or delayed data can pass an entry check (D3); **CG6** an unresolved critical
or high dependency finding on an internet-facing component with no recorded exception (S1); **CG7** tenant
isolation untested or failing (S3); **CG8** no backup has ever been restored (O2); **CG9** a reusable secret
is exposed to a browser, log, telemetry or audit payload (S4); **CG10** the UI presents delayed, simulated or
paper data as live (§22 Product truthfulness).

### Labels
| Label | Minimum conditions |
| --- | --- |
| Internal paper pilot (current scope) | `PAPER_PILOT_READINESS.md` gates for the pilot's own scope |
| Paper pilot, expanded | All critical gates CG1–CG5 and CG8 Verified for the expanded scope; recorded two-person go/no-go |
| Customer or live-capital candidate | The above plus CG6, CG7, CG9, CG10, §22 Legal and commercial items, and the SaaS-1 verification list |
| Institutional-grade | §22 complete, every critical gate Verified and current, no category below 80%, and an independent assessment. Maintained, not achieved once |

The 80% floor and the 90-day expiry are starting values for the owner to confirm or change by ADR; they are
not findings.

### Evidence record
One row per requirement in a private copy of `PAPER_PILOT_EVIDENCE_WORKSHEET.md` (or a dated file under
`docs/audits/`, redacted): requirement ID, status, evidence link, commit SHA, verifier, date, expiry, and what
was **not** checked. Never commit account numbers, tokens or live identifiers.

### Facts established on 2026-11-28 (reproducible; for IR-0 to confirm)
- `npm audit` on `frontend/package-lock.json` reports 11 findings: 2 critical, 3 high, 6 moderate.
- `pip-audit -r backend/requirements.txt` reports 34 findings in 5 packages (`starlette` 14, `cryptography` 14,
  `scikit-learn` 2, `python-dotenv` 2, `pytest` 2).
- CI runs both audits with `|| true` (`.github/workflows/ci.yml`), so they inform but cannot block a release.
- The backend has no MFA / TOTP code path (a search for `totp`, `mfa`, `two_factor`, `2fa` in `backend/app`
  finds nothing).
- `PAPER_PILOT_READINESS.md` records that no off-site backup target was configured on 2026-10-20, and no restore
  drill is recorded.
- `AUDIT_2026-06.md` records that the IBKR connection is set to delayed-frozen market data (type 4), so
  real-time data (D1) is unverified. A search of `backend/app/services` by file name found no module dedicated
  to recording provenance on every decision snapshot (D2); IR-0 must confirm this by reading the code, not the names.
These are findings, not conclusions about severity or exploitability; each needs triage.

## Implementation tracks (one reviewable PR per coherent milestone)
### R0 — Release and operational confidence [FIRST]
Verify CI, production deployment path, rollback, account separation, order/position reconciliation and broker-event identity. Record results. Do not declare production-ready from test presence alone.

### R1 — Trading safety [FIRST]
Replace portfolio gate fail-open on state-load failure with refusal of **new risk-increasing orders** when portfolio exposure is unverifiable. Preserve authorized exits and emergency shutdown. Add negative tests for DB errors, stale snapshots, reconnects, retries, partial fills, duplicate orders and ambiguous broker responses. Require paper-only end-to-end validation before rollout.

### R2 — Broker reconciliation and entry authority [AFTER R1]
Track the existing acceptance plan in `R2_BROKER_RECONCILIATION_SAFETY_AUDIT.md`
and integration gaps in `audits/R2Q_ORDER_SUBMISSION_INTEGRATION.md`. Complete
authenticated account/tenant-scoped history, contract-aware reconciliation,
durable single-use authorization, replay/concurrency/restart protection, and
independently authorized risk-reducing exits. Keep existing broker-ordering and
timeout coverage. WIP PR #149 does not implement a successful authorization
path; full CI and a paper-only end-to-end drill remain release gates.

### UX-1 — Design system and information architecture
Reuse current navy terminal tokens and components; simplify basic navigation while preserving Pro tools. Standardize states for loading, stale, empty, error, rejected and delayed market data. Verify 320px layout and accessible focus/contrast/touch targets. Audit existing components before adding new ones.

### UX-2 — Experience-level preferences
Use Beginner/Intermediate/Pro preference shared throughout read-only Home, Markets, Signals, Portfolio and educational panels; keep a reversible switch and accessible labels. Retain identical underlying data, permissions and trading risk controls. Treat the merged PR #123 as onboarding groundwork only.

### UX-3 — Signal explainability
Every signal should show plain-language rationale, supporting indicators, **uncertainty and model limitations**, market-data timestamp, possible max loss when grounded in actual contract economics, and why trades were rejected. Provide expandable technical trace (features, model/version, predicted metric, thresholds). Never label return-on-risk regression as probability of profit.

### UX-4 — Education and simulation
Contextual glossary, guided onboarding and **paper-only** trade walk-through, what-if outcome scenarios with fees, spread, slippage, expiry/assignment assumptions and clear hypothetical labeling. No auto-submission from tutorials.

### UX-5 — Mobile and usability verification
Real-browser iPhone/Android/tablet/desktop matrix; test authentication, data-state errors, navigation, signal explanations, paper preview, rejection workflows, keyboard and screen-reader access. Record feedback from finance novices and experienced traders. JSDOM-only unit tests do not prove responsive rendering.

### PRO-1 — Benchmark-led research workspace [AFTER R0/R1 evidence]

Benchmark workflows, not competitor branding or claimed investment returns.
The following are product references, not assertions of feature parity:

| Reference | Olbos surface to reuse | Gap to test | Acceptance evidence |
| --- | --- | --- | --- |
| [TradingView charts](https://www.tradingview.com/pricing/) / [TrendSpider research](https://help.trendspider.com/kb/charting/interface-overview) | Chart Workstation, watchlist, Signals | One instrument selection across chart, watchlist, signal and position; source/freshness continuity | Real-browser desktop/tablet/phone tests; no cross-panel stale or fabricated values |
| [Option Alpha automation](https://optionalpha.com/faqs) | Trade Desk 2.0, Copilot, modes | Explain each eligibility/approval/exit state without parallel order controls | Paper-only intent-to-reconciliation trace and negative authorization tests |
| [OptionStrat scenarios](https://optionstrat.com/tutorials/options-builder) | Options Desk, Greeks, scenario lab | Contract-verified multi-leg payoff, max loss and fees with unknown quote states | Quote/contract fixtures and scenario parity tests; no probability claims from uncalibrated scores |
| [QuantConnect research](https://www.quantconnect.com/docs/v2/writing-algorithms/live-trading) | Backtest Center, model registry, replay | Research-to-paper parity, reproducible data and costs | Point-in-time, net-of-cost walk-forward and forward-paper reports with sample sizes |
| [IBKR Risk Navigator](https://www.interactivebrokers.com/en/trading/risk-navigator.php) | Risk Center, portfolio/position views | Broker-reconciled exposure and what-if drill-down | Account-scoped source and freshness evidence; unknown exposure never displayed as zero |

First delivery is a read-only Pro workspace that reuses the existing chart,
watchlist, Signals and risk panels. Selecting a symbol updates relevant panels
without creating an approval, trade intent, or order. Follow with options
scenario and backtest-evidence PRs only after their data contracts are verified.
AI agents and automated pattern recognition are separate research proposals;
they are not prerequisites for the Pro shell and cannot bypass R1/R2 gates.
The inspected component map and first PR contract are in
`docs/PRO_WORKSPACE_IMPLEMENTATION_MAP.md`.

### ML-1 — Signal science
Validate point-in-time features, train/serve parity, data leakage, VIX-term-slope history, walk-forward net expectancy, baselines, costs, calibration and drawdown. Keep ML separate from hard risk controls; only expand automation after demonstrated paper evidence.

### PERF-1 — Optional C++
Benchmark end-to-end bottlenecks before migration. Prototype isolated risk evaluation only if justified, with parity tests and a Python fallback. Avoid parallel competing order managers.

### SaaS-1 — Commercial readiness
Verify tenancy, RBAC, auth, broker credentials, audit, billing, privacy, data licensing, legal review and tenant isolation before onboarding paying customers. Do not imply regulatory approval or investment profitability.

### IR-0 — Institutional readiness baseline [START NOW; documentation only]
Score every requirement in the rubric above as Verified / Not verified / Failed / Not applicable, from the
actual code, CI results and recorded drills, using the evidence-record format. Produce the first dated assessment
and a list of the critical gates and their current state. No code or behaviour change. Acceptance: every
requirement has a status and a pointer to evidence or to what is missing; the assessment names what was not
checked; a second reviewer has re-checked a sample of the "Verified" rows against the code.

### SEC-1 — Security hardening [PARALLEL with R0–R2; does not wait for the paper drill]
Extends SaaS-1's verification list and the identity row of `PAPER_PILOT_READINESS.md`; it does not duplicate
them. Independent of operator paper evidence, so it can proceed now.
- **SEC-1a Dependency remediation.** One reviewable PR per package family (starlette with its FastAPI pin,
  cryptography, scikit-learn, python-dotenv; the frontend lockfile; pytest is a development dependency and should be separated from runtime requirements). Each PR runs the full CI, states what changed in
  behaviour (expected: none), and records the before/after audit output.
- **SEC-1b Release-blocking audits.** After SEC-1a, remove `|| true` from the two audit steps in CI and add a
  reviewed allow-list where every exception carries a reason, an owner and an expiry date. Acceptance: a new
  critical or high finding fails CI; an expired exception fails CI.
- **SEC-1c Privileged-user MFA and step-up.** Design first (an ADR covering enrolment, recovery, and which
  actions need step-up, for example kill-switch release, execution-mode change, broker connection change), then
  implement on the existing auth rather than beside it. Acceptance: negative tests for each protected action
  without a second factor; recovery path documented; no secret in logs.
- **SEC-1d Session, tenancy and role review.** Review every consequential route for session handling,
  organization scoping and role checks; add cross-tenant denial tests; prepare the scope for an external review.

### DATA-1 — Market data integrity [audit first; redesign only if justified]
A real-time subscription is necessary but not sufficient. It does not by itself provide provenance, freshness
policy, gap and duplicate detection, consistent timestamps and sessions, corporate-action handling, provider
disagreement checks or reproducible history.
- **DATA-1a Entitlement and freshness evidence.** Record, per feed (equity quotes, options chains, historical
  bars), the provider, the market-data type actually received (real-time, delayed, delayed-frozen), the
  source timestamp and the receipt timestamp. Acceptance: a read-only report shows live versus delayed per
  feed; an entry path fed delayed data is shown to refuse in paper; the UI never labels delayed data as live.
- **DATA-1b Architecture audit and decision.** Map today's data paths (broker bars, yfinance fallbacks, chain
  cache, snapshots) against D1–D8; list which requirements the current design meets, which it cannot meet with
  bounded change, and why. Output is a written design note and, if a redesign is justified, an ADR under
  `docs/adr/` following the selective-redesign policy below.
- **DATA-1c Quality checks.** Missing, duplicate and invalid observation detection with visible counters, and
  a rule that unknown or stale data is shown as unknown, never as a safe value.

### OPS-1 — Backup, recovery and monitoring [PARALLEL; operator-supervised drills]
- **OPS-1a Off-site encrypted backup** configured and verified by retrieval (not only by the dump existing).
- **OPS-1b Isolated restore drill** into a disposable database, never production, with schema head, row counts and
  selected redacted records compared and a broker reconciliation recorded; measure RPO and RTO.
- **OPS-1c Monitoring and alerting** with a named owner for broker disconnects, stale data, failed jobs, backup
  failure and kill-switch state, plus an exercised incident runbook.

## Selective redesign policy
The existing plan and code stay authoritative. A subsystem may be redesigned when, and only when, a written
deficiency report in the PR or an ADR shows: (1) the specific requirement it fails (rubric ID or §22 item),
(2) evidence that bounded changes to the current design cannot meet it, (3) the options considered, including
doing nothing, (4) a migration and rollback plan, and (5) parity tests proving behaviour that must not change.
New technology (a data store, cache, queue, tracing stack, ML framework or a compiled language) is adopted only
against a benchmark or an operational need that the current stack demonstrably cannot meet; PERF-1 already
requires this. There is never more than one order manager, and a redesign never weakens a safety boundary above.

## Prioritised backlog (v2.1)
Priority orders the work; dependencies say what must come first. Paper drills are performed by the operator.

| Pri | Work | Milestone | Depends on | Acceptance (summary) |
| --- | --- | --- | --- | --- |
| P0 | Close the open R0, R1 and R2 evidence gates; operator paper drill | R0, R1, R2 | none | Recorded paper lifecycle, fault, restart and reconciliation evidence |
| P0 | Dependency remediation | SEC-1a | none | Audit output with no unresolved critical/high or a recorded exception; full CI green |
| P0 | Baseline assessment | IR-0 | none | Every rubric requirement has a status and evidence pointer |
| P0 | Confirm real-time entitlement and freshness | DATA-1a | none | Per-feed live/delayed report; delayed data refuses entries in paper |
| P1 | Release-blocking audits | SEC-1b | SEC-1a | New critical/high or expired exception fails CI |
| P1 | Market data architecture audit and decision | DATA-1b | DATA-1a | Written design note and, if justified, an ADR |
| P1 | MFA and step-up for privileged users | SEC-1c | design ADR | Negative tests for each protected action |
| P1 | Off-site backup and isolated restore drill | OPS-1a, OPS-1b | operator | Retrieval and restore evidence with RPO/RTO |
| P1 | Cost-inclusive signal validation | ML-1 | DATA-1a for data type | Walk-forward net of costs and a forward-paper sample, tracked in the Edge Lab ledger |
| P2 | Monitoring, alerting and incident drills | OPS-1c | OPS-1a | Named owner; alerts exercised |
| P2 | Benchmark before adding technology | PERF-1 | measured need | Benchmark report before any adoption |
| P2 | Evidence-driven terminal validation | UX-5 | none | Real-device and accessibility results; verified versus estimated values distinguished on screen |
| P2 | Independent institutional assessment | IR / §22 | critical gates Verified | External report; legal and licensing review (G1, G2) |

Terminal note: the major workspaces exist; the work is validation (accessibility, accurate account and order
state, consistent risk warnings, performance under data load, a clear distinction between estimated and
verified information), not a redesign, unless that validation records a specific failure.

## Single source-of-truth delivery workflow
1. Sync `main`; read `AGENTS.md`, this roadmap, architecture, relevant feature specs, code and tests.
2. Identify the **single milestone ID** (e.g. UX-3) and exact affected surfaces.
3. Inspect existing implementation; write a small plan and acceptance tests, including regression and rollback considerations.
4. Change only what the milestone requires on a feature branch; never overwrite another agent's unmerged branch.
5. Run frontend typecheck/unit/build, E2E browser tests for UX, and backend tests relevant to affected safety modules; CI must pass.
6. In PR body record milestone, user-visible behavior, affected files, tests, risk/permissions impacts, data provenance, release/rollback, and outstanding issues.
7. After merge, update this plan's milestone status and link the PR. Deployment and production verification are separate from merge.

## Historical status ledger — 2026-10-25
The entries below record the October 25 handoff and are **not** current release
status. Use the November 12 evidence snapshot above until it is superseded.
| Track | Status | Evidence / next gate |
| --- | --- | --- |
| R0 | Incomplete | Offline paper preflight on main; **operator must deploy `30ef70d` then run the paper drill** in `BROKER_PAPER_VALIDATION_RUNBOOK.md` (see R0 handoff below) |
| R1 | Partial | Broker-read fail-closed on main; freshness, complete exposure, paper disconnect/reconnect remain open |
| R2 | Incomplete / WIP | Flex intake #170 + history staging #172 on main (unverified / offline). #148/#149 deny-all WIP must not merge without a verified authorization path |
| UX-1 | Partial | Reference shell palette (#183) + Strategies daily-nav focus (#182) on main; specialist panels / UX-2 preference wiring remain |
| UX-2 | Partial | PR #123 merged; app-wide preference integration needed |
| UX-3 | Partial existing attribution | Standard explanation contract + testing needed |
| UX-4 | Partial glossary/onboarding | Paper guided simulation not verified |
| UX-5 | Partial | Chart legend/catalysts (#179/#180), safe areas (#181) on main; Chromium matrix still green; Safari/iOS and novice/pro records still open |
| ML-1 | Research baseline exists | Cost-inclusive walk-forward evidence needed |
| PERF-1 | Not prioritized | Benchmark first |
| SaaS-1 | Not certified | OAuth/health/snapshot/preflight merged; vendor registration + isolated paper drill pending |

## Agent handoff protocol
Every task, regardless of IDE/agent, must leave a PR or handoff note with: `Milestone ID`, `base SHA`, `branch`, `files changed`, `what passed`, `what was not run`, `migration implications`, `trading safety implications`, `deployment status`, `open risks`, `next owner`. A different tool must verify the latest branch rather than trust chat summaries.

## Checked to-do items — 2026-10-25 R1 follow-up

- [x] Review current main and the open PRs; avoid duplicating active R2 work.
- [x] Confirm existing DB-failure denial in code and regression tests.
- [x] Implement broker-read failure denial in this proposed branch, retaining the explicit `portfolio_state_unavailable` response.
- [x] Verify equity/options entry-path denial, empty/populated DB cases, and recovery on a new successful broker read with deterministic mocks.
- [x] Run existing authorized-close and kill-switch regression tests (mock brokers only).
- [ ] Merge after full CI/review and reconcile with the active R2 branch.
- [ ] Record paper-broker disconnect/reconnect and exit evidence before rollout.
- [ ] Finish R0 operational evidence, R2 authorization/reconciliation, UX-1–5, ML-1 and SaaS-1 acceptance gates. PERF-1 remains benchmark-dependent.

A successful `get_positions()` is not proof of freshness, account scope, or
complete risk dollars for untracked positions. This R1 fix closes the exception
fallback only; those broader guarantees remain R2 requirements. No roadmap
track is certified complete by this change.

## R1 follow-up handoff

- Milestone: R1 (broker position-read exception fallback only).
- Base: `f4bdf746ee04e5750837059b5297bb60dd189497`.
- Branch: `codex/r1-broker-portfolio-fail-closed`.
- Changed files: `backend/app/services/execution_portfolio_gate.py`, its regression suite, broker-read prerequisites in `test_batch3_risk.py`, `test_equity_limit_repricing.py`, `test_risk_gate.py`, `test_trade_desk_routes.py`, `test_trade_desk_claim_route.py`, `test_trade_scope_entry_pg.py`, this plan and `CHANGELOG.md`.
- Test migration: those six existing suites now supply successful async broker position responses. Their original submit, repricing, timeout/pending-confirmation, duplicate, cooldown and margin assertions are retained; neither the portfolio gate nor authorization is globally stubbed.
- Targeted verification: 134 passed, zero skips, changed-module coverage 96.18%; 91 integration tests passed, zero skips. The exact critical-module CI command passed 500 tests, zero skips, 96.64% aggregate coverage (this is not 95% for every individual module).
- Red-first evidence: all seven new denial/recovery/route tests failed against the original fallback before the production edit. Clean main full backend run: 2,726 passed, 162 skipped, zero failures; PostgreSQL is unavailable locally, so skipped tests do not establish database correctness.
- Frontend: unchanged; typecheck/unit/browser/build not run locally for this backend-only fix. Full CI and PostgreSQL validation remain required.
- Migration/configuration: none; no new environment variables, schema change or nginx regeneration.
- Risk impact: when the portfolio gate is enabled, a broker-read exception now holds new entries even if DB counts appear safe. Existing gate-disable setting and separately checked close/kill-switch paths are unchanged. Do not disable the gate to work around unavailable data.
- Deployment: not merged, deployed, or enabled against a broker. No live or paper broker orders were placed; all execution tests used mocks.
- Open risks: cached reads may still be stale; untracked risk dollars and account/tenant/contract identity are not completely reconciled. Existing R2 work and paper-broker disconnect/reconnect/authorized-exit drills remain necessary.
- Next owner: reviewer runs full PostgreSQL CI, reconciles with #149 without overwriting it, then the operator records isolated paper evidence before any release decision. Roll back this feature commit only through normal review; rollback restores the prior unsafe fallback and is not a safety mitigation.

- Final local whole-app run: `python -m pytest --cov=app --cov-report=term --junitxml=/tmp/olbos-final-full.xml` returned exit 0: 2,733 passed, 162 skipped, zero failures/errors, 78.58% coverage. Database-backed helpers subsequently received the same explicit async position-read prerequisite; those tests require PostgreSQL CI, not local skips.

## R2-A reporting follow-up — proposed

`codex/r2-phantom-reconciliation-status`, based on main `f4bdf746ee04`, corrects
legacy reconciliation's false clean flag for database-only open trades. The
existing non-raising warning policy is retained. Operator responses and saved
snapshots are verified as `status=warning`, `clean=false`; this is not an entry
authorization or contract-level reconciliation implementation. See
`R2_BROKER_RECONCILIATION_SAFETY_AUDIT.md` for the handoff and remaining gates.
PR #152's independent R1 broker-read fix and WIP PR #149 are left intact.

## R2-A contract evidence validation — proposed

- Branch: `codex/r2-contract-input-validation`; base main `f4bdf746ee04e5750837059b5297bb60dd189497`.
- The read-only contract comparator refuses fractional/string/boolean quantities, blank identifiers, invalid expiration types, and non-finite/non-positive strikes as `invalid_contract_leg`. Invalid evidence is unverified and non-clean; signed aggregation of valid integer quantities remains supported.
- Red-first: 29 failures against original main, including fractional quantity truncation producing a false match. Validation tests cover both evidence sources; valid normalization remains tested.
- Targeted: 56 reconciler/contract/snapshot tests passed, zero skips. Full backend and CI results are recorded in the PR. Frontend untouched; local frontend checks not run.
- Files: contract comparator, contract tests, this roadmap and changelog. No migration, environment-variable, nginx, broker-call, risk-limit, order authorization, merge or deployment change.
- This helper is used by `PositionReconciler.check_contracts()` but remains outside order submission. Complete authenticated history, account/tenant/freshness proof and legacy spread mapping remain open R2 work. PRs #149/#152/#153 remain independent and untouched.
- Next owner: reviewer verifies CI and strict input contract before integration. Rollback restores permissive evidence coercion; paper validation and broader R2 gates remain required before execution integration.


## Combined review and release handoff — 2026-10-25

R0/R1/R2-A: the fixes from PRs #152, #153 and #154 are consolidated on
`codex/combined-reconciliation-fixes`, based on `f4bdf746ee04`. Application
changes combine unchanged; changelog/roadmap conflicts were resolved by
preserving all three entries. No inline review threads were outstanding on
those PRs. Combined CI is the merge gate; original per-PR CI is insufficient.
Historical branch handoffs above describe pre-merge evidence and are retained.
The combined PR supersedes the three separate proposals after merge.

No migration, new environment variable or frontend change. No deployment,
risk-limit adjustment or broker order. A connected, isolated paper broker is
not configured in this workspace, so no broker drill can be claimed. Existing
mocked lifecycle tests are automated evidence, not a paper-broker drill.
PR #149 remains separate WIP; durable authenticated history, authorization,
concurrency/replay/restart evidence and verified exits remain open. Reverting
this combined change restores known unsafe reporting/coercion/fallback behavior
and is not a safety mitigation. CI results and merge SHA belong in the PR.


## R2-B strict proof validation — proposed

- Base `c22522be395f8c8b9483d7ae3373d2bad8cb224b` (merged #155); branch `codex/r2-strict-reconciliation-proof`.
- Require actual boolean verified/clean/scope flags and the expected evidence object. Truthy strings/integers must not establish proof. Malformed timestamp objects return a denial rather than raising.
- Red-first: 27 new cases failed on original policy. Targeted policy/preflight tests: 36 passed, zero skips, 100% statement/branch policy coverage. Full-suite/CI evidence is recorded in the PR.
- Files: policy, policy tests, roadmap and changelog. No schema/config/frontend edits, migration, broker orders, risk-limit change or deployment. Local frontend checks not run.
- Integration: existing order_reconciliation_preflight calls this policy, but neither constitutes durable authorization nor complete-history proof. PR #149 remains WIP; live execution is not enabled.
- Next owner: review CI and integration; complete trusted proof production/consumption and isolated paper-broker evidence. Reverting restores permissive truthiness; not a safety mitigation.

## R2 history ingestion staging — proposed

Offline single-writer quarantine on `codex/r2-history-staging` (rebased as
`cursor/r2-history-staging-rebase-d67f`) tracks declared periods, page receipts,
restart/resume, duplicates and conflicting executions. Complete imports remain
`staged_unverified`; native Flex parsing, authenticated retrieval,
complete-history attestation and PostgreSQL promotion remain open. See
`HISTORY_IMPORT_STAGING.md` for usage, validation and handoff. No entry
authorization or broker operation is enabled. Complements merged Flex intake #170.

## R2 native Flex intake — merged via #170, not deployed

Branch `codex/r2-flex-evidence-intake` / rebase `cursor/r2-flex-rebase-d67f` landed on main. Adds a versioned, offline Activity Flex
XML parser and safe-summary inspector for stock/individual-option execution
candidates. Rejects summary-only, mixed-scope, malformed, ambiguous-time and
visible correction/conflict cases. Every result remains unauthenticated and
unverified; no order permission or ledger promotion is connected. Complements
the separate draft staging work without merging it. See
`IBKR_FLEX_EVIDENCE_INTAKE.md` for the supported subset, validation and remaining
authenticated transport, complete-history, current-book, authorization and paper
validation gates. R2 remains incomplete; no merge/deployment is implied.

## SaaS-1 broker-hosted onboarding prerequisite — merged, not deployed

Base `df31690f1fce3a65effe7d408925f659c7165554`, branch
`codex/broker-oauth-onboarding`. See `BROKER_OAUTH_ONBOARDING.md` for behavior,
configuration, rollback and remaining execution gates. Adds a broker picker,
Alpaca paper/read-only OAuth, encrypted isolated grants and one-use session-bound
state. IBKR/Schwab remain unavailable. No execution routing, order permission,
mode activation, risk-limit changes, merge or deployment. R2 remains incomplete.

## SaaS-1 account health prerequisite — merged, not deployed

- PR #160 merged as `ca0e9a080948855defafe604167de5f112eea561` after green
  CI run 40632369474. Merge does not establish deployment or real broker proof.
- New branch `codex/broker-connection-health`, based on that merge, adds a
  per-connection paper-only account check, persisted health/timestamp and
  readable reconnect/restriction states. Revision 0044 follows 0043.
- Point-in-time verification cannot grant execution authority or prove holdings,
  open orders, stop coverage or complete history. R2 remains incomplete.
- Conditional writes bind tenant, connection, broker, paper environment, account,
  exact encrypted token and previous observation, so disconnect/reconnect or a
  newer check wins over an older broker response. No locks during broker I/O.
- No order submission, risk-limit or mode changes; no deployment. Registered
  app credentials/approval and a real paper account are still external gates.

## SaaS-1 selected paper account data — merged, not deployed

- PR #161 merged as `9549e4aec1e0c8315d952ff0c29818562a38965f`; PR #162
  merged as `e79e2b103141092dc23f833685aec7f1837d941e`. These merges do not
  establish deployment, real connectivity or execution readiness.
- Add a read-only selected paper-account data view with balances, positions,
  nested open-order results, partial/unavailable/stale states and clear limits.
- Validate broker account identity before/after collection and reuse the
  connection/token/observation conditional write. Never authorize orders from
  these non-atomic reads or infer complete reconciliation/stop coverage.
- No migration beyond dependency 0044, order mutations, risk/mode changes,
  deployment or real broker drill. See `BROKER_PAPER_ACCOUNT_DATA.md` for bounds,
  rollback and the remaining execution requirements.

## SaaS-1 offline configuration preflight — merged via #171, not drilled

Merged to main via PR #171. `python -m app.broker_paper_preflight` is secret-free
and offline-only. Local shape checks: exit 1 with empty settings; exit 0 with
synthetic shaped env (throwaway Fernet key + placeholder OAuth values — not
production secrets). See `BROKER_PAPER_VALIDATION_RUNBOOK.md`. Application
registration, exact callback registration, schema deploy, proxy redaction and a
real isolated paper disconnect/reconnect/exit drill remain external gates.
No deployment or broker order was performed.

## UX-1 / UX-5 reference integration — proposed

`codex/design-reference-match` combines PR #158 at `27ce927` with main
`e79e2b1` and aligns header, five-tab navigation and broker styling with the
approved reference images. See `UI_REFERENCE_MATCH_HANDOFF.md`. No merge or
deployment; browser captures and complete CI remain review gates.

## UX-1 / UX-5 remaining workspace continuity — proposed

Base `e7c397a`, branch `codex/ui-workspace-continuity`: extend navy/gold
presentation to Risk, Journal, Analytics, Backtesting, Research, System and
Account/credential pages. See `UI_WORKSPACE_CONTINUITY.md` for exact coverage,
unknown-data fixes, validation and remaining specialist-panel/device gaps.
No merge, deployment, migration, permission or execution change.

## R0 / UX batch deploy handoff — awaiting operator (2026-10-31)

Merged to `main` and CI-green on GitHub; **not deployed** from this agent
(no production SSH). Target SHA: `30ef70df66f9f6552a16e40fa9e2bb55df8b3a86`.

| PR | Milestone | What landed |
| --- | --- | --- |
| #179 / #180 | UX-5 | Institutional Markets chart: on-plot Legend toggle, short R/S/E titles, catalysts above plot, 44px timeframe targets |
| #181 | UX-5 | `viewport-fit=cover` + shell safe-area insets + phone tab clearance |
| #182 | UX-1 | Strategies daily nav (Alpha Edge / Live Signals / History / Library / Health); research under Advanced |
| #183 | UX-1 | `reference-v2.css` near-black shell + layered Command Center / Home intro |

Also already on main ahead of this batch: Flex intake #170, history staging #172,
paper preflight #171. Presentation / offline tooling only — no live trading,
risk-limit, or authorization-path change.

### Operator steps (explicit authorization required)

1. Two-stage Hetzner deploy per `docs/runbook.md` → Deploying:
   `git pull --ff-only origin main` then `bash deploy/hetzner/update.sh`.
2. Confirm `/api/health/detail` and that `git rev-parse HEAD` on the host is
   `30ef70d` (or a later ff-only main tip that contains it).
3. Offline: `python -m app.broker_paper_preflight` (or the compose form in
   `BROKER_PAPER_VALIDATION_RUNBOOK.md`). Exit 0 is configuration shape only.
4. Run the isolated Alpaca paper drill table in that runbook. Record
   pass/fail/not-run with sanitized timestamps. Do not mark R0 complete if
   steps were skipped.
5. Phone spot-check: Markets chart Legend toggle, Strategies five daily tabs,
   notch/home-indicator clearance. Safari/iOS remains a separate UX-5 gate.

Rollback: prior reviewed image via the existing update/rollback path. Do not
rotate `BROKER_ENCRYPTION_KEY` as a rollback. No migration is required for this
UX batch; preflight/Flex/history staging brought their own docs only.

Next owner after deploy evidence: R1 freshness/disconnect-reconnect paper
proof, then R2 authorization (do not merge deny-all #148/#149).
