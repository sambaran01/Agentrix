import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { studioApi } from "@/lib/studio-api";
import type { StudioProviderPage } from "@/lib/studio-api";
import { EvaluationWorkbench } from "@/features/evaluations/evaluation-workbench";

vi.mock("@/lib/studio-api", () => ({
  studioApi: {
    listProviders: vi.fn(),
    evaluateRag: vi.fn(),
    getRagEvaluation: vi.fn(),
    evaluateGroundedness: vi.fn(),
    getGroundedness: vi.fn(),
    compare: vi.fn(),
    getComparison: vi.fn(),
  },
}));

const providers: StudioProviderPage = {
  items: [
    {
      provider_id: "openai",
      adapter: "openai-chat-completions",
      model_ids: ["gpt-test"],
      tool_calls: true,
      model_listing: false,
      supports_seed: true,
      configured: true,
      secret_configured: true,
      live_calls_enabled: true,
      health_status: "not_checked" as const,
    },
    {
      provider_id: "ollama",
      adapter: "ollama-local",
      model_ids: ["local-test"],
      tool_calls: false,
      model_listing: true,
      supports_seed: false,
      configured: true,
      secret_configured: false,
      live_calls_enabled: false,
      health_status: "not_checked" as const,
    },
  ],
};

const ragResponse = {
  artifact_id: "11111111-1111-4111-8111-111111111111",
  artifact_schema_version: 1 as const,
  result: {
    schema_version: 1 as const,
    evaluator_version: "rag-dataset-v1",
    dataset_id: "support-queries",
    dataset_version: "v3",
    corpus_version: "corpus-17",
    k: 3,
    sample_count: 1,
    examples: [
      {
        query_id: "q-1",
        retrieval: {
          k: 3,
          status: "AVAILABLE" as const,
          recall_at_k: 1,
          precision_at_k: 0.333,
          hit_rate_at_k: 1,
          mean_reciprocal_rank: 1,
          ndcg_at_k: 1,
          ranked_unique_document_ids: ["doc-1"],
          duplicate_count: 0,
          unjudged_document_ids: [],
        },
        retrieval_latency_ms: 18,
        answer_passed: false,
        citation_valid: false,
        failed_answer_checks: ["required_citations"],
        unavailable_answer_checks: [],
      },
    ],
    recall_at_k: { status: "AVAILABLE" as const, sample_count: 1, unavailable_count: 0, mean: 1, p50: 1, p95: 1, p99: 1, evidence_scope: "observed_rankings" },
    precision_at_k: { status: "AVAILABLE" as const, sample_count: 1, unavailable_count: 0, mean: 0.333, p50: 0.333, p95: 0.333, p99: 0.333, evidence_scope: "observed_rankings" },
    hit_rate_at_k: { status: "AVAILABLE" as const, sample_count: 1, unavailable_count: 0, mean: 1, p50: 1, p95: 1, p99: 1, evidence_scope: "observed_rankings" },
    mean_reciprocal_rank: { status: "AVAILABLE" as const, sample_count: 1, unavailable_count: 0, mean: 1, p50: 1, p95: 1, p99: 1, evidence_scope: "observed_rankings" },
    ndcg_at_k: { status: "AVAILABLE" as const, sample_count: 1, unavailable_count: 0, mean: 1, p50: 1, p95: 1, p99: 1, evidence_scope: "observed_rankings" },
    retrieval_latency_ms: { status: "AVAILABLE" as const, sample_count: 1, unavailable_count: 0, mean: 18, p50: 18, p95: 18, p99: 18, evidence_scope: "observed_retrieval_latency" },
    citation_validity: { status: "AVAILABLE" as const, sample_count: 1, unavailable_count: 0, mean: 0, p50: 0, p95: 0, p99: 0, evidence_scope: "deterministic_fixture_checks" },
  },
};

