import { describe, expect, it } from "vitest";

import { durationBetween, formatCount, formatDuration, formatTimestamp } from "@/lib/format";

describe("formatters preserve unavailable evidence", () => {
  it("does not format a missing timestamp or duration as zero", () => {
    expect(formatTimestamp(null)).toBe("Unavailable");
    expect(formatDuration(null)).toBe("Unavailable");
    expect(formatCount(null)).toBe("Unavailable");
    expect(durationBetween("2026-01-01T00:00:00Z", null)).toBeNull();
  });

  it("formats valid timestamps in UTC and measured durations", () => {
    expect(formatTimestamp("2026-10-25T00:00:00Z")).toContain("UTC");
    expect(formatDuration(1_250)).toBe("1.25 s");
    expect(durationBetween("2026-10-25T00:00:00Z", "2026-10-25T00:00:01Z")).toBe(1_000);
  });

  it("rejects negative or invalid durations instead of implying a valid interval", () => {
    expect(formatDuration(-1)).toBe("Unavailable");
    expect(durationBetween("not-a-time", "2026-10-25T00:00:00Z")).toBeNull();
    expect(durationBetween("2026-10-25T00:00:01Z", "2026-10-25T00:00:00Z")).toBeNull();
  });
});
