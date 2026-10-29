import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { TraceViewer } from "@/features/traces/trace-viewer";
import type { TracePageEvidence } from "@/features/traces/trace-viewer";

function tracePage(): TracePageEvidence {
  const injection = '<img src="x" onerror="window.__agentrixXss=1">';
  return {
    workflow_id: "workflow-1",
    trace_id: injection,
    spans: [{
      event_id: injection,
      workflow_run_id: "workflow-1",
      step_id: "step-1",
      attempt_id: injection,
      operation_ref: injection,
      worker_id: injection,
      registration_generation: 1,
      fencing_token: 1,
      trace_id: injection,
      span_id: "span-1",
      parent_span_id: null,
      span_sequence: 1,
      operation: injection,
      target: injection,
      status: injection,
      duration_ms: null,
      error_category: injection,
      fault_injected: false,
      result_count: null,
      top_k: null,
      dropped_count: 0,
      capture_complete: true,
      recorded_at: "2026-10-28T00:00:00Z",
    }],
    limit: 100,
    offset: 0,
    status: "complete",
    reason_codes: [injection],
    known_limitations: [injection],
  };
}

describe("trace evidence rendering security", () => {
  it("renders untrusted trace fields as text and keeps the retry state bounded", () => {
    const page = tracePage();
    const retry = vi.fn();
    const view = render(<TraceViewer page={page} />);

    expect(screen.getAllByText('<img src="x" onerror="window.__agentrixXss=1">').length).toBeGreaterThan(0);
    expect(document.querySelector("img[src='x']")).toBeNull();
    expect((window as Window & { __agentrixXss?: number }).__agentrixXss).toBeUndefined();

    view.rerender(<TraceViewer error onRetry={retry} />);
    expect(screen.getByRole("alert")).toHaveTextContent("Trace data could not be loaded.");
    screen.getByRole("button", { name: "Retry" }).click();
    expect(retry).toHaveBeenCalledOnce();
  });
});
