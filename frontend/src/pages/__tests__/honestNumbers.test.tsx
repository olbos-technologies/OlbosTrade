/** A number the server could not read, or never had, must not look like a real one. */
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

import RiskMonitor from "../RiskMonitor";
import Guardrails from "../Guardrails";
import TradeDesk from "../TradeDesk";
import PortfolioGreeks from "../../components/PortfolioGreeks";
import { riskWarnings } from "../../components/CommandAttention";
import { api } from "../../api/client";
import { useRisk } from "../../hooks/useRisk";
import { accountFigure, dailyLossUsed } from "../../utils/accountState";

vi.mock("../../hooks/useRisk", () => ({ useRisk: vi.fn() }));
vi.mock("../../components/RotationReviewPanel", () => ({ default: () => null }));
vi.mock("../../api/client", () => ({
  getOperatorApiKey: () => "", setOperatorApiKey: vi.fn(),
  api: new Proxy({} as Record<string, unknown>, {
    get(target, key: string) { return (target[key] ??= vi.fn().mockResolvedValue({})); },
  }),
}));

const risk = (state: object | null, guardrailStatus: object | null = {}) => vi.mocked(useRisk).mockReturnValue({
  riskState: state && { state }, portfolioState: state && { state }, guardrailStatus, portfolioStateError: false,
  reconciliation: null, refresh: vi.fn(),
} as unknown as ReturnType<typeof useRisk>);
const greeks = (body: object) => vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true, json: async () => body }));

beforeEach(() => { vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: false, json: async () => ({}) })); });
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe("the account figure", () => {
  const page = async () => { await act(async () => { render(<RiskMonitor />); }); };

  it("is unavailable when the server sent its stand-in, even with no error text", async () => {
    // A broker timeout has an empty message, so broker_error is absent and only the null live value says so.
    for (const state of [
      { account_value: 25000, account_value_live: null },
      { account_value: 25000, account_value_live: null, broker_error: "not connected" },
      { account_value: 25000, broker_error: "not connected" },
    ]) {
      risk(state);
      await page();
      expect(screen.getByText("UNAVAILABLE")).toBeInTheDocument();
      expect(screen.queryByText(/25/)).toBeNull();
      cleanup();
    }
  });

  it("is the whole account in full dollars when no limit applies", async () => {
    risk({ account_value: 124532.88, account_value_live: 124532.88 });
    await page();
    expect(screen.getByText("Portfolio Value")).toBeInTheDocument();
    expect(screen.getByText("$124,533")).toBeInTheDocument();
  });

  it("says when a trading limit applies, and shows the account beside it", async () => {
    risk({ account_value: 25000, account_value_live: 124532.88 });
    await page();
    expect(screen.queryByText("Portfolio Value")).toBeNull();
    expect(screen.getByText("Trading capital (limited)")).toBeInTheDocument();
    expect(screen.getByText("IBKR account: $124,533")).toBeInTheDocument();
  });

  it("does not guess from a missing state", () => {
    expect([accountFigure(null), accountFigure({}), accountFigure({ account_value: "25000" })]).toEqual([null, null, null]);
  });
});

describe("today's loss", () => {
  it("is the size the server reports, never zero because of its sign", () => {
    expect([dailyLossUsed({ daily_loss_pct: 0.012 }), dailyLossUsed({ daily_loss_pct: 0 }), dailyLossUsed({}), dailyLossUsed(null)])
      .toEqual([0.012, 0, null, null]);
  });

  it("raises the limit warning from portfolio state when the guardrail read failed", () => {
    expect(riskWarnings(null, { daily_loss_pct: 0.03, max_daily_loss_pct: 0.02 })).toEqual(["Daily loss limit exceeded: 3.0% / 2.0%."]);
    expect(riskWarnings(null, { daily_loss_pct: 0.01, max_daily_loss_pct: 0.02 })).toEqual([]);
  });
});

describe("Guardrail rules", () => {
  const row = (label: string) => screen.getAllByText(label)[0].parentElement!.parentElement!.textContent!;

  it("a gain larger than the loss limit is not a breach; a loss is", async () => {
    risk({}, { daily_loss_pct: 0.06, max_daily_loss_pct: 0.02, weekly_loss_pct: -0.06, max_weekly_loss_pct: 0.05 });
    await act(async () => { render(<Guardrails />); });
    expect(row("Max Daily Loss")).toContain("OK");
    expect(row("Max Weekly Loss")).toContain("Breach");
  });

  it("invents no limits and passes nothing when the status could not be read", async () => {
    risk(null, null);
    await act(async () => { render(<Guardrails />); });
    for (const label of ["Max Daily Loss", "Max Drawdown", "Max Trades Per Day", "Capital Threshold"]) {
      expect(row(label)).toContain("—");
      expect(row(label)).not.toContain("OK");
    }
  });
});

describe("Portfolio Greeks", () => {
  it("are unavailable when the server had nothing to total", async () => {
    greeks({ net_delta: 0, net_vega: 0, net_theta: 0 });
    render(<PortfolioGreeks />);
    expect(await screen.findByText("Portfolio Greeks unavailable")).toBeInTheDocument();
  });

  it("say so when options are held but no option Greeks came", async () => {
    const book = { net_delta: 12, net_vega: 0, net_theta: 0, equity_position_count: 1, options_position_count: 2, total_position_count: 3 };
    greeks(book);
    render(<PortfolioGreeks />);
    expect(await screen.findByRole("note")).toHaveTextContent("No option Greeks were received");
    cleanup();
    greeks({ ...book, options_position_count: 0, total_position_count: 1 });
    render(<PortfolioGreeks />);
    await screen.findByText("PORTFOLIO GREEKS");
    expect(screen.queryByRole("note")).toBeNull();
  });
});

describe("the P&L tab", () => {
  const trade = (over: object) => ({ status: "closed", underlying: "MU", entry_date: "2026-12-01", exit_date: "2026-12-02", credit_received: 700, quantity: 1, ...over });
  const open = async (history: unknown) => {
    risk({});
    vi.mocked(api.getTradeHistory).mockImplementation(() => history as never);
    await act(async () => { render(<MemoryRouter><TradeDesk initialTab="pnl" /></MemoryRouter>); });
  };

  it("leaves an unknown P&L out of the total and invents no costs", async () => {
    await open(Promise.resolve({ trades: [trade({ pnl: 50 }), trade({ pnl: -20 }), trade({ pnl: null, underlying: "NOPRICE" })], total: 3 }));
    await waitFor(() => expect(screen.getByText("NOPRICE")).toBeInTheDocument());
    expect(screen.getByText("NOPRICE").closest("tr")!.textContent).not.toContain("$0.00");
    expect(screen.getByText("+$30.00")).toBeInTheDocument();
    expect(screen.getByText("1 / 1")).toBeInTheDocument();
    expect(document.body.textContent).toContain("1 closed trade has no known P&L and is left out of the total.");
    expect(document.body.textContent).not.toMatch(/10,?500|1\.30|Gross P&L|Slip Est/);
  });

  it("says the history is unavailable when it is, not that there are no trades", async () => {
    await open(Promise.reject(new Error("offline")));
    expect(await screen.findByText("Trade history unavailable")).toBeInTheDocument();
    expect(screen.queryByText(/No closed trades yet/)).toBeNull();
  });
});
