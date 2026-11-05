import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { ArrowUpRight, Braces, CircleGauge, FlaskConical, GitCompareArrows, History, SearchCheck, Server, Settings2, ShieldCheck, Workflow } from "lucide-react";
import { Link } from "react-router-dom";

import { EmptyState, ErrorState, LoadingState } from "@/components/shared-states";
import { PageHeader } from "@/components/page-header";
import { studioApi, type EvaluationArtifactHistoryItem } from "@/lib/studio-api";
import "./llm-lab.css";

const WORKFLOWS = [
  {
    title: "Agent execution",
    description: "Build and submit dependency graphs from executable handlers exposed by the coordinator.",
    status: "Available",
    kind: "available",
    destination: "/workflows/new",
    icon: Workflow,
  },
  {
    title: "Model Evaluation Lab",
    description: "Run configured models against immutable dataset versions and review persisted per-case outputs.",
    status: "Available locally",
    kind: "available",
    destination: "/llm-lab/evaluation",
    icon: Braces,
  },
  {
    title: "LLM-as-a-Judge",
    description: "Version weighted rubrics, inspect repeated judgments, reverse pairwise answer order, and judge saved RAG evidence.",
    status: "Requires server opt-in",
    kind: "gated",
    destination: "/llm-lab/judge",
    icon: CircleGauge,
  },
  {
    title: "RAG Testing Lab",
    description: "Run retrieval and cited answer generation with configured embedding and model providers; scoring checks remain explicitly scoped.",
    status: "Configured providers required",
    kind: "gated",
    destination: "/llm-lab/rag",
    icon: SearchCheck,
  },
  {
    title: "Prompt Injection & Guardrail Testing",
    description: "Run registered synthetic attacks; deterministic scans report indicators only and cannot prove jailbreak resistance.",
    status: "Requires server opt-in",
    kind: "gated",
    destination: "/llm-lab/prompt-injection",
    icon: FlaskConical,
  },
  {
    title: "Security Lab",
    description: "Persist versioned attack datasets and guardrail policies, run bounded campaigns against registered RAG targets, and inspect redacted findings and comparable history.",
    status: "Local authenticated API",
    kind: "available",
    destination: "/llm-lab/security",
    icon: ShieldCheck,
  },
  {
    title: "Cross-Provider Model Comparison",
    description: "Compare persisted outputs from the same dataset version; cost remains unavailable without verified price evidence.",
    status: "Requires server opt-in",
    kind: "gated",
    destination: "/llm-lab/evaluation#comparison",
    icon: GitCompareArrows,
  },
  {
    title: "Failure & Recovery Testing Matrix",
    description: "Inspect persisted ambiguous provider attempts and per-workflow recovery evidence. Aggregate scenario outcomes are unavailable.",
    status: "Partial",
    kind: "partial",
    destination: "/llm-lab/failure-recovery",
    icon: Settings2,
  },
] as const;

function artifactDestination(item: EvaluationArtifactHistoryItem): string {
  const artifactId = encodeURIComponent(item.artifact_id);
  switch (item.kind) {
    case "rag_lab":
      return `/llm-lab/rag?artifact_id=${artifactId}`;
    case "prompt_injection":
      return `/llm-lab/prompt-injection?artifact_id=${artifactId}`;
    case "rag_evaluation":
      return `/evaluations?mode=rag&artifact_id=${artifactId}`;
    case "groundedness":
      return `/evaluations?mode=groundedness&artifact_id=${artifactId}`;
    case "model_comparison":
      return `/evaluations?mode=comparison&artifact_id=${artifactId}`;
  }
}

function artifactLabel(kind: EvaluationArtifactHistoryItem["kind"]): string {
  switch (kind) {
    case "rag_evaluation": return "RAG evidence evaluation";
    case "groundedness": return "Groundedness judge";
    case "rag_lab": return "RAG lab run";
    case "prompt_injection": return "Prompt-injection run";
    case "model_comparison": return "Model comparison";
  }
}

function observedTime(value: string): string {
  const parsed = new Date(value);
  return Number.isNaN(parsed.valueOf()) ? "Time unavailable" : parsed.toLocaleString();
}

