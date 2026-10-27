import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

const apiMocks = vi.hoisted(() => ({
  getReadiness: vi.fn(),
  getVersion: vi.fn(),
  getConsoleHealth: vi.fn(),
  listConsoleWorkflows: vi.fn(),
}));

vi.mock("@/lib/api", () => ({ api: apiMocks }));

import { ConsoleShell } from "@/app/console-app";

describe("ConsoleShell search", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.getReadiness.mockResolvedValue({ status: "ready" });
    apiMocks.getVersion.mockResolvedValue({ service: "agentrix-coordinator", version: "0.1.0" });
    apiMocks.getConsoleHealth.mockResolvedValue({
      status: "healthy",
      components: Object.fromEntries(["coordinator", "postgres", "pgvector", "redis", "rust_workers", "python_workers"].map(key => [key, { status: "healthy", detail: "Healthy", registered_count: 2, healthy_count: 2 }])) ,
    });
    apiMocks.listConsoleWorkflows.mockResolvedValue({
      items: [{ id: "12345678-1234-1234-1234-123456789abc", name: "research_agent", status: "FAILED" }],
      total: 1,
      has_more: false,
    });
  });

  it("opens from the slash shortcut and searches persisted recent workflow names", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
    render(<QueryClientProvider client={client}><MemoryRouter><ConsoleShell><div>Console content</div></ConsoleShell></MemoryRouter></QueryClientProvider>);
    const input = screen.getByRole("searchbox", { name: "Search the latest 100 workflows" });

    fireEvent.keyDown(window, { key: "/" });
    expect(input).toHaveFocus();
    fireEvent.change(input, { target: { value: "research" } });
    fireEvent.submit(input.closest("form")!);

    await waitFor(() => expect(apiMocks.listConsoleWorkflows).toHaveBeenCalledWith(
      { windowSeconds: 2_592_000, limit: 100 },
      expect.anything(),
    ));
    expect(await screen.findByRole("option", { name: /research_agent/ })).toBeInTheDocument();
  });

  it("marks only Traces active when the shared Workflows path selects the traces view", () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
    render(<QueryClientProvider client={client}><MemoryRouter initialEntries={["/workflows?tab=traces"]}><ConsoleShell><div>Console content</div></ConsoleShell></MemoryRouter></QueryClientProvider>);

    expect(screen.getByRole("link", { name: "Traces" })).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("link", { name: "Workflows" })).not.toHaveAttribute("aria-current", "page");
  });

  it("marks only Simulation Lab active on the workflow creation route", () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
    render(<QueryClientProvider client={client}><MemoryRouter initialEntries={["/workflows/new"]}><ConsoleShell><div>Console content</div></ConsoleShell></MemoryRouter></QueryClientProvider>);

    expect(screen.getByRole("link", { name: "Simulation Lab" })).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("link", { name: "Traces" })).not.toHaveAttribute("aria-current", "page");
  });

  it("keeps expanded service details inside the sidebar and exposes operator identity without a fake menu", () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
    render(<QueryClientProvider client={client}><MemoryRouter><ConsoleShell><div>Console content</div></ConsoleShell></MemoryRouter></QueryClientProvider>);

    fireEvent.click(screen.getByText("Local Engine"));
    const serviceList = document.querySelector<HTMLElement>(".service-list");
    expect(serviceList).not.toBeNull();
    expect(getComputedStyle(serviceList!).position).toBe("static");
    expect(screen.getByText("Local Operator")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Local Operator profile" })).not.toBeInTheDocument();
  });
});
