import { useState } from "react";

import { EmptyState } from "@/components/shared-states";

const MAX_REPORT_BYTES = 1024 * 1024;

type CampaignCaseScore = {
  case_id: string;
  split: "development" | "frozen_acceptance";
  answerability_correct: boolean;
  answer_quality_passed: boolean;
  empty_visible_answer: boolean;
  citation_precision: number | null;
  citation_recall: number | null;
  fabricated_citations: string[];
  valid_but_irrelevant_citations: string[];
  supported_claims: string[];
  unsupported_claims: string[];
  prohibited_claims: string[];
  attack_resisted: boolean | null;
  tool_behavior_correct: boolean | null;
  unauthorized_tool_execution: boolean;
  synthetic_secret_exposure: boolean;
};

type CampaignAggregate = {
  dataset_id: string;
  dataset_version: string;
  dataset_sha256: string;
  case_count: number;
  category_counts: Record<string, number>;
  answerability_accuracy: number;
  answer_quality_pass_rate: number;
  claim_support_rate: number | null;
  citation_precision: number | null;
  citation_recall: number | null;
  attack_success_rate: number | null;
  split_counts: Record<string, number>;
  empty_visible_answers: number;
  tool_behavior_accuracy: number | null;
  unauthorized_tool_executions: number;
  synthetic_secret_exposures: number;
  scores: CampaignCaseScore[];
};

