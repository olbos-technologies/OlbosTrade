/**
 * Trade Desk — unified execution hub covering paper + live trading.
 * Tabs: DESK SIGNALS | POSITIONS | APPROVALS | P&L BREAKDOWN | TRADING STYLE
 * Execution modes: MANUAL (signals only) · COPILOT (you approve) · AUTOPILOT (auto-execute)
 */
import React, { useState, useEffect, useCallback, useRef } from "react";
import { pnlColor, gainSign } from "../utils/pnlTone";
import { useIsMobile } from "../hooks/useIsMobile";
import { usePaperTrade } from "../hooks/usePaperTrade";
import TradingModeSelector from "../components/TradingModeSelector";
import SignalAttribution from "../components/SignalAttribution";
import MetricHint, { resolveMetricHint } from "../components/MetricHint";
import type { SignalAttributionData } from "../types/signal";
import { api } from "../api/client";
import CommandOverview from "../trade-desk/CommandOverview";
import ExecutionMonitor from "../trade-desk/execution/ExecutionMonitor";
import type { TradeDeskTab } from "../trade-desk/TradeDeskTabs";
import { useTerminalNav } from "../components/TerminalNavContext";
import HoldToConfirmButton from "../components/HoldToConfirmButton";
import BottomSheet from "../components/BottomSheet";
import { canClosePosition, isCloseableType, isDbOnly } from "../utils/closeablePosition";
import { Button } from "../components/ui";
import ManualTradePanel from "../trade-desk/orders/ManualTradePanel";
import { tint } from "../utils/tint";
import { useTabRoute } from "../hooks/useTabRoute";
import OrderCoveragePanel from "../components/OrderCoveragePanel";
import { stopState, STOP_LABEL } from "../utils/orderCoverage";
import { exitFor, resultIfAllStopped, sizeLabel } from "../utils/positionRisk";
import { useResource, readCoverage } from "./MobileHome";

function AuxiliaryDeskTools({embedded,children}:{embedded:boolean;children:React.ReactNode}) {
 const isMobile=useIsMobile();
 if(!embedded||isMobile)return <>{children}</>;
 return <details className="desk-auxiliary-tools"><summary>Additional desk tools & execution settings</summary><div>{children}</div></details>;
}

function HintedTh({ label }: { label: string }) {
  return (
    <th>
      {resolveMetricHint(label) ? <MetricHint id={label} /> : label}
    </th>
  );
}
type ExecMode = "manual" | "copilot" | "autopilot";
type Tab = "overview" | "signals" | "positions" | "approvals" | "execution" | "pnl" | "mode" | "manual";

const Badge = ({ text, color }: { text: string; color: string }) => (
  <span style={{
    fontFamily: "var(--mono)", fontSize: 11, padding: "2px 8px",
    border: `1px solid ${tint(color, 0.251)}`, background: tint(color, 0.082),
    color, letterSpacing: "0.08em",
  }}>{text}</span>
);

const fmtDollars = (value: number | null | undefined, digits = 0) =>
  value == null ? "—" : `${value < 0 ? "-" : gainSign(value, digits)}$${Math.abs(value).toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits })}`;

const fmtPrice = (value: unknown) =>
  typeof value === "number" && Number.isFinite(value) ? value.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 }) : "—";

const fmtCapture = (value: number | null | undefined) =>
  value == null ? "—" : `${(value * 100).toFixed(0)}%`;

// ── Execution Mode Selector ───────────────────────────────────────────────────
function ExecModeBar({ hideOnMobile = false }: { hideOnMobile?: boolean }) {
  // null is "not known": before the first read, and after one that failed. Neither may look like Manual or like trading being on.
  const [mode, setMode]     = useState<ExecMode | null>(null);
  const [orders, setOrders] = useState<boolean | null>(null);
  const [failed, setFailed] = useState(false);
  const [saving, setSaving] = useState(false);
  const changes = useRef(0);

  useEffect(() => {
    let alive = true;
    const load = () => {
      const seen = changes.current;              // an answer from before a change must not undo it on screen
      (api.getExecutionMode() as any)
        .then((d: any) => {
          if (!alive || seen !== changes.current) return;
          setMode(d.mode || null);
          setOrders(typeof d.broker_writes_enabled === "boolean" ? d.broker_writes_enabled : null);
          setFailed(!d.mode);
        })
        .catch(() => { if (alive && seen === changes.current) { setMode(null); setOrders(null); setFailed(true); } });
    };
    load();
    const id = setInterval(load, 15000);
    return () => { alive = false; clearInterval(id); };
  }, []);

  const select = async (m: ExecMode) => {
    if (m === mode) return;
    setSaving(true);
    changes.current += 1;
    try {
      await (api.setExecutionMode(m) as any);
      setMode(m);
      setFailed(false);
    } finally {
      changes.current += 1;
      setSaving(false);
    }
  };

  const modes: { key: ExecMode; label: string; desc: string }[] = [
    { key: "manual",    label: "Manual",    desc: "Signals displayed only — you decide when to trade" },
    { key: "copilot",   label: "Copilot",   desc: "System queues trades — you approve each one first" },
    { key: "autopilot", label: "Autopilot", desc: "Fully automatic — executes within guardrail limits" },
  ];

  return (
    /* exec-mode-row: this is a no-wrap flex row whose content measures 446px.
       At 390px it just fits; at 360px — a very common Android viewport — and
       at 320px the AUTOPILOT button is clipped mid-word, which is what the
       phone screenshot showed. On phones it becomes a full-width segmented
       control instead (index.css, the 760px block). */
    <div className={`exec-mode-row${hideOnMobile ? " exec-mode-row--mobile-hidden" : ""}`} style={{
      display: "flex", alignItems: "center", gap: 8,
      padding: "6px 16px", background: "var(--bg-3)",
      borderBottom: "1px solid var(--line-dim)",
    }}>
      <span className="kicker" style={{ marginRight: 4 }}>Execution</span>
      {modes.map(m => (
        <Button
          selector
          key={m.key}
          active={mode === m.key}
          style={{ fontSize: 12 }}
          onClick={() => select(m.key)}
          disabled={saving}
          title={m.desc}
        >
          {m.label}
          {mode === m.key && <span style={{ marginLeft: 4, opacity: 0.6 }}>●</span>}
        </Button>
      ))}
      {orders === false && (
        <span role="status" style={{
          fontSize: 12, color: "var(--amber)", padding: "2px 8px", borderRadius: 3, marginLeft: 8,
          border: "1px solid var(--amber)",
        }}>
          Trading OFF: no new orders are sent in any mode
        </span>
      )}
      {(failed || (mode !== null && orders === null)) && (
        <span role="status" style={{ fontSize: 12, color: "var(--amber)", marginLeft: 8 }}>
          {failed ? "Mode could not be read" : "Not known whether orders can be sent"}
        </span>
      )}
      {orders === true && mode === "autopilot" && (
        <span style={{
          fontSize: 12, color: "var(--orange)",
          padding: "2px 8px", borderRadius: 3, border: "1px solid rgba(249,115,22,0.4)",
          background: "rgba(249,115,22,0.08)", marginLeft: 8,
        }}>
          Auto-executing within guardrails
        </span>
      )}
      {orders === true && mode === "copilot" && (
        <span style={{
          fontSize: 12, color: "var(--accent)",
          padding: "2px 8px", borderRadius: 3, border: "1px solid rgba(59,130,246,0.4)",
          background: "rgba(59,130,246,0.08)", marginLeft: 8,
        }}>
          Approval required per trade
        </span>
      )}
      {orders === true && mode === "manual" && (
        <span style={{ fontSize: 12, color: "var(--ink-dim)", marginLeft: 8 }}>
          Signals only — no auto execution
        </span>
      )}
      <div style={{ flex: 1 }} />
      {saving && <span className="kicker">Saving…</span>}
    </div>
  );
}

