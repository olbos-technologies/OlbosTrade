/** Unavailable stream indicator. Never represents IBKR Gateway session state. */
import { useIbkrLiveControl } from "../hooks/useIbkrLiveControl";

interface IBKRLiveControlProps {
  compact?: boolean;
}

const SESSION_WARNING = "This control does not disconnect the IBKR Gateway or authorize another login.";

export default function IBKRLiveControl({ compact = false }: IBKRLiveControlProps) {
  const { status } = useIbkrLiveControl();
  const label = status === "checking"
    ? "Checking stream status"
    : status === "unavailable" ? "Live stream unavailable" : "Stream status unverified";

  const indicator = (
    <button
      type="button"
      disabled
      title={SESSION_WARNING}
      style={{
        padding: "4px 8px",
        fontSize: 11,
        fontFamily: "var(--mono)",
        border: "1px solid var(--ink-faint)",
        background: "var(--bg-2)",
        color: "var(--ink-dim)",
        borderRadius: 3,
        cursor: "not-allowed",
      }}
    >
      {label}
    </button>
  );

  if (compact) return indicator;

  return (
    <div className="instrument-card" style={{ padding: 12, marginBottom: 12 }}>
      <h3 style={{ fontSize: 12, fontWeight: 600 }}>IBKR market data stream</h3>
      {indicator}
      <p style={{ fontSize: 10, color: "var(--ink-dim)", lineHeight: 1.4 }}>
        {SESSION_WARNING}
      </p>
    </div>
  );
}
