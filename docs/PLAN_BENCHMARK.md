# Plan benchmark: our tiers against TradingView's

**Status:** proposal for discussion. Nothing here changes a limit, a price or any code.
Tier limits are enforced by the backend (`backend/app/services/tier_limits.py`) and checked
against the landing page by a test, so any change is a deliberate, owner-approved edit.

## Sources, and how far to trust them

- **Olbos Trade / Cimphawng Trading:** read from the code on `main` (`tier_limits.py`,
  `Landing.tsx` `PLANS`). Both brands share one set of tiers.
- **TradingView:** the figures below are **a summary the owner pasted** on 2026-11-14, said
  to come from TradingView's pricing page. I have not checked them against the page and
  prices change. Treat them as indicative; re-check before relying on them.

> **Superseded 2026-12-30.** There are now two plans, Free and Pro ($29.99 planned, not on sale). The comparison below
> describes the three plans of November 2026. What each plan includes is in `backend/app/services/features.py`.

## Side by side

| | **Free** | **Pro** | **Elite** |
| --- | --- | --- | --- |
| Our price (billing is **not** wired; intended) | $0 | $29/mo | $99/mo |
| Watchlist | 1 ticker | full | full |
| Signal delay | end of day | live | live |
| History | 1 year | 5 years | 5 years |
| Broker connection (Copilot execution) | no | no | yes |

| | **Essential** | **Plus** | **Premium** | **Ultimate** |
| --- | --- | --- | --- | --- |
| TradingView price (monthly, as pasted) | $14.95 | $34.95 | $69.95 | $239.95 |
| Charts per tab | 2 | 4 | 8 | 16 |
| Indicators per chart | 5 | 10 | 25 | 50 |
| Historical bars | 10K | 10K | 20K | 40K |
| Active price alerts | 20 | 100 | 400 | 1,000 |

## What the comparison shows

1. **They are not selling the same thing.** TradingView prices charting capacity. We price
   access to signals, a fail-closed risk gate and broker-connected Copilot execution. Our
   tiers differ on data freshness and execution access; theirs differ on quotas.
2. **Price points overlap loosely.** Pro ($29) sits between their Essential and Plus; Elite
   ($99) sits between Premium and Ultimate. That says little, because the products differ.
3. **We have no charting quotas to sell.** The workspace shows **one** chart. The indicators
   are now a user-chosen list (an indicator picker, up to 10 per chart, from 14), added after this
   comparison was first written; the cap exists in code but is not tied to a tier.
   Alert rules exist but are only rate-limited, not capped per tier. History is already tiered
   (1 / 5 / 5 years). **Selling a limit for a feature that does not exist yet would be a
   mistake**. An indicator picker now exists, so a cap on indicators per chart is possible (the code
   already caps at 10, tied to no tier). A multi-chart view now exists too (Markets > Multi-timeframe: 2 to 4
   charts of one symbol per page, tied to no tier), so charts per tab could also be a tier; it is a choice, not a given.
4. **Volume profile is not gated.** TradingView includes it on every paid plan. Ours is in
   the workspace for every tier today. That is a choice to make, not an accident to fix.
5. **Real-time data has a cost we do not control.** Their top plan advertises unlimited
   real-time subscriptions for professional users. Our Free tier is end-of-day by design.
   Any real-time promise depends on market-data rights we have not confirmed.

## Options

| | What | Cost and risk |
| --- | --- | --- |
| **A. Change nothing** (recommended now) | Keep Free / Pro / Elite as published. | None. Billing is not wired, so prices are still intended, not charged. |
| **B. Cap alert rules per tier** | e.g. a count per tier. Alert rules already exist, so this is a server-side count at creation. | Small and enforceable. Needs your numbers, a landing-page row and a test update. Existing users above a new cap need a rule (grandfather or warn). |
| **C. Gate the volume profile** | Pro and Elite only. | Easy, but takes a visible feature away from Free users, and the workspace is new. |
| **D. Charts per tab / indicators per chart** | Tier the multi-chart and indicator features. | **Indicators per chart:** possible now (the picker exists; the cap is 10, tied to no tier). **Charts per tab:** possible now (the multi-timeframe view shows 2 to 4; tied to no tier). |

## Decisions for the owner

1. Is the positioning "signals plus execution", not "charting", the one to keep? If yes, option A
   is the default and charting quotas are a later extra, not a core tier driver.
2. If you want a charting-capacity tier later, which feature comes first: a multi-chart view or
   an indicator picker? That choice sets what can be tiered.
3. Prices are unchanged and uncharged until billing exists. When it does, check the competitor
   figures again and settle the market-data rights for any real-time claim.

## 2026-12-19 — Owner decision: shared real-time data for Pro and Elite

