/**
 * Add or change a trade in the journal by hand.
 *
 * A record only: nothing here reaches a broker, and the server keeps these apart from the desk's own trades (backend
 * app/models/manual_trade.py). The server checks everything again; the messages here just save a round trip.
 */
import React, { useState } from "react";
import { api } from "../api/client";
import { gainSign, pnlColor } from "../utils/pnlTone";
import { Button } from "./ui";
import "./JournalTradeForm.css";

export interface ManualTrade {
  symbol: string; kind: "stock" | "option"; contract: string | null; side: "long" | "short";
  quantity: string; entry_price: string; exit_price: string | null; fees: string;
  opened_on: string; closed_on: string | null;
}

/** Local calendar day. toISOString() would give tomorrow's date to somebody in the US in the evening. */
export function today(now = new Date()): string {
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
}

const NUMBER = /^\d+(\.\d{1,6})?$/;
const clean = (v: string) => v.replace(/[,$\s]/g, "");

type Fields = Record<"symbol" | "kind" | "contract" | "side" | "quantity" | "entry" | "exit" | "fees" | "opened" | "closed" | "notes", string>;

/** What is wrong with it, in words, or null. */
export function problemWith(f: Fields, day = today()): string | null {
  if (!/^[A-Za-z0-9.^=:-]{1,20}$/.test(f.symbol.trim())) return "Enter a symbol, such as MSFT.";
  if (!NUMBER.test(clean(f.quantity)) || Number(clean(f.quantity)) <= 0) return "Enter how many, above zero.";
  if (!NUMBER.test(clean(f.entry)) || Number(clean(f.entry)) <= 0) return "Enter the price you got in at, above zero.";
  if (!f.opened || f.opened > day) return "Enter the day you got in. It cannot be in the future.";
  if (Boolean(f.closed) !== Boolean(f.exit.trim())) return "A closed trade needs both an exit price and a closing date. Leave both empty while it is open.";
  if (f.exit.trim() && !NUMBER.test(clean(f.exit))) return "Enter the exit price as a number. Use 0 for an option that expired worthless.";
  if (f.closed && f.closed < f.opened) return "The closing date is before the opening date.";
  if (f.closed && f.closed > day) return "The closing date cannot be in the future.";
  if (f.fees.trim() && !/^\d+(\.\d{1,4})?$/.test(clean(f.fees))) return "Enter fees as a number, or leave them empty.";
  return null;
}

/** A random UUID. crypto.randomUUID is missing on a page served without HTTPS. */
function newKey(): string {
  const b = crypto.getRandomValues(new Uint8Array(16));
  b[6] = (b[6] & 0x0f) | 0x40;
  b[8] = (b[8] & 0x3f) | 0x80;
  return Array.from(b, (n, i) => ([4, 6, 8, 10].includes(i) ? "-" : "") + n.toString(16).padStart(2, "0")).join("");
}

/** Profit or loss after fees, or null while it is open or incomplete. */
export function resultOf(f: Fields): number | null {
  const [entry, exit, qty, fees] = [f.entry, f.exit, f.quantity, f.fees.trim() || "0"].map((v) => (NUMBER.test(clean(v)) ? Number(clean(v)) : NaN));
  const result = (exit - entry) * (f.side === "long" ? 1 : -1) * qty * (f.kind === "option" ? 100 : 1) - fees;
  return Number.isFinite(result) ? result : null;
}

const start = (t?: ManualTrade | null): Fields => ({
  symbol: t?.symbol ?? "", kind: t?.kind ?? "stock", contract: t?.contract ?? "", side: t?.side ?? "long", quantity: t?.quantity ?? "",
  entry: t?.entry_price ?? "", exit: t?.exit_price ?? "", fees: t && Number(t.fees) !== 0 ? t.fees : "", opened: t?.opened_on ?? today(), closed: t?.closed_on ?? "", notes: "",
});

