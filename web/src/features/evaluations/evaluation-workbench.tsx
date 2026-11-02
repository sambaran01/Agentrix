import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";

import { ErrorState, LoadingState } from "@/components/shared-states";
import { CampaignCReport } from "@/features/evaluations/campaign-c-report";
import { studioApi } from "@/lib/studio-api";
import type {
  StudioComparisonRequest,
  StudioComparisonResponse,
  StudioGroundednessRequest,
  StudioGroundednessResponse,
  StudioMetricAggregate,
  StudioProviderSummary,
  StudioRagEvaluationRequest,
  StudioRagEvaluationResponse,
} from "@/lib/studio-api";

type WorkbenchMode = "rag" | "groundedness" | "comparison" | "campaign-c";
type ResultArtifact = StudioRagEvaluationResponse | StudioComparisonResponse | StudioGroundednessResponse;

const MAX_DATASET_BYTES = 512 * 1024;
const MAX_COMPARISON_CALLS = 100;
const MAX_EXPORT_BYTES = 1024 * 1024;
const MAX_GROUNDEDNESS_EVIDENCE_BYTES = 48 * 1024;

const RAG_METRICS = [
  ["recall_at_k", "Recall@k"],
  ["precision_at_k", "Precision@k"],
  ["hit_rate_at_k", "Hit rate@k"],
  ["mean_reciprocal_rank", "MRR"],
  ["ndcg_at_k", "nDCG@k"],
  ["retrieval_latency_ms", "Retrieval latency (ms)"],
  ["citation_validity", "Citation validity"],
] as const;

const COMPARISON_METRICS = [
  ["task_pass_rate", "Task pass rate"],
  ["assertion_pass_rate", "Assertion pass rate"],
  ["structured_output_validity", "Structured output validity"],
  ["tool_call_correctness", "Tool call correctness"],
  ["latency_ms", "Latency (ms)"],
] as const;

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function textField(value: unknown, maxLength: number): value is string {
  return typeof value === "string" && value.trim().length > 0 && new TextEncoder().encode(value).length <= maxLength;
}

function identifierField(value: unknown, maxLength: number): value is string {
  return textField(value, maxLength) && ![...value].some((character) => {
    const code = character.charCodeAt(0);
    return code < 32 || code === 127;
  });
}

function formatUsd(value: number): string {
  return `${new Intl.NumberFormat("en-US", { maximumSignificantDigits: 10 }).format(value)} USD`;
}

function hasOnlyFields(value: Record<string, unknown>, allowed: string[]): boolean {
  return Object.keys(value).every((key) => allowed.includes(key));
}

function parseDatasetJson(value: string): { parsed?: Record<string, unknown>; error?: string } {
  if (new TextEncoder().encode(value).length > MAX_DATASET_BYTES) {
    return { error: "Dataset JSON must be 512 KiB or smaller." };
  }
  try {
    const parsed: unknown = JSON.parse(value);
    if (!isObject(parsed)) return { error: "Enter a JSON object for the dataset." };
    return { parsed };
  } catch {
    return { error: "Enter valid JSON object syntax before running an evaluation." };
  }
}

function validateRagDataset(input: Record<string, unknown>): { request?: StudioRagEvaluationRequest; error?: string } {
  if (!hasOnlyFields(input, ["dataset_id", "dataset_version", "corpus_version", "k", "samples"])) return { error: "RAG dataset contains an unsupported field." };
  const datasetId = input.dataset_id;
  const datasetVersion = input.dataset_version;
  const corpusVersion = input.corpus_version;
  const k = input.k;
  const samples = input.samples;
  if (!textField(datasetId, 128)) return { error: "dataset_id must be non-empty text up to 128 characters." };
  if (!textField(datasetVersion, 128)) return { error: "dataset_version must be non-empty text up to 128 characters." };
  if (!textField(corpusVersion, 128)) return { error: "corpus_version must be non-empty text up to 128 characters." };
  if (!Number.isInteger(k) || Number(k) < 1 || Number(k) > 100) return { error: "k must be an integer from 1 to 100." };
  if (!Array.isArray(samples) || samples.length < 1 || samples.length > 100) return { error: "Provide between 1 and 100 RAG samples." };

  for (const [index, sample] of samples.entries()) {
    if (!isObject(sample)) return { error: `Sample ${index + 1} must be a JSON object.` };
    if (!hasOnlyFields(sample, ["query_id", "ranked_document_ids", "relevance", "retrieval_latency_ms", "answer_result"])) return { error: `Sample ${index + 1} contains an unsupported field.` };
    if (!textField(sample.query_id, 128)) return { error: `Sample ${index + 1}: query_id must be non-empty text up to 128 characters.` };
    if (!Array.isArray(sample.ranked_document_ids) || sample.ranked_document_ids.length > 10_000 || sample.ranked_document_ids.some((id) => !textField(id, 256))) {
      return { error: `Sample ${index + 1}: ranked_document_ids must be an array of document IDs.` };
    }
    if (!isObject(sample.relevance) || Object.entries(sample.relevance).some(([id, grade]) => !textField(id, 256) || !Number.isInteger(grade) || Number(grade) < 0 || Number(grade) > 5)) {
      return { error: `Sample ${index + 1}: relevance must map document IDs to integer grades from 0 to 5.` };
    }
    if (sample.retrieval_latency_ms !== undefined && sample.retrieval_latency_ms !== null && (typeof sample.retrieval_latency_ms !== "number" || !Number.isFinite(sample.retrieval_latency_ms) || sample.retrieval_latency_ms < 0 || sample.retrieval_latency_ms > 86_400_000)) {
      return { error: `Sample ${index + 1}: retrieval_latency_ms must be a non-negative finite number.` };
    }
    if (sample.answer_result !== undefined && sample.answer_result !== null) {
      if (!isObject(sample.answer_result) || !hasOnlyFields(sample.answer_result, ["passed", "evidence_scope", "checks", "retrieved_document_ids"]) || typeof sample.answer_result.passed !== "boolean" || sample.answer_result.evidence_scope !== "deterministic_fixture_checks" || !Array.isArray(sample.answer_result.checks) || sample.answer_result.checks.length > 128 || !Array.isArray(sample.answer_result.retrieved_document_ids) || sample.answer_result.retrieved_document_ids.some((id) => !textField(id, 256))) {
        return { error: `Sample ${index + 1}: answer_result must contain deterministic fixture-check evidence.` };
      }
      if (sample.answer_result.checks.some((check) => !isObject(check) || !hasOnlyFields(check, ["name", "status", "message", "observed_count"]) || !textField(check.name, 128) || !["PASS", "FAIL", "UNAVAILABLE", "NOT_REQUESTED"].includes(String(check.status)) || typeof check.message !== "string" || !Number.isInteger(check.observed_count) || Number(check.observed_count) < 0)) return { error: `Sample ${index + 1}: answer_result checks need a name, valid status, message, and non-negative observed_count.` };
    }
  }

  return {
    request: {
      dataset_id: datasetId,
      dataset_version: datasetVersion,
      corpus_version: corpusVersion,
      k: Number(k),
      samples: samples as StudioRagEvaluationRequest["samples"],
    },
  };
}