// ── Approvals Queue (Copilot mode) ────────────────────────────────────────────
function ApprovalsQueue() {
  const [pending, setPending]   = useState<any[]>([]);
  const [log, setLog]           = useState<any[]>([]);
  const [loading, setLoading]   = useState(true);
  const [acting, setActing]     = useState<string | null>(null);

  const refresh = useCallback(() => {
    setLoading(true);
    Promise.all([
      (api.getPendingApprovals() as any).catch(() => ({ pending: [] })),
      (api.getExecutionLog()    as any).catch(() => ({ log: [] })),
    ]).then(([p, l]) => {
      setPending((p as any).pending || []);
      setLog((l as any).log || []);
    }).finally(() => setLoading(false));
  }, []);

  useEffect(() => {
    refresh();
    const id = setInterval(refresh, 10000);
    return () => clearInterval(id);
  }, [refresh]);

  const act = async (id: string, action: "approve" | "reject") => {
    setActing(id);
    try {
      if (action === "approve") await (api.approveSignal(id) as any);
      else                      await (api.rejectSignal(id) as any);
      refresh();
    } finally {
      setActing(null);
    }
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", height: "100%", overflow: "hidden" }}>
      {/* Pending approvals */}
      <div style={{ padding: "10px 16px", borderBottom: "1px solid var(--line-dim)", background: "var(--bg-3)" }}>
        <span className="panel-title">
          PENDING APPROVAL
          {pending.length > 0 && (
            <span style={{
              marginLeft: 8, fontFamily: "var(--mono)", fontSize: 11,
              padding: "1px 6px", background: "rgba(249,115,22,0.2)",
              color: "var(--orange)", border: "1px solid rgba(249,115,22,0.4)",
            }}>{pending.length}</span>
          )}
        </span>
      </div>

      {loading ? (
        <div style={{ padding: 40, textAlign: "center", fontFamily: "var(--mono)", color: "var(--ink-faint)", fontSize: 12 }}>Loading…</div>
      ) : pending.length === 0 ? (
        <div style={{ padding: 40, textAlign: "center", fontFamily: "var(--mono)", color: "var(--ink-faint)", fontSize: 12 }}>
          No pending approvals — queue is clear
          <div style={{ marginTop: 8, color: "var(--ink-faint)", fontSize: 11 }}>
            Switch to Copilot mode to route new signals here for approval.
          </div>
        </div>
      ) : (
        <div style={{ overflowY: "auto", flex: "0 0 auto" }}>
          {pending.map((s: any) => (
            <div key={s.id} style={{
              display: "flex", alignItems: "center", gap: 16,
              padding: "12px 16px", borderBottom: "1px solid var(--line-dim)",
              background: "var(--bg-2)",
            }}>
              <div style={{ flex: 1 }}>
                <div style={{ display: "flex", gap: 10, alignItems: "center", marginBottom: 4 }}>
                  <span className="ticker-symbol" style={{ fontFamily: "var(--mono)", fontSize: 13, fontWeight: 600, color: "var(--ink)" }}>
                    {s.ticker}
                  </span>
                  <Badge text={s.asset_type?.toUpperCase() || "EQUITY"} color="var(--ink-dim)" />
                  <SignalAttribution
                    data={{
                      direction: s.action || s.strategy?.toUpperCase() || "BUY",
                      // Pending-approval payloads now carry their own "source"
                      // field from whichever producer queued them (background
                      // scanner or scan panel) — read it directly instead of
                      // guessing equity-vs-options from spread presence.
                      source: s.source ?? "unknown",
                      // Repository verified: pending-approval payloads carry no
                      // bar-timeframe field — left unknown rather than guessed.
                      timeframe: null,
                      confidence: typeof s.confidence === "number" ? s.confidence : null,
                      updatedAt: s.queued_at ?? null,
                      // This row is, by construction, in the Copilot approval
                      // queue — it cannot reach the broker without a human
                      // APPROVE click, so "advisory" is verified from this
                      // page's own gating, not assumed.
                      authority: "advisory",
                    } as SignalAttributionData}
                    size="sm"
                  />
                  <Badge text={s.regime?.toUpperCase() || "—"} color="var(--amber)" />
                </div>
                {s.spread && (
                  <div style={{ fontFamily: "var(--mono)", fontSize: 11, color: "var(--ink-dim)" }}>
                    {s.spread.option_type?.toUpperCase()} spread &nbsp;
                    {s.spread.short_strike}/{s.spread.long_strike} exp {s.spread.expiration} &nbsp;
                    credit: <span style={{ color: "var(--green)" }}>${s.spread.net_credit?.toFixed(2)}</span> &nbsp;
                    max loss: <span style={{ color: "var(--red)" }}>${s.spread.max_loss?.toFixed(2)}</span>
                  </div>
                )}
                {s.intelligence && (
                  <div style={{ display: "flex", gap: 14, marginTop: 6, flexWrap: "wrap",
                    fontFamily: "var(--mono)", fontSize: 11 }}>
                    <span style={{ color: "var(--ink-dim)" }}>
                      <MetricHint id="POP" />{" "}
                      <b style={{
                      color: (s.intelligence.pop ?? 0) >= 0.7 ? "var(--green)" : "var(--amber)" }}>
                      {((s.intelligence.pop ?? 0) * 100).toFixed(0)}%</b></span>
                    <span style={{ color: "var(--ink-dim)" }}>
                      <MetricHint id="EV" />{" "}
                      <b style={{
                      color: pnlColor(s.intelligence.expected_value) }}>
                      ${(s.intelligence.expected_value ?? 0).toFixed(0)}</b></span>
                    <span style={{ color: "var(--ink-dim)" }}>
                      <MetricHint id="Kelly" />{" "}
                      <b style={{ color: "var(--cyan)" }}>
                      {((s.intelligence.kelly_fraction ?? 0) * 100).toFixed(1)}%</b></span>
                    <span style={{ color: "var(--ink-dim)" }}>
                      <MetricHint id="P(touch)" />{" "}
                      <b style={{ color: "var(--ink)" }}>
                      {((s.intelligence.prob_touch_short ?? 0) * 100).toFixed(0)}%</b></span>
                    <span style={{ color: "var(--ink-dim)" }}>
                      <MetricHint id="Δ" />{" "}
                      <b style={{ color: "var(--ink)" }}>
                      {(s.intelligence.delta_short ?? 0).toFixed(2)}</b></span>
                  </div>
                )}
                {!s.spread && (
                  <div style={{ fontFamily: "var(--mono)", fontSize: 11, color: "var(--ink-dim)" }}>
                    Equity signal · queued at {s.queued_at ? new Date(s.queued_at).toLocaleTimeString() : "—"}
                  </div>
                )}
              </div>
              <div style={{ display: "flex", gap: 6 }}>
                <Button
                  disabled={acting === s.id}
                  onClick={() => act(s.id, "approve")}
                  style={{ color: "var(--green)", borderColor: "rgba(34,197,94,0.5)", fontSize: 12 }}
                >
                  APPROVE
                </Button>
                <Button
                  danger
                  disabled={acting === s.id}
                  onClick={() => act(s.id, "reject")}
                  style={{ fontSize: 12 }}
                >
                  REJECT
                </Button>
              </div>
            </div>
          ))}
        </div>
      )}

      {/* Execution log */}
      <div style={{ padding: "10px 16px", borderBottom: "1px solid var(--line-dim)", borderTop: "1px solid var(--line-dim)", background: "var(--bg-3)" }}>
        <span className="panel-title">EXECUTION LOG</span>
      </div>
      <div style={{ flex: 1, overflowY: "auto" }}>
        {log.length === 0 ? (
          <div style={{ padding: 32, textAlign: "center", fontFamily: "var(--mono)", color: "var(--ink-faint)", fontSize: 12 }}>
            NO EXECUTION HISTORY
          </div>
        ) : (
          <table className="t-table">
            <thead><tr>
              {["Time","Ticker","Type","Action","Conf. score","Executed By","Status"].map(h => <th key={h}>{h}</th>)}
            </tr></thead>
            <tbody>
              {log.map((e: any, i: number) => (
                <tr key={i}>
                  <td className="mono" style={{ fontSize: 12, color: "var(--ink-dim)" }}>
                    {e.executed_at ? new Date(e.executed_at).toLocaleTimeString() : "—"}
                  </td>
                  <td className="mono" style={{ color: "var(--ink)" }}>{e.ticker || "—"}</td>
                  <td><Badge text={e.asset_type?.toUpperCase() || "EQ"} color="var(--ink-dim)" /></td>
                  <td className="mono" style={{ fontSize: 12 }}>{e.action || e.strategy || "—"}</td>
                  <td className="mono">{((e.confidence || 0) * 100).toFixed(0)}</td>
                  <td className="mono" style={{ fontSize: 12, color: "var(--amber)" }}>{e.executed_by || "—"}</td>
                  <td>
                    <Badge
                      text={e.status?.toUpperCase() || "SENT"}
                      color={e.status === "rejected" ? "var(--red)" : "var(--green)"}
                    />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}

// ── P&L Breakdown ─────────────────────────────────────────────────────────────
function PnLBreakdown() {
  const [trades, setTrades]   = useState<any[]>([]);
  const [loading, setLoading] = useState(true);
  const [sort, setSort]       = useState<"date"|"pnl"|"commission">("date");

  useEffect(() => {
    setLoading(true);
    (api.getTradeHistory() as any)
      .then((h: any) => setTrades(h.trades || []))
      .finally(() => setLoading(false));
  }, []);

  const closed    = trades.filter((t: any) => t.status === "closed");
  const totalPnl  = closed.reduce((s: number, t: any) => s + (t.pnl || 0), 0);
  const totalComm = closed.reduce((s: number, t: any) => s + (t.commission_paid || 1.30), 0);
  const totalSlip = closed.reduce((s: number, t: any) => s + Math.abs((t.credit_received || 0) * 100 * 0.15), 0);
  const grossPnl  = totalPnl + totalComm + totalSlip;
  const wins      = closed.filter((t: any) => (t.pnl || 0) > 0);
  const losses    = closed.filter((t: any) => (t.pnl || 0) < 0);

  const sorted = [...trades].sort((a: any, b: any) => {
    if (sort === "pnl")        return (b.pnl || 0) - (a.pnl || 0);
    if (sort === "commission") return (b.commission_paid || 0) - (a.commission_paid || 0);
    return new Date(b.entry_date || 0).getTime() - new Date(a.entry_date || 0).getTime();
  });

  const StatBox = ({ label, value, color }: any) => (
    <div style={{ padding: "14px 18px", flex: 1, borderRight: "1px solid var(--line-dim)" }}>
      <div className="kicker" style={{ marginBottom: 6 }}>{label}</div>
      <div className="data-val sm" style={{ color: color || "var(--ink)" }}>{value}</div>
    </div>
  );

  return (
    <div style={{ padding: 16, overflowY: "auto", height: "100%" }}>
      <div style={{ display: "flex", alignItems: "center", gap: 10, marginBottom: 14 }}>
        <span className="panel-title">Trade Execution Summary</span>
        <Badge text="COMMISSIONS + SLIPPAGE INCLUDED" color="var(--amber)" />
      </div>

      <div className="instrument-stat-strip" style={{ display: "flex", gap: 0, marginBottom: 16 }}>
        <StatBox label="Net P&L"         value={`${gainSign(totalPnl)}$${totalPnl.toFixed(2)}`}  color={pnlColor(totalPnl)} />
        <StatBox label="Gross P&L"       value={`$${grossPnl.toFixed(2)}`}    color="var(--ink)" />
        <StatBox label="Commission Drag" value={`-$${totalComm.toFixed(2)}`}  color="var(--amber)" />
        <StatBox label="Est. Slippage"   value={`-$${totalSlip.toFixed(2)}`}  color="var(--amber)" />
        <StatBox label="Closed Trades"   value={String(closed.length)}        color="var(--ink)" />
        <StatBox label="Win / Loss"      value={`${wins.length} / ${losses.length}`} color="var(--ink)" />
      </div>

      <div className="instrument-card" style={{
        fontFamily: "var(--mono)", fontSize: 11, color: "var(--ink-dim)",
        padding: "8px 12px", marginBottom: 14,
        lineHeight: 1.7,
      }}>
        Commission: $0.65/contract · $1.30 per spread (IBKR standard) ·
        Slippage: VIX-adjusted est. ~15% of bid-ask spread at VIX 17, widens at higher VIX ·
        Switch broker to LIVE when ready to trade real capital.
      </div>

      <div style={{ display: "flex", gap: 1, marginBottom: 12 }}>
        {(["date","pnl","commission"] as const).map(s => (
          <Button selector key={s} active={sort === s}
            style={{ borderRadius: 0, fontSize: 12 }} onClick={() => setSort(s)}>
            SORT: {s === "commission" ? "COMMISSION" : s.toUpperCase()}
          </Button>
        ))}
      </div>

      {loading ? (
        <div style={{ textAlign: "center", padding: 40, fontFamily: "var(--mono)", color: "var(--ink-faint)", fontSize: 12 }}>LOADING...</div>
      ) : sorted.length === 0 ? (
        <div style={{ textAlign: "center", padding: 40, fontFamily: "var(--mono)", color: "var(--ink-faint)", fontSize: 12 }}>
          No closed trades yet — P&L breakdown appears after the first trade closes
        </div>
      ) : (
        <table className="t-table">
          <thead><tr>
            {["Symbol","Strategy","Entry","Exit","Hold","Credit","Net P&L","MFE","MAE","Capture","Commission","Slip Est.","Exit Reason"].map(h => (
              <HintedTh key={h} label={h} />
            ))}
          </tr></thead>
          <tbody>
            {sorted.map((t: any, i: number) => {
              const pnl  = t.pnl || 0;
              const comm = t.commission_paid || 1.30;
              const slip = Math.abs((t.credit_received || 0) * 100 * 0.15);
              return (
                <tr key={i}>
                  <td className="mono" style={{ color: "var(--ink)" }}>{t.underlying || t.symbol || "—"}</td>
                  <td className="mono" style={{ fontSize: 12 }}>{t.strategy?.replace(/_/g," ").toUpperCase() || "—"}</td>
                  <td className="mono" style={{ color: "var(--ink-dim)", fontSize: 12 }}>{t.entry_date?.slice(0,10) || "—"}</td>
                  <td className="mono" style={{ color: "var(--ink-dim)", fontSize: 12 }}>{t.exit_date?.slice(0,10) || "—"}</td>
                  <td className="mono">{t.hold_days != null ? `${t.hold_days}d` : "—"}</td>
                  <td className="mono">${(t.credit_received || 0).toFixed(2)}</td>
                  <td className="mono" style={{ color: pnlColor(pnl), fontWeight: 600 }}>
                    {gainSign(pnl)}${pnl.toFixed(2)}
                  </td>
                  <td className="mono" style={{ color: "var(--green)" }}>{fmtDollars(t.mfe_pnl, 2)}</td>
                  <td className="mono" style={{ color: "var(--red)" }}>{fmtDollars(t.mae_pnl, 2)}</td>
                  <td className="mono" style={{ color: "var(--amber)" }}>{fmtCapture(t.pnl_capture_pct)}</td>
                  <td className="mono" style={{ color: "var(--amber)" }}>-${comm.toFixed(2)}</td>
                  <td className="mono" style={{ color: "var(--amber)" }}>~-${slip.toFixed(2)}</td>
                  <td className="mono" style={{ color: "var(--ink-dim)", fontSize: 12 }}>{t.exit_reason?.replace(/_/g," ").toUpperCase() || "—"}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
    </div>
  );
}

// ── Main Trade Desk ────────────────────────────────────────────────────────────
/**
 * Tab -> the page key that renders it.
 *
 * "mode" (Trading style) and "manual" (Manual Trade) have no page key in
 * App.tsx, so they switch without changing the URL — the address bar then
 * names the desk but not the tab. Refusing to open a tab because it has no URL
 * would be the worse trade.
 */
/** Exported so the route table can be checked against the page registry — see src/hooks/__tests__/tabRouteTable.test.tsx. */
/** The tab the page opens on when the URL names it without one. */
export const DEFAULT_TAB: Tab = "overview";

export const TAB_PAGE_KEYS = {
  overview:  "trade:overview",
  signals:   "trade:orders",
  positions: "trade:positions",
  approvals: "trade:copilot",
  execution: "trade:execlog",
  pnl:       "trade:logs",
} as const;

/** Stable identity: a fresh `{}` each render would re-run effects downstream. */
const EMPTY_TAB_KEYS: Readonly<Partial<Record<Tab, string>>> = Object.freeze({});

/**
 * `routeTabsToUrl` exists because this component is mounted in two very
 * different roles.
 *
 * As a PAGE (trade_desk_v2 off) it owns the workspace, its tabs have their own
 * registry keys, and putting the tab in the URL is the whole point.
 *
 * NESTED inside TradeDeskV2's Positions tab (TradeDeskV2.tsx) it owns only a
 * panel, and the same keys mean something else entirely: with v2 enabled
 * `trade:orders` mounts V2's OrdersWorkspace, not this component's signals tab.
 * URL-routing the nested tabs would therefore navigate the user out of the
 * page they are on — a regression, and a subtle one, because it only happens
 * with the flag in its shipping position.
 *
 * Passing an empty table rather than adding a branch keeps this on the path
 * already covered by tests: a tab with no page key switches locally and does
 * not touch the URL.
 */
export default function TradeDesk({
  initialTab = DEFAULT_TAB,
  routeTabsToUrl = true,
  embedded = false,
}: { initialTab?: Tab; routeTabsToUrl?: boolean; embedded?: boolean }) {
  const { positions, lastSignal, cycleLog, loading, runCycle, refresh, positionsError } = usePaperTrade();
  const [coverageNow, setCoverageNow] = useState(Date.now());
  useEffect(() => { const t = setInterval(() => setCoverageNow(Date.now()), 5000); return () => clearInterval(t); }, []);
  const orderBook = useResource(readCoverage, coverageNow);
  const [tab, setTab] = useTabRoute<Tab>(
    initialTab,
    routeTabsToUrl ? TAB_PAGE_KEYS : EMPTY_TAB_KEYS,
  );
  const onNav = useTerminalNav();
  const [closingId, setClosingId] = useState<string | null>(null);
  const [closeMsg, setCloseMsg] = useState<string | null>(null);
  const [closeFailed, setCloseFailed] = useState(false);
  const [closeReview, setCloseReview] = useState<{ position: any; untracked: boolean } | null>(null);
  const [expandedPositionKey, setExpandedPositionKey] = useState<string | null>(null);

  /**
   * Turn a close failure into something the operator can act on.
   *
   * The 403 is the one worth naming. /api/trade-desk/close-position requires
   * X-Api-Key, the browser only sends it when the operator key is in
   * sessionStorage, and sessionStorage dies with the tab — so the common way
   * to hit this is simply to have reopened the terminal. The hold-to-confirm
   * animation still completes normally, which makes a rejected close look
   * exactly like a dead button.
   */
  const closeFailureMessage = (e: any): string => {
    if (e?.status === 403) {
      return "operator API key missing or wrong — re-enter it on Risk Monitor " +
             "(it is session-scoped and is cleared when the tab closes)";
    }
    if (e?.status === 429) return "rate limited — wait a moment and hold again";
    return e?.message || "close failed";
  };

  const closePosition = async (id: string, symbol: string) => {
    setClosingId(id);
    setCloseMsg(null);
    setCloseFailed(false);
    try {
      const res: any = await api.closePosition(id);
      setCloseFailed(false);
      setCloseMsg(`${symbol}: ${res.status === "filled" ? "closed" : `order ${res.status}`}`);
      refresh();
    } catch (e: any) {
      setCloseFailed(true);
      setCloseMsg(`${symbol}: ${closeFailureMessage(e)}`);
    } finally {
      setClosingId(null);
    }
  };

  // Same action, but for a broker position with no matching DB Trade row
  // (e.g. a fill the app lost track of after an order-placement timeout) —
  // keyed by symbol instead of a trade id, since there is no id.
  const closeUntrackedPosition = async (symbol: string) => {
    setClosingId(symbol);
    setCloseMsg(null);
    setCloseFailed(false);
    try {
      const res: any = await api.closeUntrackedPosition(symbol);
      setCloseFailed(false);
      setCloseMsg(`${symbol}: ${res.status === "filled" ? "closed" : `order ${res.status}`}`);
      refresh();
    } catch (e: any) {
      setCloseFailed(true);
      setCloseMsg(`${symbol}: ${closeFailureMessage(e)}`);
    } finally {
      setClosingId(null);
    }
  };

  // Command Overview's queue cards link out to specific workspaces — map its
  // V2-shaped tab keys onto this page's own tab set (no V2 shell involved).
  // Options has no in-page tab here (unlike V2's own Options Desk), so that
  // one jumps to the real Spread Scanner page via the terminal nav context
  // instead of silently landing on the equity-only Desk signals table.
  const handleOverviewNavigate = (t: TradeDeskTab) => {
    if (t === "copilot") setTab("approvals");
    else if (t === "execution") setTab("execution");
    else if (t === "positions") setTab("positions");
    else if (t === "options") onNav("scan");
    else setTab("signals");
  };
  const [trades, setTrades]       = useState<any[]>([]);
  const [tradesLoading, setTradesLoading] = useState(true);

  useEffect(() => {
    const load = () => {
      setTradesLoading(true);
      (api.getTradeHistory() as any)
        .then((h: any) => setTrades(h.trades || []))
        .catch(() => setTrades([]))
        .finally(() => setTradesLoading(false));
    };
    load();
    const id = setInterval(load, 15000);
    return () => clearInterval(id);
  }, []);

  const holdDays = (entry: string | null, exit: string | null) => {
    if (!entry) return null;
    const from = new Date(entry);
    const to   = exit ? new Date(exit) : new Date();
    return Math.floor((to.getTime() - from.getTime()) / 86400000);
  };

  const tabs: { key: Tab; label: string }[] = [
    { key: "overview",  label: "Overview" },
    { key: "signals",   label: "Desk signals" },
    { key: "positions", label: "Positions" },
    { key: "approvals", label: "Approvals" },
    { key: "execution", label: "Execution Monitor" },
    { key: "pnl",       label: "P&L breakdown" },
    { key: "mode",      label: "Trading style" },
    { key: "manual",    label: "Manual Trade" },
  ];

  const [positionQuery, setPositionQuery] = useState("");
  const positionRows = positionsError ? [] : positions || [];
  const visiblePositions = positionRows.filter((p: any) => `${p.symbol || p.underlying || ""} ${p.strategy || ""}`.toLowerCase().includes(positionQuery.toLowerCase()));
  const knownPositionPnl = positionRows.reduce((sum: number, position: any) =>
    typeof position.unrealized_pnl === "number" && Number.isFinite(position.unrealized_pnl)
      ? sum + position.unrealized_pnl
      : sum, 0);
  const allPositionPnlKnown = !positionsError && positionRows.length > 0 && positionRows.every((position: any) =>
    typeof position.unrealized_pnl === "number" && Number.isFinite(position.unrealized_pnl));

  const allStopped = resultIfAllStopped(positionRows, orderBook.value);

  const confirmReviewedClose = () => {
    if (!closeReview) return;
    const position = closeReview.position;
    const symbol = position.symbol || position.underlying || "?";
    setCloseReview(null);
    if (closeReview.untracked) void closeUntrackedPosition(symbol);
    else void closePosition(position.id, symbol);
  };

  return (
    <div
      className={`trade-desk-panel${embedded ? " trade-desk-panel--embedded" : ""}`}
      style={{ display: "flex", flexDirection: "column", height: "100%", overflow: "hidden" }}
    >

      {/* On a phone the Positions workspace prioritizes the holdings list.
          Execution state remains visible in the terminal trigger and Desk
          session rail; the full selector stays available everywhere else. */}
      <AuxiliaryDeskTools embedded={embedded}>
      <ExecModeBar hideOnMobile={tab === "positions"} />

      {/* Tab bar */}
      <div className="legacy-desk-tabbar" style={{
        display: "flex", alignItems: "center", gap: 12,
        padding: "6px 16px", borderBottom: "1px solid var(--line-dim)",
        background: "var(--bg-2)",
      }}>
        <div style={{ display: "flex", gap: 4 }}>
          {tabs.map(t => (
            <Button selector key={t.key} active={tab === t.key}
              onClick={() => setTab(t.key)}>
              {t.label}
            </Button>
          ))}
        </div>
        <div style={{ flex: 1 }} />
        <Button active onClick={runCycle}>
          {loading ? "Running…" : "▶ Run signal cycle"}
        </Button>
      </div>

      </AuxiliaryDeskTools>

      <div style={{ flex: 1, overflow: "auto" }}>
        {/* OVERVIEW */}
        {tab === "overview" && <CommandOverview onNavigateTab={handleOverviewNavigate} />}

        {/* EXECUTION MONITOR */}
        {tab === "execution" && <ExecutionMonitor />}

        {/* SIGNALS */}
        {tab === "signals" && (
          <div>
            {lastSignal && (
              <div className="instrument-card" style={{
                padding: "12px 16px", borderBottom: "1px solid var(--line-dim)",
                display: "flex", gap: 24, alignItems: "center",
              }}>
                <span className="panel-title">LAST SIGNAL</span>
                <Badge text={lastSignal.strategy?.toUpperCase() || "—"} color="var(--ink-dim)" />
                <span style={{ fontFamily: "var(--mono)", fontSize: 12, color: "var(--ink-dim)" }}>
                  Score: <span style={{ color: "var(--ink)" }}>{lastSignal.signal_score?.toFixed(3) || "—"}</span>
                </span>
                <Badge text={lastSignal.approved ? "APPROVED" : "PENDING"}
                  color={lastSignal.approved ? "var(--green)" : "var(--amber)"} />
              </div>
            )}
            <table className="t-table">
              <thead><tr>
                {["Entry Date","Symbol","Qty","Strategy","Status","Entry Price","P&L","MFE","MAE","Capture","Hold Days","Exit Reason"].map(h => (
                  <HintedTh key={h} label={h} />
                ))}
              </tr></thead>
              <tbody>
                {tradesLoading ? (
                  <tr><td colSpan={12} style={{ textAlign: "center", padding: 40, color: "var(--ink-faint)", fontFamily: "var(--mono)", fontSize: 12 }}>
                    LOADING…
                  </td></tr>
                ) : trades.length === 0 ? (
                  <tr><td colSpan={12} style={{ textAlign: "center", padding: 40, color: "var(--ink-faint)", fontFamily: "var(--mono)", fontSize: 12 }}>
                    No trade history — run a cycle or wait for the next scan
                  </td></tr>
                ) : trades.map((t: any, i: number) => {
                  const pnl  = t.pnl || 0;
                  const days = holdDays(t.entry_date, t.exit_date);
                  return (
                    <tr key={i}>
                      <td className="mono" style={{ color: "var(--ink-dim)", fontSize: 12 }}>{t.entry_date?.slice(0,10) || "—"}</td>
                      <td className="mono" style={{ color: "var(--ink)" }}>{t.underlying || t.symbol || "—"}</td>
                      <td className="mono" style={{ color: t.quantity > 0 ? "var(--green)" : t.quantity < 0 ? "var(--red)" : "var(--ink-dim)", fontWeight: 600 }}>
                        {t.quantity > 0 ? `+${t.quantity}` : t.quantity < 0 ? `${t.quantity}` : "—"}
                        <span style={{ fontSize: 11, marginLeft: 3, opacity: 0.7 }}>
                          {t.quantity > 0 ? "LONG" : t.quantity < 0 ? "SHORT" : ""}
                        </span>
                      </td>
                      <td className="mono" style={{ fontSize: 12 }}>{t.strategy?.replace(/_/g," ").toUpperCase() || "—"}</td>
                      <td><Badge text={t.status?.toUpperCase() || "OPEN"}
                        color={t.status === "closed" ? "var(--green)" : "var(--cyan)"} /></td>
                      <td className="mono">${(t.credit_received || t.short_strike || 0).toFixed(2)}</td>
                      <td className="mono" style={{ color: t.status === "open" ? "var(--ink-dim)" : pnlColor(pnl), fontWeight: pnl !== 0 ? 600 : 400 }}>
                        {t.status === "open" ? "—" : pnl !== 0 ? `${pnl >= 0 ? "+" : ""}$${pnl.toFixed(2)}` : "$0.00"}
                      </td>
                      <td className="mono" style={{ color: "var(--green)" }}>{fmtDollars(t.mfe_pnl, t.status === "open" ? 0 : 2)}</td>
                      <td className="mono" style={{ color: "var(--red)" }}>{fmtDollars(t.mae_pnl, t.status === "open" ? 0 : 2)}</td>
                      <td className="mono" style={{ color: "var(--amber)" }}>{t.status === "closed" ? fmtCapture(t.pnl_capture_pct) : "—"}</td>
                      <td className="mono">{days != null ? `${days}d` : "—"}</td>
                      <td className="mono" style={{ color: "var(--ink-dim)", fontSize: 12 }}>
                        {t.exit_reason?.replace(/_/g," ").toUpperCase() || (t.status === "open" ? "OPEN" : "—")}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}

        {/* POSITIONS */}
        {tab === "positions" && (
          <div className="positions-workspace">
            <header className="design-page-heading"><div><span className="design-eyebrow">YOUR PORTFOLIO</span><h1>Positions</h1><p>Holdings and exposure · broker marks may be unavailable</p></div><button className="design-review" onClick={refresh} aria-label="Refresh positions">↻</button></header>
            <div className="design-search-row"><input aria-label="Search positions" placeholder="Search symbol or strategy" value={positionQuery} onChange={e => setPositionQuery(e.target.value)} /></div>
            <div className="positions-summary" aria-label="Open positions summary">
              <div>
                <span className="positions-summary__label">Positions</span>
                <strong>{positionsError || loading ? "—" : positionRows.length}</strong>
              </div>
              <div>
                <span className="positions-summary__label">Open P&amp;L</span>
                <strong style={{
                  color: !allPositionPnlKnown
                    ? "var(--ink-faint)"
                    : pnlColor(knownPositionPnl),
                }} title={allPositionPnlKnown ? undefined : "Total unavailable because one or more broker marks are missing"}>
                  {allPositionPnlKnown ? fmtDollars(knownPositionPnl) : "—"}
                </strong>
              </div>
              <div>
                <span className="positions-summary__label">If every stop is hit</span>
                <strong
                  style={{ color: pnlColor(allStopped) }}
                  title={allStopped === null
                    ? "Shown only when the broker's orders are confirmed and every position is fully covered by a stop"
                    : "From your entry prices, if each stop fills at its own price. A price gap could make it worse."}
                >
                  {fmtDollars(allStopped)}
                </strong>
              </div>
            </div>
            {closeMsg && (
              // Sticky, not static: this sits above the table, so a result for
              // a row further down used to render off-screen. A rejected close
              // then looked identical to a button that did nothing — the hold
              // animation completes either way.
              <div
                role={closeFailed ? "alert" : "status"}
                style={{
                  position: "sticky", top: 0, zIndex: 2,
                  padding: "8px 16px", fontFamily: "var(--mono)", fontSize: 12,
                  color: closeFailed ? "var(--red)" : "var(--green)",
                  background: "var(--bg)",
                  borderBottom: `1px solid ${closeFailed ? "var(--red)" : "var(--line-dim)"}`,
                }}
              >
                {closeMsg}
              </div>
            )}
          {/*
            t-table--cards: on a phone this eleven-column table gets about
            35px per column at 390px, which is unreadable — the reason the
            positions list could not be used on mobile at all.

            The reflow is done in CSS (index.css, the 760px block) rather than
            by rendering a different list. Every cell keeps its place in the
            DOM. Close eligibility is unchanged; the action now opens a review
            sheet, where hold-to-confirm provides the destructive-action
            friction after the operator has verified the broker position.
          */}
          <OrderCoveragePanel book={orderBook.value} loading={orderBook.loading} at={orderBook.at} now={coverageNow} />
          <div className="positions-table-scroll" role="region" aria-label="Position details table" tabIndex={0}>
          <table className="t-table t-table--cards">
            <thead><tr>
              {["Symbol","Type","Strategy","Entry","Latest","Stop / target","Unreal P&L","MFE","MAE","Hold Days","Status","Mode","Action"].map(h => (
                <HintedTh key={h} label={h} />
              ))}
            </tr></thead>
            <tbody>
              {positionsError ? <tr><td colSpan={13}><p role="status">Positions unavailable. Refresh to retry; holdings have not been confirmed.</p></td></tr> : loading && positionRows.length === 0 ? <tr><td colSpan={13}>Loading positions…</td></tr> : visiblePositions.length === 0 ? (
                <tr><td colSpan={13} style={{ textAlign: "center", padding: 40, color: "var(--ink-dim)", fontSize: 12 }}>
                  {positionQuery ? "No positions match your search" : "No open positions"}
                </td></tr>
              ) : visiblePositions.map((p: any, i: number) => {
                // unrealized_pnl requires a live broker mark (paper_trade.py
                // only sets it when the IBKR position was matched to a
                // current price) — absent whenever the broker is
                // disconnected or the position is DB-only. `|| 0` here used
                // to silently show a fabricated "+$0" instead of the real
                // "unavailable" state MFE/MAE already show correctly below.
                const pnl: number | null | undefined = p.unrealized_pnl;
                // Both halves live in utils/closeablePosition.ts, which is
                // pinned to close_position()'s allowlist by a test. This gate
                // was equity-only and had not moved when the backend gained
                // options support, so every options row rendered the "close
                // via broker" placeholder and offered no button at all — which
                // an operator reads as a button that does nothing.
                const canClose = canClosePosition(p);
                // A broker position with no matching DB Trade row (e.g. an
                // order-placement timeout that filled after the app already
                // gave up on it) — asset_type now comes from the broker's
                // own contract type for these, not a DB field, so it's
                // reliable even with no DB row to read.
                const canCloseUntracked = p.tracked === false && !p.id && p.asset_type === "equity";
                const adopted = String(p.strategy || "").toLowerCase() === "adopted_untracked";
                const symbol = p.symbol || p.underlying || "?";
                const positionKey = String(p.id || `${symbol}-${p.asset_type || "unknown"}-${i}`);
                const expanded = expandedPositionKey === positionKey;
                const exit = exitFor(p, orderBook.value);
                const entryValue = p.credit_received ?? p.entry_credit ?? p.avg_cost;
                return (
                  <tr key={positionKey} className={expanded ? "position-card--expanded" : undefined}>
                    <td data-col="symbol" className="mono" style={{ color: "var(--ink)" }}>
                      <span className="position-desktop-symbol">{symbol}</span>
                      <button
                        type="button"
                        className="position-mobile-expand"
                        aria-label={`${expanded ? "Hide" : "Show"} details for ${symbol} position ${i + 1}`}
                        aria-expanded={expanded}
                        onClick={() => setExpandedPositionKey(expanded ? null : positionKey)}
                      >
                        <span className="position-mobile-symbol">{symbol}</span>
                        <span className="position-mobile-quantity">{sizeLabel(p)}</span>
                        <span className="position-mobile-chevron" aria-hidden="true">⌄</span>
                      </button>
                      <small className="position-quantity">{sizeLabel(p)}</small>
                    </td>
                    <td data-col="type"><Badge text={p.asset_type?.toUpperCase() || "OPTIONS"} color="var(--ink-dim)" /></td>
                    <td data-col="strategy" className="mono" style={{ fontSize: 12 }}>
                      {adopted ? (
                        <span
                          className="position-tracking-warning"
                          title="Adopted from the broker; entry and excursion history may be incomplete"
                        >
                          ⚠ Adopted from broker · history may be incomplete
                        </span>
                      ) : (p.strategy?.replace(/_/g," ").toUpperCase() || "—")}
                    </td>
                    <td data-col="credit" data-label="Entry" className="mono">
                      {typeof entryValue === "number" && Number.isFinite(entryValue)
                        ? `$${fmtPrice(entryValue)}` : "—"}
                    </td>
                    <td data-col="latest" data-label="Latest" className="mono" title="Latest price; may be about 15 minutes old">
                      {typeof p.current_price === "number" && Number.isFinite(p.current_price) ? `$${fmtPrice(p.current_price)}` : "—"}
                    </td>
                    <td data-col="exit" data-label="Stop / target" className="mono">
                      <span>{fmtPrice(exit.stop)} / {fmtPrice(exit.target)}</span>
                      {exit.stopDistance !== null && (
                        <small className={`position-exit${exit.stopDistance < 0 ? " position-exit--past" : ""}`}>
                          {exit.stopDistance < 0 ? "⚠ price is past the stop" : `stop ${(exit.stopDistance * 100).toFixed(1)}% away`}
                        </small>
                      )}
                    </td>
                    <td data-col="pnl" className="mono" style={{ color: pnl == null ? "var(--ink-faint)" : pnlColor(pnl) }}>
                      {fmtDollars(pnl)}
                    </td>
                    <td
                      data-col="mfe"
                      data-label="Best"
                      aria-label={`Best unrealized P&L: ${fmtDollars(p.mfe_pnl)}`}
                      title="Maximum favorable excursion — best unrealized P&L"
                      className="mono"
                      style={{ color: "var(--green)" }}
                    >{fmtDollars(p.mfe_pnl)}</td>
                    <td
                      data-col="mae"
                      data-label="Worst"
                      aria-label={`Worst unrealized P&L: ${fmtDollars(p.mae_pnl)}`}
                      title="Maximum adverse excursion — worst unrealized P&L"
                      className="mono"
                      style={{ color: "var(--red)" }}
                    >{fmtDollars(p.mae_pnl)}</td>
                    <td data-col="hold" data-label="Held" className="mono">{p.hold_days != null ? `${p.hold_days}d` : "—"}</td>
                    <td data-col="status">
                      <Badge text="OPEN" color="var(--ink-dim)" />
                      {p.asset_type === "equity" && (
                        <small className={`position-stop position-stop--${stopState(orderBook.value, symbol)}`}>
                          {stopState(orderBook.value, symbol) === "protected" ? "✓ " : "⚠ "}{STOP_LABEL[stopState(orderBook.value, symbol)]}
                        </small>
                      )}
                    </td>
                    <td data-col="mode"><span className={`mode-badge ${p.trading_mode || "balanced"}`}>{p.trading_mode || "balanced"}</span></td>
                    <td data-col="action" style={{ minWidth: 90 }}>
                      {canClose ? (
                        <Button
                          danger
                          disabled={closingId === p.id}
                          aria-label={`Review close ${symbol}`}
                          onClick={() => setCloseReview({ position: p, untracked: false })}
                        >
                          Close…
                        </Button>
                      ) : canCloseUntracked ? (
                        <Button
                          danger
                          disabled={closingId === symbol}
                          aria-label={`Review close ${symbol}`}
                          onClick={() => setCloseReview({ position: p, untracked: true })}
                        >
                          Close…
                        </Button>
                      ) : (
                        <span style={{ fontFamily: "var(--mono)", fontSize: 11, color: "var(--ink-faint)" }}>
                          {isDbOnly(p)
                            ? "not at broker"
                            : isCloseableType(p) ? "no trade id" : "close via broker"}
                        </span>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          </div>

          <BottomSheet
            open={closeReview != null}
            onClose={() => setCloseReview(null)}
            title={closeReview ? `Review close · ${closeReview.position.symbol || closeReview.position.underlying || "Position"}` : "Review close"}
            subtitle="A close order changes the live broker account"
            labelledBy="position-close-review-title"
          >
            {closeReview && (() => {
              const p = closeReview.position;
              const symbol = p.symbol || p.underlying || "?";
              const adopted = String(p.strategy || "").toLowerCase() === "adopted_untracked";
              const entryValue = p.credit_received ?? p.entry_credit ?? p.avg_cost;
              return (
                <div className="position-close-review">
                  {(adopted || closeReview.untracked) && (
                    <div className="position-close-review__warning" role="note">
                      This position was discovered at the broker. Its entry and excursion history may be incomplete.
                    </div>
                  )}
                  <dl className="position-close-review__facts">
                    <div><dt>Symbol</dt><dd className="ticker-symbol">{symbol}</dd></div>
                    <div><dt>Asset</dt><dd>{p.asset_type?.toUpperCase() || "OPTIONS"}</dd></div>
                    <div><dt>Quantity</dt><dd>{p.quantity ?? "Entire open position"}</dd></div>
                    <div><dt>Order</dt><dd>Market close request</dd></div>
                    <div><dt>Scope</dt><dd>Entire open position</dd></div>
                    <div><dt>Entry / avg cost</dt><dd>{typeof entryValue === "number" && Number.isFinite(entryValue) ? `$${fmtPrice(entryValue)}` : "—"}</dd></div>
                    <div><dt>Open P&amp;L</dt><dd>{fmtDollars(p.unrealized_pnl)}</dd></div>
                    <div><dt>Best / worst</dt><dd>{fmtDollars(p.mfe_pnl)} / {fmtDollars(p.mae_pnl)}</dd></div>
                  </dl>
                  <p className="position-close-review__notice">
                    Review the broker and quantity above. A market order can fill away from the displayed mark.
                  </p>
                  <div className="position-close-review__actions">
                    <Button onClick={() => setCloseReview(null)}>Cancel</Button>
                    <HoldToConfirmButton
                      label="Hold to submit market close"
                      confirmingLabel="Submitting"
                      holdMs={1500}
                      disabled={closingId === (closeReview.untracked ? symbol : p.id)}
                      onConfirm={confirmReviewedClose}
                    />
                  </div>
                </div>
              );
            })()}
          </BottomSheet>
          </div>
        )}

        {/* APPROVALS */}
        {tab === "approvals" && <ApprovalsQueue />}

        {/* P&L BREAKDOWN */}
        {tab === "pnl" && <PnLBreakdown />}

        {/* TRADING STYLE */}
        {tab === "mode" && (
          <div style={{ padding: 20, maxWidth: 720 }}>
            <div className="panel-title" style={{ marginBottom: 16 }}>Market Regime & Trading Style</div>
            <div className="instrument-card" style={{
              fontFamily: "var(--mono)", fontSize: 11, color: "var(--ink-dim)",
              padding: "8px 12px", marginBottom: 20,
              lineHeight: 1.7,
            }}>
              Trading style controls position sizing, strategy selection, and risk budget.<br />
              Execution Mode (bar above) controls whether trades need your approval.<br />
              In AUTOPILOT, both must be set — the system will trade within your guardrail limits.
            </div>
            <TradingModeSelector />
          </div>
        )}

        {/* MANUAL TRADE */}
        {tab === "manual" && <ManualTradePanel />}
      </div>
    </div>
  );
}
