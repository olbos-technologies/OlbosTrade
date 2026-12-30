/**
 * OlbosTrade beside the same money held in SPY. The server decides the verdict (services/spy_scorecard.py); this only shows it.
 * A failed read says so and shows no number: an empty chart would look like a flat result.
 */
import React, { useEffect, useState } from "react";
import { CartesianGrid, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { api } from "../api/client";
import { getBrand } from "../brand/brands";
import { Panel, StatTile } from "./ui";

interface Side { profit: number; return_pct: number; worst_fall_pct: number }
export interface Scorecard {
  status: "not_started" | "cash_flows_unknown" | "out_of_date" | "unreliable" | "too_early" | "not_proven" | "ahead" | "behind";
  base: number; sessions: number; closed_trades: number;
  first_day?: string; last_day?: string; sessions_missing?: number; sessions_behind?: number;
  frozen_days?: string[]; jump_days?: string[]; min_sessions?: number; min_closed_trades?: number;
  desk?: Side; spy?: Side; lead?: number; interest_up_to?: number;
  curve?: { day: string; desk: number; spy: number }[];
}

const DESK = "var(--accent)";
const SPY = "var(--ink-dim)";
const money = (n: number) => `${n < 0 ? "-" : n > 0 ? "+" : ""}$${Math.abs(n).toLocaleString("en-US", { maximumFractionDigits: 0 })}`;
const percent = (n: number) => `${n < 0 ? "" : "+"}${n.toFixed(2)}%`;
const day = (iso: string) => new Date(`${iso}T12:00:00Z`).toLocaleDateString("en-US", { month: "short", day: "numeric", timeZone: "UTC" });

const STATUSES = ["not_started", "cash_flows_unknown", "out_of_date", "unreliable", "too_early", "not_proven", "ahead", "behind"];

export function verdict(c: Scorecard): { title: string; why: string } {
  switch (c.status) {
    case "not_started": return { title: "Not started", why: "At least two measured trading days are needed." };
    case "unreliable": return { title: "No verdict", why: `The account value jumped on ${c.jump_days?.map(day).join(", ")}. An account reset looks like this.` };
    case "cash_flows_unknown": return { title: "No verdict", why: "This is a live account, and deposits and withdrawals are not recorded." };
    case "out_of_date": return { title: "No verdict", why: `The account history stopped ${c.sessions_behind} trading days ago.` };
    case "too_early": return { title: "Too early to tell", why: `So far ${c.sessions} trading days (${c.min_sessions} needed) and ${c.closed_trades} closed trades (${c.min_closed_trades} needed).` };
    case "not_proven": return { title: "Not proven", why: "The difference could be ordinary luck, or interest on unused money." };
    case "ahead": return { title: "Ahead of SPY", why: "The difference is larger than ordinary luck explains so far. It does not promise future results." };
    case "behind": return { title: "Behind SPY", why: "The difference is larger than ordinary luck explains so far." };
  }
}

const note: React.CSSProperties = { fontSize: 12, lineHeight: 1.5, color: "var(--ink-dim)", margin: "4px 0 0" };
const tick = { fill: "var(--ink-dim)", fontSize: 11 };
const swatch = (color: string, dashed = false) => (
  <span aria-hidden style={{ display: "inline-block", width: 16, borderTop: `2px ${dashed ? "dashed" : "solid"} ${color}`, verticalAlign: "middle", marginRight: 6 }} />
);

export default function SpyScorecard() {
  const [card, setCard] = useState<Scorecard | null>(null);
  const [error, setError] = useState<"" | "denied" | "failed">("");
  const name = getBrand().name;

  useEffect(() => {
    let live = true;
    api.getSpyScorecard()
      .then((c) => { if (live) { if (STATUSES.includes(c?.status)) setCard(c); else setError("failed"); } })   // an unknown answer is not a result
      .catch((e: any) => { if (live) setError(e?.status === 403 ? "denied" : "failed"); });
    return () => { live = false; };
  }, []);

  if (error === "denied") return null;                         // another user's page: this is the operator's account
  const title = `${name} against SPY`;
  if (error) return <Panel title={title}><p role="alert" style={note}>Unavailable: the account history or the SPY prices could not be read. No result is shown.</p></Panel>;
  if (!card) return <Panel title={title}><p style={note}>Loading…</p></Panel>;

  const v = verdict(card);
  const gaps = [
    card.sessions_missing ? `${card.sessions_missing} trading day(s) were not measured` : "",
    card.frozen_days?.length ? `on ${card.frozen_days.length} of them the broker's figure did not update` : "",
    card.sessions_behind ? `the last ${card.sessions_behind} trading day(s) are not recorded yet` : "",
  ].filter(Boolean).join("; ");

  return (
    <Panel title={title}>
      <div role="status" style={{ marginBottom: 12 }}>
        <div style={{ fontSize: 18, fontWeight: 600, color: v.title === "No verdict" ? "var(--amber)" : "var(--ink)" }}>{v.title}</div>
        <p style={note}>{v.why}</p>
      </div>
      {card.desk && card.spy && card.curve && (
        <>
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(150px, 1fr))", gap: 8 }}>
            <StatTile label={name} hint={<>{swatch(DESK)}{name}</>} value={money(card.desk.profit)} sub={`${percent(card.desk.return_pct)} · worst fall ${card.desk.worst_fall_pct.toFixed(2)}%`} />
            <StatTile label="SPY held" hint={<>{swatch(SPY, true)}SPY held</>} value={money(card.spy.profit)} sub={`${percent(card.spy.return_pct)} · worst fall ${card.spy.worst_fall_pct.toFixed(2)}%`} />
            <StatTile label="Difference" value={money(card.lead ?? 0)} sub={(card.lead ?? 0) < 0 ? "behind SPY" : "ahead of SPY"} />
          </div>
          <div style={{ height: 220, marginTop: 12 }} role="img" aria-label={`Profit since ${day(card.first_day!)}: ${name} ${money(card.desk.profit)}, SPY ${money(card.spy.profit)}`}>
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={card.curve} margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
                <CartesianGrid stroke="var(--line-dim)" vertical={false} />
                <ReferenceLine y={0} stroke="var(--ink-faint)" />
                <XAxis dataKey="day" tickFormatter={day} tick={tick} tickLine={false} axisLine={false} minTickGap={48} />
                <YAxis tickFormatter={money} tick={tick} tickLine={false} axisLine={false} width={64} />
                <Tooltip labelFormatter={(d) => day(String(d))} formatter={(value: any, key: any) => [money(Number(value)), key]}
                  contentStyle={{ background: "var(--bg-3)", border: "1px solid var(--line-dim)", fontSize: 12 }} itemStyle={{ color: "var(--ink)" }} labelStyle={{ color: "var(--ink-dim)" }} />
                <Line name="SPY held" dataKey="spy" stroke={SPY} strokeWidth={2} strokeDasharray="5 4" dot={false} isAnimationActive={false} />
                <Line name={name} dataKey="desk" stroke={DESK} strokeWidth={2} dot={false} isAnimationActive={false} />
              </LineChart>
            </ResponsiveContainer>
          </div>
          <p style={{ ...note, marginTop: 10 }}>
            {day(card.first_day!)} to {day(card.last_day!)}. Both sides start with ${card.base.toLocaleString("en-US")}. {name} is the change in the measured
            account value, so open positions and costs are included. SPY includes dividends.
            {card.interest_up_to ? ` Up to $${Math.round(card.interest_up_to).toLocaleString("en-US")} of the ${name} result could be interest on money it does not use.` : ""}
            {gaps && ` Gaps: ${gaps}.`}
          </p>
          <details style={{ marginTop: 6 }}>
            <summary style={{ ...note, cursor: "pointer" }}>Daily figures</summary>
            <div style={{ maxHeight: 220, overflowY: "auto" }}>
              <table className="t-table">
                <thead><tr><th>Day</th><th>{name}</th><th>SPY held</th></tr></thead>
                <tbody>{[...card.curve].reverse().map((p) => (
                  <tr key={p.day}><td>{p.day}</td><td className="tnum">{money(p.desk)}</td><td className="tnum">{money(p.spy)}</td></tr>
                ))}</tbody>
              </table>
            </div>
          </details>
        </>
      )}
    </Panel>
  );
}
