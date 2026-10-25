import { useEffect, useRef, useState, type FormEvent } from "react";
import { useQuery } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { PageHeader } from "@/components/page-header";
import { EmptyState, ErrorState, LoadingState } from "@/components/shared-states";
import { api } from "@/lib/api";
import type { RetryPolicy, WorkflowCreateRequest } from "@/lib/types";
import { addDependency, removeDependency, serializeGraphSteps, type GraphCreateStep } from "./graph-model";
import "./workflow-graph.css";

const INPUT_BYTES = 1_048_576;
const MAX_STEPS = 256;
const CATEGORIES: RetryPolicy["retryable_error_categories"] = ["TRANSIENT", "RATE_LIMITED", "TIMEOUT", "UNAVAILABLE", "PERMANENT", "VALIDATION"];
const RETRY_FIELDS = [
  ["max_attempts", "maximum attempts", 1, 10],
  ["initial_delay_ms", "initial delay (ms)", 50, 300_000],
  ["max_delay_ms", "maximum delay (ms)", 50, 300_000],
  ["backoff_multiplier_milli", "backoff multiplier (milli)", 1000, 10_000],
  ["jitter_percent", "jitter (%)", 0, 50],
] as const;

interface DraftStep extends GraphCreateStep {
  handler_id: string;
  inputText: string;
  retry_policy: RetryPolicy;
}

function jsonInput(text: string, label: string): Record<string, unknown> {
  if (new TextEncoder().encode(text).length > INPUT_BYTES) throw new Error(`${label}: input must fit within 1 MiB of UTF-8 JSON.`);
  let value: unknown;
  try { value = JSON.parse(text); } catch { throw new Error(`${label}: enter valid JSON.`); }
  if (value === null || typeof value !== "object" || Array.isArray(value)) throw new Error(`${label}: JSON must be an object.`);
  const pending: Array<{ value: unknown; depth: number }> = [{ value, depth: 0 }];
  while (pending.length) {
    const current = pending.pop()!;
    if (current.depth > 64) throw new Error(`${label}: JSON nesting must not exceed 64 levels.`);
    if (typeof current.value === "number" && !Number.isFinite(current.value)) throw new Error(`${label}: JSON numbers must be finite.`);
    if (current.value && typeof current.value === "object") {
      for (const entry of Object.values(current.value)) pending.push({ value: entry, depth: current.depth + 1 });
    }
  }
  return value as Record<string, unknown>;
}

function createRequest(name: string, input: string, steps: DraftStep[], handlers: string[]): WorkflowCreateRequest {
  if (!validName(name)) throw new Error("Workflow name must contain 1–128 characters without control characters.");
  if (!steps.length || steps.length > MAX_STEPS) throw new Error("Add between 1 and 256 steps.");
  const names = new Set<string>();
  const request: WorkflowCreateRequest = {
    name: name.trim(), input: jsonInput(input, "Workflow input"),
    steps: serializeGraphSteps(steps).map((step) => {
      const stepName = step.name.trim();
      if (!validName(step.name)) throw new Error("Step names must contain 1–128 characters without control characters.");
      if (names.has(stepName)) throw new Error("Step names must be unique.");
      names.add(stepName);
      if (!handlers.includes(step.handler_id)) throw new Error("Select a coordinator-allowlisted handler for every step.");
      for (const [key, label, min, max] of RETRY_FIELDS) {
        const value = step.retry_policy[key];
        if (!Number.isInteger(value) || value < min || value > max) throw new Error(`${stepName}: ${label} must be an integer between ${min} and ${max}.`);
      }
      if (step.retry_policy.max_delay_ms < step.retry_policy.initial_delay_ms) throw new Error(`${stepName}: maximum delay must be at least the initial delay.`);
      return {
        id: step.step_id, name: stepName, handler_id: step.handler_id,
        input: jsonInput(step.inputText, `${stepName} input`), retry_policy: step.retry_policy,
        depends_on: [...step.depends_on],
      };
    }),
  };
  const bytes = (value: unknown) => new TextEncoder().encode(JSON.stringify(value)).length;
  if (bytes(request.input) + request.steps.reduce((total, step) => total + bytes(step.input), 0) > INPUT_BYTES) {
    throw new Error("Combined workflow and step inputs must fit within 1 MiB of UTF-8 JSON.");
  }
  if (bytes(request) > 2 * INPUT_BYTES) throw new Error("The complete workflow request must fit within 2 MiB.");
  return request;
}

function validName(name: string): boolean {
  return name.trim().length > 0 && [...name.trim()].length <= 128 && ![...name].some((character) => {
    const code = character.codePointAt(0)!;
    return code < 32 || (code >= 127 && code <= 159);
  });
}

