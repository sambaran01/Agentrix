import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { studioApi } from "@/lib/studio-api";
import type {
  StudioFaultBehavior,
  StudioRunFault,
  StudioRunSummary,
  StudioScenarioFault,
} from "@/lib/studio-api";
import { createSimulationRecipe } from "@/features/simulation/simulation-model";
import type { SimulationRecipe } from "@/features/simulation/simulation-model";
import { EmptyState, ErrorState, LoadingState } from "@/components/shared-states";
import "./simulation.css";

const PAGE_SIZE = 100;
const MAX_RECIPE_BYTES = 65_536;
const MAX_FAULT_OCCURRENCE = Number.MAX_SAFE_INTEGER;
const MAX_FAULT_SEED = Number.MAX_SAFE_INTEGER;

const FAULT_BEHAVIORS = {
  tool: [
    "timeout_before_execution",
    "timeout_after_commit",
    "error_response",
    "invalid_tool_call",
    "invalid_tool_arguments",
  ],
  model: [
    "provider_timeout",
    "provider_error",
    "provider_unavailable",
    "partial_provider_response",
    "retry_exhaustion",
    "context_overflow",
    "rate_limit",
    "malformed_output",
    "empty_response",
  ],
  retriever: [
    "retrieval_timeout",
    "empty_results",
    "partial_results",
    "stale_document",
    "malformed_response",
    "backend_error",
    "connection_failure",
    "increased_latency",
    "duplicate_documents",
    "irrelevant_document_injection",
    "contradictory_document_injection",
    "score_perturbation",
    "result_reordering",
    "metadata_omission",
    "missing_citation_identifiers",
    "truncated_document_content",
    "embedding_dimension_mismatch",
  ],
} as const;

const RETRIEVAL_TRANSFORMS = [
  "empty_results",
  "partial_results",
  "duplicate_documents",
  "irrelevant_document_injection",
  "contradictory_document_injection",
  "score_perturbation",
  "result_reordering",
  "metadata_omission",
  "missing_citation_identifiers",
  "truncated_document_content",
  "embedding_dimension_mismatch",
] as const;

type ScenarioFault = StudioScenarioFault;
type FaultDraft = ScenarioFault & { enabled: boolean };
type FaultRequest = StudioRunFault;
type RunSummary = StudioRunSummary;
type RunRecord = { role: "baseline" | "faulted" | "scenario"; result: RunSummary };

function makeFaultRequest(draft: FaultDraft): FaultRequest {
  return {
    target_type: draft.target_type,
    target: draft.target,
    occurrence: draft.occurrence,
    behavior: draft.behavior,
    transforms: draft.transforms,
    seed: draft.seed,
    latency_ms: draft.latency_ms,
  };
}

function formatDuration(seconds: number): string {
  return `${(seconds * 1000).toFixed(0)} ms`;
}

function faultKey(fault: ScenarioFault, index: number): string {
  return `${fault.target_type}:${fault.target}:${index}`;
}

