import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { api } from "@/lib/api";
import type { ConsoleWorkflowPage, WorkflowListItem } from "@/lib/types";
import { TracesPage } from "@/features/traces/traces-page";

const items: WorkflowListItem[] = [
  {
    id: "workflow-42",
    name: "dispatch run",
    status: "FAILED",
    created_at: "2026-10-25T10:00:00Z",
    updated_at: "2026-10-25T10:00:04Z",
    completed_at: "2026-10-25T10:00:04Z",
    error_code: "handler_failed",
    step_count: 2,
    attempt_count: 3,
    retry_count: 1,
    started_at: "2026-10-25T10:00:01Z",
    duration_ms: 3_000,
    worker_id: "worker-7",
  },
  {
    id: "workflow-43",
    name: "pending run",
    status: "RUNNING",
    created_at: "2026-10-25T10:01:00Z",
    updated_at: "2026-10-25T10:01:01Z",
    completed_at: null,
    error_code: null,
    step_count: 1,
    attempt_count: 1,
    retry_count: 0,
    started_at: null,
    duration_ms: null,
    worker_id: null,
  },
];

function workflowPage(overrides: Partial<ConsoleWorkflowPage> = {}): ConsoleWorkflowPage {
  return {
    as_of: "2026-10-25T10:02:00Z",
    window_start: "2026-09-25T10:02:00Z",
    window_seconds: 2_592_000,
    items,
    limit: 100,
    offset: 0,
    total: 2,
    sort: "created_at_desc",
    time_basis: "created_at",
    ...overrides,
  };
}

function LocationLabel() {
  const location = useLocation();
  return <p role="status">Current route: {location.pathname}{location.search}</p>;
}

function renderPage(initialEntry = "/traces") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[initialEntry]}>
        <LocationLabel />
        <Routes>
          <Route path="/traces" element={<TracesPage />} />
          <Route path="/workflows/:workflowId" element={<p>Workflow detail route</p>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("traces index", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(api, "listConsoleWorkflows").mockResolvedValue(workflowPage());
  });

  it("shows real workflow entries and opens the selected persisted debugger deep link", async () => {
    renderPage();

    expect(await screen.findByRole("heading", { name: "Traces" })).toBeInTheDocument();
    expect(await screen.findByText("dispatch run")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("link", { name: /Open debugger for dispatch run/ }));

    expect(await screen.findByText("Workflow detail route")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("/workflows/workflow-42?tab=trace");
    expect(api.listConsoleWorkflows).toHaveBeenCalledWith(
      expect.objectContaining({ limit: 100, offset: 0, windowSeconds: 2_592_000 }),
      expect.any(AbortSignal),
    );
  });

  it("keeps filters and paging in the URL and preserves unavailable time evidence", async () => {
    renderPage("/traces?status=RUNNING&q=pending&offset=0");

    expect(await screen.findByRole("heading", { name: "Traces" })).toBeInTheDocument();
    expect(screen.getByLabelText("Workflow status")).toHaveValue("RUNNING");
    expect(screen.getByLabelText("Search workflows")).toHaveValue("pending");
    expect(await screen.findByText("Unavailable · no workflow.started evidence")).toBeInTheDocument();
    expect(screen.getByText("Unavailable · no persisted end time")).toBeInTheDocument();
  });

  it("applies workflow search through the URL without trimming the editable draft", async () => {
    const user = userEvent.setup();
    renderPage();

    const search = await screen.findByLabelText("Search workflows");
    await user.type(search, "pending run");
    expect(search).toHaveValue("pending run");
    await user.click(screen.getByRole("button", { name: "Search" }));

    expect(await screen.findByText("pending run")).toBeInTheDocument();
    expect(screen.queryByText("dispatch run")).not.toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("/traces?q=pending+run");
  });

  it("keeps pagination available when a search has no match on the current page", async () => {
    const nextPageItem = { ...items[0]!, id: "workflow-target", name: "target run" };
    vi.mocked(api.listConsoleWorkflows)
      .mockResolvedValueOnce(workflowPage({ total: 150 }))
      .mockResolvedValueOnce(workflowPage({ items: [nextPageItem], total: 150, offset: 100 }));
    const user = userEvent.setup();
    renderPage("/traces?q=target");

    expect(await screen.findByText("No workflow traces match this search")).toBeInTheDocument();
    const next = screen.getByRole("button", { name: "Next" });
    expect(next).toBeEnabled();
    await user.click(next);

    expect(await screen.findByText("target run")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("/traces?q=target&offset=100");
    expect(api.listConsoleWorkflows).toHaveBeenLastCalledWith(
      expect.objectContaining({ offset: 100 }),
      expect.any(AbortSignal),
    );
  });

  it("renders explicit empty and retryable error states", async () => {
    vi.mocked(api.listConsoleWorkflows).mockResolvedValueOnce(workflowPage({ items: [], total: 0 }));
    const { unmount } = renderPage();
    expect(await screen.findByText(/No workflow traces in this window/i)).toBeInTheDocument();
    unmount();

    vi.mocked(api.listConsoleWorkflows).mockRejectedValueOnce(new Error("unavailable"));
    renderPage();
    expect(await screen.findByRole("alert")).toHaveTextContent(/workflow traces could not be loaded/i);
  });
});