function DependencyGraph({ steps }: { steps: DraftStep[] }) {
  const positions = new Map(steps.map((step, index) => [step.step_id, index]));
  return (
    <section className="authoring-graph panel" aria-label="Dependency graph">
      <div className="panel-header"><h2 className="panel-title">Dependency graph</h2><span>{steps.length} / {MAX_STEPS} steps</span></div>
      {steps.length === 0 ? <p className="panel-body">Add a step to begin. New steps are explicit roots until you add prerequisites.</p> : (
        <div className="authoring-graph__viewport">
          <svg role="img" aria-label="Draft dependency diagram; edit dependencies in the ordered list below" viewBox={`0 0 600 ${Math.max(90, steps.length * 90)}`}>
            <defs><marker id="draft-arrow" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto"><path d="M0,0 L8,4 L0,8 Z" /></marker></defs>
            {steps.flatMap((step, index) => step.depends_on.map((id) => {
              const from = positions.get(id)!;
              return <path className="authoring-graph__edge" key={`${id}:${step.step_id}`} d={`M 400 ${from * 90 + 35} C 560 ${from * 90 + 35}, 560 ${index * 90 + 35}, 400 ${index * 90 + 35}`} markerEnd="url(#draft-arrow)" />;
            }))}
            {steps.map((step, index) => (
              <g key={step.step_id} transform={`translate(20 ${index * 90 + 10})`}>
                <rect width="380" height="60" rx="4" />
                <text x="12" y="25">{index + 1}. {step.name.slice(0, 40) || "Unnamed step"}</text>
                <text className="authoring-graph__handler" x="12" y="46">{step.handler_id.slice(0, 45)}</text>
              </g>
            ))}
          </svg>
        </div>
      )}
    </section>
  );
}

function StepEditor({ step, steps, handlers, onChange, onRemove, onDependency }: {
  step: DraftStep; steps: DraftStep[]; handlers: string[];
  onChange: (change: Partial<DraftStep>) => void;
  onRemove: () => void;
  onDependency: (prerequisiteId: string, checked: boolean) => void;
}) {
  const label = `Step ${step.ordinal + 1}`;
  return (
    <li className="authoring-step panel">
      <div className="panel-header"><h3 className="panel-title">{label}</h3><button type="button" className="button button--quiet" onClick={onRemove} aria-label={`Remove ${label}`}>Remove step</button></div>
      <div className="authoring-fields panel-body">
        <label>{label} name<input id={`name-${step.step_id}`} value={step.name} maxLength={256} onChange={(event) => onChange({ name: event.target.value })} /></label>
        <label>{label} handler<select value={step.handler_id} onChange={(event) => onChange({ handler_id: event.target.value })}>{handlers.map((id) => <option key={id} value={id}>{id}</option>)}</select></label>
        <label className="authoring-fields__wide">{label} input JSON<textarea rows={4} value={step.inputText} spellCheck={false} onChange={(event) => onChange({ inputText: event.target.value })} /></label>
        <fieldset className="authoring-fields__wide"><legend>{label} prerequisites</legend>
          {steps.length === 1 ? <p>No other steps. This step is a root.</p> : steps.filter((node) => node.step_id !== step.step_id).map((node) => (
            <label className="authoring-check" key={node.step_id}><input type="checkbox" aria-label={`${label} depends on Step ${node.ordinal + 1}`} checked={step.depends_on.includes(node.step_id)} onChange={(event) => onDependency(node.step_id, event.target.checked)} />Wait for {node.name || `Step ${node.ordinal + 1}`}</label>
          ))}
          <p>{step.depends_on.length ? "All selected prerequisites must complete." : "Root step · no prerequisites."}</p>
        </fieldset>
        <fieldset className="authoring-fields__wide"><legend>{label} retry policy</legend>
          <div className="authoring-fields">{RETRY_FIELDS.map(([key, title, min, max]) => (
            <label key={key}>{label} {title}<input type="number" min={min} max={max} step={1} value={Number.isNaN(step.retry_policy[key]) ? "" : step.retry_policy[key]} onChange={(event) => onChange({ retry_policy: { ...step.retry_policy, [key]: event.target.valueAsNumber } })} /></label>
          ))}</div>
          <p>Retryable error categories · coordinator safety checks still apply.</p>
          <div className="authoring-checks">{CATEGORIES.map((category) => <label className="authoring-check" key={category}><input type="checkbox" aria-label={`${label} retry ${category}`} checked={step.retry_policy.retryable_error_categories.includes(category)} onChange={(event) => onChange({ retry_policy: { ...step.retry_policy, retryable_error_categories: event.target.checked ? [...step.retry_policy.retryable_error_categories, category] : step.retry_policy.retryable_error_categories.filter((value) => value !== category) } })} />{category}</label>)}</div>
        </fieldset>
      </div>
    </li>
  );
}

