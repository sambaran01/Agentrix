import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { api } from "@/lib/api";
import type { EvaluationEvent } from "@/lib/types";
import { EvaluationsPage } from "@/features/evaluations/evaluations-page";

vi.mock("@/lib/api", () => ({
  api: {
    listEvaluations: vi.fn(),
  },
}));

const evaluationEvidence: EvaluationEvent = {
  event_id: "diag-1",
  workflow_id: "11111111-1111-4111-8111-111111111111",
  step_id: "step-evaluate",
  attempt_id: "attempt-2",
  worker_id: "python-worker-b",
  registration_generation: 4,
  fencing_token: 12,
  trace_id: "trace-abc",
  span_id: "span-eval",
  parent_span_id: "span-root",
  recorded_at: "2026-10-25T12:00:00Z",
  operation: "evaluation",
  target: "citation_check",
  status: "error",
  error_category: "citation_validation",
  fault_injected: true,
  result_count: 2,
  top_k: 5,
  dropped_count: 0,
  capture_complete: true,
};

function renderPage() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <EvaluationsPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("RAG evaluation evidence page", () => {
  beforeEach(() => vi.clearAllMocks());

  it("shows persisted evaluation evidence and unavailable numeric quality scores", async () => {
    vi.mocked(api.listEvaluations).mockResolvedValue({
      items: [evaluationEvidence],
      limit: 50,
      next_cursor: null,
    });

    renderPage();

    expect(await screen.findByText("citation_validation")).toBeInTheDocument();
    expect(screen.getByText("python-worker-b")).toBeInTheDocument();
    expect(screen.getByText("Injected fault")).toBeInTheDocument();
    expect(screen.getByText("Recall@k")).toBeInTheDocument();
    expect(screen.getAllByText("Not recorded")).toHaveLength(5);
    expect(screen.getByText(/distributed diagnostic spans do not persist numeric rag quality metrics/i)).toBeInTheDocument();
    expect(screen.queryByText("0.92")).not.toBeInTheDocument();
  });

  it("sends bounded filters to the API and labels incomplete evidence", async () => {
    vi.mocked(api.listEvaluations).mockResolvedValue({
      items: [{ ...evaluationEvidence, status: "cancelled", fault_injected: false, capture_complete: false, dropped_count: 3 }],
      limit: 50,
      next_cursor: null,
    });

    renderPage();
    await screen.findByText("CANCELLED");
    fireEvent.change(screen.getByLabelText("Operation"), { target: { value: "retrieval" } });

    expect(await screen.findByText("citation_check")).toBeInTheDocument();
    expect(screen.getAllByText("Partial capture")).toHaveLength(2);
    expect(screen.getByText("3 spans dropped")).toBeInTheDocument();
    expect(api.listEvaluations).toHaveBeenLastCalledWith(
      { limit: 50, operation: "retrieval", status: undefined, faultInjected: undefined },
      expect.any(AbortSignal),
    );
  });

  it("offers bounded cursor pagination when more evidence exists", async () => {
    vi.mocked(api.listEvaluations)
      .mockResolvedValueOnce({ items: [evaluationEvidence], limit: 50, next_cursor: "next-page" })
      .mockResolvedValueOnce({ items: [], limit: 50, next_cursor: null })
      .mockResolvedValueOnce({ items: [evaluationEvidence], limit: 50, next_cursor: "next-page" });

    renderPage();

    await screen.findByText("citation_validation");
    fireEvent.click(screen.getByRole("button", { name: "Next evidence" }));

    expect(await screen.findByText("No retrieval or evaluation evidence on this page")).toBeInTheDocument();
    expect(api.listEvaluations).toHaveBeenLastCalledWith(
      { limit: 50, cursor: "next-page", operation: undefined, status: undefined, faultInjected: undefined },
      expect.any(AbortSignal),
    );
    fireEvent.click(screen.getByRole("button", { name: "Previous evidence" }));
    expect(await screen.findByText("citation_validation")).toBeInTheDocument();
  });
});
