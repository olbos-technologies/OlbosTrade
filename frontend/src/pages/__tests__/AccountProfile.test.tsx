/**
 * The Profile screen states the plan the pricing page publishes. An earlier version kept its own copy and told people the wrong limits, so
 * these check that the two are joined, not any particular row. backend/tests/test_features.py checks the rows against the API.
 */

import React from "react";
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen } from "@testing-library/react";

const getMe = vi.fn();

vi.mock("../../api/client", () => ({
  api: { getMe: (...a: unknown[]) => getMe(...a) },
  ApiError: class extends Error {},
}));

import AccountProfile from "../account/AccountProfile";
import { PLANS } from "../Landing";

beforeEach(() => { vi.clearAllMocks(); });

async function profile(tier: string) {
  getMe.mockResolvedValue({ user: { id: "u1", email: "t@example.com", tier } });
  render(<AccountProfile />);
  await screen.findByText("t@example.com");
}
const [free, pro] = PLANS;
const SHOWN = { now: "Available", building: "In development", approval: "Planned, needs approval" };

describe("AccountProfile renders the published plan, not a copy of it", () => {
  it("shows Free only what Free has", async () => {
    await profile("free");
    for (const row of free.features) expect(screen.getByText(row.label).parentElement).toHaveTextContent(SHOWN[row.status]);
    for (const row of pro.features) expect(screen.queryByText(row.label)).not.toBeInTheDocument();
  });

  it("shows Pro both plans, and never calls a closed feature available", async () => {
    await profile("pro");
    for (const row of [...free.features, ...pro.features]) {
      expect(screen.getByText(row.label).parentElement).toHaveTextContent(SHOWN[row.status]);
    }
    expect(pro.features.some((r) => r.status === "approval")).toBe(true);
  });

  it("renders no plan block for a tier the pricing page does not publish", async () => {
    await profile("unlimited");
    expect(screen.queryByText(/your plan includes/i)).not.toBeInTheDocument();
  });
});
