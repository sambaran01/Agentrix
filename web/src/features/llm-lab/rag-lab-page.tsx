import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";

import { ErrorState, LoadingState } from "@/components/shared-states";
import { PageHeader } from "@/components/page-header";
import { studioApi, type StudioProviderSummary, type StudioRagLabResponse } from "@/lib/studio-api";

import "./llm-lab-runs.css";

const DEFAULT_DOCUMENTS = JSON.stringify([
  { source_id: "returns-guide", version: "v1", content: "Eligible items can be returned within thirty days." },
  { source_id: "shipping-guide", version: "v1", content: "Standard shipping takes five business days." },
], null, 2);

function modelOptions(items: StudioProviderSummary[]) {
  return items.flatMap((provider) => provider.model_ids.map((model_id) => ({
    key: `${provider.provider_id}/${model_id}`,
    provider_id: provider.provider_id,
    model_id,
    label: `${provider.provider_id} / ${model_id}${provider.configured ? "" : " · not configured"}`,
    configured: provider.configured,
  })));
}

function selectedTarget(key: string, items: StudioProviderSummary[]) {
  return modelOptions(items).find((item) => item.key === key);
}

function metricsText(value: number | null): string {
  return value === null ? "Not recorded" : value.toFixed(3);
}

export function RagLabPage() {
  const [searchParams] = useSearchParams();
  const providers = useQuery({
    queryKey: ["studio-providers"],
    queryFn: ({ signal }) => studioApi.listProviders(signal),
    retry: false,
  });
  const capabilities = useQuery({
    queryKey: ["rag-lab-capabilities"],
    queryFn: ({ signal }) => studioApi.getRagLabCapabilities(signal),
    retry: false,
  });
  const [targetKey, setTargetKey] = useState("");
  const [query, setQuery] = useState("How long do I have to return an eligible item?");
  const [documentsJson, setDocumentsJson] = useState(DEFAULT_DOCUMENTS);
  const [relevanceJson, setRelevanceJson] = useState('{"returns-guide": 3}');
  const [acknowledged, setAcknowledged] = useState(false);
  const [artifactId, setArtifactId] = useState(searchParams.get("artifact_id") ?? "");
  const [result, setResult] = useState<StudioRagLabResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const items = providers.data?.items ?? [];
  const target = selectedTarget(targetKey, items);

  async function execute(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    setResult(null);
    if (!target || !target.configured) {
      setError("Select a configured provider and model from the local registry.");
      return;
    }
    if (!acknowledged) {
      setError("Acknowledge that query and retrieved document text will be sent to the selected model.");
      return;
    }
    let documents: Array<{ source_id: string; version: string; content: string }>;
    let relevance: Record<string, number>;
    try {
      const parsedDocuments: unknown = JSON.parse(documentsJson);
      if (!Array.isArray(parsedDocuments) || parsedDocuments.length < 1 || parsedDocuments.length > 128) throw new Error();
      documents = parsedDocuments as typeof documents;
      const parsedRelevance: unknown = JSON.parse(relevanceJson);
      if (typeof parsedRelevance !== "object" || parsedRelevance === null || Array.isArray(parsedRelevance)) throw new Error();
      relevance = parsedRelevance as Record<string, number>;
    } catch {
      setError("Documents and source relevance must be valid bounded JSON values.");
      return;
    }
    setBusy(true);
    try {
      const response = await studioApi.runRagLab({
        provider_id: target.provider_id,
        model_id: target.model_id,
        query,
        documents,
        relevance_by_source: relevance,
        k: 5,
        corpus_version: "studio-rag-v1",
        acknowledge_provider_data_sharing: true,
      });
      setArtifactId(response.artifact_id);
      setResult(response);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "The RAG lab did not return evidence.");
    } finally {
      setBusy(false);
    }
  }

  async function loadArtifact(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    setResult(null);
    try {
      const response = await studioApi.getRagLab(artifactId.trim());
      setResult(response);
    } catch {
      setError("The RAG lab artifact could not be loaded.");
    }
  }

  return (
    <main className="llm-lab-run-page">
      <PageHeader eyebrow="LLM Engineering / RAG" title="RAG Testing Lab" description="Build a bounded temporary corpus, chunk and embed it, retrieve evidence, generate a cited answer, and inspect persisted evaluation evidence." />
      <section className="llm-lab-run-panel" aria-label="RAG server capabilities">
        {capabilities.isPending ? <LoadingState title="Checking RAG configuration">This reads server configuration only and makes no provider calls.</LoadingState> : null}
        {capabilities.isError ? <ErrorState title="RAG configuration is unavailable" onRetry={() => void capabilities.refetch()} /> : null}
        {capabilities.data ? <>
          <p className="llm-lab-run-note" role="status">
            Embeddings: {capabilities.data.embedding_configured ? `${capabilities.data.embedding_provider} / ${capabilities.data.embedding_model_id} (${capabilities.data.embedding_dimension} dimensions; ${capabilities.data.embedding_evidence_scope})` : "not configured"} · Qdrant client: {capabilities.data.qdrant_available ? "available" : "not installed"} · live model calls: {capabilities.data.live_provider_calls_enabled ? "enabled by server" : "disabled by server"}
          </p>
          {capabilities.data.embedding_evidence_scope === "deterministic_fake_embeddings" ? <p className="llm-lab-run-warning">These hash-based embeddings are deterministic fixtures, not semantic vectors. Retrieval-quality scores do not establish semantic quality.</p> : null}
        </> : null}
      </section>
      {providers.isPending ? <LoadingState title="Loading configured models" /> : null}
      {providers.isError ? <ErrorState title="Provider registry is unavailable" onRetry={() => void providers.refetch()} /> : null}
      <form className="llm-lab-run-panel llm-lab-run-form" onSubmit={(event) => void execute(event)}>
        <label>Answer model
          <select value={targetKey} onChange={(event) => setTargetKey(event.target.value)} disabled={busy}>
            <option value="">Select a registered model…</option>
            {modelOptions(items).map((item) => <option key={item.key} value={item.key} disabled={!item.configured}>{item.label}</option>)}
          </select>
        </label>
        <label>Query<textarea value={query} maxLength={16_000} rows={3} onChange={(event) => setQuery(event.target.value)} /></label>
        <label>Source documents JSON<textarea value={documentsJson} maxLength={900_000} rows={10} spellCheck={false} onChange={(event) => setDocumentsJson(event.target.value)} /></label>
        <p className="llm-lab-run-note">Documents are chunked and indexed in a temporary in-memory Qdrant collection. Source relevance is applied to each source’s generated chunks. Document text is sent to the embedding provider and, for retrieved chunks, to the answer model.</p>
        <label>Relevance by source ID JSON<textarea value={relevanceJson} maxLength={16_384} rows={3} spellCheck={false} onChange={(event) => setRelevanceJson(event.target.value)} /></label>
        <label className="llm-lab-run-check"><input type="checkbox" checked={acknowledged} onChange={(event) => setAcknowledged(event.target.checked)} /><span>I understand this run sends document text to the configured embedding provider and retrieved content to the selected model; provider use may incur charges.</span></label>
        {error ? <p className="llm-lab-run-error" role="alert">{error}</p> : null}
        <button className="button button--primary" type="submit" disabled={busy || !providers.data}>{busy ? "Running retrieval and generation…" : "Run RAG test"}</button>
      </form>
      <section className="llm-lab-run-panel" aria-labelledby="rag-artifact-heading">
        <h2 id="rag-artifact-heading">Load saved evidence</h2>
        <form className="llm-lab-run-load" onSubmit={(event) => void loadArtifact(event)}>
          <label>Artifact ID<input value={artifactId} maxLength={36} onChange={(event) => setArtifactId(event.target.value)} placeholder="UUID" /></label>
          <button className="button button--quiet" type="submit" disabled={!artifactId.trim()}>Load artifact</button>
        </form>
      </section>
      {result ? <section className="llm-lab-run-panel" aria-labelledby="rag-result-heading">
        <h2 id="rag-result-heading">Persisted RAG execution evidence</h2>
        <p>Artifact <code>{result.artifact_id}</code> · answer hash <code>{result.result.answer_sha256}</code>. Raw answer and document text are not retained.</p>
        <dl className="llm-lab-run-facts">
          <div><dt>Corpus manifest</dt><dd><code>{result.result.corpus_manifest_digest}</code></dd></div>
          <div><dt>Retrieved chunks</dt><dd>{result.result.retrieved_document_ids.length ? result.result.retrieved_document_ids.map((id) => <code key={id}>{id} </code>) : "None"}</dd></div>
          <div><dt>Embedding evidence</dt><dd>{result.result.embedding_provider} / {result.result.embedding_model_id}; {result.result.embedding_evidence_scope}</dd></div>
          <div><dt>Answer checks</dt><dd>{result.result.answer_validation.passed ? "Passed" : "Failed"} · deterministic fixture checks</dd></div>
          <div><dt>Latency</dt><dd>{result.result.latency_seconds === null ? "Unavailable" : `${(result.result.latency_seconds * 1000).toFixed(1)} ms`}</dd></div>
          <div><dt>Token usage</dt><dd>{result.result.usage ? `${result.result.usage.total_tokens} observed` : "Unavailable"}</dd></div>
        </dl>
        <div className="llm-lab-run-metrics" aria-label="Retrieval metrics">
          {[["Recall@k", result.result.retrieval_metrics.recall_at_k], ["Precision@k", result.result.retrieval_metrics.precision_at_k], ["Hit rate@k", result.result.retrieval_metrics.hit_rate_at_k], ["MRR", result.result.retrieval_metrics.mean_reciprocal_rank], ["nDCG@k", result.result.retrieval_metrics.ndcg_at_k]].map(([name, value]) => <div key={String(name)}><span>{name}</span><strong>{metricsText(value as number | null)}</strong></div>)}
        </div>
        <p className="llm-lab-run-note">Retrieval metrics are {result.result.retrieval_metrics.status.toLowerCase()}; deterministic answer checks do not establish semantic groundedness. Use the separate acknowledged groundedness judge for subjective evidence.</p>
      </section> : null}
    </main>
  );
}
