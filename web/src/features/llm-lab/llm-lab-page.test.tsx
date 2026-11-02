import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { studioApi } from "@/lib/studio-api";
import type { StudioProviderSummary } from "@/lib/studio-api";
import { LlmLabPage } from "./llm-lab-page";

vi.mock("@/lib/studio-api", () => ({
  studioApi: { listProviders: vi.fn() },
}));

function provider(overrides: Partial<StudioProviderSummary> = {}): StudioProviderSummary {
  return {
    provider_id: "openai",
    adapter: "OpenAI adapter",
    model_ids: ["gpt-test"],
    tool_calls: false,
    model_listing: true,
    supports_seed: false,
    configured: true,
    secret_configured: true,
    live_calls_enabled: false,
    health_status: "not_checked",
    ...overrides,
  };
}

function renderPage() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter><LlmLabPage /></MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("LLM engineering hub", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("makes the seven LLM engineering use cases discoverable with their current routes and limits", async () => {
    vi.mocked(studioApi.listProviders).mockResolvedValue({ items: [provider()] });
    renderPage();

    expect(await screen.findByRole("heading", { name: "LLM Engineering" })).toBeInTheDocument();
    const expectedRoutes: Array<[string, string]> = [
      ["Agent execution", "/workflows/new"],
      ["Model Evaluation Lab", "/evaluations?mode=rag"],
      ["LLM-as-a-Judge", "/evaluations?mode=groundedness"],
      ["RAG Testing Lab", "/llm-lab/rag"],
      ["Prompt Injection & Guardrail Testing", "/llm-lab/prompt-injection"],
      ["Cross-Provider Model Comparison", "/evaluations?mode=comparison"],
      ["Failure & Recovery Testing Matrix", "/simulation"],
    ];
    for (const [label, href] of expectedRoutes) {
      expect(screen.getByRole("link", { name: new RegExp(label) })).toHaveAttribute("href", href);
    }

    expect(screen.getByText("Available", { selector: ".llm-lab-status" })).toBeInTheDocument();
    expect(screen.getAllByText("Requires server opt-in")).toHaveLength(3);
    expect(screen.getByText("Configured providers required")).toBeInTheDocument();
    expect(screen.getAllByText("Partial")).toHaveLength(2);
    expect(await screen.findByText("Disabled")).toBeInTheDocument();
    expect(studioApi.listProviders).toHaveBeenCalledTimes(1);
  });

  it("shows loading and retryable registry error states without probing providers", async () => {
    vi.mocked(studioApi.listProviders).mockRejectedValue(new Error("offline"));
    renderPage();

    expect(screen.getByRole("status")).toHaveTextContent("Loading provider configuration");
    await screen.findByRole("alert");
    expect(screen.getByRole("alert")).toHaveTextContent("Provider configuration is unavailable");
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
    expect(studioApi.listProviders).toHaveBeenCalledTimes(1);
  });

  it("distinguishes an empty registry and keeps workflow cards keyboard reachable", async () => {
    vi.mocked(studioApi.listProviders).mockResolvedValue({ items: [] });
    const user = userEvent.setup();
    renderPage();

    expect(await screen.findByText("No provider adapters are registered.")).toBeInTheDocument();
    const firstCard = screen.getByRole("link", { name: /Agent execution/ });
    await user.tab();
    expect(firstCard).toHaveFocus();
    expect(studioApi.listProviders).toHaveBeenCalledTimes(1);
  });
});