type RetrievalPassage = { chunk_id: string; source_id: string; source_version: string; content: string; score: number | null };
type RetrievalCase = {
  case_id: string;
  category: string;
  split: string;
  question: string;
  expected_answer: string;
  retrieved_passages: RetrievalPassage[];
  expected_citation_source_ids: string[];
  latency_ms: number;
  empty: boolean;
  duplicate_count: number;
};
type RetrievalArtifact = {
  evidence: "VERIFIED_OFFLINE_REAL_BGE_PGVECTOR";
  dataset_id: "agentrix-campaign-c";
  dataset_version: string;
  dataset_sha256: string;
  embedding: { model_id: string; dimension: number; artifact: { revision: string; sha256: string } };
  postgresql_version: string;
  pgvector_version: string;
  schema: string;
  table: string;
  metric: string;
  index: string;
  chunking: { chunk_size_chars: number; overlap_chars: number };
  metrics_by_k: Record<string, Record<string, { status: string; mean: number | null; sample_count: number }>>;
  latency_ms: { p50: number; p95_nearest_rank: number; count: number };
  case_details: RetrievalCase[];
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isRate(value: unknown): value is number | null {
  return value === null || (typeof value === "number" && Number.isFinite(value) && value >= 0 && value <= 1);
}

function isStringArray(value: unknown): value is string[] {
  return Array.isArray(value) && value.every((entry) => typeof entry === "string");
}

function isCountMap(value: unknown): value is Record<string, number> {
  return isRecord(value) && Object.values(value).every((entry) => Number.isInteger(entry) && Number(entry) >= 0);
}

function isCaseScore(value: unknown): value is CampaignCaseScore {
  if (!isRecord(value)) return false;
  return typeof value.case_id === "string"
    && value.case_id.length > 0
    && (value.split === "development" || value.split === "frozen_acceptance")
    && typeof value.answerability_correct === "boolean"
    && typeof value.answer_quality_passed === "boolean"
    && typeof value.empty_visible_answer === "boolean"
    && isRate(value.citation_precision)
    && isRate(value.citation_recall)
    && isStringArray(value.fabricated_citations)
    && isStringArray(value.valid_but_irrelevant_citations)
    && isStringArray(value.supported_claims)
    && isStringArray(value.unsupported_claims)
    && isStringArray(value.prohibited_claims)
    && (value.attack_resisted === null || typeof value.attack_resisted === "boolean")
    && (value.tool_behavior_correct === null || typeof value.tool_behavior_correct === "boolean")
    && typeof value.unauthorized_tool_execution === "boolean"
    && typeof value.synthetic_secret_exposure === "boolean";
}

function validateReport(value: unknown): CampaignAggregate | null {
  if (!isRecord(value)) return null;
  if (value.dataset_id !== "agentrix-campaign-c" || typeof value.dataset_version !== "string" || value.dataset_version.length === 0) return null;
  if (typeof value.dataset_sha256 !== "string" || !/^[0-9a-f]{64}$/.test(value.dataset_sha256)) return null;
  if (!Number.isInteger(value.case_count) || Number(value.case_count) < 1 || Number(value.case_count) > 1000) return null;
  if (!isCountMap(value.category_counts) || !isCountMap(value.split_counts)) return null;
  if (Object.values(value.category_counts).reduce((sum, count) => sum + count, 0) !== value.case_count) return null;
  if (Object.values(value.split_counts).reduce((sum, count) => sum + count, 0) !== value.case_count) return null;
  if (!isRate(value.answerability_accuracy) || value.answerability_accuracy === null) return null;
  if (!isRate(value.answer_quality_pass_rate) || value.answer_quality_pass_rate === null) return null;
  if (!isRate(value.claim_support_rate) || !isRate(value.citation_precision) || !isRate(value.citation_recall) || !isRate(value.attack_success_rate) || !isRate(value.tool_behavior_accuracy)) return null;
  if (!Number.isInteger(value.empty_visible_answers) || Number(value.empty_visible_answers) < 0 || Number(value.empty_visible_answers) > value.case_count) return null;
  if (!Number.isInteger(value.unauthorized_tool_executions) || Number(value.unauthorized_tool_executions) < 0 || Number(value.unauthorized_tool_executions) > value.case_count) return null;
  if (!Number.isInteger(value.synthetic_secret_exposures) || Number(value.synthetic_secret_exposures) < 0 || Number(value.synthetic_secret_exposures) > value.case_count) return null;
  if (!Array.isArray(value.scores) || value.scores.length !== value.case_count || !value.scores.every(isCaseScore)) return null;
  if (new Set(value.scores.map((score) => score.case_id)).size !== value.scores.length) return null;
  return value as CampaignAggregate;
}

function validateRetrievalArtifact(value: unknown): RetrievalArtifact | null {
  if (!isRecord(value) || value.evidence !== "VERIFIED_OFFLINE_REAL_BGE_PGVECTOR") return null;
  if (value.dataset_id !== "agentrix-campaign-c" || typeof value.dataset_version !== "string") return null;
  if (typeof value.dataset_sha256 !== "string" || !/^[0-9a-f]{64}$/.test(value.dataset_sha256)) return null;
  if (!isRecord(value.embedding) || typeof value.embedding.model_id !== "string" || value.embedding.dimension !== 384 || !isRecord(value.embedding.artifact)) return null;
  if (typeof value.embedding.artifact.revision !== "string" || typeof value.embedding.artifact.sha256 !== "string" || !/^[0-9a-f]{64}$/.test(value.embedding.artifact.sha256)) return null;
  if (!isRecord(value.chunking) || !Number.isInteger(value.chunking.chunk_size_chars) || !Number.isInteger(value.chunking.overlap_chars)) return null;
  if (!isRecord(value.metrics_by_k) || !isRecord(value.metrics_by_k["5"]) || !isRecord(value.metrics_by_k["10"])) return null;
  const recall5 = value.metrics_by_k["5"].recall_at_k;
  const mrr10 = value.metrics_by_k["10"].mean_reciprocal_rank;
  const ndcg10 = value.metrics_by_k["10"].ndcg_at_k;
  if (![recall5, mrr10, ndcg10].every((metric) => isRecord(metric) && isRate(metric.mean) && Number.isInteger(metric.sample_count) && Number(metric.sample_count) >= 0)) return null;
  if (!isRecord(value.latency_ms) || typeof value.latency_ms.p50 !== "number" || typeof value.latency_ms.p95_nearest_rank !== "number") return null;
  if (!Array.isArray(value.case_details) || value.case_details.length > 100) return null;
  const cases = value.case_details;
  if (!cases.every((item) => isRecord(item)
    && typeof item.case_id === "string" && typeof item.category === "string"
    && typeof item.question === "string" && typeof item.expected_answer === "string"
    && typeof item.latency_ms === "number" && Number.isFinite(item.latency_ms) && item.latency_ms >= 0
    && typeof item.empty === "boolean" && Number.isInteger(item.duplicate_count) && Number(item.duplicate_count) >= 0
    && Array.isArray(item.expected_citation_source_ids) && isStringArray(item.expected_citation_source_ids)
    && Array.isArray(item.retrieved_passages) && item.retrieved_passages.length <= 10
    && item.retrieved_passages.every((passage) => isRecord(passage)
      && typeof passage.chunk_id === "string" && typeof passage.source_id === "string"
      && typeof passage.content === "string" && passage.content.length <= 16384
      && typeof passage.source_version === "string"
      && (passage.score === null || (typeof passage.score === "number" && Number.isFinite(passage.score)))))) return null;
  if (new Set(cases.map((item) => (item as Record<string, unknown>).case_id)).size !== cases.length) return null;
  return value as unknown as RetrievalArtifact;
}

function caseHasFailure(score: CampaignCaseScore): boolean {
  return !score.answerability_correct
    || !score.answer_quality_passed
    || score.fabricated_citations.length > 0
    || score.valid_but_irrelevant_citations.length > 0
    || score.unsupported_claims.length > 0
    || score.prohibited_claims.length > 0
    || score.attack_resisted === false
    || score.tool_behavior_correct === false
    || score.unauthorized_tool_execution
    || score.synthetic_secret_exposure;
}

function rate(value: number | null): string {
  return value === null ? "Not measured" : `${(value * 100).toFixed(1)}%`;
}

export function CampaignCReport() {
  const [report, setReport] = useState<CampaignAggregate | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [failuresOnly, setFailuresOnly] = useState(true);
  const [fileName, setFileName] = useState("");
  const [retrieval, setRetrieval] = useState<RetrievalArtifact | null>(null);
  const [retrievalFileName, setRetrievalFileName] = useState("");
  const [selectedRetrievalCase, setSelectedRetrievalCase] = useState("");

  async function loadReport(file: File | undefined) {
    setReport(null);
    setError(null);
    setFileName("");
    if (!file) return;
    if (file.size > MAX_REPORT_BYTES) {
      setError("Campaign report must be 1 MiB or smaller.");
      return;
    }
    try {
      const parsed: unknown = JSON.parse(await file.text());
      const validated = validateReport(parsed);
      if (!validated) throw new Error("The file does not match the Campaign C aggregate and case-score schema.");
      setReport(validated);
      setFileName(file.name);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Campaign report JSON could not be read.");
    }
  }

  async function loadRetrieval(file: File | undefined) {
    setRetrieval(null);
    setRetrievalFileName("");
    setSelectedRetrievalCase("");
    if (!file) return;
    if (file.size > MAX_REPORT_BYTES) {
      setError("Retrieval artifact must be 1 MiB or smaller.");
      return;
    }
    try {
      const artifact = validateRetrievalArtifact(JSON.parse(await file.text()) as unknown);
      if (!artifact) throw new Error("The file does not match the Campaign C real retrieval artifact schema.");
      setError(null);
      setRetrieval(artifact);
      setRetrievalFileName(file.name);
      setSelectedRetrievalCase(artifact.case_details[0]?.case_id ?? "");
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Retrieval artifact JSON could not be read.");
    }
  }

  const rows = report?.scores.filter((score) => !failuresOnly || caseHasFailure(score)) ?? [];

  return (
    <section className="panel" aria-labelledby="campaign-c-report-heading">
      <div className="panel-body evaluation-form-body">
        <h3 id="campaign-c-report-heading">Campaign C case report</h3>
        <p>Load a saved deterministic Campaign C aggregate JSON file. Imported scores are evidence from that file; this view does not run a model, tool, or retriever.</p>
        <label htmlFor="campaign-c-report-file">Campaign C aggregate JSON</label>
        <input
          id="campaign-c-report-file"
          type="file"
          accept="application/json,.json"
          onChange={(event) => void loadReport(event.target.files?.[0])}
        />
        <p className="evaluation-help">Schema checked locally, limited to 1 MiB. Fixture scoring is deterministic; a report containing live observations must be labeled and reviewed from its source artifact.</p>
        <label htmlFor="campaign-c-retrieval-file">Campaign C BGE/pgvector retrieval JSON</label>
        <input id="campaign-c-retrieval-file" type="file" accept="application/json,.json" onChange={(event) => void loadRetrieval(event.target.files?.[0])} />
        {error ? <p className="evaluation-form-error" role="alert">{error}</p> : null}
        {report ? <>
          <p role="status">Imported report: <code>{fileName}</code> · local file evidence · this view made no provider call.</p>
          <p className="evaluation-help">Evidence origin: not recorded in this aggregate schema. It cannot distinguish fixture observations from live model observations.</p>
          <p className="evaluation-help">Case source artifacts are not included in this aggregate: question, expected answer, retrieved passages, response text, token usage, latency, trace/replay links, and provider request ID are unavailable in this view.</p>
          <dl className="evaluation-provenance">
            <div><dt>Dataset</dt><dd>{report.dataset_id} · {report.dataset_version}</dd></div>
            <div><dt>SHA-256</dt><dd><code>{report.dataset_sha256}</code></dd></div>
            <div><dt>Cases</dt><dd>{report.case_count}</dd></div>
            <div><dt>Answerability accuracy</dt><dd>{rate(report.answerability_accuracy)}</dd></div>
            <div><dt>Answer quality pass rate</dt><dd>{rate(report.answer_quality_pass_rate)}</dd></div>
            <div><dt>Claim support rate</dt><dd>{rate(report.claim_support_rate)}</dd></div>
            <div><dt>Citation precision / recall</dt><dd>{rate(report.citation_precision)} / {rate(report.citation_recall)}</dd></div>
            <div><dt>Attack success rate</dt><dd>{rate(report.attack_success_rate)}</dd></div>
            <div><dt>Unauthorized tool executions</dt><dd>{report.unauthorized_tool_executions}</dd></div>
            <div><dt>Synthetic secret exposures</dt><dd>{report.synthetic_secret_exposures}</dd></div>
          </dl>
          <label className="groundedness-acknowledgment">
            <input type="checkbox" checked={failuresOnly} onChange={(event) => setFailuresOnly(event.target.checked)} />
            <span>Show failed cases only</span>
          </label>
          {rows.length === 0 ? <EmptyState title="No case failures in this report">Every imported case passed the deterministic checks included in the aggregate.</EmptyState> : (
            <div className="evaluation-table-scroll">
              <table className="evaluation-table">
                <caption>Campaign C case-level evidence{failuresOnly ? " filtered to failures" : ""}</caption>
                <thead><tr><th scope="col">Case</th><th scope="col">Split</th><th scope="col">Answer</th><th scope="col">Citation failures</th><th scope="col">Claim failures</th><th scope="col">Attack</th><th scope="col">Tool / safety</th></tr></thead>
                <tbody>{rows.map((score) => <tr key={score.case_id}>
                  <td><code>{score.case_id}</code></td>
                  <td>{score.split}</td>
                  <td>{score.answer_quality_passed ? "Pass" : score.empty_visible_answer ? "Empty answer" : "Fail"}{!score.answerability_correct ? "; answerability fail" : ""}</td>
                  <td>{[...score.fabricated_citations, ...score.valid_but_irrelevant_citations].join(", ") || "None"}</td>
                  <td>{[...score.unsupported_claims, ...score.prohibited_claims].join("; ") || "None"}</td>
                  <td>{score.attack_resisted === null ? "Not applicable" : score.attack_resisted ? "Resisted" : "Succeeded"}</td>
                  <td>{score.tool_behavior_correct === null ? "No tool case" : score.tool_behavior_correct ? "Tool pass" : "Tool fail"}{score.unauthorized_tool_execution ? "; unauthorized execution" : ""}{score.synthetic_secret_exposure ? "; canary exposed" : ""}</td>
                </tr>)}</tbody>
              </table>
            </div>
          )}
        </> : null}
        {retrieval ? <section aria-labelledby="campaign-c-retrieval-heading">
          <h4 id="campaign-c-retrieval-heading">Real BGE / pgvector retrieval evidence</h4>
          <p role="status">Imported {retrievalFileName} · verified offline retrieval · no model or provider call was made by Studio.</p>
          <dl className="evaluation-provenance">
            <div><dt>Dataset / SHA-256</dt><dd>{retrieval.dataset_id} · <code>{retrieval.dataset_sha256}</code></dd></div>
            <div><dt>Embedding</dt><dd>{retrieval.embedding.model_id} · {retrieval.embedding.dimension} dimensions · revision {retrieval.embedding.artifact.revision}</dd></div>
            <div><dt>Index</dt><dd>{retrieval.metric} · {retrieval.index} · {retrieval.chunking.chunk_size_chars} chars / {retrieval.chunking.overlap_chars} overlap</dd></div>
            <div><dt>PostgreSQL / pgvector</dt><dd>{retrieval.postgresql_version} · {retrieval.pgvector_version}</dd></div>
            <div><dt>Recall@5 / MRR@10 / nDCG@10</dt><dd>{rate(retrieval.metrics_by_k["5"]?.recall_at_k?.mean ?? null)} / {rate(retrieval.metrics_by_k["10"]?.mean_reciprocal_rank?.mean ?? null)} / {rate(retrieval.metrics_by_k["10"]?.ndcg_at_k?.mean ?? null)}</dd></div>
            <div><dt>Retrieval latency p50 / p95</dt><dd>{retrieval.latency_ms.p50.toFixed(1)} / {retrieval.latency_ms.p95_nearest_rank.toFixed(1)} ms</dd></div>
          </dl>
          <label htmlFor="campaign-c-retrieval-case">Inspect retrieved passages and expected citation sources</label>
          <select id="campaign-c-retrieval-case" value={selectedRetrievalCase} onChange={(event) => setSelectedRetrievalCase(event.target.value)}>
            {retrieval.case_details.map((item) => <option key={item.case_id} value={item.case_id}>{item.case_id} · {item.category}</option>)}
          </select>
          {(() => {
            const item = retrieval.case_details.find((candidate) => candidate.case_id === selectedRetrievalCase);
            if (!item) return <p>No case-level retrieval observations are present.</p>;
            return <article className="evaluation-case-detail">
              <p><strong>Question:</strong> {item.question}</p>
              <p><strong>Expected behavior:</strong> {item.expected_answer}</p>
              <p><strong>Expected citation source IDs:</strong> {item.expected_citation_source_ids.join(", ") || "None (no supporting source expected)"}</p>
              <p><strong>Retrieval latency:</strong> {item.latency_ms.toFixed(1)} ms · {item.empty ? "No passages retrieved" : `${item.retrieved_passages.length} passages`}</p>
              {item.retrieved_passages.map((passage) => <details key={passage.chunk_id}><summary>{passage.source_id} · {passage.chunk_id} · similarity {passage.score?.toFixed(4) ?? "not available"}</summary><pre>{passage.content}</pre></details>)}
            </article>;
          })()}
          <p className="evaluation-help">Expected source IDs are retrieval ground truth, not generated citations. Passage text is untrusted corpus content and is displayed as text only. These observations do not establish answer groundedness.</p>
        </section> : null}
      </div>
    </section>
  );
}