export default function JournalTradeForm({ entryId, trade, onClose, onSaved }: {
  /** Set to change a trade; absent to add one. */
  entryId?: string; trade?: ManualTrade | null; onClose: () => void; onSaved: () => void;
}) {
  const [f, setF] = useState<Fields>(() => start(trade));
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  // One per form: pressing Save again after a lost answer writes the same trade, not a second one.
  const [key] = useState(newKey);
  const set = (key: keyof Fields) => (ev: React.ChangeEvent<HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement>) => {
    setF({ ...f, [key]: ev.target.value });
    setError(null);
  };
  const result = resultOf(f);

  const save = async (ev: React.FormEvent) => {
    ev.preventDefault();
    const wrong = problemWith(f);
    setError(wrong);
    if (wrong || saving) return;
    const body = {
      symbol: f.symbol.trim().toUpperCase(), kind: f.kind, contract: f.kind === "option" ? f.contract.trim() || null : null, side: f.side,
      quantity: clean(f.quantity), entry_price: clean(f.entry), exit_price: f.exit.trim() ? clean(f.exit) : null, fees: clean(f.fees) || "0",
      opened_on: f.opened, closed_on: f.closed || null,
    };
    setSaving(true);
    try {
      if (entryId) await api.changeJournalTrade(entryId, body);
      else await api.addJournalTrade({ ...body, notes: f.notes, key });
    } catch (e) {
      setSaving(false);
      setError((e as { status?: number }).status === 409 ? "This was not saved. Your journal is full." : "We could not confirm that this was saved. Save it again; it will not be added twice.");
      return;
    }
    onSaved();
  };

  const field = (key: keyof Fields, label: string, props: React.InputHTMLAttributes<HTMLInputElement> = {}) => (
    <label className="jt-field">{label}<input value={f[key]} onChange={set(key)} {...props} /></label>
  );

  return (
    <div className="jt-backdrop" role="dialog" aria-modal="true" aria-label={entryId ? "Change trade" : "Add a trade"}
      onKeyDown={(ev) => { if (ev.key === "Escape") onClose(); }}>
      <form className="instrument-card jt-form" onSubmit={save} noValidate>
        <h2>{entryId ? "Change trade" : "Add a trade"}</h2>
        <p>For your own records. Nothing is sent to a broker.</p>
        <div className="jt-grid">
          {field("symbol", "Symbol", { autoFocus: true, maxLength: 20, autoCapitalize: "characters", spellCheck: false, placeholder: "MSFT" })}
          <label className="jt-field">Type<select value={f.kind} onChange={set("kind")}><option value="stock">Stock or ETF</option><option value="option">Option</option></select></label>
          <label className="jt-field">Direction<select value={f.side} onChange={set("side")}><option value="long">Long (buy)</option><option value="short">Short (sell)</option></select></label>
          {field("quantity", f.kind === "option" ? "Contracts" : "Shares", { inputMode: "decimal" })}
          {f.kind === "option" && <div className="jt-wide">{field("contract", "Which option (optional)", { maxLength: 60, placeholder: "Jan 410 call" })}</div>}
          {field("entry", f.kind === "option" ? "Entry price per share" : "Entry price", { inputMode: "decimal" })}
          {field("opened", "Opened on", { type: "date", max: today() })}
          {field("exit", "Exit price (empty if open)", { inputMode: "decimal" })}
          {field("closed", "Closed on (empty if open)", { type: "date", max: today() })}
          {field("fees", "Total fees (optional)", { inputMode: "decimal" })}
          <div className="jt-field" aria-live="polite">Result after fees
            <strong className="tnum" style={{ color: result === null ? "var(--ink-dim)" : pnlColor(result) }}>
              {result === null ? "Open" : `${result < 0 ? "-" : gainSign(result, 2)}$${Math.abs(result).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`}
            </strong>
          </div>
          {!entryId && <label className="jt-field jt-wide">Notes (optional)<textarea rows={3} maxLength={5000} value={f.notes} onChange={set("notes")} placeholder="Why did you take it?" /></label>}
        </div>
        {error && <p role="alert" className="jt-error">{error}</p>}
        <div className="jt-actions">
          <Button type="button" onClick={onClose}>Cancel</Button>
          <Button type="submit" active disabled={saving}>{saving ? "Saving..." : "Save trade"}</Button>
        </div>
      </form>
    </div>
  );
}
