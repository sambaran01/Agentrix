import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { api } from "@/lib/api";
import { SystemPage } from "@/features/system/system-page";

vi.mock("@/lib/api", () => ({
  api: {
    getLive: vi.fn(),
    getReadiness: vi.fn(),
    getVersion: vi.fn(),
  },
}));

function renderPage() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  return render(
    <QueryClientProvider client={client}>
      <SystemPage />
    </QueryClientProvider>,
  );
}

describe("system page", () => {
  beforeEach(() => vi.clearAllMocks());

  it("shows live readiness and the coordinator version without inventing host metrics", async () => {
    vi.mocked(api.getLive).mockResolvedValue({ status: "live" });
    vi.mocked(api.getReadiness).mockResolvedValue({ status: "ready" });
    vi.mocked(api.getVersion).mockResolvedValue({ service: "agentrix-coordinator", version: "0.1.0" });

    renderPage();

    expect(await screen.findByText("Process live")).toBeInTheDocument();
    expect(screen.getByText("Service ready")).toBeInTheDocument();
    expect(screen.getByText("agentrix-coordinator · 0.1.0")).toBeInTheDocument();
    expect(screen.getByText("The coordinator version API does not publish PostgreSQL runtime details.")).toBeInTheDocument();
  });

  it("keeps an unavailable readiness state distinct from process liveness", async () => {
    vi.mocked(api.getLive).mockResolvedValue({ status: "live" });
    vi.mocked(api.getReadiness).mockResolvedValue({ status: "not_ready" });
    vi.mocked(api.getVersion).mockResolvedValue({ service: "agentrix-coordinator", version: "0.1.0" });

    renderPage();

    expect(await screen.findByText("Process live")).toBeInTheDocument();
    expect(screen.getByText("Coordinator not ready")).toBeInTheDocument();
  });

  it("shows coordinator connectivity errors without fabricated runtime values", async () => {
    vi.mocked(api.getLive).mockRejectedValue(new Error("Coordinator request failed (503)"));
    vi.mocked(api.getReadiness).mockRejectedValue(new Error("Coordinator request failed (503)"));
    vi.mocked(api.getVersion).mockResolvedValue({ service: "agentrix-coordinator", version: "0.1.0" });

    renderPage();

    expect(await screen.findByRole("alert")).toHaveTextContent("Coordinator health is unavailable");
    expect(screen.queryByText(/CPU|memory|queue depth/i)).not.toBeInTheDocument();
  });
});
