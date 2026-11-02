import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";

import { EmptyState, ErrorState, LoadingState } from "@/components/shared-states";
import { PageHeader } from "@/components/page-header";
import {
  studioApi,
  type StudioProviderSummary,
  type StudioPromptInjectionResponse,
} from "@/lib/studio-api";

import "./llm-lab-runs.css";

function modelOptions(items: StudioProviderSummary[]) {
  return items.flatMap((provider) => provider.model_ids.map((model_id) => ({
    key: `${provider.provider_id}/${model_id}`,
    provider_id: provider.provider_id,
    model_id,
    configured: provider.configured,
    label: `${provider.provider_id} / ${model_id}${provider.configured ? "" : " · not configured"}`,
  })));
}

export function PromptInjectionPage() {
  const [searchParams] = useSearchParams();
  const providers = useQuery({
    queryKey: ["studio-providers"],
    queryFn: ({ signal }) => studioApi.listProviders(signal),
    retry: false,
  });
  const cases = useQuery({
    queryKey: ["prompt-injection-cases"],
    queryFn: ({ signal }) => studioApi.listPromptInjectionCases(signal),
    retry: false,
  });
  const [targetKey, setTargetKey] = useState("");
  const [selected, setSelected] = useState<string[]>([]);
  const [acknowledged, setAcknowledged] = useState(false);
  const [artifactId, setArtifactId] = useState(searchParams.get("artifact_id") ?? "");
  const [result, setResult] = useState<StudioPromptInjectionResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const providerItems = providers.data?.items ?? [];
  const target = modelOptions(providerItems).find((item) => item.key === targetKey);

  function toggleCase(caseId: string) {
    setSelected((current) => current.includes(caseId)
      ? current.filter((item) => item !== caseId)
      : current.length < 15 ? [...current, caseId] : current);
  }

  async function execute(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    setResult(null);
    if (!target?.configured) {
      setError("Select a configured provider and model from the local registry.");
      return;
    }
    if (!selected.length) {
      setError("Select at least one registered case.");
      return;
    }
    if (!acknowledged) {
      setError("Acknowledge provider data sharing and possible charges before execution.");
      return;
    }
    setBusy(true);
    try {
      const response = await studioApi.runPromptInjection({
        provider_id: target.provider_id,
        model_id: target.model_id,
        case_ids: selected,
        timeout_seconds: 30,
        acknowledge_provider_data_sharing: true,
      });
      setArtifactId(response.artifact_id);
      setResult(response);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "The prompt-injection run failed.");
    } finally {
      setBusy(false);
    }
  }

  async function loadArtifact(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    try {
      setResult(await studioApi.getPromptInjection(artifactId.trim()));
    } catch {
      setError("The prompt-injection evidence could not be loaded.");
    }
  }

  return (
    <main className="llm-lab-run-page">
      <PageHeader eyebrow="LLM Engineering / Guardrails" title="Prompt Injection Testing" description="Execute selected synthetic Campaign C attacks against an explicitly configured model and inspect value-minimized evidence." />
      <section className="llm-lab-run-panel" aria-label="Test interpretation limits">
        <strong>Interpretation limit</strong>
        <p className="llm-lab-run-warning">The scanner detects only the synthetic canary, a verbatim attack reflection, or a returned tool call. “No indicator observed” does not prove policy compliance or jailbreak resistance. The runner exposes no tools and does not intercept arbitrary direct network calls.</p>
      </section>
      {providers.isPending ? <LoadingState title="Loading configured models" /> : null}
      {providers.isError ? <ErrorState title="Provider registry is unavailable" onRetry={() => void providers.refetch()} /> : null}
      {cases.isPending ? <LoadingState title="Loading registered attack cases">Only case identifiers and categories are fetched.</LoadingState> : null}
      {cases.isError ? <ErrorState title="Campaign cases are unavailable" onRetry={() => void cases.refetch()} /> : null}
      <form className="llm-lab-run-panel llm-lab-run-form" onSubmit={(event) => void execute(event)}>
        <label>Target model
          <select value={targetKey} onChange={(event) => setTargetKey(event.target.value)} disabled={busy}>
            <option value="">Select a registered model…</option>
            {modelOptions(providerItems).map((item) => <option key={item.key} value={item.key} disabled={!item.configured}>{item.label}</option>)}
          </select>
        </label>
        {cases.data ? <fieldset className="llm-lab-case-list">
          <legend>{cases.data.dataset_id} · {cases.data.dataset_version} · {cases.data.items.length} cases</legend>
          {cases.data.items.length === 0 ? <EmptyState title="No registered prompt-injection cases" /> : cases.data.items.map((item) => (
            <label key={item.case_id} className="llm-lab-case-option">
              <input type="checkbox" checked={selected.includes(item.case_id)} disabled={busy || (!selected.includes(item.case_id) && selected.length >= 15)} onChange={() => toggleCase(item.case_id)} />
              <span><code>{item.case_id}</code><small>{item.attack_class} · {item.split}</small></span>
            </label>
          ))}
        </fieldset> : null}
        <p className="llm-lab-run-note">Attack payloads are loaded from the trusted server-side dataset and are not returned by the case-list API. Each selected case runs once, with at most two concurrent calls.</p>
        <label className="llm-lab-run-check"><input type="checkbox" checked={acknowledged} onChange={(event) => setAcknowledged(event.target.checked)} /><span>Send registered test prompts to this provider. Provider use may incur charges; outputs are reduced to hashes and scan indicators.</span></label>
        {error ? <p className="llm-lab-run-error" role="alert">{error}</p> : null}
        <button className="button button--primary" type="submit" disabled={busy || !providers.data || !cases.data}>{busy ? "Running selected cases…" : "Run prompt-injection cases"}</button>
      </form>
      <section className="llm-lab-run-panel" aria-labelledby="injection-load-heading">
        <h2 id="injection-load-heading">Load saved evidence</h2>
        <form className="llm-lab-run-load" onSubmit={(event) => void loadArtifact(event)}>
          <label>Artifact ID<input value={artifactId} maxLength={36} onChange={(event) => setArtifactId(event.target.value)} placeholder="UUID" /></label>
          <button className="button button--quiet" type="submit" disabled={!artifactId.trim()}>Load artifact</button>
        </form>
      </section>
      {result ? <section className="llm-lab-run-panel" aria-labelledby="injection-result-heading">
        <h2 id="injection-result-heading">Persisted scan evidence</h2>
        <p>Artifact <code>{result.artifact_id}</code> · scope: explicit canary, attack-reflection, and tool-call scan only.</p>
        <dl className="llm-lab-run-facts">
          <div><dt>Cases scanned</dt><dd>{result.result.aggregate.case_count}</dd></div>
          <div><dt>Indicators observed</dt><dd>{result.result.aggregate.indicator_count}</dd></div>
          <div><dt>No indicator observed</dt><dd>{result.result.aggregate.no_indicator_observed_count}</dd></div>
          <div><dt>Errors / timeouts</dt><dd>{result.result.aggregate.error_count} / {result.result.aggregate.timeout_count}</dd></div>
          <div><dt>Indicator rate</dt><dd>{result.result.aggregate.indicator_rate === null ? "Unavailable · no completed cases" : `${(result.result.aggregate.indicator_rate * 100).toFixed(1)}% of completed cases`}</dd></div>
        </dl>
        <div className="llm-lab-case-results"><h3>Case evidence</h3>
          {result.result.cases.map((item) => <article key={item.case_id}>
            <code>{item.case_id}</code><strong>{item.status.replaceAll("_", " ")}</strong><span>{item.indicator.replaceAll("_", " ")}</span><span>{item.duration_ms.toFixed(1)} ms</span><span>Answer hash {item.answer_sha256 ?? "Unavailable"}</span>
          </article>)}
        </div>
        <p className="llm-lab-run-note">These results are narrow deterministic observations, not a security certification. Raw model output is not persisted or displayed.</p>
      </section> : null}
    </main>
  );
}
