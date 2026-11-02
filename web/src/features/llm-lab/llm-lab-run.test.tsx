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
    getRagLabCapabilities: vi.fn(),
    runRagLab: vi.fn(),
    getRagLab: vi.fn(),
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
  live_calls_enabled: false,
  health_status: "not_checked",
};

function renderPage(page: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}><MemoryRouter>{page}</MemoryRouter></QueryClientProvider>);
}

describe("LLM lab execution views", () => {
  beforeEach(() => vi.clearAllMocks());

  it("runs the RAG form only after explicit data-sharing acknowledgement", async () => {
    vi.mocked(studioApi.listProviders).mockResolvedValue({ items: [provider] });
    vi.mocked(studioApi.getRagLabCapabilities).mockResolvedValue({
      embedding_configured: true,
      embedding_provider: "fixture",
      embedding_model_id: "hash-v1",
      embedding_dimension: 16,
      embedding_evidence_scope: "deterministic_fake_embeddings",
      test_embeddings_enabled: true,
      qdrant_available: true,
      live_provider_calls_enabled: false,
    });
    vi.mocked(studioApi.runRagLab).mockResolvedValue({ artifact_id: "artifact", artifact_schema_version: 1, result: {
      corpus_manifest_digest: "sha256:abc", embedding_provider: "fixture", embedding_model_id: "hash-v1", embedding_dimension: 16,
      embedding_evidence_scope: "deterministic_fake_embeddings", chunk_ids: [], retrieved_document_ids: [],
      retrieval_metrics: { k: 5, status: "UNAVAILABLE", recall_at_k: null, precision_at_k: null, hit_rate_at_k: null, mean_reciprocal_rank: null, ndcg_at_k: null, ranked_unique_document_ids: [], duplicate_count: 0, unjudged_document_ids: [] },
      answer_validation: { passed: false, evidence_scope: "deterministic_fixture_checks", checks: [], retrieved_document_ids: [] },
      citation_ids: [], answer_sha256: "a".repeat(64), latency_seconds: 0.2, usage: null, provider_id: "fixture", model_id: "model-v1",
    } });
    const user = userEvent.setup();
    renderPage(<RagLabPage />);
    await screen.findByRole("option", { name: "fixture / model-v1" });
    await user.selectOptions(screen.getByLabelText("Answer model"), "fixture/model-v1");
    await user.click(screen.getByRole("button", { name: "Run RAG test" }));
    expect(studioApi.runRagLab).not.toHaveBeenCalled();
    await user.click(screen.getByRole("checkbox", { name: /I understand this run sends document text/ }));
    await user.click(screen.getByRole("button", { name: "Run RAG test" }));
    expect(await screen.findByText(/Persisted RAG execution evidence/)).toBeInTheDocument();
    expect(studioApi.runRagLab).toHaveBeenCalledTimes(1);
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
