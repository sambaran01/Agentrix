import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { api } from "@/lib/api";
import { WorkflowExplorerPage } from "@/features/workflows/workflow-explorer-page";

vi.mock("@/lib/api", () => ({
  api: {
    listWorkflows: vi.fn(),
    listConsoleWorkflows: vi.fn(),
  },
}));

function renderExplorer(initialEntry: string) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[initialEntry]}>
        <Routes>
          <Route path="/workflows" element={<WorkflowExplorerPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("workflow explorer overview deep links", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    window.localStorage.clear();
  });

  it("uses the exact terminal-time window from the failed-runs KPI", async () => {
    vi.mocked(api.listConsoleWorkflows).mockResolvedValue({
      as_of: "2026-10-26T12:00:00Z",
      window_start: "2026-10-26T11:00:00Z",
      window_seconds: 3_600,
      items: [],
      limit: 50,
      offset: 0,
      total: 0,
      sort: "completed_at_desc",
      time_basis: "completed_at",
    });

    renderExplorer("/workflows?status=FAILED&window_seconds=3600&as_of=2026-10-26T12%3A00%3A00Z&time_basis=completed_at");

    await screen.findByText("No workflows in this window");
    await waitFor(() => expect(api.listConsoleWorkflows).toHaveBeenCalledWith({
      windowSeconds: 3_600,
      asOf: "2026-10-26T12:00:00Z",
      status: "FAILED",
      sort: "completed_at_desc",
      timeBasis: "completed_at",
      limit: 50,
      offset: 0,
    }, expect.any(AbortSignal)));
    expect(api.listWorkflows).not.toHaveBeenCalled();
    expect(screen.getByText("Completed", { selector: "span" })).toBeInTheDocument();
  });

  it("keeps the cyan Create workflow action text high contrast", () => {
    vi.mocked(api.listConsoleWorkflows).mockResolvedValue({
      as_of: "2026-10-26T12:00:00Z",
      window_start: "2026-10-25T12:00:00Z",
      window_seconds: 86_400,
      items: [],
      limit: 50,
      offset: 0,
      total: 0,
      sort: "created_at_desc",
      time_basis: "created_at",
    });
    renderExplorer("/workflows");

    const action = screen.getByRole("link", { name: "Create workflow" });
    expect(getComputedStyle(action).color).toBe("rgb(5, 36, 30)");
  });

  it("saves bounded status filters locally and reapplies them", async () => {
    vi.mocked(api.listWorkflows).mockResolvedValue({ items: [], limit: 50, next_cursor: null });
    const initial = renderExplorer("/workflows");

    fireEvent.change(screen.getByLabelText("Status"), { target: { value: "FAILED" } });
    fireEvent.change(screen.getByLabelText("Save current filters as"), { target: { value: "Failed cases" } });
    fireEvent.click(screen.getByRole("button", { name: "Save filter" }));
    expect(await screen.findByText("Saved Failed cases.")).toBeInTheDocument();
    expect(window.localStorage.length).toBe(1);
    expect(window.localStorage.getItem(window.localStorage.key(0) ?? "")).toContain('"status":"FAILED"');
    initial.unmount();

    renderExplorer("/workflows");
    fireEvent.change(screen.getByLabelText("Saved view"), { target: { value: "Failed cases" } });

    await waitFor(() => expect(api.listWorkflows).toHaveBeenLastCalledWith(
      expect.objectContaining({ status: "FAILED", limit: 50 }),
      expect.any(AbortSignal),
    ));
    expect(screen.getByLabelText("Status")).toHaveValue("FAILED");
  });
});
