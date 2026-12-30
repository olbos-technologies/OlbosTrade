/**
 * Landing — the public page. Distinct layout from the terminal shell, same design
 * tokens (index.css). It fetches nothing and calls no authenticated endpoint.
 *
 * It says what a customer can use today and labels everything else. Trading and
 * signals run only for the operator and are closed to customers, so the page does
 * not describe them as something a visitor gets.
 */
import LanguageToggle from "../components/LanguageToggle";
import { getBrand } from "../brand/brands";
import { landingCopyFor } from "../brand/landingCopy";
import React, { useState } from "react";
import { Link } from "react-router-dom";
import "../landing.css";
import BrandWordmark from "../components/BrandWordmark";

function NavLink({ href, children }: { href: string; children: React.ReactNode }) {
  return <a href={href}>{children}</a>;
}

function PipelineStage({ n, title, detail }: { n: string; title: string; detail: string }) {
  return (
    <div className="pipeline-stage">
      <div className="pipeline-stage-num">{n}</div>
      <div className="pipeline-stage-title">{title}</div>
      <div className="pipeline-stage-detail">{detail}</div>
    </div>
  );
}

function Cell({ title, body }: { title: string; body: string }) {
  return (
    <div className="landing-cell">
      <div className="landing-cell-title">{title}</div>
      <div className="landing-cell-body">{body}</div>
    </div>
  );
}

function Metric({ label, value, placeholder = true }: { label: string; value: string; placeholder?: boolean }) {
  return (
    <div className="landing-cell">
      <div className="landing-metric-value">{value}</div>
      <div className="landing-metric-label">{label}</div>
      {placeholder && <div className="landing-placeholder-tag">Awaiting verified history</div>}
    </div>
  );
}

/** "now": customers can use it. "building": not ready. "approval": closed until the legal and broker approvals it needs. */
export type PlanStatus = "now" | "building" | "approval";

export type Plan = {
  name: string;
  price: string;
  priceNote?: string;
  tagline: string;
  features: { label: string; feature: string; status: PlanStatus }[];
  featured?: boolean;
};

export const PLAN_GROUPS: { status: PlanStatus; title: string }[] = [
  { status: "now", title: "Available now" },
  { status: "building", title: "In development" },
  { status: "approval", title: "Planned, needs legal and broker approval" },
];

// `feature` and `status` are checked against backend/app/services/features.py by
// test_the_pricing_page_says_what_each_plan_really_opens, so a card cannot call
// something available that the API refuses. The account Profile screen shows
// these same rows. Every card leads to /request-access: there is no billing, and
// the plan is set by hand.
export const PLANS: Plan[] = [
  {
    name: "Free",
    price: "$0",
    tagline: "Study the market and keep a record of your own trades.",
    features: [
      { label: "Watchlists, heatmap and sector rotation", feature: "market_overview", status: "now" },
      { label: "Price charts", feature: "charts", status: "now" },
      { label: "News, company filings and insider activity", feature: "news", status: "now" },
      { label: "Trading journal for your own trades", feature: "journal", status: "now" },
    ],
  },
  {
    name: "Pro",
    price: "$29.99",
    priceNote: "Planned price. Not on sale yet.",
    tagline: "Everything in Free, plus deeper research tools as each one is ready.",
    featured: true,
    features: [
      { label: "Unusual options activity", feature: "unusual_options", status: "now" },
      { label: "Your results compared with SPY", feature: "performance", status: "building" },
      { label: "Strategy backtesting", feature: "backtesting", status: "building" },
      { label: "Portfolio risk", feature: "portfolio_risk", status: "building" },
      { label: "Quantitative signals", feature: "live_signals", status: "approval" },
      { label: "Broker connection", feature: "broker", status: "approval" },
      { label: "Manual trading", feature: "manual_trading", status: "approval" },
      { label: "Copilot trading", feature: "copilot", status: "approval" },
      { label: "Autopilot trading", feature: "autopilot", status: "approval" },
    ],
  },
];

