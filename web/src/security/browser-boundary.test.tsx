import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { WorkflowExplorerPage } from "@/features/workflows/workflow-explorer-page";
import { api } from "@/lib/api";

vi.mock("@/lib/api", () => ({
  api: {
    listWorkflows: vi.fn(),
  },
}));

function renderPage() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });

  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={["/workflows"]}>
        <Routes>
          <Route path="/workflows" element={<WorkflowExplorerPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("browser security boundary", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    sessionStorage.clear();
  });

  it("renders coordinator workflow strings as text rather than executable markup", async () => {
    const hostileName = 'run "><img src=x onerror="window.__agentrixInjected=1">';
    vi.mocked(api.listWorkflows).mockResolvedValueOnce({
      items: [
        {
          id: "workflow-1",
          name: hostileName,
          status: "FAILED",
          created_at: "2026-10-25T00:00:00Z",
          updated_at: "2026-10-25T00:00:01Z",
          completed_at: "2026-10-25T00:00:01Z",
          error_code: null,
          step_count: 1,
          attempt_count: 1,
          retry_count: 0,
        },
      ],
      limit: 50,
      next_cursor: null,
    });

    const { container } = renderPage();

    expect(await screen.findByText(hostileName)).toBeInTheDocument();
    expect(container.querySelector("img")).not.toBeInTheDocument();
    expect(window).not.toHaveProperty("__agentrixInjected");
    expect(localStorage.length).toBe(0);
    expect(sessionStorage.length).toBe(0);
  });
});
