import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { api } from "@/lib/api";
import type { ConsoleWorkerSummary } from "@/lib/types";
import { WorkerDetailPage, WorkersPage } from "@/features/workers/workers-page";

vi.mock("@/lib/api", () => ({
  api: {
    listWorkers: vi.fn(),
    getWorker: vi.fn(),
  },
}));

const worker: ConsoleWorkerSummary = {
  worker_id: "python-worker-a",
  runtime_version: "3.12.4",
  registration_generation: 7,
  capabilities: {
    runtime: "python",
    handler_ids: ["agentrix.python.pure.v1", "agentrix.langgraph.v1"],
    protocol_features: ["diagnostics.v1"],
    max_concurrency: 2,
  },
  status: "ACTIVE",
  available: true,
  registered_at: "2026-10-25T10:00:00Z",
  last_heartbeat_at: "2026-10-25T12:00:00Z",
  lease_expires_at: "2026-10-25T12:00:30Z",
  active_attempt_count: 1,
};

function renderPage(path = "/workers") {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/workers" element={<WorkersPage />} />
          <Route path="/workers/:workerId" element={<WorkerDetailPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("worker registry pages", () => {
  beforeEach(() => vi.clearAllMocks());

  it("shows lease and registration evidence without claiming process liveness", async () => {
    vi.mocked(api.listWorkers).mockResolvedValue({ items: [worker], limit: 50, offset: 0 });

    renderPage();

    expect(await screen.findByText("python-worker-a")).toBeInTheDocument();
    expect(screen.getByText("ACTIVE")).toBeInTheDocument();
    expect(screen.getByText("1 active attempt")).toBeInTheDocument();
    expect(screen.getByText(/lease availability does not prove process liveness/i)).toBeInTheDocument();
    expect(screen.queryByText(/process alive/i)).not.toBeInTheDocument();
  });

  it("paginates bounded worker pages and links to a detail inspector", async () => {
    const user = userEvent.setup();
    vi.mocked(api.listWorkers)
      .mockResolvedValueOnce({ items: Array.from({ length: 50 }, (_, index) => ({ ...worker, worker_id: `worker-${index}` })), limit: 50, offset: 0 })
      .mockResolvedValueOnce({ items: [{ ...worker, worker_id: "worker-next" }], limit: 50, offset: 50 });

    renderPage();

    expect(await screen.findByText("worker-0")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Next workers" }));
    expect(await screen.findByText("worker-next")).toBeInTheDocument();
    expect(api.listWorkers).toHaveBeenLastCalledWith({ limit: 50, offset: 50 }, expect.any(AbortSignal));
    expect(screen.getByRole("link", { name: "worker-next" })).toHaveAttribute("href", "/workers/worker-next");
  });

  it("shows worker runtime and capabilities in detail", async () => {
    vi.mocked(api.getWorker).mockResolvedValue(worker);

    renderPage("/workers/python-worker-a");

    expect(await screen.findByRole("heading", { name: "python-worker-a" })).toBeInTheDocument();
    expect(screen.getByText("Generation 7")).toBeInTheDocument();
    expect(screen.getByText("agentrix.langgraph.v1")).toBeInTheDocument();
    expect(screen.getByText(/not proof that the operating-system process is alive/i)).toBeInTheDocument();
  });

  it("renders an explicit empty state when there are no registrations", async () => {
    vi.mocked(api.listWorkers).mockResolvedValue({ items: [], limit: 50, offset: 0 });

    renderPage();

    expect(await screen.findByText("No registered workers")).toBeInTheDocument();
  });
});
