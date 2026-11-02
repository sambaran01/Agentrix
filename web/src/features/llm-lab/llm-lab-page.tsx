import { useQuery } from "@tanstack/react-query";
import { ArrowUpRight, Braces, CircleGauge, FlaskConical, GitCompareArrows, SearchCheck, Server, Settings2, Workflow } from "lucide-react";
import { Link } from "react-router-dom";

import { EmptyState, ErrorState, LoadingState } from "@/components/shared-states";
import { PageHeader } from "@/components/page-header";
import { studioApi } from "@/lib/studio-api";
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
    description: "Run deterministic supplied-evidence checks and review bounded evaluation artifacts.",
    status: "Partial",
    kind: "partial",
    destination: "/evaluations?mode=rag",
    icon: Braces,
  },
  {
    title: "LLM-as-a-Judge",
    description: "Request an explicitly acknowledged provider judgment; this sends query, answer, and evidence to the selected model.",
    status: "Requires server opt-in",
    kind: "gated",
    destination: "/evaluations?mode=groundedness",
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
    title: "Cross-Provider Model Comparison",
    description: "Compare registered models; runs require configured targets and explicit server live-call opt-in.",
    status: "Requires server opt-in",
    kind: "gated",
    destination: "/evaluations?mode=comparison",
    icon: GitCompareArrows,
  },
  {
    title: "Failure & Recovery Testing Matrix",
    description: "Compare baseline and faulted scenario runs using the optional local Python Studio service.",
    status: "Partial",
    kind: "partial",
    destination: "/simulation",
    icon: Settings2,
  },
] as const;

export function LlmLabPage() {
  const providers = useQuery({
    queryKey: ["studio-providers"],
    queryFn: ({ signal }) => studioApi.listProviders(signal),
    retry: false,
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
          <span className="llm-lab-count">07 use cases</span>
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
    </main>
  );
}
