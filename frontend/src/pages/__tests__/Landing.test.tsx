import React from "react";
import { describe, it, expect } from "vitest";
import { render, screen, fireEvent, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

import Landing from "../Landing";

const UNSUPPORTED_CLAIMS = [
  /guaranteed returns?/i,
  /risk-free/i,
  /market-beating/i,
  /passive income/i,
  /proven alpha/i,
  /consistent profits?/i,
];

function renderLanding() {
  return render(
    <MemoryRouter>
      <Landing />
    </MemoryRouter>
  );
}

describe("Landing", () => {
  it("renders the hero and primary CTA", () => {
    renderLanding();
    expect(screen.getByRole("heading", { level: 1 })).toBeInTheDocument();
    expect(screen.getAllByRole("link", { name: /start free/i }).length).toBeGreaterThan(0);
  });

  it("sends every signup CTA to the access queue and Sign In to the terminal", () => {
    // These used to all point at /terminal, which was honest while the
    // terminal was open to anyone. With AUTH_ENABLED on it became a dead end
    // dressed as a call to action: a sign-in screen for an account the visitor
    // has no way to obtain. Sign In still goes to /terminal — that one is for
    // people who already have an account.
    renderLanding();
    const ctas = screen.getAllByRole("link", { name: /start free/i });
    expect(ctas.length).toBeGreaterThan(0);
    ctas.forEach((cta) => expect(cta).toHaveAttribute("href", "/request-access"));
    const signInLinks = screen.getAllByRole("link", { name: /^sign in$/i });
    expect(signInLinks.length).toBeGreaterThan(0);
    signInLinks.forEach((link) => expect(link).toHaveAttribute("href", "/terminal"));
  });

  it("shows two plans, both leading to the same queue, and says nothing is charged", () => {
    renderLanding();
    const planCtas = screen.getAllByRole("link", { name: /request access/i });
    expect(planCtas.length).toBe(2);
    planCtas.forEach((cta) => expect(cta).toHaveAttribute("href", "/request-access"));
    const bodyText = document.body.textContent || "";
    expect(bodyText).toContain("$29.99");
    expect(bodyText).toMatch(/not on sale yet/i);
    expect(bodyText).toMatch(/no billing yet/i);
    expect(bodyText).not.toMatch(/elite|\$99|mailto:|mangpijasuan@/i);
  });

  it("offers no signals, trading or broker connection as something a customer has", () => {
    renderLanding();
    const waiting = screen.getByRole("heading", { name: /planned, needs legal and broker approval/i }).parentElement!;
    const closed = ["Quantitative signals", "Broker connection", "Manual trading", "Copilot trading", "Autopilot trading"];
    for (const label of closed) {
      expect(within(waiting).getByText(label)).toBeInTheDocument();
      expect(screen.getAllByText(label)).toHaveLength(1);
    }
    const bodyText = document.body.textContent || "";
    expect(bodyText).toMatch(/customer accounts\s+cannot place orders/i);
    expect(bodyText).toMatch(/are not offered to\s+customers/i);
    expect(bodyText).not.toMatch(/start paper trading|accounts open in paper|live signal feed|crypto/i);
  });

  it("never sends a signup CTA back to the terminal", () => {
    // The pin that matters. Retargeting three cards and three buttons by hand
    // is exactly the edit where one gets missed, and the one that is missed
    // looks fine until someone clicks it.
    renderLanding();
    const stragglers = screen
      .getAllByRole("link")
      .filter((a) => /start free|request access|sign up/i.test(a.textContent || ""))
      .filter((a) => a.getAttribute("href") !== "/request-access");
    expect(stragglers.map((a) => a.textContent)).toEqual([]);
  });

  it("labels every performance metric as unpublished/placeholder instead of fabricating numbers", () => {
    renderLanding();
    expect(screen.getByText("Not published")).toBeInTheDocument();
    expect(screen.getByText("Demo data")).toBeInTheDocument();
    expect(screen.getAllByText("Awaiting verified history").length).toBeGreaterThanOrEqual(2);
  });

  it("never uses unsupported/guaranteed-return marketing language", () => {
    renderLanding();
    const bodyText = document.body.textContent || "";
    UNSUPPORTED_CLAIMS.forEach((pattern) => {
      expect(bodyText).not.toMatch(pattern);
    });
  });

  it("does not render a fake-functional waitlist form that silently discards input", () => {
    renderLanding();
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  });

  it("footer is honest — no disabled legal stubs pretending to be links", () => {
    renderLanding();
    expect(screen.getByText(/disclosures coming soon/i)).toBeInTheDocument();
    expect(screen.queryByText("Privacy")).not.toBeInTheDocument();
    expect(screen.queryByTitle("Not published")).not.toBeInTheDocument();
  });

  it("mobile nav toggle is keyboard accessible and reports its expanded state", () => {
    renderLanding();
    const toggle = screen.getByRole("button", { name: /open menu/i });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
  });
});
