import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, useLocation, useRoutes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

const apiMocks = vi.hoisted(() => ({
  getReadiness: vi.fn(),
  getVersion: vi.fn(),
  getConsoleHealth: vi.fn(),
  listConsoleWorkflows: vi.fn(),
}));

vi.mock("@/lib/api", () => ({ api: apiMocks }));

import { ConsoleShell } from "@/app/console-app";
import { traceModule } from "@/features/traces/routes";

function LocationText() {
  return <output data-testid="current-path">{useLocation().pathname}</output>;
}

function TraceNavigationHarness() {
  const content = useRoutes([
    { path: "/", element: <h1>Overview test page</h1> },
    ...traceModule.routes,
  ]);
  return <ConsoleShell commands={traceModule.navigation}>{content}</ConsoleShell>;
}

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

  it("opens the command palette with Ctrl+K and navigates by keyboard", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={["/"]}>
          <ConsoleShell commands={[{ label: "Traces", to: "/traces", section: "Observability" }]}>
            <LocationText />
          </ConsoleShell>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    expect(screen.getByRole("dialog", { name: "Navigate Agentrix" })).toBeInTheDocument();
    expect(screen.getByRole("searchbox", { name: "Search pages and recent workflows" })).toHaveFocus();
    fireEvent.keyDown(screen.getByRole("searchbox", { name: "Search pages and recent workflows" }), { key: "Enter" });

    await waitFor(() => expect(screen.getByTestId("current-path")).toHaveTextContent("/traces"));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("closes the command palette with Escape", () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
    render(<QueryClientProvider client={client}><MemoryRouter><ConsoleShell><div>Console content</div></ConsoleShell></MemoryRouter></QueryClientProvider>);
    fireEvent.click(screen.getByRole("button", { name: /Commands/ }));
    fireEvent.keyDown(screen.getByRole("searchbox", { name: "Search pages and recent workflows" }), { key: "Escape" });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("marks Traces active on the independent trace index", () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
    render(<QueryClientProvider client={client}><MemoryRouter initialEntries={["/traces"]}><ConsoleShell><div>Console content</div></ConsoleShell></MemoryRouter></QueryClientProvider>);

    expect(screen.getByRole("link", { name: "Traces" })).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("link", { name: "Workflows" })).not.toHaveAttribute("aria-current", "page");
  });

  it("opens the actual Traces page content from primary navigation", async () => {
    apiMocks.listConsoleWorkflows.mockResolvedValue({ items: [], total: 0, has_more: false });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
    render(<QueryClientProvider client={client}><MemoryRouter initialEntries={["/"]}><TraceNavigationHarness /></MemoryRouter></QueryClientProvider>);
    expect(screen.getByRole("heading", { name: "Overview test page" })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("link", { name: "Traces" }));
    expect(await screen.findByRole("heading", { name: "Traces" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Overview test page" })).not.toBeInTheDocument();
  });

  it("keeps workflow and trace navigation active for their respective detail views", () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
    const { unmount } = render(<QueryClientProvider client={client}><MemoryRouter initialEntries={["/workflows/workflow-42?tab=graph"]}><ConsoleShell><div>Console content</div></ConsoleShell></MemoryRouter></QueryClientProvider>);

    expect(screen.getByRole("link", { name: "Workflows" })).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("link", { name: "Traces" })).not.toHaveAttribute("aria-current", "page");
    unmount();

    render(<QueryClientProvider client={client}><MemoryRouter initialEntries={["/workflows/workflow-42?tab=trace"]}><ConsoleShell><div>Console content</div></ConsoleShell></MemoryRouter></QueryClientProvider>);
    expect(screen.getByRole("link", { name: "Traces" })).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("link", { name: "Workflows" })).not.toHaveAttribute("aria-current", "page");
  });

  it("marks Simulation Lab active on its independent simulation route", () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
    render(<QueryClientProvider client={client}><MemoryRouter initialEntries={["/simulation"]}><ConsoleShell><div>Console content</div></ConsoleShell></MemoryRouter></QueryClientProvider>);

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