**Milestones:** SaaS-1 (commercial readiness), ML-1 (validation), UX-3 (signal explainability). This is a subordinate product decision under [the master upgrade plan](MASTER_UPGRADE_PLAN.md) and [architecture](MASTER_ARCHITECTURE.md), not an alternate roadmap or release approval.

The owner confirmed that paid Pro and Elite should both include reliable real-time market data. Retain the intended pricing ($0 / $29 / $99 per month) and the existing Free end-of-day signal policy. The following is a **target** subject to licensing, engineering, and acceptance; it is not a representation of currently available feeds or billing.

| Entitlement | Free | Pro | Elite |
| --- | --- | --- | --- |
| Licensed market data | End-of-day | Real-time US stocks and options | Same real-time feed quality as Pro |
| Signals | Existing end-of-day policy | Real-time when verified available | Same freshness; deeper analytics planned |
| Analytics | Existing basic capabilities | Options scanner, indicators and alerts (as implemented and validated) | Advanced research, backtesting and risk analytics (planned enhancements) |
| Broker access | No | No | Existing eligibility only; not permission to trade |

Do not degrade Pro quotes to manufacture an Elite differentiator. Keep the current watchlist/history limits and execution access policy unchanged unless approved separately. Do not activate billing, expand user access, or advertise unverified live data.

### Commercial licensing and procurement gate

- Keep personal brokerage data separate from the commercial shared feed. An ordinary IBKR API market-data subscription is for the account holder's trading-related use, not customer redistribution or commercial distribution of derived models/outputs. See [IBKR API usage FAQ](https://www.interactivebrokers.com/docs/market-data/faq).
- Evaluate MarketData.app commercial, Massive business, and other licensed alternatives. Obtain written terms for both intended brands (Olbos Trade and Siamsil Trade), display, non-display analytics, automated signal generation, training, derived outputs, historical storage, caching, geography, and any user/exchange fees. Delayed and end-of-day data also require suitable rights.
- No provider, quote, spend, recurring subscription, contract or data transfer is approved by this decision. Obtain owner approval of the actual vendor, license scope and costs first.
- Validate whether the advertised feed is exchange quotes, NBBO or derived prices. Derived prices and delayed/indicative quotes are not execution-quality substitutes. No unauthorized fallback to yfinance or personal brokerage feeds for customer use.

### Engineering acceptance sequence (after migration)

1. Inventory existing data-fetcher, broker, scanner, signal engine and tier enforcement paths; extend rather than duplicate working services. Keep shared market intelligence separate from isolated broker execution and tenant account data.
2. Specify a provider-neutral quote interface with source, venue/coverage, instrument identity, exchange timestamp, receipt timestamp, bid/ask, data quality, entitlement and freshness; preserve those attributes through caching, API, and UI. Protect credentials on the server. Use existing persistence and cache mechanisms unless measurements justify new dependencies.
3. Enforce commercial licensing and paid tier entitlements server-side for REST, WebSocket, historical queries and exports; do not trust client tier claims. Include tests for Free, Pro, Elite, expired subscription, revoked entitlement, unauthenticated and cross-tenant access, and cache/reconnect replay. Preserve private single-operator behavior without permitting a public bypass.
4. Treat stale, missing, crossed, indicative or otherwise unfit prices as unavailable for execution-sensitive uses. Label delayed/derived/stale data visibly. Keep all existing risk, position, order and reconciliation controls. A market-data entitlement is not an execution permission.
5. Establish an offline baseline and a matched candidate evaluation using authorized historical data; test timestamp integrity, feed latency/coverage, option spread and liquidity checks, temporal leakage, out-of-sample and walk-forward results, calibration, false-signal rate, net expectancy, drawdown, and execution assumptions including fees and slippage. Report sample sizes and uncertainty. Better data is not evidence of improved profitability until validated.
6. Test paper-only in isolation, including provider outages, throttling, stale caches, reconnect gaps and entitlement revocation. No production activation until security, commercial/broker/legal review, billing/entitlement tests, migration stability, independent review and explicit owner approval.

### Handoff and exclusions

- Branch: `codex/saas1-market-data-entitlements`; baseline `ca978bcebdc522c8fe97862ca390f46fd070a897`.
- Scope: documentation-only amendment of this benchmark. No change to tier code, marketing claims, database schema, environment, broker connectivity, signal engine, CI or deploy files. No subscription purchased.
- The active Contabo migration remains the priority. Keep Hetzner unchanged, reserved production database empty and trading disabled on Contabo; no deployment, gateway handover, order mutation or cutover is authorized here. Existing protective orders and separate activation approvals remain mandatory.
- Next owner: product owner approves commercial terms; engineering agents coordinate post-migration implementation in small reviewed PRs, using the existing SaaS-1/ML-1 acceptance gates. Record exact CI outcomes on the PR; this document alone proves no runtime capability.