function validateComparisonDataset(input: Record<string, unknown>): { dataset?: StudioComparisonRequest["dataset"]; error?: string } {
  if (!hasOnlyFields(input, ["schema_version", "dataset_id", "dataset_version", "corpus_version", "rag_k", "samples"])) return { error: "Comparison dataset contains an unsupported field." };
  if (input.schema_version !== 1) return { error: "schema_version must be 1." };
  if (!textField(input.dataset_id, 128)) return { error: "dataset_id must be non-empty text up to 128 characters." };
  if (!textField(input.dataset_version, 128)) return { error: "dataset_version must be non-empty text up to 128 characters." };
  if (!Array.isArray(input.samples) || input.samples.length < 1 || input.samples.length > 50) return { error: "Provide between 1 and 50 comparison samples." };

  const sampleIds = new Set<string>();
  let hasRagEvidence = false;
  for (const [index, sample] of input.samples.entries()) {
    if (!isObject(sample) || !textField(sample.sample_id, 128)) return { error: `Sample ${index + 1} needs a non-empty sample_id up to 128 characters.` };
    if (!hasOnlyFields(sample, ["sample_id", "messages", "tools", "expect_json", "expected_output", "expected_tool_calls", "rag"])) return { error: `Sample ${index + 1} contains an unsupported field.` };
    if (sampleIds.has(sample.sample_id)) return { error: `Sample IDs must be unique; ${sample.sample_id} is repeated.` };
    sampleIds.add(sample.sample_id);
    if (!Array.isArray(sample.messages) || sample.messages.length < 1 || sample.messages.length > 128) return { error: `Sample ${index + 1} needs between 1 and 128 messages.` };
    if (sample.messages.some((message) => !isObject(message) || !hasOnlyFields(message, ["role", "content", "name", "tool_call_id"]) || !["system", "developer", "user", "assistant", "tool"].includes(String(message.role)) || typeof message.content !== "string" || (message.name !== undefined && message.name !== null && !textField(message.name, 256)) || (message.tool_call_id !== undefined && message.tool_call_id !== null && !textField(message.tool_call_id, 256)))) {
      return { error: `Sample ${index + 1}: each message needs a supported role and string content.` };
    }
    if (sample.tools !== undefined && (!Array.isArray(sample.tools) || sample.tools.length > 32 || sample.tools.some((tool) => !isObject(tool) || !hasOnlyFields(tool, ["name", "description", "parameters"]) || !textField(tool.name, 256) || (tool.description !== undefined && typeof tool.description !== "string") || !isObject(tool.parameters)))) {
      return { error: `Sample ${index + 1}: tools must be an array of at most 32 tool definitions.` };
    }
    if (sample.expect_json !== undefined && typeof sample.expect_json !== "boolean") return { error: `Sample ${index + 1}: expect_json must be true or false.` };
    if (sample.expected_output !== undefined && sample.expected_output !== null && !isObject(sample.expected_output)) return { error: `Sample ${index + 1}: expected_output must be a JSON object.` };
    if (sample.expected_output !== undefined && sample.expected_output !== null && sample.expect_json !== true) return { error: `Sample ${index + 1}: expected_output requires expect_json=true.` };
    if (sample.expected_tool_calls !== undefined && sample.expected_tool_calls !== null && (!Array.isArray(sample.expected_tool_calls) || sample.expected_tool_calls.length > 32 || sample.expected_tool_calls.some((call) => !isObject(call)))) {
      return { error: `Sample ${index + 1}: expected_tool_calls must be an array of at most 32 calls.` };
    }
    if (Array.isArray(sample.expected_tool_calls) && sample.expected_tool_calls.some((call) => !hasOnlyFields(call as Record<string, unknown>, ["name", "arguments"]) || !textField(call.name, 256) || (call.arguments !== undefined && !isObject(call.arguments)))) return { error: `Sample ${index + 1}: expected tool calls need a name and JSON object arguments.` };
    if (sample.rag !== undefined && sample.rag !== null) {
      hasRagEvidence = true;
      if (!isObject(sample.rag) || !hasOnlyFields(sample.rag, ["ranked_document_ids", "relevance", "documents", "answer_spec", "retrieval_latency_ms"]) || !Array.isArray(sample.rag.ranked_document_ids) || sample.rag.ranked_document_ids.length > 10_000 || sample.rag.ranked_document_ids.some((id) => !textField(id, 256)) || !isObject(sample.rag.relevance) || Object.entries(sample.rag.relevance).some(([id, grade]) => !textField(id, 256) || !Number.isInteger(grade) || Number(grade) < 0 || Number(grade) > 5)) return { error: `Sample ${index + 1}: rag needs ranked_document_ids and integer relevance labels from 0 to 5.` };
      if (sample.rag.documents !== undefined && (!Array.isArray(sample.rag.documents) || sample.rag.documents.length > 100 || sample.rag.documents.some((document) => !isObject(document) || !hasOnlyFields(document, ["document_id", "content", "metadata", "score", "raw_score", "score_semantics", "score_higher_is_better", "version"]) || !textField(document.document_id, 256) || typeof document.content !== "string" || (document.metadata !== undefined && !isObject(document.metadata))))) return { error: `Sample ${index + 1}: rag documents must contain at most 100 valid document objects.` };
      if (sample.rag.answer_spec !== undefined && sample.rag.answer_spec !== null && (!isObject(sample.rag.answer_spec) || !hasOnlyFields(sample.rag.answer_spec, ["required_fields", "citation_field", "required_citations", "expected_citation_ids", "required_facts", "forbidden_claims", "contradictory_facts", "expected_abstention", "decision_field", "abstention_value"]))) return { error: `Sample ${index + 1}: rag answer_spec has an unsupported shape.` };
      if (sample.rag.answer_spec !== undefined && sample.rag.answer_spec !== null && (!Array.isArray(sample.rag.documents) || sample.rag.documents.length === 0)) return { error: `Sample ${index + 1}: rag answer_spec requires retrieved documents.` };
      if (sample.rag.retrieval_latency_ms !== undefined && sample.rag.retrieval_latency_ms !== null && (typeof sample.rag.retrieval_latency_ms !== "number" || !Number.isFinite(sample.rag.retrieval_latency_ms) || sample.rag.retrieval_latency_ms < 0 || sample.rag.retrieval_latency_ms > 86_400_000)) return { error: `Sample ${index + 1}: rag retrieval_latency_ms must be a non-negative finite number.` };
    }
  }
  if (input.corpus_version !== undefined && input.corpus_version !== null && !textField(input.corpus_version, 128)) return { error: "corpus_version must be non-empty text up to 128 characters." };
  if (input.rag_k !== undefined && (!Number.isInteger(input.rag_k) || Number(input.rag_k) < 1 || Number(input.rag_k) > 100)) return { error: "rag_k must be an integer from 1 to 100." };
  if (hasRagEvidence && !textField(input.corpus_version, 128)) return { error: "RAG evidence requires a corpus_version." };
  return { dataset: input as StudioComparisonRequest["dataset"] };
}