export default function Landing() {
  const [menuOpen, setMenuOpen] = useState(false);
  const copy = landingCopyFor(getBrand());

  return (
    <div className="landing">
      <header className="landing-nav">
        <div className="landing-container landing-nav-row">
          <BrandWordmark className="landing-wordmark" height={32} />
          <nav
            id="landing-nav-links"
            className={`landing-nav-links${menuOpen ? " open" : ""}`}
            aria-label="Primary"
          >
            <NavLink href="#product">Product</NavLink>
            {copy.community && <NavLink href="#community">Community</NavLink>}
            <NavLink href="#included">What You Can Use</NavLink>
            <NavLink href="#track-record">Track Record</NavLink>
            <NavLink href="#pricing">Pricing</NavLink>
            {/* On a phone the switch lives in this menu: beside the logo and the
                Sign Up button it left the button 26px wide at 320px. */}
            <LanguageToggle className="landing-lang-menu" />
          </nav>
          <div className="landing-nav-actions">
            <LanguageToggle className="landing-lang-nav" />
            <Link className="landing-signin" to="/terminal">Sign In</Link>
            {/* One label now. This carried two — a long label and a
                compact one swapped by CSS — because the full label
                measures 173px, most of the phone nav row's budget. "Sign Up"
                is about a third of that, so the swap has nothing left to do
                and the markup, the CSS and three tests that existed only to
                keep it working all go away with it. */}
            <Link className="landing-cta-btn landing-nav-cta" to="/request-access">
              Sign Up
            </Link>
            <button
              type="button"
              className="landing-nav-toggle"
              aria-expanded={menuOpen}
              aria-controls="landing-nav-links"
              aria-label={menuOpen ? "Close menu" : "Open menu"}
              onClick={() => setMenuOpen((o) => !o)}
            >
              {menuOpen ? "✕" : "☰"}
            </button>
          </div>
        </div>
      </header>

      <main>
        {/* ── Hero ──────────────────────────────────────────────────────── */}
        <section className="landing-section landing-hero" id="product">
          <div className="landing-container">
            <div className="landing-eyebrow">{copy.eyebrow}</div>
            <h1 className="landing-h1">
              {copy.h1}
            </h1>
            <p className="landing-lede">{copy.lede}</p>
            <div className="landing-hero-ctas">
              <Link className="landing-cta-btn" to="/request-access">Start Free</Link>
              <a className="landing-cta-btn secondary" href="#pricing">See the plans</a>
            </div>

            <div className="pipeline" role="img" aria-label="How it is used: read the market, study a stock, record your trades, review what happened">
              <PipelineStage n="01" title="Read the market" detail="Watchlists, a market heatmap and sector rotation." />
              <PipelineStage n="02" title="Study a stock" detail="Charts next to its news, company filings and insider activity." />
              <PipelineStage n="03" title="Record your trades" detail="Add your own stock and option trades to a journal, with fees and notes." />
              <PipelineStage n="04" title="Review what happened" detail="Results by month, tag and mistake, from what you recorded." />
            </div>
          </div>
        </section>

        {/* ── Community (brands that have one) ──────────────────────────── */}
        {copy.community && (
          <section className="landing-section" id="community">
            <div className="landing-container">
              <div className="landing-eyebrow">{copy.community.eyebrow}</div>
              <h2 className="landing-h2">{copy.community.heading}</h2>
              <p className="landing-lede">{copy.community.lede}</p>
              <div className="landing-grid-3">
                {copy.community.cells.map((c) => <Cell key={c.title} title={c.title} body={c.body} />)}
              </div>
            </div>
          </section>
        )}

        {/* ── What a customer can use ──────────────────────────────────── */}
        <section className="landing-section" id="included">
          <div className="landing-container">
            <div className="landing-eyebrow">What You Can Use</div>
            <h2 className="landing-h2">Research tools, and an honest record of your own trades</h2>
            <div className="landing-grid-3">
              <Cell title="Market overview" body="Watchlists, a market heatmap and sector rotation. Data can be delayed or missing." />
              <Cell title="Charts" body="Price charts for a symbol, or several timeframes of it side by side." />
              <Cell title="News and filings" body="Headlines, company filings and insider activity for the symbol you are studying." />
              <Cell title="Trading journal" body="Enter your own trades by hand. The result after fees is worked out for you, and other customers cannot open your journal." />
              <Cell title="Monthly review" body="Your numbers for the month, stated plainly. It does not tell you what to buy or sell." />
              <Cell title="Unusual options activity" body="Options contracts with unusually high volume for the number already open. Part of the Pro plan." />
            </div>
            <p className="landing-lede" style={{ margin: "28px 0 0" }}>
              Trading signals, broker connections and automated trading are not offered to
              customers. They need legal and broker approval first, and we will not give a date
              for them.
            </p>
          </div>
        </section>

        {/* ── Metrics ───────────────────────────────────────────────────── */}
        <section className="landing-section" id="track-record">
          <div className="landing-container">
            <div className="landing-eyebrow">Track Record</div>
            <h2 className="landing-h2">Published only once verified</h2>
            <p className="landing-lede">
              We do not publish performance numbers that mix backtest, paper, and live results,
              and we do not publish anything before it is verifiable. The fields below are
              placeholders until a track record exists.
            </p>
            <div className="landing-grid-4">
              <Metric label="Live since" value="Not published" />
              <Metric label="Trades evaluated" value="Demo data" />
              <Metric label="Maximum drawdown" value="Awaiting verified history" placeholder={false} />
              <Metric label="Risk-gate rejection rate" value="Awaiting verified history" placeholder={false} />
            </div>
          </div>
        </section>

        {/* ── Pricing ───────────────────────────────────────────────────── */}
        <section className="landing-section" id="pricing">
          <div className="landing-container">
            <div className="landing-eyebrow">Pricing</div>
            <h2 className="landing-h2">Free now. One paid plan when it is ready.</h2>
            <p className="landing-lede">
              There is no billing yet: no card to enter, and nothing charges you. Pro will be a
              single plan with every paid tool in it. Its price is what we plan to charge, and
              each card says what works today and what does not.
            </p>
            <div className="pricing-grid">
              {PLANS.map((plan) => (
                <div className={`pricing-card${plan.featured ? " featured" : ""}`} key={plan.name}>
                  <div className="pricing-card-head">
                    <div className="pricing-card-name">{plan.name}</div>
                    <div className="pricing-card-price">
                      <span className="pricing-card-amount">{plan.price}</span>
                      <span className="pricing-card-period">/mo</span>
                    </div>
                  </div>
                  <p className="pricing-card-tagline">{plan.tagline}{plan.priceNote && <> <strong>{plan.priceNote}</strong></>}</p>
                  {PLAN_GROUPS.map(({ status, title }) => {
                    const rows = plan.features.filter((f) => f.status === status);
                    return rows.length > 0 && (
                      <div className="pricing-card-group" key={status}>
                        <h3 className="pricing-card-group-title">{title}</h3>
                        <ul className="pricing-card-capabilities">
                          {rows.map((f) => (
                            <li className={`pricing-card-capability${status === "now" ? "" : " excluded"}`} key={f.feature}>
                              <span className="pricing-card-capability-mark" aria-hidden="true">{status === "now" ? "✓" : "—"}</span>
                              {f.label}
                            </li>
                          ))}
                        </ul>
                      </div>
                    );
                  })}
                  <Link className="landing-cta-btn" to="/request-access">Request access</Link>
                </div>
              ))}
            </div>
          </div>
        </section>

        {/* ── Trust & transparency ──────────────────────────────────────── */}
        <section className="landing-section">
          <div className="landing-container">
            <div className="landing-eyebrow">Trust &amp; Transparency</div>
            <h2 className="landing-h2">What you can expect from us</h2>
            <div className="landing-trust-list">
              <div className="landing-trust-item">
                <span className="landing-trust-mark">&rarr;</span>
                <span className="landing-cell-body">Data we could not read is shown as unknown. It is never replaced with a value that looks safe.</span>
              </div>
              <div className="landing-trust-item">
                <span className="landing-trust-mark">&rarr;</span>
                <span className="landing-cell-body">Your journal holds your trades only. Other customers cannot open it, and it is not mixed with ours.</span>
              </div>
              <div className="landing-trust-item">
                <span className="landing-trust-mark">&rarr;</span>
                <span className="landing-cell-body">Performance is published only once it is verified and clearly sourced. Backtest, paper and live results are never mixed.</span>
              </div>
              <div className="landing-trust-item">
                <span className="landing-trust-mark">&rarr;</span>
                <span className="landing-cell-body">This is a research tool. It does not know your situation and does not give investment advice.</span>
              </div>
            </div>
          </div>
        </section>

        {/* ── Final CTA ─────────────────────────────────────────────────── */}
        <section className="landing-section" style={{ textAlign: "center" }}>
          <div className="landing-container">
            <h2 className="landing-h2">{copy.finalHeading}</h2>
            <p className="landing-lede" style={{ margin: "0 auto 28px" }}>
              Access is by invitation, and a person reviews every request. Customer accounts
              cannot place orders.
            </p>
            <Link className="landing-cta-btn" to="/request-access">Start Free</Link>
          </div>
        </section>
      </main>

      <footer className="landing-footer">
        <div className="landing-container">
          <div className="landing-footer-row">
            <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
              <BrandWordmark className="landing-wordmark" height={22} />
              <span style={{ width: 1, height: 12, background: "var(--line-dim)" }} />
              <span style={{
                fontFamily: "var(--mono)", fontSize: 9, fontWeight: 500,
                letterSpacing: "0.14em", color: "var(--ink-faint)", lineHeight: 1, whiteSpace: "nowrap",
              }}>TRADING SYSTEM</span>
            </div>
            <div className="landing-footer-links">
              <span className="landing-cell-body" style={{ fontSize: 12, color: "var(--ink-faint)" }}>
                Disclosures coming soon
              </span>
              <Link to="/terminal">Sign In</Link>
            </div>
          </div>
          <p className="landing-disclosure">
            Options and equity trading involves substantial risk of loss and is not suitable for
            all investors. {getBrand().systemName} is currently in paper-trading evaluation with no
            verified live performance history. Nothing on this page is investment advice, and past
            or simulated results, once published, will not guarantee future returns.
          </p>
        </div>
      </footer>
    </div>
  );
}
