# OPS-4.5 — locked backend commissioning candidate

Base 2a805e98768de907d77c49c9777310f86d0d29dd. No deployment or gateway
activation. Existing staging, production and gateway Compose unchanged.

## Audit
- broker_factory wraps execution-disabled clients in ReadOnlyBroker, which
  explicitly permits cancellation and delegates unlisted attributes. It is
  not a no-mutation boundary for commissioning.
- IBKRClient.connect uses connectAsync without readonly=True or exact account
  verification. Existing production behavior must not be changed silently.
- IBKRClient get_positions reads cached portfolio and filters asset classes;
  get_open_orders may expose cached data. Neither proves fresh complete
  holdings. Existing paper reconciliation explicitly denies history coverage.
- The application scheduler and global singleton have DB mutation paths.
  Do not start FastAPI on copied production data for this diagnostic phase.

## Candidate
Separate PaperCommissioningClient accepts an injected session; fixed private
endpoint and read-only handshake; validates exactly one expected DU account
before accepting a connection and before/after fresh position/order reads.
No raw session forwarding, cancellation, order placement, ledger writes or
history coverage claim. Unknown evidence is unavailable, never flat. DU
identity and readonly handshake alone do not prove vendor read-only enforcement.
Position comparison uses signed contract quantities, order comparison uses
permanent IDs only, not full order attributes. Account balances, tenant
ledger scope, freshness of ledger evidence, contract coverage and protective
order details require additional reviewed integration; no authority to trade.

## Private network design
Keep DB and frontend on OPS-3 isolated bridge only. Future diagnostic
container joins ONLY a dedicated internal broker bridge, no default routes,
no published ports, no Docker socket or host network. No full app scheduler.
Use pinned endpoint IP/MAC and actual veth identity; narrowly allow TCP
4004 backend -> gateway, established replies only, necessary scoped ARP,
deny IPv6 and every other path. No general backend internet. Existing OPS-4
bridge table intentionally blocks all same-bridge forwarding; do not append
an allow rule that is overridden or remove the blanket guard. The supplied
offline contract builder is a design artifact, not installed firewall.
Future activation requires atomic scoped ruleset replacement and packet
tests, runtime guard membership update, no DNS leakage, actual reboot
persistence and independent review. Do not attach real backend or gateway.

## Testing and release gate
Synthetic adapter tests use injected mocks only, no credentials or real
broker. Existing OPS-4 network tests remain mandatory. No new runnable
Compose profile or production factory selection in this PR: this is a
locked diagnostic adapter candidate, not an operational integration.
Before activation design a separate launcher with no DB writes or global
scheduler, verify scoped ledger read path, account summary freshness,
session generation/reconnect, full order comparison and independent
network enforcement. Preserve all existing risk-reducing exit semantics
on Hetzner. No merge or deployment authorized by this milestone.

## Second iteration
ScopedEvidence requires exact account and expected organization UUID, valid nonzero finite Decimal quantities and positive integer order identifiers, with a monotonic observation age no greater than 30 seconds. This is caller-provided evidence, not proof of tenant authorization or DB provenance. The adapter serializes connect/read, requires an established session, invalidates generation on disconnect, rejects stale or changed input during reads, and preserves cancellation propagation. The separate namespace lab tests port 4004 only with a synthetic gateway and an unauthorized peer, using actual bridge conntrack. It is not a replacement for the existing OPS-4 firewall and does not exercise real IBKR protocol. Account balances, full order attributes, trusted scoped ledger acquisition, reconnect detection within vendor session, firewall persistence and production DNS isolation remain gates. No launcher or activation.

## Third iteration — read-only evidence boundary
The existing broker_execution_fills table contains option executions, not a complete holdings baseline, and OMS attempts have no verified permanent-ID mapping to IBKR orders. Do not manufacture missing records. The new scoped SQL reader verifies existing personal organization ownership and membership in a single SELECT, binds all parameters, and returns observed signed quantities only. Caller must supply authenticated identity, operator-pinned account and dedicated read-only connection; no live DB access or authorization route is installed. A fresh account-summary response must contain finite USD NetLiquidation, TotalCashValue, BuyingPower; missing/ambiguous values reject. Plain single-leg order attribute normalization detects economic drift, but complex orders and unsupported attributes remain unverified. The diagnostic entrypoint invokes these checks and never declares full order verification or history coverage. Real vendor summary response contract and DB read-only role must be validated before activation. No production integration or gateway unlock.

## Fourth iteration — vendor and PostgreSQL contracts
ib_insync 0.9.86 documentation/source (https://ib-insync.readthedocs.io/_modules/ib_insync/ib.html and wrapper.html) shows reqAccountSummaryAsync is a completion future, not a list of values. Capture only callbacks for a dedicated unique request ID, wait for completion and cancel the subscription, restoring the wrapper callback. Actual wrapper tests are offline; no broker contact. The integrated reader requires a fresh PostgreSQL transaction, repeatable read and read-only mode verified by SHOW. Disposable schema tests check ownership, account/broker filtering and PostgreSQL write rejection, and exercise the diagnostic with actual SQL plus synthetic vendor callbacks. The current schema cannot provide authoritative open-order evidence; a hard rejection function documents this requirement and diagnostics retain full_orders_verified=false. No new order ledger or production launcher is authorized. The transaction setting is not a replacement for a least-privilege DB role. Vendor callback interception relies on dedicated exclusive session ownership; independent review and actual deployment validation remain required.

## Fifth iteration — lifecycle hardening
The adapter permanently claims each injected session, requires vendor connected/disconnected events and retires the session on disconnect or unexpected connection. A retired session cannot reconnect through this adapter; a future launcher must construct a new exclusive session. This is process-local cooperative ownership, not a sandbox against arbitrary Python code holding the raw session. Summary cleanup restores callbacks, requests subscription cancellation, cancels pending futures and removes only the request's internal tracking entries, including on cancellation and transport failure. The pinned vendor internals are covered by real-wrapper regression tests. OPS-4.5 PostgreSQL tests are included in the mandatory no-skip gate. No production launcher, gateway unlock, or authoritative order history claim.