export function LlmLabPage() {
  const [historyOffset, setHistoryOffset] = useState(0);
  const providers = useQuery({
    queryKey: ["studio-providers"],
    queryFn: ({ signal }) => studioApi.listProviders(signal),
    retry: false,
  });
  const history = useQuery({
    queryKey: ["llm-lab-artifact-history", 20, historyOffset],
    queryFn: ({ signal }) => studioApi.listEvaluationHistory({ limit: 20, offset: historyOffset }, signal),
    retry: false,
    staleTime: 15_000,
  });

  const items = providers.data?.items;
  const configured = items?.filter((provider) => provider.configured) ?? [];
  const liveEnabledCount = configured.filter((provider) => provider.live_calls_enabled).length;

  return (
    <main className="llm-lab-page">
      <PageHeader
        eyebrow="Agentrix capabilities"
        title="LLM Engineering"
        description="Find the existing workflows for building, testing, evaluating, and configuring agent systems."
      />

      <section className="llm-lab-workflows" aria-labelledby="llm-lab-workflows-heading">
        <div className="llm-lab-section-heading">
          <div>
            <h2 id="llm-lab-workflows-heading">Engineering workflows</h2>
            <p>Each link opens the current workflow surface and its supported evidence.</p>
          </div>
          <span className="llm-lab-count">08 use cases</span>
        </div>
        <div className="llm-lab-grid">
          {WORKFLOWS.map(({ title, description, status, kind, destination, icon: Icon }) => (
            <Link className="llm-lab-card" to={destination} key={title}>
              <div className="llm-lab-card__topline">
                <span className="llm-lab-card__icon" aria-hidden="true"><Icon size={18} strokeWidth={1.8} /></span>
                <span className={`llm-lab-status llm-lab-status--${kind}`}>{status}</span>
              </div>
              <h3>{title}</h3>
              <p>{description}</p>
              <span className="llm-lab-card__link-label">Open workflow <ArrowUpRight size={14} aria-hidden="true" /></span>
            </Link>
          ))}
        </div>
      </section>

      <section className="llm-lab-configuration" aria-labelledby="llm-lab-configuration-heading">
        <div className="llm-lab-configuration__heading">
          <span aria-hidden="true"><Server size={17} /></span>
          <div>
            <h2 id="llm-lab-configuration-heading">Provider configuration</h2>
            <p>Read-only metadata from the local Studio registry. No provider checks or inference calls are made here.</p>
          </div>
        </div>
        <div className="llm-lab-configuration__body">
          {providers.isPending ? (
            <LoadingState title="Loading provider configuration">Reading the local provider registry.</LoadingState>
          ) : providers.isError ? (
            <ErrorState title="Provider configuration is unavailable" onRetry={() => void providers.refetch()}>
              The local Studio API could not return provider metadata.
            </ErrorState>
          ) : providers.data.items.length === 0 ? (
            <EmptyState title="No provider adapters are registered.">
              The local Studio API returned an empty provider registry.
            </EmptyState>
          ) : (
            <dl className="llm-lab-facts" aria-live="polite">
              <div><dt>Registered adapters</dt><dd>{providers.data.items.length}</dd></div>
              <div><dt>Configured providers</dt><dd>{configured.length}</dd></div>
              <div>
                <dt>Server live-call opt-in</dt>
                <dd>{configured.length === 0
                  ? "No configured providers"
                  : liveEnabledCount === configured.length
                    ? `Enabled for ${liveEnabledCount} configured ${liveEnabledCount === 1 ? "provider" : "providers"}`
                    : liveEnabledCount === 0
                      ? "Disabled"
                      : `Enabled for ${liveEnabledCount} of ${configured.length} configured providers`}</dd>
              </div>
            </dl>
          )}
        </div>
      </section>

      <section className="llm-lab-configuration" aria-labelledby="llm-lab-history-heading">
        <div className="llm-lab-configuration__heading">
          <span aria-hidden="true"><History size={17} /></span>
          <div>
            <h2 id="llm-lab-history-heading">Recent lab evidence</h2>
            <p>Local artifact metadata only. Prompts, documents, and model outputs are not included in this list.</p>
          </div>
          <button className="button button--quiet" type="button" onClick={() => void history.refetch()} disabled={history.isFetching}>
            {history.isFetching ? "Refreshing…" : "Refresh"}
          </button>
        </div>
        <div className="llm-lab-configuration__body">
          {history.isPending ? <LoadingState title="Loading saved lab evidence">Reading a bounded metadata page from the local Studio artifact directory.</LoadingState> : null}
          {history.isError ? <ErrorState title="Saved lab evidence is unavailable" onRetry={() => void history.refetch()}>The local Studio API could not list artifact metadata.</ErrorState> : null}
          {history.data?.scan_truncated ? <p className="llm-lab-history-warning" role="status">History scan reached its safety bound. This page may omit older artifacts; it does not imply that no other artifacts exist.</p> : null}
          {history.data && history.data.items.length === 0 ? <EmptyState title={historyOffset > 0 ? "No artifacts on this page." : "No saved lab artifacts were found."}>Run an evaluation, RAG test, prompt-injection campaign, or model comparison to create local evidence.</EmptyState> : null}
          {history.data && history.data.items.length > 0 ? <div className="llm-lab-history-list">
            {history.data.items.map((item) => <article className="llm-lab-history-item" key={`${item.kind}:${item.artifact_id}`}>
              <div>
                <h3>{artifactLabel(item.kind)}</h3>
                <p><code>{item.artifact_id}</code></p>
                <time dateTime={item.observed_file_mtime}>Artifact file observed {observedTime(item.observed_file_mtime)}</time>
              </div>
              <div className="llm-lab-history-item__actions">
                <span className="llm-lab-history-status">{item.status}</span>
                <Link className="button button--quiet" to={artifactDestination(item)}>
                  Open {item.kind === "rag_lab" ? "RAG lab" : item.kind === "prompt_injection" ? "prompt-injection" : "evaluation"} artifact
                </Link>
              </div>
            </article>)}
            {history.data.invalid_count > 0 ? <p className="llm-lab-history-warning" role="status">{history.data.invalid_count} invalid or unreadable artifacts were excluded from this page.</p> : null}
          </div> : null}
          {history.data ? <nav className="llm-lab-history-pagination" aria-label="Lab evidence pages">
            <button className="button button--quiet" type="button" onClick={() => setHistoryOffset((value) => Math.max(0, value - 20))} disabled={historyOffset === 0 || history.isFetching}>Previous</button>
            <span>Page {Math.floor(historyOffset / 20) + 1}</span>
            <button className="button button--quiet" type="button" onClick={() => setHistoryOffset(history.data?.next_offset ?? historyOffset + 20)} disabled={!history.data.has_more || history.isFetching}>Next</button>
          </nav> : null}
        </div>
      </section>
    </main>
  );
}
