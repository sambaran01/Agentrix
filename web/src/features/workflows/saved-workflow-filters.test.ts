import { describe, expect, it } from "vitest";

import {
  parseSavedWorkflowFilters,
  removeWorkflowFilter,
  saveWorkflowFilter,
  type SavedWorkflowFilter,
} from "@/features/workflows/saved-workflow-filters";

describe("saved workflow filters", () => {
  it("loads only bounded, known filter values and unique names", () => {
    const filters = parseSavedWorkflowFilters(JSON.stringify([
      { name: "Failed", status: "FAILED", range: "7d", ignored: "safe" },
      { name: "failed", status: "ALL", range: "all" },
      { name: "Injected", status: "<script>", range: "all" },
      { name: "Bad range", status: "FAILED", range: "forever" },
    ]));

    expect(filters).toEqual([{ name: "Failed", status: "FAILED", range: "7d" }]);
    expect(parseSavedWorkflowFilters("not json")).toEqual([]);
    expect(parseSavedWorkflowFilters("x".repeat(8_193))).toEqual([]);
  });

  it("updates a same-named preset, rejects invalid or over-cap saves, and removes by name", () => {
    const filters: SavedWorkflowFilter[] = Array.from({ length: 10 }, (_, index) => ({
      name: `Filter ${index}`,
      status: "ALL",
      range: "all",
    }));

    expect(saveWorkflowFilter(filters, "Filter 0", "FAILED", "24h")).toHaveLength(10);
    expect(saveWorkflowFilter(filters, "New", "FAILED", "24h")).toBeNull();
    expect(saveWorkflowFilter(filters, "\u0000Injected", "FAILED", "24h")).toBeNull();
    expect(removeWorkflowFilter(filters, "Filter 0")).toHaveLength(9);
  });
});
