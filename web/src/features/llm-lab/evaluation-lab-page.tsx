import { useMemo, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { PageHeader } from "@/components/page-header";
import { ErrorState, LoadingState } from "@/components/shared-states";
import { evaluationLabApi, type EvaluationComparison, type EvaluationJob } from "@/lib/evaluation-lab-api";
import { studioApi } from "@/lib/studio-api";
import { formatEvaluationDataset, parseEvaluationDataset } from "./evaluation-dataset";
import { deriveComparisonScores } from "./evaluation-comparison-scores";
import { summarizeComparisonJob } from "./evaluation-comparison-metrics";
import "./evaluation-lab.css";
import "./evaluation-lab-metrics.css";

const DEFAULT_CASES = `[
  {"case_id":"refund-window","input":{"question":"How long do I have to return an item?"},"expected_output":"30 days"},
  {"case_id":"refund-condition","input":{"question":"Can I return a used item?"},"expected_output":"Unused items only"}
]`;

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : "The evaluation request failed.";
}

export function EvaluationLabPage() {
  const queryClient = useQueryClient();
  const [selectedId, setSelectedId] = useState("");
  const [selectedVersion, setSelectedVersion] = useState<number | null>(null);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [editor, setEditor] = useState(DEFAULT_CASES);
  const [rawImport, setRawImport] = useState<{ format: "csv" | "jsonl"; content: string } | null>(null);
  const [importError, setImportError] = useState("");
  const [error, setError] = useState("");
  const [targetA, setTargetA] = useState("");
  const [targetB, setTargetB] = useState("");
  const [promptTemplate, setPromptTemplate] = useState("Answer the request using the supplied context. Request: {{input}}");
  const [parametersText, setParametersText] = useState('{"max_tokens":64}');
  const [concurrency, setConcurrency] = useState(1);
  const [timeoutSeconds, setTimeoutSeconds] = useState(60);
  const [acknowledged, setAcknowledged] = useState(false);
  const [compareA, setCompareA] = useState("");
  const [compareB, setCompareB] = useState("");
  const [comparison, setComparison] = useState<EvaluationComparison | null>(null);
  const datasets = useQuery({ queryKey: ["evaluation-lab-datasets"], queryFn: () => evaluationLabApi.listDatasets(), retry: false });
  const providers = useQuery({ queryKey: ["evaluation-lab-providers"], queryFn: ({ signal }) => studioApi.listProviders(signal), retry: false });
  const jobs = useQuery({
    queryKey: ["evaluation-lab-jobs"], queryFn: () => evaluationLabApi.listJobs(), retry: false,
    refetchInterval: (query) => query.state.data?.items.some((job) => job.status === "QUEUED" || job.status === "RUNNING") ? 1500 : false,
  });
  const comparisonHistory = useQuery({ queryKey: ["evaluation-lab-comparisons"], queryFn: () => evaluationLabApi.listComparisons(), retry: false });
  const dataset = useQuery({
    queryKey: ["evaluation-lab-dataset", selectedId], queryFn: () => evaluationLabApi.getDataset(selectedId),
    enabled: Boolean(selectedId), retry: false,
  });
  const versions = useQuery({
    queryKey: ["evaluation-lab-versions", selectedId], queryFn: () => evaluationLabApi.listDatasetVersions(selectedId),
    enabled: Boolean(selectedId), retry: false,
  });
  const targets = useMemo(() => (providers.data?.items ?? []).flatMap((provider) =>
    provider.model_ids.map((model_id) => ({ key: `${provider.provider_id}/${model_id}`, provider_id: provider.provider_id, model_id, enabled: provider.configured && provider.live_calls_enabled, adapter: provider.adapter }))), [providers.data]);
  const activeDataset = datasets.data?.items.find((item) => item.dataset_id === selectedId);
  const activeVersion = selectedVersion ?? activeDataset?.version ?? null;

  async function refresh() {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ["evaluation-lab-datasets"] }),
      queryClient.invalidateQueries({ queryKey: ["evaluation-lab-dataset", selectedId] }),
      queryClient.invalidateQueries({ queryKey: ["evaluation-lab-versions", selectedId] }),
      queryClient.invalidateQueries({ queryKey: ["evaluation-lab-jobs"] }),
    ]);
  }

  async function selectDataset(id: string) {
    setSelectedId(id);
    setSelectedVersion(null);
    setError("");
    if (!id) return;
    try {
      const saved = await evaluationLabApi.getDataset(id);
      setSelectedVersion(saved.version);
      setEditor(formatEvaluationDataset(saved.cases ?? []));
    } catch (cause) { setError(errorMessage(cause)); }
  }

  async function saveDataset(event: React.FormEvent) {
    event.preventDefault(); setError("");
    try {
      const cases = parseEvaluationDataset(editor, "preview.json");
      if (selectedId) {
        const version = await evaluationLabApi.createDatasetVersion(selectedId, cases);
        setSelectedVersion(version.version);
      }
      else {
        const created = rawImport
          ? await evaluationLabApi.importDataset({ name, description, ...rawImport })
          : await evaluationLabApi.createDataset({ name, description, cases });
        setSelectedId(created.dataset_id);
        setSelectedVersion(created.version);
        setEditor(formatEvaluationDataset(created.cases ?? cases));
      }
      await refresh();
    } catch (cause) { setError(errorMessage(cause)); }
  }

  async function importFile(file?: File) {
    if (!file) return;
    setImportError("");
    try {
      const content = await file.text();
      const cases = parseEvaluationDataset(content, file.name);
      setEditor(formatEvaluationDataset(cases));
      const extension = file.name.toLowerCase().split(".").pop();
      setRawImport(extension === "csv" ? { format: "csv", content } : extension === "jsonl" || extension === "ndjson" ? { format: "jsonl", content } : null);
    } catch (cause) { setImportError(errorMessage(cause)); }
  }

  async function archiveDataset() {
    if (!selectedId) return;
    setError("");
    try { await evaluationLabApi.archiveDataset(selectedId); setSelectedId(""); await refresh(); }
    catch (cause) { setError(errorMessage(cause)); }
  }

  async function runBatch(event: React.FormEvent) {
    event.preventDefault(); setError("");
    if (!activeDataset || !targetA || !acknowledged) return;
    let parameters: Record<string, unknown>;
    try {
      const parsed: unknown = JSON.parse(parametersText);
      if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) throw new Error("Generation parameters must be a JSON object.");
      parameters = parsed as Record<string, unknown>;
    } catch (cause) { setError(cause instanceof Error ? cause.message : "Generation parameters must be valid JSON."); return; }
    const selectedTargets = [targetA, targetB].filter((value, index, all) => value && all.indexOf(value) === index);
    try {
      for (const key of selectedTargets) {
        const target = targets.find((item) => item.key === key);
        if (!target) throw new Error("Choose an available configured provider and model.");
        await evaluationLabApi.createJob({
          dataset_id: activeDataset.dataset_id, dataset_version: activeVersion ?? activeDataset.version,
          provider_id: target.provider_id, model_id: target.model_id, prompt_template: promptTemplate,
          parameters, concurrency, timeout_seconds: timeoutSeconds,
          acknowledge_provider_data_sharing: true,
        });
      }
      setAcknowledged(false);
      await refresh();
    } catch (cause) { setError(errorMessage(cause)); }
  }

  async function loadJob(job: EvaluationJob) {
    setError("");
    try {
      await evaluationLabApi.getJob(job.job_id);
      await queryClient.invalidateQueries({ queryKey: ["evaluation-lab-jobs"] });
    } catch (cause) { setError(errorMessage(cause)); }
  }

  async function jobAction(action: "cancel" | "resume", jobId: string) {
    setError("");
    try {
      if (action === "cancel") await evaluationLabApi.cancelJob(jobId);
      else {
        const job = (jobs.data?.items ?? []).find((item) => item.job_id === jobId);
        if (!job || !["QUEUED", "OUTCOME_UNKNOWN", "CANCELLED"].includes(job.status) || !job.cases.some((item) => item.status === "QUEUED")) return;
        await evaluationLabApi.resumeJob(jobId);
      }
      await queryClient.invalidateQueries({ queryKey: ["evaluation-lab-jobs"] });
    } catch (cause) { setError(errorMessage(cause)); }
  }

  async function replaceUnknownCase(jobId: string, caseId: string) {
    setError("");
    try {
      await evaluationLabApi.replaceUnknownCase(jobId, caseId);
      await queryClient.invalidateQueries({ queryKey: ["evaluation-lab-jobs"] });
    } catch (cause) { setError(errorMessage(cause)); }
  }

  async function compareRuns(event: React.FormEvent) {
    event.preventDefault(); setError(""); setComparison(null);
    try {
      setComparison(await evaluationLabApi.compareJobs([compareA, compareB]));
      await queryClient.invalidateQueries({ queryKey: ["evaluation-lab-comparisons"] });
    }
    catch (cause) { setError(errorMessage(cause)); }
  }

  async function reloadComparison(comparisonId: string) {
    setError("");
    try { setComparison(await evaluationLabApi.getComparison(comparisonId)); }
    catch (cause) { setError(errorMessage(cause)); }
  }

  async function exportComparison(comparisonId: string) {
    setError("");
    try {
      const artifact = await evaluationLabApi.getComparison(comparisonId);
      const url = URL.createObjectURL(new Blob([JSON.stringify(artifact, null, 2)], { type: "application/json" }));
      const link = document.createElement("a");
      link.href = url;
      link.download = `comparison-${artifact.comparison_id}.json`;
      link.click();
      URL.revokeObjectURL(url);
    } catch (cause) { setError(errorMessage(cause)); }
  }

  const comparableJobs = jobs.data?.items.filter((job) => ["COMPLETED", "FAILED", "CANCELLED", "OUTCOME_UNKNOWN"].includes(job.status) && job.cases.length > 0) ?? [];
  const selectedCompareA = comparableJobs.find((job) => job.job_id === compareA);
  const selectedCompareB = comparableJobs.find((job) => job.job_id === compareB);
  const sameVersion = Boolean(selectedCompareA && selectedCompareB && selectedCompareA.dataset_id === selectedCompareB.dataset_id && selectedCompareA.dataset_version === selectedCompareB.dataset_version);

  const comparisonScores = comparison ? deriveComparisonScores(comparison) : [];

  if (datasets.isPending) return <main className="evaluation-lab-page"><LoadingState title="Loading evaluation datasets" /></main>;

  return <main className="evaluation-lab-page">
    <PageHeader eyebrow="LLM Engineering / Evaluation" title="Model Evaluation Lab" description="Import and version datasets, run configured models against the same cases, and inspect persisted per-case evidence." />
    {datasets.isError ? <ErrorState title="Evaluation Lab is unavailable" onRetry={() => void datasets.refetch()} /> : null}
    {providers.isError ? <p className="evaluation-lab-note" role="status">Provider metadata is unavailable. No models can be run until configured targets load.</p> : null}
    {error ? <p className="evaluation-lab-error" role="alert">{error}</p> : null}
    <section className="evaluation-lab-panel" aria-labelledby="dataset-heading">
      <div className="evaluation-lab-panel__heading"><div><span>01 / DATA</span><h2 id="dataset-heading">Dataset library</h2></div><span className="evaluation-lab-meta">{datasets.data?.items.length ?? 0} saved</span></div>
      <div className="evaluation-lab-grid">
        <div className="evaluation-lab-sidebar">
          <label>Saved datasets<select value={selectedId} onChange={(event) => void selectDataset(event.target.value)}><option value="">New dataset…</option>{(datasets.data?.items ?? []).map((item) => <option key={item.dataset_id} value={item.dataset_id}>{item.name} · v{item.version}{item.archived ? " · archived" : ""}</option>)}</select></label>
          {(datasets.data?.items ?? []).map((item) => <button key={item.dataset_id} className={`evaluation-lab-dataset ${selectedId === item.dataset_id ? "is-active" : ""}`} type="button" onClick={() => void selectDataset(item.dataset_id)}><strong>{item.name}</strong><span>v{item.version} · {item.case_count ?? "?"} cases · {item.archived ? "Archived" : "Active"}</span></button>)}
        </div>
        <form className="evaluation-lab-editor" onSubmit={(event) => void saveDataset(event)}>
          {!selectedId ? <div className="evaluation-lab-inline"><label>Dataset name<input aria-label="Dataset name" required maxLength={120} value={name} onChange={(event) => setName(event.target.value)} /></label><label>Description<input aria-label="Dataset description" maxLength={512} value={description} onChange={(event) => setDescription(event.target.value)} /></label></div> : <div className="evaluation-lab-version-bar"><strong>{dataset.data?.name ?? activeDataset?.name}</strong><label>Preview version<select aria-label="Preview version" value={activeVersion ?? ""} onChange={(event) => { const version = Number(event.target.value); if (!selectedId || !version) return; setSelectedVersion(version); void evaluationLabApi.getDatasetVersion(selectedId, version).then((saved) => setEditor(formatEvaluationDataset(saved.cases))).catch((cause: unknown) => setError(errorMessage(cause))); }}>{(versions.data?.items ?? []).map((version) => <option key={version.version} value={version.version}>v{version.version}</option>)}</select></label>{activeDataset?.archived ? <span>Archived</span> : null}<button className="button button--quiet" type="button" disabled={!activeVersion} onClick={() => { if (selectedId && activeVersion) void evaluationLabApi.getDatasetVersion(selectedId, activeVersion).then((saved) => setEditor(formatEvaluationDataset(saved.cases))).catch((cause: unknown) => setError(errorMessage(cause))); }}>Reload saved version</button><button className="button button--quiet" type="button" disabled={!dataset.data || dataset.data.archived} onClick={() => void archiveDataset()}>Archive</button></div>}
          {dataset.isError ? <p className="evaluation-lab-error" role="alert">This dataset could not be loaded.</p> : null}
          <label className="evaluation-lab-import">Import CSV, JSONL, or JSON<input type="file" accept=".csv,.jsonl,.ndjson,.json,text/csv,application/json" onChange={(event) => void importFile(event.target.files?.[0])} /><span>CSV columns: case_id, input, expected_output. JSON uses an array; JSONL uses one case per line.</span></label>
          <label>Cases preview and editor<textarea aria-label="Cases JSON editor" spellCheck={false} rows={14} value={editor} onChange={(event) => { setRawImport(null); setEditor(event.target.value); }} /></label>
          {importError ? <p className="evaluation-lab-error" role="alert">{importError}</p> : null}
          <div className="evaluation-lab-actions"><span>{(() => { try { return `${parseEvaluationDataset(editor, "preview.json").length} valid cases`; } catch { return "Preview has validation errors"; } })()}</span><button className="button button--primary" type="submit" disabled={Boolean(activeDataset?.archived)}>{selectedId ? "Save as new version" : "Create dataset"}</button></div>
          {versions.data?.items.length ? <details className="evaluation-lab-history"><summary>Version history ({versions.data.items.length})</summary>{versions.data.items.map((version) => <button className="button button--quiet" key={version.version} type="button" onClick={() => { setSelectedVersion(version.version); void evaluationLabApi.getDatasetVersion(selectedId, version.version).then((saved) => setEditor(formatEvaluationDataset(saved.cases))).catch((cause: unknown) => setError(errorMessage(cause))); }}>v{version.version} · {version.fingerprint.slice(0, 12)} · {new Date(version.created_at).toLocaleString()}</button>)}</details> : null}
        </form>
      </div>
    </section>

    <section className="evaluation-lab-panel" aria-labelledby="run-heading">
      <div className="evaluation-lab-panel__heading"><div><span>02 / EXECUTE</span><h2 id="run-heading">Batch runs</h2></div><span className="evaluation-lab-meta">Persisted model outputs</span></div>
      <form className="evaluation-lab-run-form" onSubmit={(event) => void runBatch(event)}>
        <label>Dataset<select aria-label="Evaluation dataset" value={selectedId} onChange={(event) => void selectDataset(event.target.value)}><option value="">Select dataset…</option>{(datasets.data?.items ?? []).filter((item) => !item.archived).map((item) => <option key={item.dataset_id} value={item.dataset_id}>{item.name} · v{item.version}</option>)}</select></label>
        <label>Dataset version<select aria-label="Evaluation dataset version" value={activeVersion ?? ""} onChange={(event) => { const version = Number(event.target.value); setSelectedVersion(version || null); if (selectedId && version) void evaluationLabApi.getDatasetVersion(selectedId, version).then((saved) => setEditor(formatEvaluationDataset(saved.cases))).catch((cause: unknown) => setError(errorMessage(cause))); }}><option value="">Select version…</option>{(versions.data?.items ?? []).map((version) => <option key={version.version} value={version.version}>v{version.version}</option>)}</select></label>
        <label>Primary model<select aria-label="Primary model" value={targetA} onChange={(event) => setTargetA(event.target.value)}><option value="">Select model…</option>{targets.map((target) => <option key={target.key} value={target.key} disabled={!target.enabled}>{target.key} · {target.adapter}{target.enabled ? "" : " · disabled"}</option>)}</select></label>
        <label>Comparison model (optional)<select aria-label="Comparison model" value={targetB} onChange={(event) => setTargetB(event.target.value)}><option value="">None</option>{targets.map((target) => <option key={target.key} value={target.key} disabled={!target.enabled || target.key === targetA}>{target.key} · {target.adapter}</option>)}</select></label>
        <label className="evaluation-lab-prompt">Prompt template<textarea aria-label="Prompt template" rows={3} value={promptTemplate} onChange={(event) => setPromptTemplate(event.target.value)} /><span>Include <code>{"{{input}}"}</code> where each case input should be inserted.</span></label>
        <label>Generation parameters (JSON)<textarea aria-label="Generation parameters JSON" rows={3} value={parametersText} onChange={(event) => setParametersText(event.target.value)} /><span>Provider parameters, for example <code>{'{"max_tokens":64}'}</code>.</span></label>
        <label>Concurrency<input aria-label="Generation concurrency" type="number" min="1" max="8" value={concurrency} onChange={(event) => setConcurrency(Math.max(1, Math.min(8, Number(event.target.value) || 1)))} /></label>
        <label>Per-case timeout (seconds)<input aria-label="Generation timeout seconds" type="number" min="1" max="300" value={timeoutSeconds} onChange={(event) => setTimeoutSeconds(Math.max(1, Math.min(300, Number(event.target.value) || 1)))} /></label>
        <label className="evaluation-lab-ack"><input type="checkbox" checked={acknowledged} onChange={(event) => setAcknowledged(event.target.checked)} />I acknowledge that inputs will be sent to the selected provider and may incur cost.</label>
        <button className="button button--primary" type="submit" disabled={!activeDataset || activeDataset.archived || !targetA || !acknowledged || !promptTemplate.includes("{{input}}")}>Run evaluation batch</button>
      </form>
      <div className="evaluation-lab-job-list" aria-live="polite">{(jobs.data?.items ?? []).map((job) => <article key={job.job_id} className="evaluation-lab-job">
        <header><div><strong>{job.config.provider_id}/{job.config.model_id}</strong><small>{job.job_id}</small></div><span className={`evaluation-lab-status evaluation-lab-status--${job.status.toLowerCase()}`}>{job.status}</span></header>
        <p>Dataset {job.dataset_id.slice(0, 8)} · v{job.dataset_version} · {job.cases.length} cases · {new Date(job.created_at ?? "").toLocaleString()}</p>
        <div className="evaluation-lab-case-list">{job.cases.map((item) => <details key={item.case_id}><summary><span>{item.case_id}</span><span>{item.status}{item.latency_ms === undefined ? "" : ` · ${item.latency_ms.toFixed(1)} ms`}</span></summary>{item.output ? <pre>{item.output}</pre> : null}{item.error_code ? <p className="evaluation-lab-error">{item.error_code}</p> : null}{item.usage ? <small>{item.usage.total_tokens ?? "?"} tokens</small> : null}{item.status === "OUTCOME_UNKNOWN" ? <button className="button button--quiet" type="button" onClick={() => void replaceUnknownCase(job.job_id, item.case_id)}>Explicitly replace unknown outcome</button> : null}</details>)}</div>
        <footer><button className="button button--quiet" type="button" onClick={() => void loadJob(job)}>Reload persisted result</button>{job.status === "RUNNING" ? <button className="button button--quiet" type="button" onClick={() => void jobAction("cancel", job.job_id)}>Cancel run</button> : null}{["QUEUED", "OUTCOME_UNKNOWN", "CANCELLED"].includes(job.status) && job.cases.some((item) => item.status === "QUEUED") ? <button className="button button--quiet" type="button" onClick={() => void jobAction("resume", job.job_id)}>Resume queued cases</button> : null}<button className="button button--quiet" type="button" onClick={() => void evaluationLabApi.exportJob(job.job_id).then((data) => { const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: "application/json" })); const link = document.createElement("a"); link.href = url; link.download = `evaluation-${job.job_id}.json`; link.click(); URL.revokeObjectURL(url); }).catch((cause: unknown) => setError(errorMessage(cause)))}>Export JSON</button></footer>
      </article>)}</div>
      {jobs.isError ? <ErrorState title="Saved evaluation runs are unavailable" onRetry={() => void jobs.refetch()} /> : null}
      <section id="comparison" className="evaluation-lab-compare" aria-labelledby="compare-heading">
        <h3 id="compare-heading">Compare persisted runs</h3>
        <form onSubmit={(event) => void compareRuns(event)}>
          <label>Run A<select value={compareA} onChange={(event) => setCompareA(event.target.value)}><option value="">Select run…</option>{comparableJobs.map((job) => <option key={job.job_id} value={job.job_id}>{job.config.provider_id}/{job.config.model_id} · v{job.dataset_version} · {job.job_id.slice(0, 8)}</option>)}</select></label>
          <label>Run B<select value={compareB} onChange={(event) => setCompareB(event.target.value)}><option value="">Select run…</option>{comparableJobs.filter((job) => job.job_id !== compareA).map((job) => <option key={job.job_id} value={job.job_id}>{job.config.provider_id}/{job.config.model_id} · v{job.dataset_version} · {job.job_id.slice(0, 8)}</option>)}</select></label>
          <button className="button button--quiet" type="submit" disabled={!sameVersion}>Compare same dataset version</button>
        </form>
        {comparisonHistory.data?.items.length ? <details className="evaluation-lab-history"><summary>Saved comparison history ({comparisonHistory.data.items.length})</summary>{comparisonHistory.data.items.map((item) => <button className="button button--quiet" key={item.comparison_id} type="button" onClick={() => void reloadComparison(item.comparison_id)}>v{item.dataset_version} · {item.jobs.map((job) => `${job.provider_id}/${job.model_id}`).join(" vs ")} · {item.comparison_id.slice(0, 12)}</button>)}</details> : null}
        {comparison ? <div className="evaluation-lab-metrics">
          {comparison.jobs.map((job) => { const stats = summarizeComparisonJob(job); return <article key={job.job_id}><strong>{job.provider_id}/{job.model_id}</strong><span>{stats.meanLatency === null ? "Latency unavailable" : `Mean latency ${stats.meanLatency.toFixed(1)} ms`}</span><span>{stats.failed}/{stats.total} failed cases · {stats.failedRate === null ? "failure rate unavailable" : `${(stats.failedRate * 100).toFixed(1)}%`}</span><span>{stats.unknown} unknown outcomes · {stats.cancelled} cancelled · {stats.pending} pending</span><span>{stats.tokens === null ? "Token usage unavailable" : `${stats.tokens} tokens`}</span><span>Cost unavailable · no versioned pricing was recorded</span></article>; })}
          <section className="evaluation-lab-score-comparisons" aria-label="Pinned rubric score comparisons"><h3>Judge score comparison</h3>{comparisonScores.length ? comparisonScores.map((group) => <article key={`${group.rubric_id}:${group.rubric_version}:${group.judge_provider_id}:${group.judge_model_id}`}><h4>Rubric {group.rubric_id.slice(0, 8)} v{group.rubric_version} · judge {group.judge_provider_id}/{group.judge_model_id}</h4><p>Aggregate mean is the mean of available per-case judged means (0–100); counts show valid observations and observed cases.</p><div className="evaluation-lab-score-models">{group.scores.map((score) => <p key={score.job_id}><strong>{score.provider_id}/{score.model_id}</strong><span>Aggregate mean: {score.mean === null ? "unavailable · no matching completed judgment" : `${score.mean.toFixed(1)}/100`}</span><span>{score.valid_observations} valid observations across {score.observed_cases} cases</span></p>)}</div><div className="evaluation-lab-score-cases">{group.cases.map((item) => <p key={item.case_id}><strong>{item.case_id}</strong>{item.scores.map((score) => { const job = comparison.jobs.find((entry) => entry.job_id === score.job_id); return <span key={score.job_id}>{job?.provider_id}/{job?.model_id}: {score.mean === null ? "unavailable" : `${score.mean.toFixed(1)}/100`} ({score.valid_observations} valid)</span>; })}</p>)}</div></article>) : <p>Score unavailable · this comparison snapshot has no completed judgments.</p>}</section>
          <div className="evaluation-lab-output-cases" aria-label="Side-by-side model outputs">{(comparison.jobs[0]?.cases ?? []).map((item) => <article key={item.case_id}><strong>{item.case_id}</strong><div>{comparison.jobs.map((job) => <section key={job.job_id}><span>{job.provider_id}/{job.model_id} · {job.cases.find((entry) => entry.case_id === item.case_id)?.status ?? "missing"}</span><pre>{job.cases.find((entry) => entry.case_id === item.case_id)?.output ?? "No persisted output."}</pre></section>)}</div></article>)}</div>
          <p>Comparison for dataset {comparison.dataset_id.slice(0, 8)} · version {comparison.dataset_version}. Outputs and metrics come from persisted run evidence.</p>
          <button className="button button--quiet" type="button" onClick={() => void exportComparison(comparison.comparison_id)}>Export comparison JSON</button>
        </div> : null}
      </section>
    </section>
  </main>;
}
