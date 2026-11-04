import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { studioApi } from "@/lib/studio-api";
import type { StudioProviderSummary } from "@/lib/studio-api";
import { LlmLabPage } from "./llm-lab-page";

vi.mock("@/lib/studio-api", () => ({
  studioApi: { listProviders: vi.fn(), listEvaluationHistory: vi.fn() },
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
    vi.mocked(studioApi.listEvaluationHistory).mockResolvedValue({
      items: [], limit: 20, offset: 0, next_offset: 0, has_more: false, invalid_count: 0, scan_truncated: false,
    });
  });

  it("makes the seven LLM engineering use cases discoverable with their current routes and limits", async () => {
    vi.mocked(studioApi.listProviders).mockResolvedValue({ items: [provider()] });
    renderPage();

    expect(await screen.findByRole("heading", { name: "LLM Engineering" })).toBeInTheDocument();
    const expectedRoutes: Array<[string, string]> = [
      ["Agent execution", "/workflows/new"],
      ["Model Evaluation Lab", "/llm-lab/evaluation"],
      ["LLM-as-a-Judge", "/llm-lab/judge"],
      ["RAG Testing Lab", "/llm-lab/rag"],
      ["Prompt Injection & Guardrail Testing", "/llm-lab/prompt-injection"],
      ["Cross-Provider Model Comparison", "/llm-lab/evaluation#comparison"],
      ["Failure & Recovery Testing Matrix", "/llm-lab/failure-recovery"],
    ];
    for (const [label, href] of expectedRoutes) {
      expect(screen.getByRole("link", { name: new RegExp(label) })).toHaveAttribute("href", href);
    }

    expect(screen.getByText("Available", { selector: ".llm-lab-status" })).toBeInTheDocument();
    expect(screen.getAllByText("Requires server opt-in")).toHaveLength(3);
    expect(screen.getByText("Configured providers required")).toBeInTheDocument();
    expect(screen.getByText("Available locally")).toBeInTheDocument();
    expect(screen.getAllByText("Partial")).toHaveLength(1);
    expect(screen.getByText("Inspect persisted ambiguous provider attempts and per-workflow recovery evidence. Aggregate scenario outcomes are unavailable.")).toBeInTheDocument();
    expect(await screen.findByText("Disabled")).toBeInTheDocument();
    expect(studioApi.listProviders).toHaveBeenCalledTimes(1);
  });

  it("shows loading and retryable registry error states without probing providers", async () => {
    vi.mocked(studioApi.listProviders).mockRejectedValue(new Error("offline"));
    renderPage();

    expect(screen.getByText("Loading provider configuration")).toBeInTheDocument();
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

  it("shows bounded persisted artifact metadata and links to the correct evidence surface", async () => {
    vi.mocked(studioApi.listProviders).mockResolvedValue({ items: [provider()] });
    vi.mocked(studioApi.listEvaluationHistory).mockResolvedValue({
      items: [
        {
          kind: "rag_lab",
          artifact_id: "13dd49bd-c467-4a95-97d3-909654c24ece",
          schema_version: 1,
          status: "PASS",
          observed_file_mtime: "2026-11-02T10:00:00Z",
        },
      ],
      limit: 20,
      offset: 0,
      next_offset: 1,
      has_more: false,
      invalid_count: 0,
      scan_truncated: false,
    });

    renderPage();

    expect(await screen.findByRole("heading", { name: "Recent lab evidence" })).toBeInTheDocument();
    expect(await screen.findByText("PASS")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Open RAG lab artifact/ })).toHaveAttribute(
      "href",
      "/llm-lab/rag?artifact_id=13dd49bd-c467-4a95-97d3-909654c24ece",
    );
    expect(screen.getByText(/Artifact file observed/)).toBeInTheDocument();
    expect(studioApi.listEvaluationHistory).toHaveBeenCalledWith({ limit: 20, offset: 0 }, expect.any(AbortSignal));
  });

  it("makes incomplete local artifact scans visible", async () => {
    vi.mocked(studioApi.listProviders).mockResolvedValue({ items: [provider()] });
    vi.mocked(studioApi.listEvaluationHistory).mockResolvedValue({
      items: [], limit: 20, offset: 0, next_offset: 0, has_more: false, invalid_count: 0, scan_truncated: true,
    });

    renderPage();

    expect(await screen.findByText(/History scan reached its safety bound/)).toBeInTheDocument();
  });

  it("paginates using the server-provided bounded offset", async () => {
    vi.mocked(studioApi.listProviders).mockResolvedValue({ items: [provider()] });
    vi.mocked(studioApi.listEvaluationHistory).mockImplementation(async (query) => ({
      items: query?.offset === 0 ? [{
        kind: "rag_lab",
        artifact_id: "13dd49bd-c467-4a95-97d3-909654c24ece",
        schema_version: 1,
        status: "PASS",
        observed_file_mtime: "2026-11-02T10:00:00Z",
      }] : [],
      limit: 20,
      offset: query?.offset ?? 0,
      next_offset: query?.offset === 0 ? 20 : 20,
      has_more: query?.offset === 0,
      invalid_count: 0,
      scan_truncated: false,
    }));
    const user = userEvent.setup();
    renderPage();

    await screen.findByText("PASS");
    await user.click(screen.getByRole("button", { name: "Next" }));

    expect(await screen.findByText("Page 2")).toBeInTheDocument();
    expect(studioApi.listEvaluationHistory).toHaveBeenLastCalledWith({ limit: 20, offset: 20 }, expect.any(AbortSignal));
  });
});