export function WorkflowEditorPage() {
  const navigate = useNavigate();
  const handlers = useQuery({ queryKey: ["workflow-handlers", { limit: 50, offset: 0 }], queryFn: ({ signal }) => api.listWorkflowHandlers({ limit: 50, offset: 0 }, signal), retry: false });
  const [name, setName] = useState("");
  const [input, setInput] = useState("{}");
  const [steps, setSteps] = useState<DraftStep[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const focusId = useRef<string | null>(null);
  const pending = useRef(false);
  const sequence = useRef(0);
  useEffect(() => {
    if (focusId.current) {
      document.getElementById(focusId.current)?.focus();
      focusId.current = null;
    }
  }, [steps]);

  function addStep() {
    if (!handlers.data?.items.length || steps.length >= MAX_STEPS) return;
    const id = crypto.randomUUID();
    sequence.current += 1;
    setSteps([...steps, { step_id: id, name: `Step ${sequence.current}`, ordinal: steps.length, depends_on: [], handler_id: handlers.data.items[0]!, inputText: "{}", retry_policy: { max_attempts: 1, initial_delay_ms: 1000, max_delay_ms: 60_000, backoff_multiplier_milli: 2000, jitter_percent: 0, retryable_error_categories: [] } }]);
    focusId.current = `name-${id}`;
  }

  function dependency(stepId: string, prerequisite: string, checked: boolean) {
    try {
      const graph = checked ? addDependency(steps, stepId, prerequisite) : removeDependency(steps, stepId, prerequisite);
      setSteps(steps.map((step, index) => ({ ...step, depends_on: graph[index]!.depends_on })));
      setError(null);
    } catch (cause) { setError(cause instanceof Error ? cause.message : "Invalid dependency."); }
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (pending.current || !handlers.data?.items.length) return;
    let request: WorkflowCreateRequest;
    try { request = createRequest(name, input, steps, handlers.data.items); }
    catch (cause) { setError(cause instanceof Error ? cause.message : "Invalid workflow draft."); return; }
    pending.current = true;
    setSubmitting(true);
    setError(null);
    try {
      const workflow = await api.createWorkflow(request);
      navigate(`/workflows/${encodeURIComponent(workflow.id)}`);
    } catch {
      setError("Could not create workflow. The draft is preserved. A connection failure may occur after creation; check Workflows before submitting again.");
      pending.current = false;
      setSubmitting(false);
    }
  }

  return (
    <main className="authoring-page" id="main-content">
      <PageHeader eyebrow="Developer studio" title="Create workflow" description="Author a dependency DAG. Submission creates a new immutable run." />
      <div className="authoring-semantics"><p>One active step per workflow. Prerequisites control readiness; ready steps run in list order.</p><p>Each step has explicit JSON input. Outputs are not passed automatically.</p></div>
      {handlers.isPending ? <LoadingState title="Loading workflow handlers">Reading 50 allowlisted identifiers from the coordinator.</LoadingState>
        : handlers.isError ? <ErrorState title="Workflow handlers unavailable" onRetry={() => void handlers.refetch()}>Check the coordinator connection and retry loading its allowlist.</ErrorState>
          : handlers.data.items.length === 0 ? <EmptyState title="No workflow handlers available">Configure an executable coordinator with registered handlers, then refresh this page.</EmptyState>
            : <form noValidate onSubmit={(event) => void submit(event)}>
              <fieldset className="authoring-draft" disabled={submitting}>
                <legend className="sr-only">Workflow draft</legend>
                <section className="panel authoring-fields panel-body" aria-label="Workflow definition">
                  <label>Workflow name<input value={name} maxLength={256} onChange={(event) => setName(event.target.value)} /></label>
                  <label className="authoring-fields__wide">Workflow input JSON<textarea rows={3} value={input} spellCheck={false} onChange={(event) => setInput(event.target.value)} /></label>
                  <p className="authoring-fields__wide">JSON objects only · combined input limit 1 MiB UTF-8 · nesting up to 64 levels. Handler choices are the first 50 coordinator-allowlisted IDs.</p>
                </section>
                <DependencyGraph steps={steps} />
                <section aria-labelledby="ordered-steps-title">
                  <div className="authoring-actions"><h2 id="ordered-steps-title">Ordered steps</h2><button id="add-workflow-step" type="button" className="button" disabled={steps.length >= MAX_STEPS} onClick={addStep}>Add step</button></div>
                  <p className="authoring-help">Use the prerequisite checkboxes to add or remove edges with the keyboard.</p>
                  <ol aria-label="Ordered steps" className="authoring-steps">{steps.map((step) => <StepEditor key={step.step_id} step={step} steps={steps} handlers={handlers.data.items} onChange={(change) => setSteps(steps.map((node) => node.step_id === step.step_id ? { ...node, ...change } : node))} onDependency={(id, checked) => dependency(step.step_id, id, checked)} onRemove={() => {
                    const remaining = steps.filter((node) => node.step_id !== step.step_id).map((node, ordinal) => ({ ...node, ordinal, depends_on: node.depends_on.filter((id) => id !== step.step_id) }));
                    setSteps(remaining);
                    focusId.current = remaining.length ? `name-${remaining[Math.min(step.ordinal, remaining.length - 1)]!.step_id}` : "add-workflow-step";
                    setError(null);
                  }} />)}</ol>
                </section>
              </fieldset>
              {error ? <div className="authoring-error" role="alert">{error}</div> : null}
              <div className="authoring-actions"><p>The coordinator validates the definition before creating a run.</p><button className="button button--primary" type="submit" disabled={submitting}>{submitting ? "Creating workflow…" : "Create workflow"}</button></div>
              {submitting ? <p role="status">Submitting workflow once. Waiting for its coordinator ID…</p> : null}
            </form>}
    </main>
  );
}
