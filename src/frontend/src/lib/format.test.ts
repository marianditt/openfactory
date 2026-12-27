import { afterEach, describe, expect, it, vi } from "vitest";
import { clockTime, relativeTime, shortId, shortSha, truncate, until } from "./format";

describe("shortId", () => {
  it("drops the run_ prefix and keeps eight characters", () => {
    expect(shortId("run_abcdef123456")).toBe("abcdef12");
    expect(shortId("short")).toBe("short");
  });
});

describe("relativeTime", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it("bucketizes the distance into human units", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-18T12:00:00Z"));

    const ago = (seconds: number) =>
      new Date(Date.now() - seconds * 1000).toISOString();

    // just now under five seconds
    expect(relativeTime(ago(0))).toBe("just now");
    expect(relativeTime(ago(4))).toBe("just now");
    // then seconds, minutes, hours, and days, each rounded
    expect(relativeTime(ago(30))).toBe("30s ago");
    expect(relativeTime(ago(90))).toBe("2m ago");
    expect(relativeTime(ago(45 * 60))).toBe("45m ago");
    expect(relativeTime(ago(90 * 60))).toBe("2h ago");
    expect(relativeTime(ago(20 * 3600))).toBe("20h ago");
    expect(relativeTime(ago(60 * 3600))).toBe("3d ago");
  });
});

describe("clockTime", () => {
  it("formats a timestamp as a meridiem-free clock reading", () => {
    // hour 23 with hour12 disabled: two-digit groups and no AM/PM marker
    expect(clockTime("2026-12-18T23:04:05")).toMatch(/^\d{2}:\d{2}:\d{2}$/);
    expect(clockTime("2026-12-18T23:04:05")).not.toMatch(/am|pm/i);
  });
});

describe("truncate", () => {
  it("keeps short values intact", () => {
    expect(truncate("short", 10)).toBe("short");
    expect(truncate("x".repeat(10), 10)).toBe("x".repeat(10));
  });

  it("trims long values to the limit minus one plus an ellipsis", () => {
    expect(truncate("x".repeat(11), 10)).toBe(`${"x".repeat(9)}…`);
  });
});

describe("shortSha", () => {
  it("keeps seven characters of a sha", () => {
    expect(shortSha("abcdef123456")).toBe("abcdef1");
  });

  it("renders nothing without a sha", () => {
    expect(shortSha(null)).toBe("");
  });
});

describe("until", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it("names the day only when it is not today", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date(2026, 11, 18, 12, 0));

    expect(until(new Date(2026, 11, 18, 11, 0).toISOString())).toBe("now");
    expect(until(new Date(2026, 11, 18, 15, 0).toISOString())).toMatch(/^at /);
    expect(until(new Date(2026, 11, 20, 15, 0).toISOString())).toMatch(/^on .*20.* at /);
  });
});