const comparisonResponse = {
  artifact_id: "22222222-2222-4222-8222-222222222222",
  artifact_schema_version: 1 as const,
  comparison: {
    schema_version: 1 as const,
    evaluator_version: "comparison-v1",
    comparison_id: "cmp-1",
    status: "PARTIAL" as const,
    started_at: "2026-10-27T10:00:00Z",
    ended_at: "2026-10-27T10:00:02Z",
    dataset_id: "qa-set",
    dataset_version: "v2",
    corpus_version: null,
    rag_k: 5,
    dataset_sha256: `sha256:${"a".repeat(64)}`,
    config_sha256: `sha256:${"b".repeat(64)}`,
    config_summary: { trials: 1 },
    trials: 1,
    sample_count: 1,
    expected_call_count: 2,
    attempted_call_count: 2,
    uncertainty_label: "single_observation" as const,
    interpretation_note: "One trial; interpret as a bounded observation.",
    targets: [
      {
        target: { provider_id: "openai", model_id: "gpt-test", supports_seed: true },
        status: "PARTIAL" as const,
        expected_call_count: 1,
        attempted_call_count: 1,
        failure_count: 0,
        samples: [{ sample_id_sha256: `sha256:${"c".repeat(64)}`, trial_index: 1, outcome_status: "COMPLETED", failure_category: null, task_passed: true, assertion_passed: true, structured_output_valid: null, tool_call_correct: null, latency_ms: 110, usage_status: "UNAVAILABLE", usage: null }],
        task_pass_rate: { status: "AVAILABLE" as const, sample_count: 1, unavailable_count: 0, mean: 1, p50: 1, p95: 1, p99: 1 },
        assertion_pass_rate: { status: "AVAILABLE" as const, sample_count: 1, unavailable_count: 0, mean: 1, p50: 1, p95: 1, p99: 1 },
        structured_output_validity: { status: "UNAVAILABLE" as const, sample_count: 0, unavailable_count: 1, mean: null, p50: null, p95: null, p99: null },
        tool_call_correctness: { status: "UNAVAILABLE" as const, sample_count: 0, unavailable_count: 1, mean: null, p50: null, p95: null, p99: null },
        latency_ms: { status: "AVAILABLE" as const, sample_count: 1, unavailable_count: 0, mean: 110, p50: 110, p95: 110, p99: 110 },
        usage: {},
        cost: {},
        rag_metrics: null,
      },
      {
        target: { provider_id: "local-lab", model_id: "fixture-a", supports_seed: false },
        status: "PARTIAL" as const,
        expected_call_count: 1,
        attempted_call_count: 1,
        failure_count: 1,
        samples: [{ sample_id_sha256: `sha256:${"d".repeat(64)}`, trial_index: 1, outcome_status: "PROVIDER_ERROR", failure_category: "provider_timeout", task_passed: null, assertion_passed: null, structured_output_valid: null, tool_call_correct: null, latency_ms: null, usage_status: "UNAVAILABLE", usage: null }],
        task_pass_rate: { status: "UNAVAILABLE" as const, sample_count: 0, unavailable_count: 1, mean: null, p50: null, p95: null, p99: null },
        assertion_pass_rate: { status: "UNAVAILABLE" as const, sample_count: 0, unavailable_count: 1, mean: null, p50: null, p95: null, p99: null },
        structured_output_validity: { status: "UNAVAILABLE" as const, sample_count: 0, unavailable_count: 1, mean: null, p50: null, p95: null, p99: null },
        tool_call_correctness: { status: "UNAVAILABLE" as const, sample_count: 0, unavailable_count: 1, mean: null, p50: null, p95: null, p99: null },
        latency_ms: { status: "UNAVAILABLE" as const, sample_count: 0, unavailable_count: 1, mean: null, p50: null, p95: null, p99: null },
        usage: {},
        cost: {},
        rag_metrics: null,
      },
    ],
  },
};

const groundednessResponse = {
  artifact_id: "33333333-3333-4333-8333-333333333333",
  artifact_schema_version: 1 as const,
  result: {
    schema_version: 1 as const,
    status: "AVAILABLE" as const,
    kind: "groundedness" as const,
    provider_id: "openai",
    model_id: "gpt-test",
    provider_model_id: "gpt-test-2026-10",
    rubric_id: "agentrix-groundedness",
    rubric_version: "1",
    prompt_version: "agentrix-rag-judge-v1",
    dataset_id: "policy-qa",
    dataset_version: "v4",
    corpus_version: "corpus-9",
    score: 4,
    label: "fully_supported",
    usage: { input_tokens: 210, output_tokens: 20, total_tokens: 230 },
    cost_usd: null,
    cost_evidence_source: null,
    error_category: null,
    raw_response: null,
  },
};