function validateGroundednessEvidence(value: string): { evidence?: StudioGroundednessRequest["evidence"]; error?: string } {
  if (new TextEncoder().encode(value).length > MAX_GROUNDEDNESS_EVIDENCE_BYTES) return { error: "Evidence JSON must be 48 KiB or smaller." };
  let parsed: unknown;
  try {
    parsed = JSON.parse(value);
  } catch {
    return { error: "Enter valid JSON for the evidence documents." };
  }
  if (!Array.isArray(parsed) || parsed.length < 1 || parsed.length > 16) return { error: "Provide between 1 and 16 evidence documents." };

  const documentIds = new Set<string>();
  let contentBytes = 0;
  let contentCharacters = 0;
  for (const [index, document] of parsed.entries()) {
    if (!isObject(document) || !hasOnlyFields(document, ["document_id", "content", "metadata", "score", "raw_score", "score_semantics", "score_higher_is_better", "version"])) {
      return { error: `Evidence document ${index + 1} contains an unsupported field.` };
    }
    if (!identifierField(document.document_id, 256) || typeof document.content !== "string") return { error: `Evidence document ${index + 1} needs a document_id and string content.` };
    if (documentIds.has(document.document_id)) return { error: `Evidence document IDs must be unique; ${document.document_id} is repeated.` };
    documentIds.add(document.document_id);
    if (document.metadata !== undefined && !isObject(document.metadata)) return { error: `Evidence document ${index + 1}: metadata must be a JSON object.` };
    for (const field of ["score", "raw_score"] as const) {
      const score = document[field];
      if (score !== undefined && score !== null && (typeof score !== "number" || !Number.isFinite(score))) return { error: `Evidence document ${index + 1}: ${field} must be a finite number or null.` };
    }
    if (document.score_semantics !== undefined && !["unspecified", "distance", "cosine_distance", "euclidean_distance", "squared_euclidean_distance", "similarity", "cosine_similarity", "dot_product", "overlap", "provider_native"].includes(String(document.score_semantics))) return { error: `Evidence document ${index + 1}: score_semantics is not supported.` };
    if (document.score_higher_is_better !== undefined && document.score_higher_is_better !== null && typeof document.score_higher_is_better !== "boolean") return { error: `Evidence document ${index + 1}: score_higher_is_better must be true, false, or null.` };
    if (document.version !== undefined && document.version !== null && typeof document.version !== "string") return { error: `Evidence document ${index + 1}: version must be string or null.` };
    contentBytes += new TextEncoder().encode(document.document_id).length + new TextEncoder().encode(document.content).length;
    contentCharacters += document.document_id.length + document.content.length;
  }
  if (contentBytes > MAX_GROUNDEDNESS_EVIDENCE_BYTES || contentCharacters > MAX_GROUNDEDNESS_EVIDENCE_BYTES) return { error: "Combined evidence document IDs and content must fit within 48 KiB." };
  return { evidence: parsed as StudioGroundednessRequest["evidence"] };
}

function validateGroundednessText(value: string, field: string): string | null {
  if (!textField(value, 16_000)) return `${field} must be non-empty text up to 16,000 UTF-8 bytes.`;
  return null;
}

function formatValue(value: number | null | undefined, suffix = ""): string {
  return value === null || value === undefined || !Number.isFinite(value)
    ? "Unavailable"
    : `${Number(value.toFixed(3))}${suffix}`;
}

function aggregate(value: unknown): StudioMetricAggregate | null {
  if (!isObject(value) || (value.status !== "AVAILABLE" && value.status !== "UNAVAILABLE")) return null;
  const mean = typeof value.mean === "number" && Number.isFinite(value.mean) ? value.mean : null;
  return {
    status: value.status,
    sample_count: typeof value.sample_count === "number" ? value.sample_count : 0,
    unavailable_count: typeof value.unavailable_count === "number" ? value.unavailable_count : 0,
    mean,
    p50: typeof value.p50 === "number" && Number.isFinite(value.p50) ? value.p50 : null,
    p95: typeof value.p95 === "number" && Number.isFinite(value.p95) ? value.p95 : null,
    p99: typeof value.p99 === "number" && Number.isFinite(value.p99) ? value.p99 : null,
    ...(typeof value.evidence_scope === "string" ? { evidence_scope: value.evidence_scope } : {}),
  };
}

