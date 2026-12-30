/**
 * Who you are signed in as, and what your plan includes.
 *
 * Reads /api/auth/me rather than the cached session in the status bar, so a
 * tier changed on the server shows up on reload instead of persisting until
 * the cookie expires. That matters here specifically: tier changes are made by
 * hand (there is no billing), so the gap between "the operator upgraded you"
 * and "the UI admits it" would otherwise be a support question.
 */
import React, { useEffect, useState } from "react";
import { api, ApiError, type AccountUser } from "../../api/client";
import { PLANS, type PlanStatus } from "../Landing";

const MONO = "var(--mono)";

const STATUS: Record<PlanStatus, string> = { now: "Available", building: "In development", approval: "Planned, needs approval" };

/**
 * The pricing page's own rows, not a copy: a copy here once told people the wrong limits. Pro includes Free, so it lists both. A backend
 * test checks the rows against what the API opens.
 */
function planRows(tier: string) {
  const at = PLANS.findIndex(p => p.name.toLowerCase() === tier);
  return PLANS.slice(0, at + 1).flatMap(p => p.features);
}

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div style={{
      display: "flex", justifyContent: "space-between", gap: 16,
      padding: "9px 0", borderBottom: "1px solid var(--line-dim)",
    }}>
      <span style={{ fontFamily: MONO, fontSize: 12, color: "var(--ink-dim)",
                     textTransform: "uppercase", letterSpacing: "0.06em" }}>{label}</span>
      <span style={{ fontFamily: MONO, fontSize: 12 }}>{children}</span>
    </div>
  );
}

export default function AccountProfile() {
  const [user, setUser] = useState<AccountUser | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let live = true;
    api.getMe()
      .then(d => { if (live) setUser(d.user); })
      .catch(e => { if (live) setError(e instanceof ApiError ? e.message : "Could not load your account."); })
      .finally(() => { if (live) setLoading(false); });
    return () => { live = false; };
  }, []);

  const tier = (user?.tier || "").toLowerCase();
  const rows = planRows(tier);

  return (
    <div style={{ padding: 16, height: "100%", overflowY: "auto" }}>
      <div className="panel-title" style={{ marginBottom: 10 }}>Profile</div>

      {loading && <div style={{ fontFamily: MONO, fontSize: 12, color: "var(--ink-faint)" }}>loading…</div>}
      {error && <div role="alert" style={{ fontFamily: MONO, fontSize: 12, color: "var(--red)" }}>{error}</div>}

      {user && (
        <>
          <div className="instrument-card" style={{ maxWidth: 520, padding: "12px 16px" }}>
            <Row label="Email">{user.email}</Row>
            <Row label="Plan">
              <span style={{ color: tier === "free" ? "var(--ink-dim)" : "var(--brand)",
                             textTransform: "uppercase", letterSpacing: "0.06em" }}>
                {user.tier || "unknown"}
              </span>
            </Row>
          </div>

          {rows.length > 0 && (
            <div style={{ maxWidth: 520, marginTop: 16 }}>
              <div className="panel-title" style={{ marginBottom: 8 }}>Your plan includes</div>
              <div className="instrument-card" style={{ padding: "2px 16px" }}>
                {rows.map(row => (
                  <Row key={row.feature} label={row.label}>{STATUS[row.status]}</Row>
                ))}
              </div>
              <div style={{ marginTop: 10, fontFamily: MONO, fontSize: 11,
                            color: "var(--ink-faint)", lineHeight: 1.6 }}>
                Plan changes are made by hand — there is no billing in the app.
                Ask the operator to move you between plans.
              </div>
            </div>
          )}
        </>
      )}
    </div>
  );
}