const ragDataset = JSON.stringify({
  dataset_id: "support-queries",
  dataset_version: "v3",
  corpus_version: "corpus-17",
  k: 3,
  samples: [{ query_id: "q-1", ranked_document_ids: ["doc-1", "doc-2"], relevance: { "doc-1": 3 }, retrieval_latency_ms: 18 }],
});

const comparisonDataset = JSON.stringify({
  schema_version: 1,
  dataset_id: "qa-set",
  dataset_version: "v2",
  samples: [{ sample_id: "case-1", messages: [{ role: "user", content: "Explain the policy." }] }],
});

const groundedEvidence = JSON.stringify([
  { document_id: "policy-1", content: "The return window is thirty days.", metadata: { version: "published" } },
]);

function renderWorkbench(initialMode: "rag" | "groundedness" | "comparison" | "campaign-c" = "rag", initialArtifactId = "") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  return render(<QueryClientProvider client={client}><EvaluationWorkbench initialMode={initialMode} initialArtifactId={initialArtifactId} /></QueryClientProvider>);
}

describe("evaluation workbench", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(studioApi.listProviders).mockResolvedValue(providers);
  });

  it("validates deterministic RAG input and renders actual metrics, provenance, and per-example failures", async () => {
    vi.mocked(studioApi.evaluateRag).mockResolvedValue(ragResponse);
    renderWorkbench();

    fireEvent.change(screen.getByLabelText("RAG dataset JSON"), { target: { value: "{" } });
    fireEvent.click(screen.getByRole("button", { name: "Evaluate supplied RAG evidence" }));
    expect(await screen.findByText(/valid JSON object/i)).toBeInTheDocument();
    expect(studioApi.evaluateRag).not.toHaveBeenCalled();

    fireEvent.change(screen.getByLabelText("RAG dataset JSON"), { target: { value: ragDataset } });
    fireEvent.click(screen.getByRole("button", { name: "Evaluate supplied RAG evidence" }));

    expect(await screen.findByText("rag-dataset-v1")).toBeInTheDocument();
    expect(screen.getByText("corpus-17")).toBeInTheDocument();
    expect(screen.getByText(/required_citations \(failed\)/)).toBeInTheDocument();
    expect(screen.getByRole("table", { name: /RAG metric results/i })).toBeInTheDocument();
    expect(screen.getByRole("img", { name: /RAG quality metrics from returned evaluation/i })).toBeInTheDocument();
    expect(screen.getByText(/semantic groundedness judge: unavailable/i)).toBeInTheDocument();
    expect(studioApi.evaluateRag).toHaveBeenCalledWith({
      dataset_id: "support-queries",
      dataset_version: "v3",
      corpus_version: "corpus-17",
      k: 3,
      samples: [{ query_id: "q-1", ranked_document_ids: ["doc-1", "doc-2"], relevance: { "doc-1": 3 }, retrieval_latency_ms: 18 }],
    });
  });

  it("loads a persisted RAG evaluation from a history link without rerunning evaluation", async () => {
    vi.mocked(studioApi.getRagEvaluation).mockResolvedValue(ragResponse);
    renderWorkbench("rag", ragResponse.artifact_id);

    expect(screen.getByLabelText("Artifact ID")).toHaveValue(ragResponse.artifact_id);
    fireEvent.click(screen.getByRole("button", { name: "Load RAG artifact" }));

    expect(await screen.findByText("rag-dataset-v1")).toBeInTheDocument();
    expect(studioApi.getRagEvaluation).toHaveBeenCalledWith(ragResponse.artifact_id);
    expect(studioApi.evaluateRag).not.toHaveBeenCalled();
  });

  it("loads a persisted model comparison from a history link without provider calls", async () => {
    vi.mocked(studioApi.getComparison).mockResolvedValue(comparisonResponse);
    renderWorkbench("comparison", comparisonResponse.artifact_id);

    expect(screen.getByLabelText("Artifact ID")).toHaveValue(comparisonResponse.artifact_id);
    fireEvent.click(screen.getByRole("button", { name: "Load comparison artifact" }));

    expect(await screen.findByText("Returned model comparison")).toBeInTheDocument();
    expect(studioApi.getComparison).toHaveBeenCalledWith(comparisonResponse.artifact_id);
    expect(studioApi.compare).not.toHaveBeenCalled();
  });

  it("restricts model choices to the provider registry and gates comparisons without server opt-in", async () => {
    renderWorkbench();
    fireEvent.click(screen.getByRole("button", { name: "Multi-model comparison" }));

    const ollamaChoice = await screen.findByLabelText(/ollama \/ local-test/);
    expect(screen.getByLabelText(/openai \/ gpt-test/)).toBeInTheDocument();
    expect(ollamaChoice).toBeDisabled();
    expect(screen.getByText(/server has not enabled live provider calls/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Run bounded comparison" })).toBeDisabled();
    expect(studioApi.compare).not.toHaveBeenCalled();
  });

  it("submits a bounded comparison using registry targets and renders real failed-case evidence", async () => {
    vi.mocked(studioApi.listProviders).mockResolvedValue({
      items: [
        providers.items[0]!,
        { ...providers.items[1]!, provider_id: "local-lab", adapter: "local-fixture", model_ids: ["fixture-a"], live_calls_enabled: true },
      ],
    });
    vi.mocked(studioApi.compare).mockResolvedValue(comparisonResponse);
    renderWorkbench();
    fireEvent.click(screen.getByRole("button", { name: "Multi-model comparison" }));

    fireEvent.click(await screen.findByLabelText(/openai \/ gpt-test/));
    fireEvent.click(screen.getByLabelText(/local-lab \/ fixture-a/));
    fireEvent.change(screen.getByLabelText("Comparison dataset JSON"), { target: { value: comparisonDataset } });
    fireEvent.change(screen.getByLabelText("Temperature (optional)"), { target: { value: "0.4" } });
    fireEvent.change(screen.getByLabelText("Top-p (optional)"), { target: { value: "0.8" } });
    fireEvent.click(screen.getByRole("button", { name: "Run bounded comparison" }));

    expect(await screen.findByText("provider_timeout")).toBeInTheDocument();
    expect(screen.getByText(/single observation/i)).toBeInTheDocument();
    expect(screen.getByText(/sha256:[c]+/i)).toBeInTheDocument();
    expect(screen.getByRole("table", { name: /openai gpt-test comparison metrics/i })).toBeInTheDocument();
    expect(screen.getByRole("img", { name: /comparison metric chart from returned results/i })).toBeInTheDocument();
    await waitFor(() => expect(studioApi.compare).toHaveBeenCalledWith(expect.objectContaining({
      dataset: expect.objectContaining({ dataset_id: "qa-set", dataset_version: "v2", samples: [{ sample_id: "case-1", messages: [{ role: "user", content: "Explain the policy." }] }] }),
      targets: [{ provider_id: "openai", model_id: "gpt-test", supports_seed: true }, { provider_id: "local-lab", model_id: "fixture-a", supports_seed: false }],
      config: expect.objectContaining({ trials: 1, base_seed: 0, request_timeout_seconds: 30, generation_parameters: { max_tokens: 256, temperature: 0.4, top_p: 0.8 } }),
    })));
  });

  it("requires live opt-in and explicit cost acknowledgment for groundedness, then renders returned judge evidence", async () => {
    vi.mocked(studioApi.evaluateGroundedness).mockResolvedValue(groundednessResponse);
    renderWorkbench();
    fireEvent.click(screen.getByRole("button", { name: "Groundedness judge" }));

    const providerSelect = await screen.findByLabelText("Judge provider/model");
    expect(within(providerSelect).getByRole("option", { name: /ollama \/ local-test/ })).toBeDisabled();
    fireEvent.change(providerSelect, { target: { value: JSON.stringify(["openai", "gpt-test"]) } });
    fireEvent.change(screen.getByLabelText("Dataset ID"), { target: { value: "policy-qa" } });
    fireEvent.change(screen.getByLabelText("Dataset version"), { target: { value: "v4" } });
    fireEvent.change(screen.getByLabelText("Corpus version"), { target: { value: "corpus-9" } });
    fireEvent.change(screen.getByLabelText("Query"), { target: { value: "When can I return an item?" } });
    fireEvent.change(screen.getByLabelText("Candidate answer"), { target: { value: "Items may be returned within thirty days." } });
    fireEvent.change(screen.getByLabelText("Evidence documents JSON"), { target: { value: groundedEvidence } });

    const submit = screen.getByRole("button", { name: "Run groundedness judge" });
    expect(submit).toBeDisabled();
    expect(studioApi.evaluateGroundedness).not.toHaveBeenCalled();
    fireEvent.click(screen.getByLabelText(/I understand this fixed judge prompt sends the query/i));
    expect(submit).toBeEnabled();
    fireEvent.click(submit);

    expect(await screen.findByText("agentrix-groundedness")).toBeInTheDocument();
    expect(screen.getByText("fully_supported")).toBeInTheDocument();
    expect(screen.getByText("gpt-test-2026-10")).toBeInTheDocument();
    expect(screen.getByText(/raw response unavailable by design/i)).toBeInTheDocument();
    expect(studioApi.evaluateGroundedness).toHaveBeenCalledWith({
      provider_id: "openai",
      model_id: "gpt-test",
      dataset_id: "policy-qa",
      dataset_version: "v4",
      corpus_version: "corpus-9",
      query: "When can I return an item?",
      candidate_answer: "Items may be returned within thirty days.",
      evidence: [{ document_id: "policy-1", content: "The return window is thirty days.", metadata: { version: "published" } }],
    });
  });

  it("loads an existing groundedness artifact without a provider call", async () => {
    vi.mocked(studioApi.getGroundedness).mockResolvedValue(groundednessResponse);
    renderWorkbench();
    fireEvent.click(screen.getByRole("button", { name: "Groundedness judge" }));
    fireEvent.change(await screen.findByLabelText("Artifact ID"), { target: { value: groundednessResponse.artifact_id } });
    fireEvent.click(screen.getByRole("button", { name: "Load artifact" }));

    expect(await screen.findByText("agentrix-groundedness")).toBeInTheDocument();
    expect(studioApi.getGroundedness).toHaveBeenCalledWith(groundednessResponse.artifact_id);
    expect(studioApi.evaluateGroundedness).not.toHaveBeenCalled();
  });

  it("exports the returned groundedness artifact without raw query or candidate answer", async () => {
    vi.mocked(studioApi.evaluateGroundedness).mockResolvedValue(groundednessResponse);
    const exportedBlobs: Blob[] = [];
    const createObjectURL = vi.fn((blob: Blob) => {
      exportedBlobs.push(blob);
      return "blob:groundedness-artifact";
    });
    vi.stubGlobal("URL", { ...URL, createObjectURL, revokeObjectURL: vi.fn() });
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
    renderWorkbench();
    fireEvent.click(screen.getByRole("button", { name: "Groundedness judge" }));
    fireEvent.change(await screen.findByLabelText("Judge provider/model"), { target: { value: JSON.stringify(["openai", "gpt-test"]) } });
    fireEvent.change(screen.getByLabelText("Dataset ID"), { target: { value: "policy-qa" } });
    fireEvent.change(screen.getByLabelText("Dataset version"), { target: { value: "v4" } });
    fireEvent.change(screen.getByLabelText("Corpus version"), { target: { value: "corpus-9" } });
    fireEvent.change(screen.getByLabelText("Query"), { target: { value: "PRIVATE QUERY SHOULD NOT EXPORT" } });
    fireEvent.change(screen.getByLabelText("Candidate answer"), { target: { value: "PRIVATE ANSWER SHOULD NOT EXPORT" } });
    fireEvent.change(screen.getByLabelText("Evidence documents JSON"), { target: { value: groundedEvidence } });
    fireEvent.click(screen.getByLabelText(/I understand this fixed judge prompt sends the query/i));
    fireEvent.click(screen.getByRole("button", { name: "Run groundedness judge" }));
    fireEvent.click(await screen.findByRole("button", { name: /export groundedness artifact/i }));

    const exported = await exportedBlobs[0]!.text();
    expect(exported).toContain(groundednessResponse.artifact_id);
    expect(exported).toContain('"artifact_schema_version": 1');
    expect(exported).not.toContain("PRIVATE QUERY SHOULD NOT EXPORT");
    expect(exported).not.toContain("PRIVATE ANSWER SHOULD NOT EXPORT");
    expect(JSON.parse(exported).result.raw_response).toBeNull();
    expect(click).toHaveBeenCalled();
    click.mockRestore();
    vi.unstubAllGlobals();
  });

  it("exports only an actual returned versioned artifact", async () => {
    vi.mocked(studioApi.evaluateRag).mockResolvedValue(ragResponse);
    const exportedBlobs: Blob[] = [];
    const createObjectURL = vi.fn((blob: Blob) => {
      exportedBlobs.push(blob);
      return "blob:test-artifact";
    });
    const revokeObjectURL = vi.fn();
    vi.stubGlobal("URL", { ...URL, createObjectURL, revokeObjectURL });
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
    renderWorkbench();

    fireEvent.change(screen.getByLabelText("RAG dataset JSON"), { target: { value: ragDataset } });
    fireEvent.click(screen.getByRole("button", { name: "Evaluate supplied RAG evidence" }));
    fireEvent.click(await screen.findByRole("button", { name: /export returned artifact/i }));

    expect(createObjectURL).toHaveBeenCalledWith(expect.any(Blob));
    expect(exportedBlobs).toHaveLength(1);
    expect(await exportedBlobs[0]!.text()).toContain(ragResponse.artifact_id);
    expect(await exportedBlobs[0]!.text()).toContain('"artifact_schema_version": 1');
    expect(click).toHaveBeenCalled();
    expect(screen.getByRole("button", { name: /export returned artifact \(schema version 1\)/i })).toBeInTheDocument();
    click.mockRestore();
    vi.unstubAllGlobals();
  });

  it("shows an API failure without rendering a success-shaped evaluation", async () => {
    vi.mocked(studioApi.evaluateRag).mockRejectedValue(new Error("Studio API request failed (503)"));
    renderWorkbench();
    fireEvent.change(screen.getByLabelText("RAG dataset JSON"), { target: { value: ragDataset } });
    fireEvent.click(screen.getByRole("button", { name: "Evaluate supplied RAG evidence" }));

    expect(await screen.findByText(/Studio API request failed \(503\)/)).toBeInTheDocument();
    expect(screen.queryByText("Returned deterministic RAG evaluation")).not.toBeInTheDocument();
    expect(studioApi.evaluateRag).toHaveBeenCalledTimes(1);
  });

  it("rejects comparison workloads above the server call bound before making a request", async () => {
    vi.mocked(studioApi.listProviders).mockResolvedValue({
      items: [
        providers.items[0]!,
        { ...providers.items[1]!, provider_id: "local-lab", adapter: "local-fixture", model_ids: ["fixture-a"], live_calls_enabled: true },
      ],
    });
    renderWorkbench();
    fireEvent.click(screen.getByRole("button", { name: "Multi-model comparison" }));
    fireEvent.click(await screen.findByLabelText(/openai \/ gpt-test/));
    fireEvent.click(screen.getByLabelText(/local-lab \/ fixture-a/));
    fireEvent.change(screen.getByLabelText("Comparison dataset JSON"), { target: { value: JSON.stringify({
      schema_version: 1,
      dataset_id: "large-set",
      dataset_version: "v1",
      samples: Array.from({ length: 50 }, (_, index) => ({ sample_id: `case-${index}`, messages: [{ role: "user", content: "Question" }] })),
    }) } });
    fireEvent.change(screen.getByLabelText("Trials (1–10)"), { target: { value: "10" } });
    fireEvent.click(screen.getByRole("button", { name: "Run bounded comparison" }));

    expect(await screen.findByText(/more than 100 provider calls/i)).toBeInTheDocument();
    expect(studioApi.compare).not.toHaveBeenCalled();
  });
});