function downloadRecipe(recipe: SimulationRecipe): void {
  const contents = JSON.stringify(recipe, null, 2);
  if (new TextEncoder().encode(contents).byteLength > MAX_RECIPE_BYTES) {
    throw new Error("The selected fault configuration is too large to export.");
  }
  const url = URL.createObjectURL(new Blob([contents], { type: "application/json" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = `${recipe.scenario.scenario_id}-simulation-recipe.json`;
  link.click();
  URL.revokeObjectURL(url);
}

export function SimulationPage() {
  const [offset, setOffset] = useState(0);
  const [selectedId, setSelectedId] = useState("");
  const [faultDraftsByScenario, setFaultDraftsByScenario] = useState<Record<string, FaultDraft[]>>({});
  const [runRecords, setRunRecords] = useState<RunRecord[]>([]);
  const [runState, setRunState] = useState<"idle" | "running" | "complete" | "cancelled" | "error">("idle");
  const [runMessage, setRunMessage] = useState("");
  const [faultError, setFaultError] = useState("");
  const [exportError, setExportError] = useState("");
  const controllerRef = useRef<AbortController | null>(null);

  const scenarios = useQuery({
    queryKey: ["studio-scenarios", offset],
    queryFn: ({ signal }) => studioApi.listScenarios({ limit: PAGE_SIZE, offset }, signal),
    retry: false,
  });
  const detail = useQuery({
    queryKey: ["studio-scenario", selectedId],
    queryFn: ({ signal }) => studioApi.getScenario(selectedId, signal),
    enabled: selectedId.length > 0,
    retry: false,
  });

  useEffect(() => {
    return () => {
      controllerRef.current?.abort();
    };
  }, []);

  function selectScenario(scenarioId: string) {
    if (controllerRef.current) return;
    setSelectedId(scenarioId);
    setRunRecords([]);
    setRunState("idle");
    setRunMessage("");
    setFaultError("");
    setExportError("");
  }

  function updateFault(index: number, update: Partial<FaultDraft>) {
    const selected = detail.data;
    if (!selected || controllerRef.current) return;
    setFaultDraftsByScenario((current) => {
      const drafts = current[selectedId] ?? selected.faults.map((fault) => ({ ...fault, enabled: true }));
      return {
        ...current,
        [selectedId]: drafts.map((fault, position) =>
          position === index ? { ...fault, ...update } : fault,
        ),
      };
    });
    setRunRecords([]);
    setRunState("idle");
  }

  async function run() {
    const selected = detail.data;
    if (!selected || controllerRef.current || runState === "running") return;
    const enabledFaults = faultDrafts.filter((fault) => fault.enabled);
    if (selected.faults.length > 0 && enabledFaults.length === 0) {
      setFaultError("Enable at least one registered fault to compare with the baseline.");
      return;
    }
    if (faultDrafts.some((fault) => !Number.isSafeInteger(fault.occurrence) || fault.occurrence < 1 || fault.occurrence > MAX_FAULT_OCCURRENCE)) {
      setFaultError("Occurrence must be a positive safe whole number.");
      return;
    }
    if (faultDrafts.some((fault) => fault.target_type === "retriever" && (!Number.isSafeInteger(fault.seed) || Math.abs(fault.seed) > MAX_FAULT_SEED))) {
      setFaultError("Retriever seed must be a safe whole number.");
      return;
    }
    if (faultDrafts.some((fault) => fault.behavior === "increased_latency" && (!Number.isInteger(fault.latency_ms) || fault.latency_ms < 0 || fault.latency_ms > 30_000))) {
      setFaultError("Injected retrieval latency must be from 0 to 30,000 ms.");
      return;
    }

    const controller = new AbortController();
    controllerRef.current = controller;
    setRunState("running");
    setRunMessage("");
    setFaultError("");
    setExportError("");
    setRunRecords([]);
    try {
      if (selected.faults.length === 0) {
        const response = await studioApi.runScenario({ scenario_id: selected.item.scenario_id }, controller.signal);
        setRunRecords([{ role: "scenario", result: response.result }]);
      } else {
        const baseline = await studioApi.runScenario(
          { scenario_id: selected.item.scenario_id, faults: [] },
          controller.signal,
        );
        setRunRecords([{ role: "baseline", result: baseline.result }]);
        const injected = await studioApi.runScenario(
          {
            scenario_id: selected.item.scenario_id,
            faults: enabledFaults.map(makeFaultRequest),
          },
          controller.signal,
        );
        setRunRecords((current) => [...current, { role: "faulted", result: injected.result }]);
      }
      setRunState("complete");
    } catch (error) {
      if (controller.signal.aborted || (error instanceof Error && error.name === "AbortError")) {
        setRunState("cancelled");
        setRunMessage("Simulation cancelled. Completed run evidence remains available.");
      } else {
        setRunState("error");
        setRunMessage(error instanceof Error ? error.message : "The local simulation could not be completed.");
      }
    } finally {
      if (controllerRef.current === controller) controllerRef.current = null;
    }
  }

  function cancelRun() {
    controllerRef.current?.abort();
  }

  function exportRecipe() {
    const selected = detail.data;
    if (!selected) return;
    try {
      downloadRecipe(createSimulationRecipe({
        scenario: selected.item,
        faults: faultDrafts.filter((fault) => fault.enabled).map(makeFaultRequest),
      }));
      setExportError("");
    } catch (error) {
      setExportError(error instanceof Error ? error.message : "The run recipe could not be exported.");
    }
  }

  const selectedDetail = detail.data;
  const faultControlsLocked = runState === "running";
  const faultDrafts = selectedDetail
    ? faultDraftsByScenario[selectedId] ?? selectedDetail.faults.map((fault) => ({ ...fault, enabled: true }))
    : [];
  const recipeReady = runState === "complete" && runRecords.length > 0 && Boolean(selectedDetail?.faults.length);

  return (
    <main className="sim-page">
      <header className="sim-header">
        <div>
          <p className="sim-eyebrow">Reliability lab / local simulation</p>
          <h1>Simulation Lab</h1>
          <p className="sim-intro">Run a registered scenario with its faults disabled, then inject the selected registered faults and compare recorded outcomes.</p>
        </div>
        <span className="sim-local-badge">LOCAL STUDIO API</span>
      </header>

      <section className="sim-panel sim-select-panel" aria-labelledby="sim-select-title">
        <div className="sim-panel-heading">
          <div>
            <p className="sim-step">01 / Select</p>
            <h2 id="sim-select-title">Registered scenario</h2>
          </div>
          {scenarios.data ? <span className="sim-count">{scenarios.data.total} available</span> : null}
        </div>
        {scenarios.isLoading ? <LoadingState title="Loading scenarios" /> : null}
        {scenarios.isError ? <ErrorState title="Could not load scenarios" onRetry={() => void scenarios.refetch()}>{scenarios.error instanceof Error ? scenarios.error.message : "Studio API is unavailable."}</ErrorState> : null}
        {scenarios.data && scenarios.data.items.length === 0 ? (
          <EmptyState title="No registered scenarios" className="sim-empty">Add a validated scenario to the server-side scenarios directory, then refresh this page.</EmptyState>
        ) : null}
        {scenarios.data && scenarios.data.items.length > 0 ? (
          <div className="sim-select-row">
            <label htmlFor="sim-scenario">Scenario</label>
            <select id="sim-scenario" value={selectedId} disabled={runState === "running"} onChange={(event) => selectScenario(event.target.value)}>
              <option value="">Choose a registered scenario…</option>
              {scenarios.data.items.map((scenario) => (
                <option key={scenario.scenario_id} value={scenario.scenario_id}>
                  {scenario.scenario_id} · {scenario.agent_id}
                </option>
              ))}
            </select>
            {scenarios.data.total > PAGE_SIZE ? (
              <div className="sim-pagination" aria-label="Scenario pages">
                <button type="button" onClick={() => { selectScenario(""); setOffset((value) => Math.max(0, value - PAGE_SIZE)); }} disabled={offset === 0 || runState === "running"}>Previous</button>
                <span>{offset + 1}–{Math.min(offset + PAGE_SIZE, scenarios.data.total)} of {scenarios.data.total}</span>
                <button type="button" onClick={() => { selectScenario(""); setOffset((value) => value + PAGE_SIZE); }} disabled={offset + PAGE_SIZE >= scenarios.data.total || runState === "running"}>Next</button>
              </div>
            ) : null}
          </div>
        ) : null}
      </section>

      {selectedId && detail.isLoading ? <LoadingState title="Validating scenario details" className="sim-panel" /> : null}
      {selectedId && detail.isError ? <ErrorState title="Could not load scenario details" onRetry={() => void detail.refetch()} className="sim-panel">{detail.error instanceof Error ? detail.error.message : "The selected scenario could not be validated."}</ErrorState> : null}

      {selectedDetail ? (
        <>
          <section className="sim-workspace" aria-label="Scenario and fault configuration">
            <article className="sim-panel sim-map-panel">
              <div className="sim-panel-heading">
                <div>
                  <p className="sim-step">02 / Inspect</p>
                  <h2>Scenario metadata map</h2>
                </div>
                <span className="sim-schema">schema v{selectedDetail.item.schema_version}</span>
              </div>
              <p className="sim-note">Validated scenario metadata only; the Python Studio API does not expose the agent’s runtime execution graph.</p>
              <dl className="sim-metadata-grid">
                <div><dt>Scenario</dt><dd><code>{selectedDetail.item.scenario_id}</code></dd></div>
                <div><dt>Registered agent</dt><dd><code>{selectedDetail.item.agent_id}</code></dd></div>
                <div><dt>Fault boundaries</dt><dd>{selectedDetail.faults.length || "None registered"}</dd></div>
                <div><dt>Assertions</dt><dd>{selectedDetail.assertion_types.length}</dd></div>
              </dl>
              <div className="sim-boundary-list">
                <h3>Declared boundaries</h3>
                {selectedDetail.faults.length > 0 ? (
                  <ul>
                    {selectedDetail.faults.map((fault, index) => (
                      <li key={faultKey(fault, index)}>
                        <span className={`sim-target sim-target--${fault.target_type}`}>{fault.target_type}</span>
                        <code>{fault.target}</code>
                        <span>{fault.behavior}</span>
                        <small>call {fault.occurrence}</small>
                      </li>
                    ))}
                  </ul>
                ) : <p className="sim-note">No fault boundaries are registered for this scenario.</p>}
              </div>
              <div className="sim-assertions">
                <h3>Assertion gates</h3>
                <ul>{selectedDetail.assertion_types.map((assertion, index) => <li key={`${assertion}-${index}`}><code>{assertion}</code></li>)}</ul>
              </div>
              <dl className="sim-limits">
                <div><dt>Tool calls</dt><dd>{selectedDetail.limits.max_tool_calls ?? "Unavailable"}</dd></div>
                <div><dt>Model calls</dt><dd>{selectedDetail.limits.max_model_calls ?? "Unavailable"}</dd></div>
                <div><dt>Retrieval calls</dt><dd>{selectedDetail.limits.max_retrieval_calls ?? "Unavailable"}</dd></div>
                <div><dt>Scenario timeout</dt><dd>{selectedDetail.limits.timeout_seconds === null ? "Unavailable" : `${selectedDetail.limits.timeout_seconds} s`}</dd></div>
              </dl>
            </article>

            <article className="sim-panel sim-fault-panel">
              <div className="sim-panel-heading">
                <div>
                  <p className="sim-step">03 / Configure</p>
                  <h2>Fault controls</h2>
                </div>
                <span className="sim-count">{faultDrafts.filter((fault) => fault.enabled).length} enabled</span>
              </div>
              {faultDrafts.length === 0 ? (
                <EmptyState title="No registered faults" className="sim-empty">This scenario can run once; a fault-injected comparison is unavailable.</EmptyState>
              ) : (
                <div className="sim-fault-list">
                  {faultDrafts.map((fault, index) => (
                    <fieldset className="sim-fault-card" key={faultKey(fault, index)}>
                      <legend>
                        <label>
                          <input type="checkbox" checked={fault.enabled} disabled={faultControlsLocked} onChange={(event) => updateFault(index, { enabled: event.target.checked })} />
                          <span>Enable {fault.target_type} fault</span>
                        </label>
                      </legend>
                      <div className="sim-fault-identity">
                        <span className={`sim-target sim-target--${fault.target_type}`}>{fault.target_type}</span>
                        <code>{fault.target}</code>
                      </div>
                      <div className="sim-fault-fields">
                        <label>
                          <span>Fault behavior</span>
                          <select aria-label={`Fault behavior for ${fault.target}`} value={fault.behavior} disabled={faultControlsLocked || !fault.enabled} onChange={(event) => {
                            const behavior = event.target.value as StudioFaultBehavior;
                            updateFault(index, {
                              behavior,
                              transforms: fault.transforms.filter((transform) => transform !== behavior),
                            });
                          }}>
                            {FAULT_BEHAVIORS[fault.target_type].map((behavior) => <option key={behavior} value={behavior}>{behavior}</option>)}
                          </select>
                        </label>
                        <label>
                          <span>Occurrence</span>
                          <input aria-label={`Occurrence for ${fault.target}`} type="number" min={1} max={MAX_FAULT_OCCURRENCE} step={1} value={Number.isNaN(fault.occurrence) ? "" : fault.occurrence} disabled={faultControlsLocked || !fault.enabled} onChange={(event) => updateFault(index, { occurrence: Number(event.target.value) })} />
                        </label>
                        {fault.target_type === "retriever" ? (
                          <label>
                            <span>Deterministic seed</span>
                            <input aria-label={`Seed for ${fault.target}`} type="number" min={-MAX_FAULT_SEED} max={MAX_FAULT_SEED} step={1} value={Number.isNaN(fault.seed) ? "" : fault.seed} disabled={faultControlsLocked || !fault.enabled} onChange={(event) => updateFault(index, { seed: Number(event.target.value) })} />
                          </label>
                        ) : null}
                        {fault.target_type === "retriever" && fault.behavior === "increased_latency" ? (
                          <label>
                            <span>Injected latency (ms)</span>
                            <input aria-label={`Latency for ${fault.target}`} type="number" min={0} max={30_000} step={1} value={Number.isNaN(fault.latency_ms) ? "" : fault.latency_ms} disabled={faultControlsLocked || !fault.enabled} onChange={(event) => updateFault(index, { latency_ms: Number(event.target.value) })} />
                          </label>
                        ) : null}
                      </div>
                      {fault.target_type === "retriever" ? (
                        <fieldset className="sim-transform-list" disabled={faultControlsLocked || !fault.enabled}>
                          <legend>Additional retrieval transforms</legend>
                          {RETRIEVAL_TRANSFORMS.map((transform) => (
                            <label key={transform}>
                              <input
                                type="checkbox"
                                checked={fault.transforms.includes(transform)}
                                disabled={faultControlsLocked || !fault.enabled || fault.behavior === transform || (!fault.transforms.includes(transform) && fault.transforms.length >= 8)}
                                onChange={(event) => updateFault(index, {
                                  transforms: event.target.checked
                                    ? [...fault.transforms, transform]
                                    : fault.transforms.filter((value) => value !== transform),
                                })}
                              />
                              <span>{transform}</span>
                            </label>
                          ))}
                        </fieldset>
                      ) : null}
                      {fault.target_type === "retriever" ? <p className="sim-transform-note">Up to eight additional transforms can be injected.</p> : null}
                    </fieldset>
                  ))}
                </div>
              )}
              <p className="sim-note">Targets stay bound to validated scenario entries. Fault probability, tool/model seed, and arbitrary target selection are unavailable in this API.</p>
              {faultError ? <p className="sim-inline-error" role="alert">{faultError}</p> : null}
              <div className="sim-run-actions">
                <button className="sim-button sim-button--primary" type="button" onClick={() => void run()} disabled={faultControlsLocked || detail.isLoading}>
                  {runState === "running" ? "Running comparison…" : selectedDetail.faults.length === 0 ? "Run scenario" : "Run comparison"}
                </button>
                {runState === "running" ? <button className="sim-button" type="button" onClick={cancelRun}>Cancel run</button> : null}
              </div>
              {runMessage ? <p className={`sim-run-message sim-run-message--${runState}`} role={runState === "error" ? "alert" : "status"}>{runMessage}</p> : null}
            </article>
          </section>

          <section className="sim-panel sim-results-panel" aria-labelledby="sim-results-title">
            <div className="sim-panel-heading">
              <div>
                <p className="sim-step">04 / Evidence</p>
                <h2 id="sim-results-title">Run evidence</h2>
              </div>
              {recipeReady ? <button className="sim-button" type="button" onClick={exportRecipe}>Export regression recipe</button> : null}
            </div>
            {runRecords.length === 0 && runState !== "running" ? (
              <EmptyState title="No run evidence yet" className="sim-empty">Choose a scenario and run it to inspect assertion results, effects, and measured duration.</EmptyState>
            ) : null}
            {runState === "running" && runRecords.length === 0 ? <LoadingState title="Running baseline" className="sim-empty" /> : null}
            {runState === "running" && runRecords.length > 0 ? <p className="sim-running-note" role="status">Baseline returned. Running the fault-injected scenario…</p> : null}
            {runRecords.length > 0 ? (
              <>
                {runRecords.length === 2 ? <ComparisonSummary baseline={runRecords[0]!.result} injected={runRecords[1]!.result} /> : null}
                <div className="sim-result-grid">
                  {runRecords.map(({ role, result }) => <RunEvidence key={`${role}-${result.run_id}`} role={role} result={result} />)}
                </div>
              </>
            ) : null}
            {exportError ? <p className="sim-inline-error" role="alert">{exportError}</p> : null}
            {recipeReady ? <p className="sim-note">The versioned recipe stores the selected registered scenario ID and fault controls. It does not copy scenario inputs or initial state; reuse requires the same server-side scenario definition.</p> : null}
          </section>
        </>
      ) : null}
    </main>
  );
}

function ComparisonSummary({ baseline, injected }: { baseline: RunSummary; injected: RunSummary }) {
  const passed = (result: RunSummary) => result.assertions.filter((item) => item.passed).length;
  const durationDelta = (injected.duration_seconds - baseline.duration_seconds) * 1000;
  return (
    <dl className="sim-delta-grid" aria-label="Baseline to injected comparison">
      <div><dt>Run status</dt><dd><span>{baseline.status}</span><b aria-hidden="true">→</b><span>{injected.status}</span></dd></div>
      <div><dt>Passing assertions</dt><dd><span>{passed(baseline)}</span><b aria-hidden="true">→</b><span>{passed(injected)}</span></dd></div>
      <div><dt>Measured duration delta</dt><dd>{durationDelta >= 0 ? "+" : "−"}{Math.abs(durationDelta).toFixed(0)} ms</dd></div>
      <div><dt>Committed effects</dt><dd><span>{baseline.effect_count}</span><b aria-hidden="true">→</b><span>{injected.effect_count}</span></dd></div>
    </dl>
  );
}

function RunEvidence({ role, result }: { role: RunRecord["role"]; result: RunSummary }) {
  return (
    <article className="sim-run-card">
      <div className="sim-run-card__heading">
        <div>
          <p className="sim-run-kind">{role === "baseline" ? "Baseline" : role === "faulted" ? "Fault injected" : "Registered scenario"}</p>
          <code>{result.run_id}</code>
        </div>
        <span className={`sim-status sim-status--${result.status.toLowerCase()}`}>{result.status}</span>
      </div>
      <dl className="sim-run-stats">
        <div><dt>Invocation</dt><dd>{result.invocation_outcome}</dd></div>
        <div><dt>Measured duration</dt><dd>{formatDuration(result.duration_seconds)}</dd></div>
        <div><dt>Committed effects</dt><dd>{result.effect_count}</dd></div>
        <div><dt>Error category</dt><dd>{result.error_code ?? "None recorded"}</dd></div>
      </dl>
      <div className="sim-run-assertions">
        <h3>Assertions</h3>
        {result.assertions.length === 0 ? <p className="sim-note">No assertion evidence returned.</p> : (
          <ul>
            {result.assertions.map((assertion, index) => (
              <li key={`${assertion.assertion_type}-${index}`}>
                <span className={assertion.passed ? "sim-assertion-pass" : "sim-assertion-fail"}>{assertion.passed ? "PASS" : "FAIL"}</span>
                <code>{assertion.assertion_type}</code>
                <small>{assertion.evidence_count} evidence items</small>
              </li>
            ))}
          </ul>
        )}
      </div>
    </article>
  );
}
