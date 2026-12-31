/**
 * Reading GET /api/risk/portfolio-state.
 *
 * Its daily_loss_pct is the SIZE of the loss: 0.012 on a day down 1.2%, and 0 on a gain. /api/guardrails/status uses the same field
 * name for a signed ratio (-0.012 for that day). Reading this route as signed showed every loss as 0% used and the budget as full.
 */
type State = {
  account_value?: unknown; account_value_live?: unknown; broker_error?: unknown;
  daily_loss_pct?: unknown;
} | null | undefined;

const finite = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v);

/** Share of capital lost today, never negative; null when not reported. */
export function dailyLossUsed(state: State): number | null {
  const size = state?.daily_loss_pct;
  return finite(size) ? Math.abs(size) : null;
}

/**
 * The account figure to show, or null when the broker could not be read. The server then sends the configured starting capital in
 * its place, with account_value_live null. `capped` means a trading limit applies, so the desk's figure is not the whole account.
 */
export function accountFigure(state: State): { desk: number; live: number | null; capped: boolean } | null {
  if (!state || state.broker_error || state.account_value_live === null || !finite(state.account_value)) return null;
  const desk = state.account_value;
  const live = finite(state.account_value_live) ? state.account_value_live : null;
  return { desk, live, capped: live !== null && Math.abs(live - desk) >= 0.5 };
}

export const wholeDollars = (n: number) =>
  `${n < 0 ? "−" : ""}$${Math.abs(n).toLocaleString("en-US", { maximumFractionDigits: 0 })}`;
