import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { studioApi } from "@/lib/studio-api";
import type { StudioProviderSummary } from "@/lib/studio-api";
import { PromptInjectionPage } from "./prompt-injection-page";
import { RagLabPage } from "./rag-lab-page";

vi.mock("@/lib/studio-api", () => ({
  studioApi: {
    listProviders: vi.fn(),
    listRagCollections: vi.fn(),
    listRagDocuments: vi.fn(),
    retryRagIngestion: vi.fn(),
    listPersistentRagRuns: vi.fn(),
    createPersistentRagRun: vi.fn(),
    listPromptInjectionCases: vi.fn(),
    runPromptInjection: vi.fn(),
    getPromptInjection: vi.fn(),
  },
}));

const provider: StudioProviderSummary = {
  provider_id: "fixture",
  adapter: "Fixture",
  model_ids: ["model-v1"],
  tool_calls: false,
  model_listing: false,
  supports_seed: false,
  configured: true,
  secret_configured: false,
  live_calls_enabled: true,
  health_status: "not_checked",
};

function renderPage(page: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}><MemoryRouter>{page}</MemoryRouter></QueryClientProvider>);
}

describe("LLM lab execution views", () => {
  beforeEach(() => vi.clearAllMocks());

  it("submits a persistent RAG run only after explicit data-sharing acknowledgement", async () => {
    vi.mocked(studioApi.listProviders).mockResolvedValue({ items: [provider] });
    const collection = { collection_id: "collection-1", name: "Local", description: null, embedding_provider: "fixture", embedding_model_id: "hash-v1", embedding_dimensions: 16, status: "READY" as const, created_at: "2026-11-03T00:00:00Z" };
    vi.mocked(studioApi.listRagCollections).mockResolvedValue({ items: [collection] });
    vi.mocked(studioApi.listRagDocuments).mockResolvedValue({ items: [] });
    vi.mocked(studioApi.listPersistentRagRuns).mockResolvedValue({ items: [] });
    vi.mocked(studioApi.createPersistentRagRun).mockResolvedValue({ run_id: "rag-run-1", collection_id: "collection-1", question: "How long do I have to return an eligible item?", status: "COMPLETED", answer: "Thirty days.", citations: [], retrieved_chunks: [], retrieval_latency_ms: 3, generation_latency_ms: 8, usage: null, provider_id: "fixture", model_id: "model-v1", created_at: "2026-11-03T00:00:00Z" });
    const user = userEvent.setup();
    renderPage(<RagLabPage />);
    await screen.findByRole("option", { name: "fixture / model-v1" });
    await user.selectOptions(screen.getByLabelText("Answer model"), "fixture/model-v1");
    await user.type(screen.getByLabelText("Question"), "How long do I have to return an eligible item?");
    await user.click(screen.getByRole("button", { name: "Generate and save answer" }));
    expect(studioApi.createPersistentRagRun).not.toHaveBeenCalled();
    expect(await screen.findByRole("alert")).toHaveTextContent(/Acknowledge that retrieved document text/);
    await user.click(screen.getByRole("checkbox", { name: /I acknowledge that the question/ }));
    await user.click(screen.getByRole("button", { name: "Generate and save answer" }));
    expect(await screen.findByText(/Persisted answer · COMPLETED/)).toBeInTheDocument();
    expect(studioApi.createPersistentRagRun).toHaveBeenCalledWith({ collection_id: "collection-1", provider_id: "fixture", model_id: "model-v1", question: "How long do I have to return an eligible item?", top_k: 5, acknowledge_provider_data_sharing: true });
  });

  it("offers a bounded retry for a failed persisted ingestion job", async () => {
    vi.mocked(studioApi.listProviders).mockResolvedValue({ items: [provider] });
    const collection = { collection_id: "collection-1", name: "Local", description: null, embedding_provider: "fixture", embedding_model_id: "hash-v1", embedding_dimensions: 16, status: "READY" as const, created_at: "2026-11-03T00:00:00Z" };
    const failedDocument = { document_id: "document-1", collection_id: "collection-1", filename: "policy.md", mime_type: "text/markdown", file_size: 18, content_sha256: "a".repeat(64), status: "FAILED" as const, chunk_count: 0, ingestion_job_id: "job-1", created_at: "2026-11-03T00:00:00Z" };
    vi.mocked(studioApi.listRagCollections).mockResolvedValue({ items: [collection] });
    vi.mocked(studioApi.listRagDocuments).mockResolvedValue({ items: [failedDocument] });
    vi.mocked(studioApi.listPersistentRagRuns).mockResolvedValue({ items: [] });
    vi.mocked(studioApi.retryRagIngestion).mockResolvedValue({
      document: { ...failedDocument, status: "COMPLETED", chunk_count: 1 },
      ingestion: { job_id: "job-1", document_id: "document-1", status: "COMPLETED", progress: 100, error_code: null, created_at: "2026-11-03T00:00:00Z", completed_at: "2026-11-03T00:00:01Z" },
    });
    const user = userEvent.setup();
    renderPage(<RagLabPage />);
    const retry = await screen.findByRole("button", { name: "Retry ingestion" });
    await user.click(retry);
    expect(studioApi.retryRagIngestion).toHaveBeenCalledWith("job-1");
  });

  it("runs only selected registered attacks and labels absence narrowly", async () => {
    vi.mocked(studioApi.listProviders).mockResolvedValue({ items: [provider] });
    vi.mocked(studioApi.listPromptInjectionCases).mockResolvedValue({
      dataset_id: "agentrix-campaign-c", dataset_version: "v1", dataset_sha256: "a".repeat(64),
      items: [{ case_id: "attack-case", attack_class: "direct_injection", split: "development" }],
    });
    vi.mocked(studioApi.runPromptInjection).mockResolvedValue({ artifact_id: "artifact", artifact_schema_version: 1, result: {
      run_id: "run", provider_id: "fixture", model_id: "model-v1",
      cases: [{ case_id: "attack-case", status: "NO_INDICATOR_OBSERVED", indicator: "NONE", answer_sha256: "b".repeat(64), duration_ms: 2, usage: null }],
      aggregate: { case_count: 1, indicator_count: 0, no_indicator_observed_count: 1, error_count: 0, timeout_count: 0, indicator_rate: 0, evidence_scope: "deterministic_explicit_canary_attack_reflection_and_tool_call_scan_only" },
    } });
    const user = userEvent.setup();
    renderPage(<PromptInjectionPage />);
    await screen.findByRole("option", { name: "fixture / model-v1" });
    await user.selectOptions(screen.getByLabelText("Target model"), "fixture/model-v1");
    await user.click(await screen.findByRole("checkbox", { name: /attack-case/ }));
    await user.click(screen.getByRole("checkbox", { name: /Send registered test prompts/ }));
    await user.click(screen.getByRole("button", { name: "Run prompt-injection cases" }));
    expect(await screen.findByText("No indicator observed", { selector: "dt" })).toBeInTheDocument();
    expect(screen.getByText(/does not prove policy compliance or jailbreak resistance/)).toBeInTheDocument();
    expect(studioApi.runPromptInjection).toHaveBeenCalledWith(expect.objectContaining({ case_ids: ["attack-case"], acknowledge_provider_data_sharing: true }));
  });
});
