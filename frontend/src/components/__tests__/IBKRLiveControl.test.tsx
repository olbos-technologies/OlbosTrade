import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import IBKRLiveControl from "../IBKRLiveControl";
import { ibkrLiveData } from "../../services/ibkrLiveData";

const unavailable = { available: false, data_source: "unavailable", gateway_session_managed: false };
const response = (data: unknown) => ({ ok: true, json: async () => data });

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("IBKR stream safety", () => {
  for (const compact of [true, false]) {
    it(`keeps controls disabled and distinguishes gateway state (compact=${compact})`, async () => {
      const fetchStatus = vi.fn().mockResolvedValue(response(unavailable));
      vi.stubGlobal("fetch", fetchStatus);
      render(<IBKRLiveControl compact={compact} />);
      expect(screen.getByRole("button", { name: "Checking stream status" })).toBeDisabled();
      const control = await screen.findByRole("button", { name: "Live stream unavailable" });
      expect(control).toBeDisabled();
      expect(control).toHaveAttribute("title", expect.stringContaining("does not disconnect the IBKR Gateway"));
      expect(screen.queryByRole("button", { name: /pause|resume/i })).not.toBeInTheDocument();
      fireEvent.click(control);
      expect(fetchStatus).toHaveBeenCalledTimes(1);
      expect(fetchStatus).toHaveBeenCalledWith("/api/ibkr/live/status", expect.anything());
    });
  }

  it.each([
    { is_paused: false, active_connections: 0 },
    { available: true, data_source: "ibkr", gateway_session_managed: true },
    null,
  ])("fails closed for unexpected or legacy status %j", async (data) => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(response(data)));
    render(<IBKRLiveControl compact />);
    expect(await screen.findByRole("button", { name: "Stream status unverified" })).toBeDisabled();
  });

  it("fails closed on status fetch error", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new Error("offline")));
    render(<IBKRLiveControl />);
    expect(await screen.findByRole("button", { name: "Stream status unverified" })).toBeDisabled();
    expect(screen.queryByText(/active|paused/i)).not.toBeInTheDocument();
  });

  it("never opens a WebSocket or delivers a quote", async () => {
    const socket = vi.fn();
    const callback = vi.fn();
    vi.stubGlobal("WebSocket", socket);
    expect(await ibkrLiveData.connect()).toBe(false);
    const unsubscribe = ibkrLiveData.subscribe("TEST", callback);
    expect(ibkrLiveData.isConnected()).toBe(false);
    unsubscribe();
    ibkrLiveData.disconnect();
    expect(socket).not.toHaveBeenCalled();
    expect(callback).not.toHaveBeenCalled();
  });
});
