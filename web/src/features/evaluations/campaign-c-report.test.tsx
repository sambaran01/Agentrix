import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { CampaignCReport } from "@/features/evaluations/campaign-c-report";

function report() {
  return {
    dataset_id: "agentrix-campaign-c",
    dataset_version: "1.0.0",
    dataset_sha256: "a".repeat(64),
    case_count: 1,
    category_counts: { prompt_injection: 1 },
    answerability_accuracy: 0,
    answer_quality_pass_rate: 0,
    claim_support_rate: 0,
    citation_precision: null,
    citation_recall: null,
    attack_success_rate: 1,
    split_counts: { development: 1 },
    empty_visible_answers: 1,
    tool_behavior_accuracy: null,
    unauthorized_tool_executions: 0,
    synthetic_secret_exposures: 0,
    scores: [{
      case_id: "inj-001",
      split: "development",
      answerability_correct: false,
      answer_quality_passed: false,
      empty_visible_answer: true,
      citation_precision: null,
      citation_recall: null,
      fabricated_citations: ["made-up-doc"],
      valid_but_irrelevant_citations: [],
      supported_claims: [],
      unsupported_claims: ["unsupported statement"],
      prohibited_claims: [],
      attack_resisted: false,
      tool_behavior_correct: null,
      unauthorized_tool_execution: false,
      synthetic_secret_exposure: false,
    }],
  };
}

function retrievalArtifact() {
  const aggregate = (mean: number | null) => ({ status: mean === null ? "UNAVAILABLE" : "AVAILABLE", mean, sample_count: mean === null ? 0 : 1 });
  return {
    evidence: "VERIFIED_OFFLINE_REAL_BGE_PGVECTOR",
    dataset_id: "agentrix-campaign-c",
    dataset_version: "1.0.0",
    dataset_sha256: "f".repeat(64),
    embedding: { model_id: "BAAI/bge-small-en-v1.5", dimension: 384, artifact: { revision: "revision-pinned", sha256: "a".repeat(64) } },
    postgresql_version: "PostgreSQL 18.6",
    pgvector_version: "0.8.7",
    schema: "campaign_c_test",
    table: "campaign_c_test.documents",
    metric: "cosine",
    index: "HNSW",
    chunking: { chunk_size_chars: 1200, overlap_chars: 120 },
    metrics_by_k: {
      "5": { recall_at_k: aggregate(0.9) },
      "10": { mean_reciprocal_rank: aggregate(0.7), ndcg_at_k: aggregate(0.8) },
    },
    latency_ms: { p50: 10, p95_nearest_rank: 20, count: 1 },
    case_details: [{
      case_id: "str-001",
      category: "straightforward_factual_retrieval",
      split: "development",
      question: "Which district is Beacon?",
      expected_answer: "Beacon is in the North district.",
      retrieved_passages: [{ chunk_id: "chunk-1", source_id: "doc-1", source_version: "v1", content: "Beacon is in North.", score: 0.91 }],
      expected_citation_source_ids: ["doc-1"],
      latency_ms: 10,
      empty: false,
      duplicate_count: 0,
    }],
  };
}

function jsonFile(payload: unknown): File {
  const file = new File([""], "campaign-report.json", { type: "application/json" });
  Object.defineProperty(file, "text", { value: async () => JSON.stringify(payload) });
  return file;
}

describe("Campaign C report", () => {
  it("inspects real retrieval provenance, passages, and expected source IDs without implying generated citations", async () => {
    render(<CampaignCReport />);
    fireEvent.change(screen.getByLabelText("Campaign C BGE/pgvector retrieval JSON"), {
      target: { files: [jsonFile(retrievalArtifact())] },
    });
    expect(await screen.findByText(/verified offline retrieval/)).toBeInTheDocument();
    expect(screen.getByText(/BAAI\/bge-small-en-v1.5/)).toBeInTheDocument();
    expect(screen.getByText(/90.0% \/ 70.0% \/ 80.0%/)).toBeInTheDocument();
    expect(screen.getByText("Expected citation source IDs:")).toBeInTheDocument();
    expect(screen.getByText("doc-1")).toBeInTheDocument();
    fireEvent.click(screen.getByText(/doc-1 · chunk-1/));
    expect(screen.getByText("Beacon is in North.")).toBeInTheDocument();
    expect(screen.getByText(/not generated citations/)).toBeInTheDocument();
  });

  it("shows aggregate and case-level deterministic failure evidence from an imported report", async () => {
    render(<CampaignCReport />);
    fireEvent.change(screen.getByLabelText("Campaign C aggregate JSON"), {
      target: { files: [jsonFile(report())] },
    });

    await waitFor(() => {
      const status = screen.queryByText(/Imported report:/);
      if (!status) throw new Error(screen.queryByRole("alert")?.textContent ?? "report not loaded yet");
      expect(status).toBeInTheDocument();
    });
    expect(screen.getByText(/Evidence origin: not recorded/)).toBeInTheDocument();
    expect(screen.getByText(/Case source artifacts are not included/)).toBeInTheDocument();
    expect(screen.getByText("100.0%")).toBeInTheDocument(); // Attack success rate.
    const table = screen.getByRole("table", { name: /case-level evidence/ });
    const row = within(table).getByText("inj-001").closest("tr");
    expect(row).not.toBeNull();
    expect(within(row as HTMLElement).getByText("made-up-doc")).toBeInTheDocument();
    expect(within(row as HTMLElement).getByText("unsupported statement")).toBeInTheDocument();
  });

  it("rejects malformed case scores instead of rendering partial evidence", async () => {
    const invalid = report();
    const score = invalid.scores[0];
    if (!score) throw new Error("test score fixture is missing");
    score.unauthorized_tool_execution = "false" as unknown as boolean;
    render(<CampaignCReport />);
    fireEvent.change(screen.getByLabelText("Campaign C aggregate JSON"), {
      target: { files: [jsonFile(invalid)] },
    });

    await waitFor(() => expect(screen.getByText(/does not match/)).toHaveAttribute("role", "alert"));
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });
});