function MetricTable({
  ariaLabel,
  metrics,
}: {
  ariaLabel: string;
  metrics: Array<{ name: string; value: StudioMetricAggregate | null }>;
}) {
  return (
    <div className="evaluation-table-scroll">
      <table className="evaluation-table evaluation-metric-table" aria-label={ariaLabel}>
        <thead><tr><th scope="col">Metric</th><th scope="col">Mean</th><th scope="col">p50</th><th scope="col">p95</th><th scope="col">p99</th><th scope="col">Evidence</th></tr></thead>
        <tbody>
          {metrics.map(({ name, value }) => (
            <tr key={name}>
              <th scope="row">{name}</th>
              <td>{value?.status === "AVAILABLE" ? formatValue(value.mean) : "Unavailable"}</td>
              <td>{value?.status === "AVAILABLE" ? formatValue(value.p50) : "Unavailable"}</td>
              <td>{value?.status === "AVAILABLE" ? formatValue(value.p95) : "Unavailable"}</td>
              <td>{value?.status === "AVAILABLE" ? formatValue(value.p99) : "Unavailable"}</td>
              <td>{!value ? "Metric not returned" : value.status === "AVAILABLE" ? `${value.sample_count} measured` : `${value.unavailable_count} unavailable`}{value?.evidence_scope ? <small>{value.evidence_scope}</small> : null}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function MetricBars({
  label,
  items,
}: {
  label: string;
  items: Array<{ name: string; value: number | null; maximum?: number }>;
}) {
  return (
    <div className="evaluation-chart" role="img" aria-label={label}>
      {items.map((item) => {
        const valid = item.value !== null && Number.isFinite(item.value);
        const maximum = item.maximum ?? 1;
        const width = valid ? Math.max(0, Math.min(100, ((item.value ?? 0) / maximum) * 100)) : 0;
        return (
          <div className="evaluation-chart__row" key={item.name}>
            <span>{item.name}</span>
            <span className="evaluation-chart__track" aria-hidden="true">
              <span className={valid ? "evaluation-chart__bar" : "evaluation-chart__bar evaluation-chart__bar--empty"} style={{ width: `${width}%` }} />
            </span>
            <span>{valid ? formatValue(item.value) : "Unavailable"}</span>
          </div>
        );
      })}
    </div>
  );
}

function Provenance({ items }: { items: Array<[string, string | number | null | undefined]> }) {
  return (
    <dl className="evaluation-provenance">
      {items.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value === null || value === undefined || value === "" ? "Unavailable" : value}</dd></div>)}
    </dl>
  );
}

function downloadArtifact(artifact: ResultArtifact, kind: "rag-evaluation" | "model-comparison" | "groundedness"): string | null {
  const serialized = JSON.stringify(artifact, null, 2);
  if (new TextEncoder().encode(serialized).length > MAX_EXPORT_BYTES) return "The returned artifact exceeds the 1 MiB export limit.";
  const blob = new Blob([serialized], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = `${kind}-v${artifact.artifact_schema_version}-${artifact.artifact_id}.json`;
  anchor.click();
  URL.revokeObjectURL(url);
  return null;
}

function RagResults({ response }: { response: StudioRagEvaluationResponse }) {
  const result = response.result;
  const metricItems = RAG_METRICS.map(([key, name]) => ({ name, value: aggregate(result[key]) }));
  return (
    <section className="panel evaluation-result" aria-labelledby="rag-result-heading">
      <header className="panel-header">
        <div><h2 className="panel-title" id="rag-result-heading">Returned deterministic RAG evaluation</h2><p className="evaluation-feed__note">Scores are computed from supplied rankings and explicit relevance labels.</p></div>
      </header>
      <div className="panel-body">
        <Provenance items={[
          ["Evaluator", result.evaluator_version], ["Artifact", response.artifact_id], ["Artifact schema", `v${response.artifact_schema_version}`],
          ["Dataset", result.dataset_id], ["Dataset version", result.dataset_version], ["Corpus version", result.corpus_version],
          ["Samples", result.sample_count], ["Cutoff k", result.k],
        ]} />
        <MetricBars label="RAG quality metrics from returned evaluation" items={RAG_METRICS.slice(0, 5).map(([key, name]) => ({ name, value: aggregate(result[key])?.mean ?? null }))} />
        <MetricTable ariaLabel="RAG metric results" metrics={metricItems} />
        <p className="evaluation-unavailable-note">Semantic groundedness judge: unavailable through this deterministic Studio endpoint. Citation and answer checks only report the supplied deterministic fixture evidence.</p>
        <h3 className="evaluation-section-title">Per-query evidence</h3>
        <div className="evaluation-table-scroll">
          <table className="evaluation-table">
            <caption className="visually-hidden">Returned RAG evaluation evidence for each query</caption>
            <thead><tr><th scope="col">Query</th><th scope="col">Ranked documents</th><th scope="col">Recall@k</th><th scope="col">Latency</th><th scope="col">Answer / citation</th><th scope="col">Failed checks</th></tr></thead>
            <tbody>{result.examples.map((example) => <tr key={example.query_id}>
              <th scope="row"><code>{example.query_id}</code></th>
              <td><code>{example.retrieval.ranked_unique_document_ids.join(", ") || "Unavailable"}</code>{example.retrieval.duplicate_count > 0 ? <small>{example.retrieval.duplicate_count} duplicate IDs</small> : null}</td>
              <td>{formatValue(example.retrieval.recall_at_k)}</td>
              <td>{formatValue(example.retrieval_latency_ms, " ms")}</td>
              <td>{example.answer_passed === null ? "Unavailable" : example.answer_passed ? "Pass" : "Fail"} / {example.citation_valid === null ? "Unavailable" : example.citation_valid ? "Valid" : "Invalid"}</td>
              <td>{[...example.failed_answer_checks, ...example.unavailable_answer_checks].length ? [...example.failed_answer_checks.map((name) => `${name} (failed)`), ...example.unavailable_answer_checks.map((name) => `${name} (unavailable)`)].join(", ") : "None returned"}</td>
            </tr>)}</tbody>
          </table>
        </div>
      </div>
    </section>
  );
}

function safeString(record: Record<string, unknown>, key: string): string {
  return typeof record[key] === "string" ? String(record[key]) : "Unavailable";
}

function safeMetric(record: Record<string, unknown>, key: string): string {
  const value = aggregate(record[key]);
  return value?.status === "AVAILABLE" ? formatValue(value.mean) : "Unavailable";
}

function ComparisonResults({ response }: { response: StudioComparisonResponse }) {
  const result = response.comparison;
  const chartItems = result.targets.map((target) => ({
    name: `${target.target.provider_id} / ${target.target.model_id}`,
    value: aggregate(target.task_pass_rate)?.mean ?? null,
  }));
  return (
    <section className="panel evaluation-result" aria-labelledby="comparison-result-heading">
      <header className="panel-header">
        <div><h2 className="panel-title" id="comparison-result-heading">Returned model comparison</h2><p className="evaluation-feed__note">{result.status} · {result.uncertainty_label.replaceAll("_", " ")}</p></div>
      </header>
      <div className="panel-body">
        <Provenance items={[
          ["Evaluator", result.evaluator_version], ["Artifact", response.artifact_id], ["Artifact schema", `v${response.artifact_schema_version}`],
          ["Comparison ID", result.comparison_id], ["Dataset", result.dataset_id], ["Dataset version", result.dataset_version],
          ["Dataset hash", result.dataset_sha256], ["Config hash", result.config_sha256], ["Config summary", JSON.stringify(result.config_summary)], ["Corpus version", result.corpus_version],
          ["Samples", result.sample_count], ["Trials", result.trials], ["Expected calls", result.expected_call_count],
          ["Attempted calls", result.attempted_call_count], ["Started", result.started_at], ["Ended", result.ended_at],
        ]} />
        <p className="evaluation-interpretation">{result.interpretation_note}</p>
        <MetricBars label="Comparison metric chart from returned results" items={chartItems} />
        {result.targets.map((target, index) => {
          const metrics = COMPARISON_METRICS.map(([key, name]) => ({ name, value: aggregate(target[key]) }));
          return <section className="evaluation-target" key={`${target.target.provider_id}:${target.target.model_id}:${index}`} aria-label={`${target.target.provider_id} ${target.target.model_id} results`}>
            <h3 className="evaluation-section-title">{target.target.provider_id} / {target.target.model_id}</h3>
            <p className="evaluation-feed__note">{target.status} · {target.attempted_call_count} of {target.expected_call_count} attempted · {target.failure_count} failures</p>
            <MetricTable ariaLabel={`${target.target.provider_id} ${target.target.model_id} comparison metrics`} metrics={metrics} />
            {isObject(target.rag_metrics) ? <MetricTable
              ariaLabel={`${target.target.provider_id} ${target.target.model_id} RAG metrics`}
              metrics={RAG_METRICS.map(([key, name]) => ({ name, value: aggregate(target.rag_metrics?.[key]) }))}
            /> : null}
            {(() => {
              const usage = isObject(target.usage) ? target.usage : {};
              const cost = isObject(target.cost) ? target.cost : {};
              const estimatedCost = typeof cost.known_estimated_total_usd === "number" && Number.isFinite(cost.known_estimated_total_usd)
                ? formatUsd(cost.known_estimated_total_usd)
                : "Unavailable";
              return <Provenance items={[
                ["Usage status", safeString(usage, "status")],
                ["Observed input tokens", typeof usage.input_tokens === "number" ? usage.input_tokens : "Unavailable"],
                ["Observed output tokens", typeof usage.output_tokens === "number" ? usage.output_tokens : "Unavailable"],
                ["Observed total tokens", typeof usage.total_tokens === "number" ? usage.total_tokens : "Unavailable"],
                ["Cost estimate", `${estimatedCost} · ${safeString(cost, "status")}`],
                ["Pricing source", cost.pricing_source_id === null ? "Unavailable" : safeString(cost, "pricing_source_id")],
                ["Pricing version", cost.pricing_version === null ? "Unavailable" : safeString(cost, "pricing_version")],
              ]} />;
            })()}
            <div className="evaluation-table-scroll">
              <table className="evaluation-table">
                <caption className="visually-hidden">Per-example call evidence for {target.target.provider_id} {target.target.model_id}</caption>
                <thead><tr><th scope="col">Sample fingerprint</th><th scope="col">Trial</th><th scope="col">Outcome</th><th scope="col">Failure</th><th scope="col">Task</th><th scope="col">Assertion</th><th scope="col">RAG recall@k</th><th scope="col">RAG citation</th><th scope="col">Latency</th></tr></thead>
                <tbody>{target.samples.map((sample, sampleIndex) => {
                  const row = isObject(sample) ? sample : {};
                  const rag = isObject(row.rag_metrics) ? row.rag_metrics : {};
                  return <tr key={`${safeString(row, "sample_id_sha256")}-${sampleIndex}`}>
                    <th scope="row"><code>{safeString(row, "sample_id_sha256")}</code></th>
                    <td>{typeof row.trial_index === "number" ? row.trial_index : "Unavailable"}</td>
                    <td>{safeString(row, "outcome_status")}</td>
                    <td>{row.failure_category === null ? "None" : safeString(row, "failure_category")}</td>
                    <td>{row.task_passed === null || row.task_passed === undefined ? "Unavailable" : row.task_passed ? "Pass" : "Fail"}</td>
                    <td>{row.assertion_passed === null || row.assertion_passed === undefined ? "Unavailable" : row.assertion_passed ? "Pass" : "Fail"}</td>
                    <td>{safeMetric(rag, "recall_at_k")}</td>
                    <td>{rag.citation_valid === null || rag.citation_valid === undefined ? "Unavailable" : rag.citation_valid ? "Valid" : "Invalid"}</td>
                    <td>{typeof row.latency_ms === "number" ? formatValue(row.latency_ms, " ms") : "Unavailable"}</td>
                  </tr>;
                })}</tbody>
              </table>
            </div>
          </section>;
        })}
      </div>
    </section>
  );
}

function GroundednessResults({ response }: { response: StudioGroundednessResponse }) {
  const result = response.result;
  const usage = result.usage;
  return (
    <section className="panel evaluation-result" aria-labelledby="groundedness-result-heading">
      <header className="panel-header">
        <div>
          <h2 className="panel-title" id="groundedness-result-heading">Returned groundedness judge artifact</h2>
          <p className="evaluation-feed__note">{result.status} · judge-generated assessment · raw response unavailable by design</p>
        </div>
      </header>
      <div className="panel-body">
        <Provenance items={[
          ["Artifact", response.artifact_id], ["Artifact schema", `v${response.artifact_schema_version}`],
          ["Result schema", `v${result.schema_version}`], ["Kind", result.kind], ["Provider", result.provider_id],
          ["Requested model", result.model_id], ["Provider-reported model", result.provider_model_id],
          ["Evaluator rubric", result.rubric_id], ["Rubric version", result.rubric_version], ["Prompt version", result.prompt_version],
          ["Dataset", result.dataset_id], ["Dataset version", result.dataset_version], ["Corpus version", result.corpus_version],
          ["Score", result.score === null ? "Unavailable" : `${result.score} / 4`], ["Label", result.label],
          ["Usage", usage ? `${usage.total_tokens} tokens (${usage.input_tokens} in / ${usage.output_tokens} out)` : "Unavailable"],
          ["Cost", result.cost_usd === null ? "Unavailable" : formatUsd(result.cost_usd)],
          ["Cost evidence", result.cost_evidence_source], ["Error category", result.error_category],
        ]} />
        {result.score === null ? <p className="evaluation-unavailable-note">The judge did not return a score. The artifact records the returned error category; no score was inferred.</p> : (
          <div className="groundedness-score" aria-label="Groundedness score visualization">
            <label htmlFor="groundedness-score-meter">Groundedness score (0 to 4)</label>
            <meter id="groundedness-score-meter" min={0} max={4} value={result.score}>{result.score} / 4</meter>
            <strong>{result.score} / 4 · {result.label ?? "Label unavailable"}</strong>
          </div>
        )}
        <p className="evaluation-unavailable-note">This result is the returned fixed-rubric judge artifact. The submitted query, answer, and evidence are excluded from the artifact export.</p>
      </div>
    </section>
  );
}

function providerModels(items: StudioProviderSummary[]) {
  return items.flatMap((provider) => provider.model_ids.map((modelId) => ({ provider, modelId, key: JSON.stringify([provider.provider_id, modelId]) })));
}

export function EvaluationWorkbench({
  initialMode = "rag",
  initialArtifactId = "",
}: { initialMode?: WorkbenchMode; initialArtifactId?: string }) {
  const [mode, setMode] = useState<WorkbenchMode>(initialMode);
  const [ragJson, setRagJson] = useState("");
  const [comparisonJson, setComparisonJson] = useState("");
  const [ragError, setRagError] = useState<string | null>(null);
  const [comparisonError, setComparisonError] = useState<string | null>(null);
  const [groundednessError, setGroundednessError] = useState<string | null>(null);
  const [ragResult, setRagResult] = useState<StudioRagEvaluationResponse | null>(null);
  const [comparisonResult, setComparisonResult] = useState<StudioComparisonResponse | null>(null);
  const [groundednessResult, setGroundednessResult] = useState<StudioGroundednessResponse | null>(null);
  const [ragSubmitting, setRagSubmitting] = useState(false);
  const [comparisonSubmitting, setComparisonSubmitting] = useState(false);
  const [groundednessSubmitting, setGroundednessSubmitting] = useState(false);
  const [groundednessArtifactLoading, setGroundednessArtifactLoading] = useState(false);
  const [ragArtifactLoading, setRagArtifactLoading] = useState(false);
  const [comparisonArtifactLoading, setComparisonArtifactLoading] = useState(false);
  const [groundednessTargetKey, setGroundednessTargetKey] = useState("");
  const [groundednessAcknowledged, setGroundednessAcknowledged] = useState(false);
  const [groundedDatasetId, setGroundedDatasetId] = useState("");
  const [groundedDatasetVersion, setGroundedDatasetVersion] = useState("");
  const [groundedCorpusVersion, setGroundedCorpusVersion] = useState("");
  const [groundedQuery, setGroundedQuery] = useState("");
  const [groundedAnswer, setGroundedAnswer] = useState("");
  const [groundedEvidenceJson, setGroundedEvidenceJson] = useState("");
  const [ragArtifactId, setRagArtifactId] = useState(initialArtifactId);
  const [comparisonArtifactId, setComparisonArtifactId] = useState(initialArtifactId);
  const [groundedArtifactId, setGroundedArtifactId] = useState(initialArtifactId);
  const [selectedModels, setSelectedModels] = useState<string[]>([]);
  const [trials, setTrials] = useState(1);
  const [baseSeed, setBaseSeed] = useState(0);
  const [timeoutSeconds, setTimeoutSeconds] = useState(30);
  const [maxTokens, setMaxTokens] = useState(256);
  const [temperature, setTemperature] = useState<number | null>(null);
  const [topP, setTopP] = useState<number | null>(null);
  const [exportError, setExportError] = useState<string | null>(null);

  const providersQuery = useQuery({
    queryKey: ["studio-providers"],
    queryFn: ({ signal }) => studioApi.listProviders(signal),
    enabled: mode === "comparison" || mode === "groundedness",
    retry: false,
  });
  const models = useMemo(() => providerModels(providersQuery.data?.items ?? []), [providersQuery.data]);
  const selected = models.filter((model) => selectedModels.includes(model.key));
  const providerCallsEnabled = selected.length >= 2 && selected.every((model) => model.provider.configured && model.provider.live_calls_enabled);
  const groundednessTarget = models.find((model) => model.key === groundednessTargetKey);
  const groundednessCallsEnabled = Boolean(groundednessTarget?.provider.configured && groundednessTarget.provider.live_calls_enabled);

  async function runRag(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setRagError(null);
    setRagResult(null);
    const parsed = parseDatasetJson(ragJson);
    if (parsed.error || !parsed.parsed) { setRagError(parsed.error ?? "Dataset is not available."); return; }
    const validated = validateRagDataset(parsed.parsed);
    if (validated.error || !validated.request) { setRagError(validated.error ?? "Dataset is not valid."); return; }
    setRagSubmitting(true);
    try {
      setRagResult(await studioApi.evaluateRag(validated.request));
    } catch (error) {
      setRagError(error instanceof Error ? `${error.message}. The local Studio API did not return an evaluation artifact.` : "The local Studio API did not return an evaluation artifact.");
    } finally {
      setRagSubmitting(false);
    }
  }

  async function runComparison(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setComparisonError(null);
    setComparisonResult(null);
    const parsed = parseDatasetJson(comparisonJson);
    if (parsed.error || !parsed.parsed) { setComparisonError(parsed.error ?? "Dataset is not available."); return; }
    const validated = validateComparisonDataset(parsed.parsed);
    if (validated.error || !validated.dataset) { setComparisonError(validated.error ?? "Dataset is not valid."); return; }
    if (!providerCallsEnabled || selected.length > 8) { setComparisonError("Select 2–8 configured registry models with server live-call opt-in enabled."); return; }
    if (!Number.isInteger(trials) || trials < 1 || trials > 10) { setComparisonError("Trials must be an integer from 1 to 10."); return; }
    if (!Number.isInteger(baseSeed) || baseSeed < 0 || baseSeed > 2_147_483_647) { setComparisonError("Base seed must be an integer from 0 to 2147483647."); return; }
    if (!Number.isFinite(timeoutSeconds) || timeoutSeconds < 0.1 || timeoutSeconds > 120) { setComparisonError("Request timeout must be from 0.1 to 120 seconds."); return; }
    if (!Number.isInteger(maxTokens) || maxTokens < 1 || maxTokens > 8192) { setComparisonError("Maximum output tokens must be an integer from 1 to 8192."); return; }
    if (temperature !== null && (!Number.isFinite(temperature) || temperature < 0 || temperature > 2)) { setComparisonError("Temperature must be from 0 to 2."); return; }
    if (topP !== null && (!Number.isFinite(topP) || topP <= 0 || topP > 1)) { setComparisonError("Top-p must be greater than 0 and at most 1."); return; }
    if (validated.dataset.samples.length * trials * selected.length > MAX_COMPARISON_CALLS) {
      setComparisonError(`This selection would make more than ${MAX_COMPARISON_CALLS} provider calls. Reduce samples, trials, or models.`);
      return;
    }
    const request: StudioComparisonRequest = {
      dataset: validated.dataset,
      targets: selected.map(({ provider, modelId }) => ({ provider_id: provider.provider_id, model_id: modelId, supports_seed: provider.supports_seed })),
      config: {
        trials,
        base_seed: baseSeed,
        request_timeout_seconds: timeoutSeconds,
        generation_parameters: {
          max_tokens: maxTokens,
          ...(temperature === null ? {} : { temperature }),
          ...(topP === null ? {} : { top_p: topP }),
        },
      },
    };
    setComparisonSubmitting(true);
    try {
      setComparisonResult(await studioApi.compare(request));
    } catch (error) {
      setComparisonError(error instanceof Error ? `${error.message}. The local Studio API did not return a comparison artifact.` : "The local Studio API did not return a comparison artifact.");
    } finally {
      setComparisonSubmitting(false);
    }
  }

  async function loadRagArtifact(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setRagError(null);
    setRagResult(null);
    if (!/^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(ragArtifactId)) {
      setRagError("Enter a valid RAG evaluation artifact UUID.");
      return;
    }
    setRagArtifactLoading(true);
    try {
      setRagResult(await studioApi.getRagEvaluation(ragArtifactId));
    } catch (error) {
      setRagError(error instanceof Error ? `${error.message}. No saved RAG evaluation artifact was returned.` : "No saved RAG evaluation artifact was returned.");
    } finally {
      setRagArtifactLoading(false);
    }
  }

  async function loadComparisonArtifact(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setComparisonError(null);
    setComparisonResult(null);
    if (!/^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(comparisonArtifactId)) {
      setComparisonError("Enter a valid model comparison artifact UUID.");
      return;
    }
    setComparisonArtifactLoading(true);
    try {
      setComparisonResult(await studioApi.getComparison(comparisonArtifactId));
    } catch (error) {
      setComparisonError(error instanceof Error ? `${error.message}. No saved comparison artifact was returned.` : "No saved comparison artifact was returned.");
    } finally {
      setComparisonArtifactLoading(false);
    }
  }

  async function runGroundedness(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setGroundednessError(null);
    setGroundednessResult(null);
    if (!groundednessCallsEnabled || !groundednessTarget) {
      setGroundednessError("Select a configured registry model with server live-call opt-in enabled.");
      return;
    }
    if (!groundednessAcknowledged) {
      setGroundednessError("Acknowledge the provider data-sharing and possible cost notice before submitting.");
      return;
    }
    for (const [value, label] of [
      [groundedDatasetId, "Dataset ID"],
      [groundedDatasetVersion, "Dataset version"],
      [groundedCorpusVersion, "Corpus version"],
    ]) {
      if (!identifierField(value, 128)) {
        setGroundednessError(`${label} must be non-empty text up to 128 UTF-8 bytes.`);
        return;
      }
    }
    const queryError = validateGroundednessText(groundedQuery, "Query");
    if (queryError) { setGroundednessError(queryError); return; }
    const answerError = validateGroundednessText(groundedAnswer, "Candidate answer");
    if (answerError) { setGroundednessError(answerError); return; }
    const validatedEvidence = validateGroundednessEvidence(groundedEvidenceJson);
    if (validatedEvidence.error || !validatedEvidence.evidence) {
      setGroundednessError(validatedEvidence.error ?? "Evidence is not valid.");
      return;
    }
    const inputSize = [groundedQuery, groundedAnswer, ...validatedEvidence.evidence.flatMap((document) => [document.document_id, document.content])]
      .reduce((total, value) => total + new TextEncoder().encode(value).length, 0);
    const inputCharacters = groundedQuery.length + groundedAnswer.length + validatedEvidence.evidence.reduce((total, document) => total + document.document_id.length + document.content.length, 0);
    if (inputSize > MAX_GROUNDEDNESS_EVIDENCE_BYTES || inputCharacters > MAX_GROUNDEDNESS_EVIDENCE_BYTES) {
      setGroundednessError("Query, candidate answer, evidence IDs, and evidence text must fit within 48 KiB combined.");
      return;
    }
    const request: StudioGroundednessRequest = {
      provider_id: groundednessTarget.provider.provider_id,
      model_id: groundednessTarget.modelId,
      dataset_id: groundedDatasetId,
      dataset_version: groundedDatasetVersion,
      corpus_version: groundedCorpusVersion,
      query: groundedQuery,
      candidate_answer: groundedAnswer,
      evidence: validatedEvidence.evidence,
    };
    setGroundednessSubmitting(true);
    try {
      setGroundednessResult(await studioApi.evaluateGroundedness(request));
    } catch (error) {
      setGroundednessError(error instanceof Error ? `${error.message}. The local Studio API did not return a groundedness artifact.` : "The local Studio API did not return a groundedness artifact.");
    } finally {
      setGroundednessSubmitting(false);
    }
  }

  async function loadGroundednessArtifact(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setGroundednessError(null);
    setGroundednessResult(null);
    if (!/^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(groundedArtifactId)) {
      setGroundednessError("Enter a valid groundedness artifact UUID.");
      return;
    }
    setGroundednessArtifactLoading(true);
    try {
      setGroundednessResult(await studioApi.getGroundedness(groundedArtifactId));
    } catch (error) {
      setGroundednessError(error instanceof Error ? `${error.message}. No saved groundedness artifact was returned.` : "No saved groundedness artifact was returned.");
    } finally {
      setGroundednessArtifactLoading(false);
    }
  }

  function exportResult(artifact: ResultArtifact, kind: "rag-evaluation" | "model-comparison" | "groundedness") {
    setExportError(downloadArtifact(artifact, kind));
  }

  return (
    <section className="evaluation-workbench" aria-labelledby="evaluation-workbench-heading">
      <header className="panel evaluation-workbench__intro">
        <div>
          <p className="page-eyebrow">Local Studio API</p>
          <h2 id="evaluation-workbench-heading">Evaluation workbench</h2>
          <p>Run deterministic retrieval checks, inspect a Campaign C case report, request an explicitly acknowledged groundedness judgment, or compare registered models.</p>
        </div>
        <div className="evaluation-mode-switch" role="group" aria-label="Evaluation workbench mode">
          <button className="button button--quiet" type="button" aria-pressed={mode === "rag"} onClick={() => setMode("rag")}>RAG dataset evaluation</button>
          <button className="button button--quiet" type="button" aria-pressed={mode === "groundedness"} onClick={() => setMode("groundedness")}>Groundedness judge</button>
          <button className="button button--quiet" type="button" aria-pressed={mode === "comparison"} onClick={() => setMode("comparison")}>Multi-model comparison</button>
          <button className="button button--quiet" type="button" aria-pressed={mode === "campaign-c"} onClick={() => setMode("campaign-c")}>Campaign C report</button>
        </div>
      </header>

      {mode === "campaign-c" ? <CampaignCReport /> : mode === "rag" ? <>
        <section className="panel" aria-labelledby="rag-workbench-heading">
          <div className="panel-body evaluation-form-body">
            <h3 id="rag-workbench-heading">Evaluate retrieval evidence</h3>
            <p>Supply observed ranked document IDs and relevance labels. This makes no model-provider call. Inputs stay in this page and are sent to the same-origin local Studio API only when submitted.</p>
            <form className="evaluation-form" onSubmit={(event) => void runRag(event)}>
              <label htmlFor="rag-dataset-json">RAG dataset JSON</label>
              <textarea id="rag-dataset-json" value={ragJson} onChange={(event) => setRagJson(event.target.value)} rows={13} maxLength={MAX_DATASET_BYTES} spellCheck={false} placeholder={'{\n  "dataset_id": "my-queries",\n  "dataset_version": "v1",\n  "corpus_version": "corpus-v1",\n  "k": 5,\n  "samples": [{\n    "query_id": "q-1",\n    "ranked_document_ids": ["doc-1", "doc-2"],\n    "relevance": {"doc-1": 3},\n    "retrieval_latency_ms": 25\n  }]\n}'} />
              <p className="evaluation-help">Up to 100 samples and 512 KiB. Relevance grades are integers from 0 to 5. This endpoint evaluates deterministic supplied evidence; use the separate groundedness judge mode for a provider-based assessment.</p>
              {ragError ? <p className="evaluation-form-error" role="alert">{ragError}</p> : null}
              <button className="button button--primary" type="submit" disabled={ragSubmitting}>{ragSubmitting ? "Evaluating supplied evidence…" : "Evaluate supplied RAG evidence"}</button>
            </form>
          </div>
        </section>
        <section className="panel" aria-labelledby="rag-artifact-load-heading">
          <div className="panel-body evaluation-form-body">
            <h3 id="rag-artifact-load-heading">Load a saved RAG evaluation</h3>
            <p>Loading a saved artifact reads local persisted evaluation evidence and makes no provider call.</p>
            <form className="groundedness-load-form" onSubmit={(event) => void loadRagArtifact(event)}>
              <label htmlFor="rag-evaluation-artifact-id">Artifact ID</label>
              <input id="rag-evaluation-artifact-id" value={ragArtifactId} maxLength={36} onChange={(event) => setRagArtifactId(event.target.value)} placeholder="UUID" />
              <button className="button button--quiet" type="submit" disabled={ragArtifactLoading}>{ragArtifactLoading ? "Loading artifact…" : "Load RAG artifact"}</button>
            </form>
          </div>
        </section>
        {ragResult ? <div className="evaluation-result-wrap"><RagResults response={ragResult} /><button className="button button--quiet" type="button" onClick={() => exportResult(ragResult, "rag-evaluation")}>Export returned artifact (schema version 1)</button></div> : null}
      </> : mode === "groundedness" ? <>
        <section className="panel" aria-labelledby="groundedness-workbench-heading">
          <div className="panel-body evaluation-form-body">
            <h3 id="groundedness-workbench-heading">Request a groundedness judgment</h3>
            <div className="groundedness-warning" role="note">
              <strong>Provider call and possible cost.</strong> The fixed judge prompt sends the query, candidate answer, and supplied evidence text to the selected provider. The provider may charge for the request. The saved result and export contain only the returned versioned judge evidence, not the raw query, answer, or prompt.
            </div>
            {providersQuery.isPending ? <LoadingState title="Loading configured provider registry">Judge choices are read from the local Studio API and no provider call is made.</LoadingState> : null}
            {providersQuery.isError ? <ErrorState title="Provider registry is unavailable" onRetry={() => void providersQuery.refetch()} /> : null}
            {providersQuery.data ? <>
              <label className="groundedness-control-label" htmlFor="groundedness-provider">Judge provider/model</label>
              <select
                id="groundedness-provider"
                className="groundedness-provider-select"
                value={groundednessTargetKey}
                disabled={providersQuery.isPending || providersQuery.isError}
                onChange={(event) => {
                  setGroundednessTargetKey(event.target.value);
                  setGroundednessAcknowledged(false);
                  setGroundednessResult(null);
                  setGroundednessError(null);
                }}
              >
                <option value="">Select a configured model with live-call opt-in</option>
                {models.map(({ provider, modelId, key }) => {
                  const eligible = provider.configured && provider.live_calls_enabled;
                  return <option key={key} value={key} disabled={!eligible}>
                    {provider.provider_id} / {modelId} — {eligible ? "server opt-in enabled" : "server opt-in disabled"}
                  </option>;
                })}
              </select>
              {providersQuery.data.items.some((provider) => provider.configured && provider.model_ids.length > 0 && !provider.live_calls_enabled)
                && !providersQuery.data.items.some((provider) => provider.configured && provider.live_calls_enabled && provider.model_ids.length > 0)
                ? <p className="evaluation-form-error" role="status">No configured model has server live-call opt-in enabled. Groundedness judging is unavailable until the local Studio owner enables it.</p>
                : null}
            </> : null}
            <form className="evaluation-form" onSubmit={(event) => void runGroundedness(event)}>
              <div className="evaluation-config-grid groundedness-config-grid">
                <label>Dataset ID<input value={groundedDatasetId} maxLength={128} disabled={!groundednessCallsEnabled || groundednessSubmitting} onChange={(event) => setGroundedDatasetId(event.target.value)} /></label>
                <label>Dataset version<input value={groundedDatasetVersion} maxLength={128} disabled={!groundednessCallsEnabled || groundednessSubmitting} onChange={(event) => setGroundedDatasetVersion(event.target.value)} /></label>
                <label>Corpus version<input value={groundedCorpusVersion} maxLength={128} disabled={!groundednessCallsEnabled || groundednessSubmitting} onChange={(event) => setGroundedCorpusVersion(event.target.value)} /></label>
              </div>
              <label htmlFor="groundedness-query">Query</label>
              <textarea id="groundedness-query" value={groundedQuery} maxLength={16_000} rows={3} disabled={!groundednessCallsEnabled || groundednessSubmitting} onChange={(event) => setGroundedQuery(event.target.value)} />
              <label htmlFor="groundedness-answer">Candidate answer</label>
              <textarea id="groundedness-answer" value={groundedAnswer} maxLength={16_000} rows={5} disabled={!groundednessCallsEnabled || groundednessSubmitting} onChange={(event) => setGroundedAnswer(event.target.value)} />
              <label htmlFor="groundedness-evidence">Evidence documents JSON</label>
              <textarea id="groundedness-evidence" value={groundedEvidenceJson} maxLength={MAX_GROUNDEDNESS_EVIDENCE_BYTES} rows={10} spellCheck={false} disabled={!groundednessCallsEnabled || groundednessSubmitting} placeholder={'[{\n  "document_id": "doc-1",\n  "content": "Supplied evidence text",\n  "metadata": {}\n}]'} onChange={(event) => setGroundedEvidenceJson(event.target.value)} />
              <p className="evaluation-help">Provide 1–16 unique documents. Query, answer, evidence IDs, and evidence text are limited to 48 KiB combined; evidence JSON is also capped at 48 KiB.</p>
              <label className="groundedness-acknowledgment" htmlFor="groundedness-acknowledgment">
                <input
                  id="groundedness-acknowledgment"
                  type="checkbox"
                  checked={groundednessAcknowledged}
                  disabled={!groundednessCallsEnabled || groundednessSubmitting}
                  onChange={(event) => setGroundednessAcknowledged(event.target.checked)}
                />
                <span>I understand this fixed judge prompt sends the query, candidate answer, and evidence text to the selected provider and may incur provider charges.</span>
              </label>
              {groundednessError ? <p className="evaluation-form-error" role="alert">{groundednessError}</p> : null}
              <button className="button button--primary" type="submit" disabled={!groundednessCallsEnabled || !groundednessAcknowledged || providersQuery.isPending || providersQuery.isError || groundednessSubmitting}>
                {groundednessSubmitting ? "Requesting groundedness judgment…" : "Run groundedness judge"}
              </button>
            </form>
          </div>
        </section>
        <section className="panel" aria-labelledby="groundedness-load-heading">
          <div className="panel-body evaluation-form-body">
            <h3 id="groundedness-load-heading">Load a saved groundedness artifact</h3>
            <p>Loading a saved artifact is local Studio API retrieval and does not make a provider call.</p>
            <form className="groundedness-load-form" onSubmit={(event) => void loadGroundednessArtifact(event)}>
              <label htmlFor="groundedness-artifact-id">Artifact ID</label>
              <input id="groundedness-artifact-id" value={groundedArtifactId} maxLength={36} onChange={(event) => setGroundedArtifactId(event.target.value)} placeholder="UUID" />
              <button className="button button--quiet" type="submit" disabled={groundednessArtifactLoading}>{groundednessArtifactLoading ? "Loading artifact…" : "Load artifact"}</button>
            </form>
          </div>
        </section>
        {groundednessResult ? <div className="evaluation-result-wrap"><GroundednessResults response={groundednessResult} /><button className="button button--quiet" type="button" onClick={() => exportResult(groundednessResult, "groundedness")}>Export groundedness artifact (schema version 1)</button></div> : null}
      </> : <>
        <section className="panel" aria-labelledby="comparison-workbench-heading">
          <div className="panel-body evaluation-form-body">
            <h3 id="comparison-workbench-heading">Compare registered models</h3>
            <p>Provider and model choices come only from the local server registry. Comparison runs require explicit server live-call opt-in; no secret is requested or stored in this browser.</p>
            {providersQuery.isPending ? <LoadingState title="Loading configured provider registry">Model choices are not inferred from text input.</LoadingState> : null}
            {providersQuery.isError ? <ErrorState title="Provider registry is unavailable" onRetry={() => void providersQuery.refetch()} /> : null}
            {providersQuery.data ? <fieldset className="evaluation-provider-list">
              <legend>Registered provider / model targets (select 2–8)</legend>
              {models.length === 0 ? <p>No models are registered in the local Studio API.</p> : models.map(({ provider, modelId, key }) => {
                const eligible = provider.configured && provider.live_calls_enabled;
                return <label className="evaluation-provider-choice" key={key}>
                  <input type="checkbox" checked={selectedModels.includes(key)} disabled={!eligible || (!selectedModels.includes(key) && selectedModels.length >= 8)} onChange={(event) => setSelectedModels((current) => event.target.checked ? [...current, key] : current.filter((entry) => entry !== key))} />
                  <span><strong>{provider.provider_id} / {modelId}</strong><small>{provider.adapter} · {provider.configured ? "configured" : "not configured"} · {provider.live_calls_enabled ? "server live-call opt-in enabled" : "server live-call opt-in disabled"} · {provider.supports_seed ? "seed supported" : "seed unsupported"}</small></span>
                </label>;
              })}
              {providersQuery.data.items.some((provider) => provider.configured && !provider.live_calls_enabled) ? <p className="evaluation-help">The server has not enabled live provider calls. Ask the local Studio owner to configure the opt-in before submitting comparisons.</p> : null}
            </fieldset> : null}
            <form className="evaluation-form" onSubmit={(event) => void runComparison(event)}>
              <label htmlFor="comparison-dataset-json">Comparison dataset JSON</label>
              <textarea id="comparison-dataset-json" value={comparisonJson} onChange={(event) => setComparisonJson(event.target.value)} rows={13} maxLength={MAX_DATASET_BYTES} spellCheck={false} placeholder={'{\n  "schema_version": 1,\n  "dataset_id": "support-qa",\n  "dataset_version": "v1",\n  "samples": [{\n    "sample_id": "case-1",\n    "messages": [{"role": "user", "content": "Question text"}]\n  }]\n}'} />
              <p className="evaluation-help">Up to 50 samples and 512 KiB. Prompts are sent only after you submit. Responses and artifacts come from the configured local API.</p>
              <div className="evaluation-config-grid">
                <label>Trials (1–10)<input type="number" min="1" max="10" step="1" value={trials} onChange={(event) => setTrials(Number(event.target.value))} /></label>
                <label>Base seed<input type="number" min="0" max="2147483647" step="1" value={baseSeed} onChange={(event) => setBaseSeed(Number(event.target.value))} /></label>
                <label>Timeout seconds<input type="number" min="0.1" max="120" step="0.1" value={timeoutSeconds} onChange={(event) => setTimeoutSeconds(Number(event.target.value))} /></label>
                <label>Maximum output tokens<input type="number" min="1" max="8192" step="1" value={maxTokens} onChange={(event) => setMaxTokens(Number(event.target.value))} /></label>
                <label>Temperature (optional)<input type="number" min="0" max="2" step="0.1" value={temperature ?? ""} onChange={(event) => setTemperature(event.target.value === "" ? null : Number(event.target.value))} /></label>
                <label>Top-p (optional)<input type="number" min="0.01" max="1" step="0.01" value={topP ?? ""} onChange={(event) => setTopP(event.target.value === "" ? null : Number(event.target.value))} /></label>
              </div>
              <p className="evaluation-help">Requests are limited to 100 provider calls per run. Seed is recorded for reproducibility; a provider may not honor it.</p>
              {comparisonError ? <p className="evaluation-form-error" role="alert">{comparisonError}</p> : null}
              <button className="button button--primary" type="submit" disabled={!providerCallsEnabled || providersQuery.isPending || providersQuery.isError || comparisonSubmitting}>{comparisonSubmitting ? "Running bounded comparison…" : "Run bounded comparison"}</button>
            </form>
          </div>
        </section>
        <section className="panel" aria-labelledby="comparison-artifact-load-heading">
          <div className="panel-body evaluation-form-body">
            <h3 id="comparison-artifact-load-heading">Load a saved model comparison</h3>
            <p>Loading an artifact reads local persisted comparison evidence and makes no provider call.</p>
            <form className="groundedness-load-form" onSubmit={(event) => void loadComparisonArtifact(event)}>
              <label htmlFor="comparison-artifact-id">Artifact ID</label>
              <input id="comparison-artifact-id" value={comparisonArtifactId} maxLength={36} onChange={(event) => setComparisonArtifactId(event.target.value)} placeholder="UUID" />
              <button className="button button--quiet" type="submit" disabled={comparisonArtifactLoading}>{comparisonArtifactLoading ? "Loading artifact…" : "Load comparison artifact"}</button>
            </form>
          </div>
        </section>
        {comparisonResult ? <div className="evaluation-result-wrap"><ComparisonResults response={comparisonResult} /><button className="button button--quiet" type="button" onClick={() => exportResult(comparisonResult, "model-comparison")}>Export returned artifact (schema version 1)</button></div> : null}
      </>}
      {exportError ? <p className="evaluation-form-error" role="alert">{exportError}</p> : null}
    </section>
  );
}
