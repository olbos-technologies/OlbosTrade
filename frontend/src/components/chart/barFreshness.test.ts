import { describe, expect, it } from "vitest";
import { barFreshness, isRegularHours } from "./barFreshness";

// Wednesday 2026-11-18. New York is on standard time (UTC-5): 10:30 ET = 15:30Z.
const at = (utc: string) => Date.parse(utc);
const bar = (utc: string) => [{ timestamp: utc }];

describe("isRegularHours", () => {
  it.each([
    ["2026-11-18T14:30:00Z", true],   // 09:30 ET, the open
    ["2026-11-18T20:59:00Z", true],   // 15:59 ET
    ["2026-11-18T21:00:00Z", false],  // 16:00 ET, the close
    ["2026-11-18T14:29:00Z", false],  // 09:29 ET
    ["2026-11-21T16:00:00Z", false],  // Saturday
    ["2026-11-22T16:00:00Z", false],  // Sunday
  ])("%s -> %s", (utc, expected) => expect(isRegularHours(at(utc))).toBe(expected));

  it("uses New York time in summer too (UTC-4)", () => {
    expect(isRegularHours(at("2026-08-12T13:30:00Z"))).toBe(true);     // 09:30 EDT
    expect(isRegularHours(at("2026-08-12T13:29:00Z"))).toBe(false);
  });
});

describe("barFreshness", () => {
  it("a bar a few minutes old during market hours is ok and says how old", () => {
    const f = barFreshness(bar("2026-11-18T15:25:00Z"), "5m", at("2026-11-18T15:30:00Z"));
    expect(f.state).toBe("ok");
    expect(f.text).toBe("Last bar Wed 10:25 ET · 5 min ago");
    expect(f.ageMinutes).toBeCloseTo(5, 5);
  });

  it("during market hours, no new bar for more than three bar lengths (at least 20 minutes) is old", () => {
    const now = at("2026-11-18T16:00:00Z");                                              // 11:00 ET
    expect(barFreshness(bar("2026-11-18T15:20:00Z"), "5m", now).state).toBe("old");      // 40 min old, limit max(20, 15) = 20
    expect(barFreshness(bar("2026-11-18T15:45:00Z"), "5m", now).state).toBe("ok");       // 15 min old
    expect(barFreshness(bar("2026-11-18T15:39:00Z"), "5m", now).state).toBe("old");      // 21 min old: just past the 20 minute floor
    expect(barFreshness(bar("2026-11-18T15:41:00Z"), "5m", now).state).toBe("ok");       // 19 min old: just inside it
  });

  it("the threshold scales with the bar length", () => {
    const now = at("2026-11-18T16:00:00Z");                                              // 11:00 ET
    expect(barFreshness(bar("2026-11-18T15:20:00Z"), "15m", now).state).toBe("ok");      // 40 min old, limit 3 x 15 = 45
    expect(barFreshness(bar("2026-11-18T15:10:00Z"), "15m", now).state).toBe("old");     // 50 min old
    expect(barFreshness(bar("2026-11-18T13:30:00Z"), "1h", now).state).toBe("ok");       // 150 min old, limit 180
    expect(barFreshness(bar("2026-11-18T12:50:00Z"), "1h", now).state).toBe("old");      // 190 min old
  });

  it("an old last bar is normal when the market is closed", () => {
    const f = barFreshness(bar("2026-11-20T21:00:00Z"), "15m", at("2026-11-22T17:00:00Z"));   // Friday close, read on Sunday
    expect(f.state).toBe("ok");
    expect(f.text).toContain("Fri");
    expect(f.text).toContain("ago");
  });

  it("daily and longer bars are never called old", () => {
    expect(barFreshness(bar("2026-11-10T21:00:00Z"), "1d", at("2026-11-18T16:00:00Z")).state).toBe("ok");
    expect(barFreshness(bar("2026-11-10T21:00:00Z"), "4h", at("2026-11-18T16:00:00Z")).state).toBe("ok");
  });

  it("no bars or an unreadable time is unknown, never fresh", () => {
    expect(barFreshness([], "5m", Date.now())).toEqual({ state: "unknown", text: "No bar time available", ageMinutes: null });
    expect(barFreshness(bar("garbage"), "5m", Date.now()).state).toBe("unknown");
  });

  it("a bar timestamped after now reads as zero minutes, not negative", () => {
    const f = barFreshness(bar("2026-11-18T16:05:00Z"), "5m", at("2026-11-18T16:00:00Z"));
    expect(f.ageMinutes).toBe(0);
    expect(f.text).toContain("under a minute ago");
  });

  it("the text counts hours and days", () => {
    expect(barFreshness(bar("2026-11-18T10:00:00Z"), "1d", at("2026-11-18T15:30:00Z")).text).toContain("5 h ago");
    expect(barFreshness(bar("2026-11-10T10:00:00Z"), "1d", at("2026-11-18T15:30:00Z")).text).toContain("8 days ago");
  });

  it("never says live", () => {
    const f = barFreshness(bar("2026-11-18T15:29:30Z"), "1m", at("2026-11-18T15:30:00Z"));
    expect(f.text.toLowerCase()).not.toContain("live");
  });
});
