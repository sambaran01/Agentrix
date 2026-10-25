import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { api } from "@/lib/api";
import { OverviewPage } from "@/features/overview/overview-page";

vi.mock("@/lib/api", () => ({
  api: {
    getOverview: vi.fn(),
  },
}));

const sampleOverview = {
  as_of: "2026-10-25T12:00:00Z",
  window_seconds: 86_400,
  window_start: "2026-10-24T12:00:00Z",
  workflow_counts: {
    pending: 0,
    running: 1,
    needs_attention: 0,
    completed: 4,
    failed: 1,
    cancelled: 0,
  },
  recent_workflows: [
    {
      id: "11111111-1111-4111-8111-111111111111",
      name: "policy-rag-check",
      status: "COMPLETED",
      created_at: "2026-10-25T11:30:00Z",
      updated_at: "2026-10-25T11:30:02Z",
      completed_at: "2026-10-25T11:30:02Z",
      error_code: null,
      step_count: 4,
      attempt_count: 5,
      retry_count: 1,
    },
  ],
  recent_failures: [],
  worker_counts: null,
  diagnostics: null,
};

function renderPage() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <OverviewPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("overview page", () => {
  beforeEach(() => vi.clearAllMocks());

  it("shows bounded real workflow counts and recent persisted runs", async () => {
    vi.mocked(api.getOverview).mockResolvedValue(sampleOverview);

    renderPage();

    expect(await screen.findByText("policy-rag-check")).toBeInTheDocument();
    expect(screen.getByText("4", { selector: "strong" })).toBeInTheDocument();
    expect(screen.getByText("5 attempts · 1 retry")).toBeInTheDocument();
    expect(screen.getByText(/24-hour window ending/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /policy-rag-check/ })).toHaveAttribute(
      "href",
      "/workflows/11111111-1111-4111-8111-111111111111",
    );
  });

  it("does not render missing worker or diagnostic aggregates as zero", async () => {
    vi.mocked(api.getOverview).mockResolvedValue(sampleOverview);

    renderPage();

    expect(await screen.findByText("Worker registry unavailable")).toBeInTheDocument();
    expect(screen.getByText("Diagnostic activity unavailable")).toBeInTheDocument();
  });

  it("shows coordinator failures as an explicit retryable state", async () => {
    vi.mocked(api.getOverview).mockRejectedValue(new Error("Coordinator request failed (503)"));

    renderPage();

    expect(await screen.findByRole("alert")).toHaveTextContent("Overview data is unavailable");
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });
});
