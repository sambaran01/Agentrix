import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { PageHeader } from "@/components/page-header";
import { ErrorState, LoadingState } from "@/components/shared-states";
import { studioApi, type StudioPersistentRagRun, type StudioProviderSummary, type StudioRagSearchResult } from "@/lib/studio-api";
import "./llm-lab-runs.css";

function targets(items: StudioProviderSummary[]) {
  return items.flatMap((provider) => provider.model_ids.filter(() => provider.configured).map((model_id) => ({
    key: `${provider.provider_id}/${model_id}`, provider_id: provider.provider_id, model_id,
    label: `${provider.provider_id} / ${model_id}${provider.live_calls_enabled ? "" : " · live calls disabled"}`,
    enabled: provider.live_calls_enabled,
  })));
}

export function RagLabPage() {
  const queryClient = useQueryClient();
  const [collectionId, setCollectionId] = useState("");
  const [collectionName, setCollectionName] = useState("");
  const [description, setDescription] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [question, setQuestion] = useState("");
  const [topK, setTopK] = useState(5);
  const [targetKey, setTargetKey] = useState("");
  const [acknowledged, setAcknowledged] = useState(false);
  const [searchResult, setSearchResult] = useState<StudioRagSearchResult | null>(null);
  const [run, setRun] = useState<StudioPersistentRagRun | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const collections = useQuery({ queryKey: ["persistent-rag-collections"], queryFn: ({ signal }) => studioApi.listRagCollections(signal), retry: false });
  const selectedCollection = collections.data?.items.find((item) => item.collection_id === collectionId) ?? collections.data?.items[0];
  const documents = useQuery({
    queryKey: ["persistent-rag-documents", selectedCollection?.collection_id],
    queryFn: ({ signal }) => studioApi.listRagDocuments(selectedCollection!.collection_id, signal),
    enabled: Boolean(selectedCollection), retry: false,
    refetchInterval: (query) => query.state.data?.items.some((item) => ["QUEUED", "PARSING", "CHUNKING", "EMBEDDING", "INDEXING"].includes(item.status)) ? 1500 : false,
  });
  const history = useQuery({ queryKey: ["persistent-rag-history", selectedCollection?.collection_id], queryFn: ({ signal }) => studioApi.listPersistentRagRuns(selectedCollection!.collection_id, signal), enabled: Boolean(selectedCollection), retry: false });
  const providers = useQuery({ queryKey: ["studio-providers"], queryFn: ({ signal }) => studioApi.listProviders(signal), retry: false });
  const providerTargets = targets(providers.data?.items ?? []);
  const target = providerTargets.find((item) => item.key === targetKey);

  async function createCollection(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault(); setError(null); setBusy(true);
    try { const created = await studioApi.createRagCollection({ name: collectionName.trim(), ...(description.trim() ? { description: description.trim() } : {}) }); setCollectionId(created.collection_id); setCollectionName(""); setDescription(""); await queryClient.invalidateQueries({ queryKey: ["persistent-rag-collections"] }); }
    catch (cause) { setError(cause instanceof Error ? cause.message : "Collection could not be created."); }
    finally { setBusy(false); }
  }

  async function uploadDocument(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault(); setError(null);
    if (!selectedCollection || !file) { setError("Select a collection and a TXT, Markdown, or text-based PDF file."); return; }
    if (file.size < 1 || file.size > 1 * 1024 * 1024) { setError("Document size must be between 1 byte and 1 MiB."); return; }
    setBusy(true);
    try { await studioApi.uploadRagDocument(selectedCollection.collection_id, file); setFile(null); const input = document.getElementById("rag-document-file") as HTMLInputElement | null; if (input) input.value = ""; await queryClient.invalidateQueries({ queryKey: ["persistent-rag-documents"] }); }
    catch (cause) { setError(cause instanceof Error ? cause.message : "Document upload failed."); }
    finally { setBusy(false); }
  }

  async function retryIngestion(jobId: string) {
    setError(null); setBusy(true);
    try {
      await studioApi.retryRagIngestion(jobId);
      await queryClient.invalidateQueries({ queryKey: ["persistent-rag-documents"] });
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Ingestion retry failed.");
    } finally { setBusy(false); }
  }

  async function retrieve() {
    if (!selectedCollection || !question.trim()) { setError("Choose a collection and enter a question."); return; }
    setError(null); setBusy(true); setRun(null);
    try { setSearchResult(await studioApi.searchRagCollection(selectedCollection.collection_id, { query: question.trim(), top_k: topK })); }
    catch (cause) { setError(cause instanceof Error ? cause.message : "Persistent retrieval failed."); }
    finally { setBusy(false); }
  }

  async function generate() {
    if (!selectedCollection || !target || !target.enabled) { setError("Select a configured model with explicit server live-call opt-in."); return; }
    if (!acknowledged) { setError("Acknowledge that retrieved document text will be sent to the selected model."); return; }
    setError(null); setBusy(true);
    try { const result = await studioApi.createPersistentRagRun({ collection_id: selectedCollection.collection_id, provider_id: target.provider_id, model_id: target.model_id, question: question.trim(), top_k: topK, acknowledge_provider_data_sharing: true }); setRun(result); await queryClient.invalidateQueries({ queryKey: ["persistent-rag-history"] }); }
    catch (cause) { setError(cause instanceof Error ? cause.message : "RAG generation failed."); }
    finally { setBusy(false); }
  }

  async function loadRun(id: string) {
    setError(null); setBusy(true);
    try { const result = await studioApi.getPersistentRagRun(id); setRun(result); setQuestion(result.question); }
    catch (cause) { setError(cause instanceof Error ? cause.message : "Saved RAG run could not be loaded."); }
    finally { setBusy(false); }
  }

  return <main className="llm-lab-run-page">
    <PageHeader eyebrow="LLM Engineering / RAG" title="RAG Testing Lab" description="Upload documents, persist their chunks and embeddings in owner-scoped pgvector storage, retrieve evidence, generate answers, and revisit saved runs." />
    {collections.isPending ? <LoadingState title="Loading RAG collections" /> : null}
    {collections.isError ? <ErrorState title="RAG collections are unavailable" onRetry={() => void collections.refetch()} /> : null}
    <section className="llm-lab-run-panel" aria-labelledby="rag-collection-heading"><h2 id="rag-collection-heading">Collections</h2>
      <form className="rag-inline-form" onSubmit={(event) => void createCollection(event)}><label>Collection name<input required maxLength={128} value={collectionName} onChange={(event) => setCollectionName(event.target.value)} /></label><label>Description<input maxLength={512} value={description} onChange={(event) => setDescription(event.target.value)} /></label><button className="button button--primary" disabled={busy}>Create collection</button></form>
      <label className="rag-select-label">Active collection<select value={selectedCollection?.collection_id ?? ""} onChange={(event) => { setCollectionId(event.target.value); setRun(null); setSearchResult(null); }}><option value="">Select a collection…</option>{(collections.data?.items ?? []).map((item) => <option key={item.collection_id} value={item.collection_id}>{item.name} · {item.status}</option>)}</select></label>
      {selectedCollection ? <p className="llm-lab-run-note">{selectedCollection.embedding_provider} / {selectedCollection.embedding_model_id} · {selectedCollection.embedding_dimensions} dimensions · {selectedCollection.status}</p> : <p className="llm-lab-run-note">Create a collection to begin. Owner identity is resolved by the Studio server and is never sent from the browser.</p>}
    </section>
    <section className="llm-lab-run-panel" aria-labelledby="rag-documents-heading"><h2 id="rag-documents-heading">Documents and ingestion</h2>
      <form className="rag-inline-form" onSubmit={(event) => void uploadDocument(event)}><label>Upload TXT, Markdown, or PDF<input id="rag-document-file" type="file" accept=".txt,.md,.markdown,.pdf,text/plain,text/markdown,application/pdf" onChange={(event) => setFile(event.target.files?.[0] ?? null)} /></label><button className="button button--primary" disabled={busy || !selectedCollection || !file}>Upload and index</button></form>
      {documents.isError ? <ErrorState title="Documents could not be loaded" onRetry={() => void documents.refetch()} /> : null}
      <div className="rag-document-list">{(documents.data?.items ?? []).map((item) => <article key={item.document_id}><strong>{item.filename}</strong><span>{item.status} · {item.chunk_count} chunks · {item.file_size} bytes</span><small>Job {item.ingestion_job_id} · sha256:{item.content_sha256}</small>{item.status === "FAILED" ? <button className="button button--quiet" type="button" disabled={busy} onClick={() => void retryIngestion(item.ingestion_job_id)}>Retry ingestion</button> : null}</article>)}</div>
      <p className="llm-lab-run-note">Accepted files are size-limited and parsed as text; upload contents are treated as untrusted data. Ingestion progress refreshes while jobs are active.</p>
    </section>
    <section className="llm-lab-run-panel" aria-labelledby="rag-query-heading"><h2 id="rag-query-heading">Retrieve and generate</h2>
      <label>Question<textarea value={question} maxLength={16_000} rows={3} onChange={(event) => setQuestion(event.target.value)} /></label><label>Top K<input type="number" min={1} max={20} value={topK} onChange={(event) => setTopK(Math.max(1, Math.min(20, Number(event.target.value) || 1)))} /></label>
      <div className="rag-actions"><button className="button button--quiet" type="button" disabled={busy || !selectedCollection} onClick={() => void retrieve()}>Search pgvector</button><label>Answer model<select value={targetKey} onChange={(event) => setTargetKey(event.target.value)}><option value="">Select model…</option>{providerTargets.map((item) => <option key={item.key} value={item.key} disabled={!item.enabled}>{item.label}</option>)}</select></label><button className="button button--primary" type="button" disabled={busy || !selectedCollection || !target} onClick={() => void generate()}>Generate and save answer</button></div>
      <label className="llm-lab-run-check"><input type="checkbox" checked={acknowledged} onChange={(event) => setAcknowledged(event.target.checked)} /><span>I acknowledge that the question and retrieved document text will be sent to the selected provider, which may incur cost.</span></label>
      {error ? <p className="llm-lab-run-error" role="alert">{error}</p> : null}
      {searchResult ? <><h3>Retrieved evidence · {searchResult.latency_ms.toFixed(1)} ms</h3><div className="rag-chunk-list">{searchResult.items.map((chunk) => <article key={chunk.chunk_id}><header><strong>{chunk.filename}</strong><span>score {chunk.score.toFixed(4)} · chars {chunk.start_char}–{chunk.end_char}</span></header><p>{chunk.content}</p><small>{chunk.chunk_id} · {chunk.document_id}</small></article>)}</div></> : null}
      {run ? <div className="rag-run-result"><h3>Persisted answer · {run.status}</h3><p>{run.answer ?? "No answer was recorded."}</p><p className="llm-lab-run-note">Run {run.run_id} · {run.provider_id}/{run.model_id} · retrieval {run.retrieval_latency_ms === null ? "unavailable" : `${run.retrieval_latency_ms.toFixed(1)} ms`} · generation {run.generation_latency_ms === null ? "unavailable" : `${run.generation_latency_ms.toFixed(1)} ms`} · tokens {run.usage?.total_tokens ?? "not recorded"}</p><h4>Source references</h4>{run.citations.length ? run.citations.map((citation) => <p key={citation.chunk_id}><code>{citation.filename}</code> · {citation.start_char}–{citation.end_char} · {citation.chunk_id}</p>) : <p>No citations were recorded.</p>}</div> : null}
    </section>
    <section className="llm-lab-run-panel" aria-labelledby="rag-history-heading"><h2 id="rag-history-heading">RAG run history</h2>{history.isError ? <ErrorState title="RAG history is unavailable" onRetry={() => void history.refetch()} /> : null}<div className="rag-history-list">{(history.data?.items ?? []).map((item) => <button key={item.run_id} className="button button--quiet" type="button" disabled={busy} onClick={() => void loadRun(item.run_id)}>{new Date(item.created_at).toLocaleString()} · {item.status} · {item.question.slice(0, 100)}</button>)}</div></section>
  </main>;
}
