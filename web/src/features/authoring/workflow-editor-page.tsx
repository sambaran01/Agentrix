import { useCallback, useEffect, useMemo, useRef, useState, type DragEvent, type FormEvent, type KeyboardEvent } from "react";
import { useQuery } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { Braces, Check, ChevronDown, CircleHelp, PanelLeftClose, PanelRightClose, Play, Plus, Redo2, Save, Search, Undo2, X } from "lucide-react";
import { ErrorState, LoadingState } from "@/components/shared-states";
import { api, ApiRequestError } from "@/lib/api";
import { providerCredentialApi, ProviderCredentialApiError } from "@/lib/provider-credentials-api";
import type { RetryPolicy, WorkflowCreateRequest } from "@/lib/types";
import { addDependency, createDataReference, getAutoPosition, getNonOverlappingPosition, removeDependency, serializeGraphSteps, validateDependencyGraph, type GraphPosition, type GraphCreateStep } from "./graph-model";
import { WorkflowCanvas, type WorkflowCanvasStep } from "./workflow-canvas";
import { friendlyHandlerName } from "./node-label";
import "./workflow-graph.css";

const INPUT_BYTES = 1_048_576;
const MAX_STEPS = 256;
const DRAFT_KEY = "agentrix.workflow-editor.draft.v1";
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
  position: GraphPosition;
}

interface SavedDraft {
  name: string;
  inputText: string;
  steps: DraftStep[];
  dataflowVersion?: boolean;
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
    if (current.value && typeof current.value === "object") for (const entry of Object.values(current.value)) pending.push({ value: entry, depth: current.depth + 1 });
  }
  return value as Record<string, unknown>;
}

function validName(name: string): boolean {
  return name.trim().length > 0 && [...name.trim()].length <= 128 && ![...name].some((character) => {
    const code = character.codePointAt(0)!;
    return code < 32 || (code >= 127 && code <= 159);
  });
}

function createRequest(name: string, input: string, steps: DraftStep[], handlers: string[], dataflowEnabled = false): WorkflowCreateRequest {
  if (!validName(name)) throw new Error("Workflow name must contain 1–128 characters without control characters.");
  if (!steps.length || steps.length > MAX_STEPS) throw new Error("Add between 1 and 256 steps.");
  const graphIssues = validateDependencyGraph(steps);
  if (graphIssues.length) throw new Error(graphIssues[0]!.message);
  const names = new Set<string>();
  const request: WorkflowCreateRequest = {
    name: name.trim(), input: jsonInput(input, "Workflow input"),
    ...(dataflowEnabled ? { dataflow_version: 1 as const } : {}),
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
  for (const step of request.steps) {
    if (step.handler_id !== "python.agentrix.llm_model_call") continue;
    const { credential_id, provider_id, model_id } = step.input;
    if (provider_id !== "groq") throw new Error(`${step.name}: select a saved GroqCloud provider configuration.`);
    if (typeof credential_id !== "string" || !/^[0-9a-f-]{36}$/i.test(credential_id)) throw new Error(`${step.name}: select a saved provider credential.`);
    if (typeof model_id !== "string" || !/^[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}$/.test(model_id)) throw new Error(`${step.name}: enter a valid model identifier.`);
    if (["api_key", "apiKey", "secret", "plaintext", "access_token"].some((key) => key in step.input)) throw new Error(`${step.name}: workflow inputs may contain only a saved credential reference, never a secret.`);
  }
  const bytes = (value: unknown) => new TextEncoder().encode(JSON.stringify(value)).length;
  if (bytes(request.input) + request.steps.reduce((total, step) => total + bytes(step.input), 0) > INPUT_BYTES) throw new Error("Combined workflow and step inputs must fit within 1 MiB of UTF-8 JSON.");
  if (bytes(request) > 2 * INPUT_BYTES) throw new Error("The complete workflow request must fit within 2 MiB.");
  return request;
}

function defaultRetryPolicy(): RetryPolicy {
  return { max_attempts: 1, initial_delay_ms: 1000, max_delay_ms: 60_000, backoff_multiplier_milli: 2000, jitter_percent: 0, retryable_error_categories: [] };
}

function safeReadDraft(): SavedDraft | null {
  try {
    const value: unknown = JSON.parse(localStorage.getItem(DRAFT_KEY) ?? "null");
    if (!value || typeof value !== "object" || !Array.isArray((value as SavedDraft).steps)) return null;
    return value as SavedDraft;
  } catch { return null; }
}

function NodeInspector({ step, steps, handlers, onChange, onConnect, onRemove, onEnableDataflow }: {
  step: DraftStep; steps: DraftStep[]; handlers: string[];
  onChange: (change: Partial<DraftStep>) => void;
  onConnect: (targetId: string, sourceId: string, connected: boolean) => void;
  onRemove: () => void;
  onEnableDataflow: () => void;
}) {
  const label = `Step ${step.ordinal + 1}`;
  const [mappingTarget, setMappingTarget] = useState("");
  const [mappingSource, setMappingSource] = useState("workflow_input");
  const [mappingPath, setMappingPath] = useState("");
  const [mappingType, setMappingType] = useState("");
  const [mappingError, setMappingError] = useState<string | null>(null);
  const providerCredentials = useQuery({
    queryKey: ["provider-credentials"],
    queryFn: () => providerCredentialApi.list(),
    retry: false,
    enabled: step.handler_id === "python.agentrix.llm_model_call",
  });
  let parsedInput: Record<string, unknown> = {};
  try {
    const value: unknown = JSON.parse(step.inputText);
    if (value && typeof value === "object" && !Array.isArray(value)) parsedInput = value as Record<string, unknown>;
  } catch { /* preserve invalid editor text; do not replace it while configuring fields */ }
  const selectedCredentialId = typeof parsedInput.credential_id === "string" ? parsedInput.credential_id : "";
  const selectedCredential = providerCredentials.data?.credentials.find((credential) => credential.id === selectedCredentialId);
  function updateInputField(field: string, value: unknown) {
    try {
      const parsed: unknown = JSON.parse(step.inputText);
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return;
      onChange({ inputText: JSON.stringify({ ...(parsed as Record<string, unknown>), [field]: value }, null, 2) });
    } catch { /* keep malformed input untouched until the user repairs it */ }
  }
  const directDependencies = steps.filter((node) => step.depends_on.includes(node.step_id));
  function addMapping() {
    const target = mappingTarget.trim();
    if (!target || !/^[A-Za-z_][A-Za-z0-9_-]{0,127}$/.test(target)) {
      setMappingError("Enter a simple input field name.");
      return;
    }
    const path = mappingPath.trim() ? mappingPath.split(".").map((segment) => segment.trim()).filter(Boolean) : [];
    let parsed: unknown;
    try { parsed = JSON.parse(step.inputText); } catch {
      setMappingError("Fix the input JSON before adding a mapping; its contents were left unchanged.");
      return;
    }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      setMappingError("Step input must be a JSON object before adding a mapping.");
      return;
    }
    const source = mappingSource === "workflow_input"
      ? { kind: "workflow_input" as const, path }
      : { kind: "step_output" as const, step_id: mappingSource, path };
    const inputObject = { ...(parsed as Record<string, unknown>) };
    inputObject[target] = createDataReference(source, mappingType ? mappingType as "null" | "boolean" | "number" | "string" | "array" | "object" : undefined);
    onChange({ inputText: JSON.stringify(inputObject, null, 2) });
    onEnableDataflow();
    setMappingTarget("");
    setMappingError(null);
  }
  return <div className="workflow-inspector__body">
    <div className="workflow-inspector__identity"><span className="workflow-inspector__icon">↳</span><div><strong>{friendlyHandlerName(step.handler_id)}</strong><code title={step.handler_id}>{step.handler_id}</code></div></div>
    <label className="workflow-field">Display name<input id={`name-${step.step_id}`} aria-label={`${label} name`} value={step.name} maxLength={256} onChange={(event) => onChange({ name: event.target.value })} /></label>
    <label className="workflow-field">Registered handler<select aria-label={`${label} handler`} value={step.handler_id} onChange={(event) => onChange({ handler_id: event.target.value })}>{handlers.map((id) => <option key={id} value={id}>{id}</option>)}</select></label>
    {step.handler_id === "python.agentrix.llm_model_call" ? <section className="workflow-provider-config" aria-label="Saved provider configuration">
      <label className="workflow-field">Saved provider<select aria-label={`${label} saved provider`} value={selectedCredentialId} onChange={(event) => {
        const credential = providerCredentials.data?.credentials.find((item) => item.id === event.target.value);
        if (!credential) return;
        try {
          const parsed: unknown = JSON.parse(step.inputText);
          if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return;
          onChange({ inputText: JSON.stringify({ ...(parsed as Record<string, unknown>), credential_id: credential.id, provider_id: credential.provider_id, model_id: credential.model_id }, null, 2) });
        } catch { /* keep malformed input untouched until the user repairs it */ }
      }}>
        <option value="">Select a saved provider</option>
        {(providerCredentials.data?.credentials ?? []).filter((credential) => credential.provider_id === "groq").map((credential) => <option key={credential.id} value={credential.id}>{credential.display_name} · GroqCloud</option>)}
      </select></label>
      {providerCredentials.isPending ? <p className="workflow-inspector__note">Loading saved provider configurations…</p> : null}
      {providerCredentials.isError ? <p className="workflow-inspector__note" role="alert">Saved provider configurations are unavailable. Unlock provider management and retry.</p> : null}
      {providerCredentials.data && !providerCredentials.data.credentials.some((credential) => credential.provider_id === "groq") ? <p className="workflow-inspector__note">No saved GroqCloud provider. This executable node currently supports GroqCloud only; add one in Models &amp; Providers.</p> : null}
      <label className="workflow-field">Model identifier<input aria-label={`${label} model identifier`} value={typeof parsedInput.model_id === "string" ? parsedInput.model_id : selectedCredential?.model_id ?? ""} onChange={(event) => updateInputField("model_id", event.target.value)} placeholder="Use the model saved with the selected provider" /></label>
      {selectedCredential && parsedInput.model_id !== selectedCredential.model_id ? <p className="workflow-inspector__note" role="alert">This credential is bound to {selectedCredential.model_id}. Update its saved model in Models &amp; Providers before using a different identifier.</p> : null}
      <p className="workflow-inspector__note">Only the saved credential reference is stored in this workflow. The API key remains encrypted on the coordinator.</p>
    </section> : null}
    <label className="workflow-field">Explicit input JSON<textarea aria-label={`${label} input JSON`} rows={7} spellCheck={false} value={step.inputText} onChange={(event) => onChange({ inputText: event.target.value })} /></label>
    <p className="workflow-inspector__note">Connections set execution order. Values pass only through explicit mappings from workflow input or a direct dependency.</p>
    <details className="workflow-inspector__advanced workflow-data-mapping"><summary>Map data into this node <ChevronDown size={13} /></summary>
      <div className="workflow-data-mapping__fields">
        <label className="workflow-field">Input field<input aria-label={`${label} mapping target`} value={mappingTarget} onChange={(event) => setMappingTarget(event.target.value)} placeholder="question" /></label>
        <label className="workflow-field">Value from<select aria-label={`${label} mapping source`} value={mappingSource} onChange={(event) => setMappingSource(event.target.value)}><option value="workflow_input">Workflow input</option>{directDependencies.map((node) => <option key={node.step_id} value={node.step_id}>{node.name} output</option>)}</select></label>
        <label className="workflow-field">Source path<input aria-label={`${label} mapping path`} value={mappingPath} onChange={(event) => setMappingPath(event.target.value)} placeholder="question or result.text" /><span>Use dots between object keys; leave blank for the complete value.</span></label>
        <label className="workflow-field">Expected type<select aria-label={`${label} mapping expected type`} value={mappingType} onChange={(event) => setMappingType(event.target.value)}><option value="">No type assertion</option>{["string", "number", "boolean", "object", "array", "null"].map((type) => <option key={type} value={type}>{type}</option>)}</select></label>
        <button type="button" className="workflow-toolbar__button" onClick={addMapping}>Add mapping</button>
        {mappingError ? <p className="workflow-inspector__note" role="alert">{mappingError}</p> : null}
      </div>
    </details>
    <details className="workflow-inspector__advanced"><summary>Retry policy <ChevronDown size={13} /></summary>
      <div className="workflow-retry-grid">{RETRY_FIELDS.map(([key, title, min, max]) => <label className="workflow-field" key={key}>{title}<input aria-label={`${label} ${title}`} type="number" min={min} max={max} step={1} value={Number.isNaN(step.retry_policy[key]) ? "" : step.retry_policy[key]} onChange={(event) => onChange({ retry_policy: { ...step.retry_policy, [key]: event.target.valueAsNumber } })} /></label>)}</div>
      <fieldset className="workflow-policy-fields"><legend>Retry after</legend>{CATEGORIES.map((category) => <label key={category}><input aria-label={`${label} retry ${category}`} type="checkbox" checked={step.retry_policy.retryable_error_categories.includes(category)} onChange={(event) => onChange({ retry_policy: { ...step.retry_policy, retryable_error_categories: event.target.checked ? [...step.retry_policy.retryable_error_categories, category] : step.retry_policy.retryable_error_categories.filter((value) => value !== category) } })} />{category}</label>)}</fieldset>
    </details>
    <fieldset className="workflow-policy-fields workflow-connections"><legend>Run after</legend>{steps.filter((node) => node.step_id !== step.step_id).map((node) => <label key={node.step_id}><input aria-label={`${label} depends on Step ${node.ordinal + 1}`} type="checkbox" checked={step.depends_on.includes(node.step_id)} onChange={(event) => onConnect(step.step_id, node.step_id, event.target.checked)} />{node.name || `Step ${node.ordinal + 1}`}</label>)}{steps.length === 1 ? <p>This node is a root.</p> : null}</fieldset>
    <button type="button" className="workflow-danger-button" onClick={onRemove}>Remove node</button>
  </div>;
}

export function WorkflowEditorPage() {
  const navigate = useNavigate();
  const handlersQuery = useQuery({ queryKey: ["workflow-handlers", { limit: 50, offset: 0 }], queryFn: ({ signal }) => api.listWorkflowHandlers({ limit: 50, offset: 0 }, signal), retry: false });
  const [initialDraft] = useState(safeReadDraft);
  const [name, setName] = useState(initialDraft?.name ?? "");
  const [input, setInput] = useState(initialDraft?.inputText ?? "{}");
  const [steps, setSteps] = useState<DraftStep[]>(() => Array.isArray(initialDraft?.steps) ? initialDraft.steps.map((step, ordinal) => ({ ...step, ordinal, position: step.position ?? getAutoPosition([], null, { x: 80, y: 80 + ordinal * 144 }) })) : []);
  const [dataflowEnabled, setDataflowEnabled] = useState(initialDraft?.dataflowVersion ?? false);
  const [selectedStepId, setSelectedStepId] = useState<string | null>(null);
  const [inspectorMode, setInspectorMode] = useState<"node" | "workflow">("workflow");
  const [paletteSearch, setPaletteSearch] = useState("");
  const [pickerSearch, setPickerSearch] = useState("");
  const [pickerAnchor, setPickerAnchor] = useState<string | null>(null);
  const [showPalette, setShowPalette] = useState(true);
  const [showInspector, setShowInspector] = useState(true);
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [jsonDraft, setJsonDraft] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [validationMessage, setValidationMessage] = useState<string | null>(null);
  const [validationIssues, setValidationIssues] = useState<{ nodeId: string; message: string }[]>([]);
  const [submitting, setSubmitting] = useState(false);
  const [draftMessage, setDraftMessage] = useState(initialDraft ? "Restored local draft" : "Draft is local to this browser");
  const [revision, setRevision] = useState(0);
  const [undoStack, setUndoStack] = useState<DraftStep[][]>([]);
  const [redoStack, setRedoStack] = useState<DraftStep[][]>([]);
  const focusId = useRef<string | null>(null);
  const pending = useRef(false);
  const sequence = useRef(initialDraft?.steps?.length ?? 0);
  const centerPositionRef = useRef<() => GraphPosition>(() => ({ x: 80, y: 80 }));
  const paletteInputRef = useRef<HTMLInputElement>(null);
  const pickerInputRef = useRef<HTMLInputElement>(null);
  const handlers = useMemo(() => handlersQuery.data?.items ?? [], [handlersQuery.data?.items]);
  const selectedStep = useMemo(() => steps.find((step) => step.step_id === selectedStepId) ?? null, [steps, selectedStepId]);
  const issuesByNode = useMemo(() => new Map(validationIssues.map((issue) => [issue.nodeId, issue.message])), [validationIssues]);
  const canvasSteps = useMemo<WorkflowCanvasStep[]>(() => steps.map((step) => ({
    step_id: step.step_id,
    name: step.name,
    handler_id: step.handler_id,
    depends_on: step.depends_on,
    position: step.position,
    validationMessage: issuesByNode.get(step.step_id),
  })), [steps, issuesByNode]);
  const visibleHandlers = useMemo(() => handlers.filter((handler) => handler.toLowerCase().includes(paletteSearch.toLowerCase().trim())), [handlers, paletteSearch]);
  const pickerHandlers = useMemo(() => handlers.filter((handler) => handler.toLowerCase().includes(pickerSearch.toLowerCase().trim())), [handlers, pickerSearch]);

  useEffect(() => {
    if (!focusId.current) return;
    document.getElementById(focusId.current)?.focus();
    focusId.current = null;
  }, [steps]);

  useEffect(() => {
    const shortcut = (event: globalThis.KeyboardEvent) => {
      if (event.key === "/" && !["INPUT", "TEXTAREA", "SELECT"].includes((event.target as HTMLElement).tagName)) {
        event.preventDefault();
        paletteInputRef.current?.focus();
      }
      if (event.key === "Escape") setPickerAnchor(null);
    };
    window.addEventListener("keydown", shortcut);
    return () => window.removeEventListener("keydown", shortcut);
  }, []);

  const commitSteps = useCallback((next: DraftStep[]) => {
    setUndoStack((stack) => [...stack.slice(-49), steps]);
    setRedoStack([]);
    setSteps(next);
    setRevision((value) => value + 1);
    setValidationIssues([]);
    setValidationMessage(null);
  }, [steps]);

  function makeStep(handlerId: string, position: GraphPosition, dependencyIds: string[] = []): DraftStep | null {
    if (steps.length >= MAX_STEPS) {
      setError("This workflow has reached the 256-node limit. Remove a node before adding another.");
      return null;
    }
    sequence.current += 1;
    const id = crypto.randomUUID();
    return { step_id: id, name: `Step ${sequence.current}`, ordinal: steps.length, depends_on: dependencyIds, handler_id: handlerId, inputText: "{}", retry_policy: defaultRetryPolicy(), position };
  }

  function addStep(handlerId?: string, position?: GraphPosition, anchorId: string | null = selectedStepId) {
    if (!handlers.length) return;
    const chosenHandler = handlerId ?? handlers[0]!;
    const point = position ?? getAutoPosition(steps, anchorId, centerPositionRef.current());
    const dependencyIds = anchorId && steps.some((step) => step.step_id === anchorId) ? [anchorId] : [];
    const step = makeStep(chosenHandler, point, dependencyIds);
    if (!step) return;
    commitSteps([...steps, step]);
    setSelectedStepId(step.step_id);
    setInspectorMode("node");
    setShowInspector(true);
    setPickerAnchor(null);
    setError(null);
    focusId.current = `name-${step.step_id}`;
  }

  function handleDropHandler(handlerId: string, position: GraphPosition) {
    if (!handlers.includes(handlerId)) return;
    addStep(handlerId, getNonOverlappingPosition(steps, position), null);
  }

  function updateStep(stepId: string, change: Partial<DraftStep>) {
    commitSteps(steps.map((step) => step.step_id === stepId ? { ...step, ...change } : step));
  }

  function connect(source: string, target: string) {
    try {
      const graph = addDependency(steps, target, source);
      commitSteps(steps.map((step) => ({ ...step, depends_on: graph.find((node) => node.step_id === step.step_id)!.depends_on })))
        ;setError(null);
    } catch (cause) { setError(cause instanceof Error ? cause.message : "Connection is invalid."); }
  }

  function canConnect(source: string, target: string) {
    try { addDependency(steps, target, source); return true; } catch { return false; }
  }

  function reconnect(oldSource: string, oldTarget: string, source: string, target: string) {
    try {
      const withoutOld = removeDependency(steps, oldTarget, oldSource);
      const graph = addDependency(withoutOld, target, source);
      commitSteps(steps.map((step) => ({ ...step, depends_on: graph.find((node) => node.step_id === step.step_id)!.depends_on })));
      setError(null);
    } catch (cause) { setError(cause instanceof Error ? cause.message : "Connection could not be moved."); }
  }

  function deleteSteps(ids: string[]) {
    const removed = new Set(ids);
    const next = steps.filter((step) => !removed.has(step.step_id)).map((step, ordinal) => ({ ...step, ordinal, depends_on: step.depends_on.filter((id) => !removed.has(id)) }));
    commitSteps(next);
    if (selectedStepId && removed.has(selectedStepId)) {
      const nextSelected = next[0]?.step_id ?? null;
      setSelectedStepId(nextSelected);
      focusId.current = nextSelected ? `name-${nextSelected}` : "add-workflow-step";
    }
  }

  function duplicateStep(stepId: string) {
    const source = steps.find((step) => step.step_id === stepId);
    if (!source) return;
    const copy = makeStep(source.handler_id, getAutoPosition(steps, source.step_id), [...source.depends_on]);
    if (!copy) return;
    copy.name = `${source.name} copy`;
    copy.inputText = source.inputText;
    copy.retry_policy = { ...source.retry_policy, retryable_error_categories: [...source.retry_policy.retryable_error_categories] };
    commitSteps([...steps, copy]);
    setSelectedStepId(copy.step_id);
  }

  function validateDraft(): boolean {
    setValidationMessage(null);
    if (steps.length > MAX_STEPS) { setError("This workflow exceeds the 256-node limit."); return false; }
    const graphIssues = validateDependencyGraph(steps);
    if (graphIssues.length) {
      setValidationIssues(graphIssues.map((issue) => ({ nodeId: issue.nodeId, message: issue.message })));
      setError(`${graphIssues.length} connection issue${graphIssues.length === 1 ? "" : "s"} found. Select an affected node to inspect it.`);
      return false;
    }
    try { createRequest(name, input, steps, handlers, dataflowEnabled); setValidationIssues([]); setError(null); setValidationMessage("Workflow is valid against the coordinator contract."); return true; }
    catch (cause) {
      const message = cause instanceof Error ? cause.message : "Workflow draft is invalid.";
      setError(message);
      const selected = selectedStepId;
      setValidationIssues(selected ? [{ nodeId: selected, message }] : []);
      return false;
    }
  }

  function saveDraft() {
    try {
      localStorage.setItem(DRAFT_KEY, JSON.stringify({ name, inputText: input, steps, dataflowVersion: dataflowEnabled } satisfies SavedDraft));
      setDraftMessage("Saved in this browser");
      setError(null);
    } catch { setError("Could not save the local draft. Check browser storage availability."); }
  }

  function selectNode(id: string | null) {
    setSelectedStepId(id);
    if (id) setInspectorMode("node");
  }

  function exportJson() {
    try {
      const request = createRequest(name || "Imported workflow", input, steps, handlers, dataflowEnabled);
      const positions = new Map(steps.map((step) => [step.step_id, step.position]));
      setJsonDraft(JSON.stringify({
        ...request,
        steps: request.steps.map((step) => ({ ...step, position: positions.get(step.id) })),
      }, null, 2));
      setShowAdvanced(true);
      setError(null);
    } catch (cause) { setError(cause instanceof Error ? cause.message : "Validate the draft before exporting."); }
  }

  function importJson() {
    try {
      const value: unknown = JSON.parse(jsonDraft);
      if (!value || typeof value !== "object" || Array.isArray(value)) throw new Error("Import must be a workflow request object.");
      const raw = value as Partial<WorkflowCreateRequest>;
      if (!Array.isArray(raw.steps) || raw.steps.length > MAX_STEPS) throw new Error("Import must contain no more than 256 steps.");
      const next = raw.steps.map((step, index): DraftStep => {
        if (!step || typeof step !== "object" || typeof step.handler_id !== "string" || !handlers.includes(step.handler_id)) throw new Error(`Step ${index + 1} must use a handler from the coordinator allowlist.`);
        if (!step.id) throw new Error(`Step ${index + 1} is missing its workflow ID.`);
        const importedPosition = (step as typeof step & { position?: Partial<GraphPosition> }).position;
        if (importedPosition && (!Number.isFinite(importedPosition.x) || !Number.isFinite(importedPosition.y) || importedPosition.x! < 0 || importedPosition.y! < 0 || importedPosition.x! > 10_000_000 || importedPosition.y! > 10_000_000)) throw new Error(`Step ${index + 1} has invalid graph coordinates.`);
        return { step_id: step.id, name: step.name, ordinal: index, depends_on: step.depends_on ?? (index ? [raw.steps![index - 1]!.id] : []), handler_id: step.handler_id, inputText: JSON.stringify(step.input ?? {}), retry_policy: step.retry_policy ?? defaultRetryPolicy(), position: importedPosition ? { x: importedPosition.x!, y: importedPosition.y! } : getAutoPosition([], null, { x: 80 + (index % 6) * 280, y: 80 + Math.floor(index / 6) * 168 }) };
      });
      commitSteps(next); setName(raw.name ?? ""); setInput(JSON.stringify(raw.input ?? {})); setDataflowEnabled(raw.dataflow_version === 1); setSelectedStepId(next[0]?.step_id ?? null); setError(null);
    } catch (cause) { setError(cause instanceof Error ? cause.message : "Could not import workflow JSON."); }
  }

  function undo() {
    const previous = undoStack.at(-1);
    if (!previous) return;
    setRedoStack((stack) => [...stack, steps]); setUndoStack((stack) => stack.slice(0, -1)); setSteps(previous); setRevision((value) => value + 1);
  }

  function redo() {
    const next = redoStack.at(-1);
    if (!next) return;
    setUndoStack((stack) => [...stack, steps]); setRedoStack((stack) => stack.slice(0, -1)); setSteps(next); setRevision((value) => value + 1);
  }

  function onEditorKeyDown(event: KeyboardEvent<HTMLElement>) {
    const target = event.target as HTMLElement;
    const editing = ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName) || target.isContentEditable;
    const insideCanvas = Boolean(target.closest(".react-flow"));
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "z" && !editing) {
      event.preventDefault();
      if (event.shiftKey) redo(); else undo();
    } else if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "y" && !editing) { event.preventDefault(); redo(); }
    else if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "d" && selectedStepId && !editing) { event.preventDefault(); duplicateStep(selectedStepId); }
    else if ((event.key === "Delete" || event.key === "Backspace") && selectedStepId && !editing && !insideCanvas) { event.preventDefault(); deleteSteps([selectedStepId]); }
    else if (event.key.startsWith("Arrow") && selectedStepId && !editing) {
      event.preventDefault();
      const step = steps.find((node) => node.step_id === selectedStepId);
      if (!step) return;
      const delta = { x: event.key === "ArrowLeft" ? -16 : event.key === "ArrowRight" ? 16 : 0, y: event.key === "ArrowUp" ? -16 : event.key === "ArrowDown" ? 16 : 0 };
      updateStep(step.step_id, { position: { x: Math.max(0, step.position.x + delta.x), y: Math.max(0, step.position.y + delta.y) } });
    }
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (pending.current || !handlers.length || !validateDraft()) return;
    let request: WorkflowCreateRequest;
    try { request = createRequest(name, input, steps, handlers, dataflowEnabled); } catch (cause) { setError(cause instanceof Error ? cause.message : "Workflow draft is invalid."); return; }
    pending.current = true;
    setSubmitting(true);
    try {
      const session = await providerCredentialApi.currentSession();
      const workflow = await api.createWorkflow(request, session.csrf_token);
      navigate(`/workflows/${encodeURIComponent(workflow.id)}`);
    } catch (cause) {
      if ((cause instanceof ProviderCredentialApiError && cause.status === 401)
        || (cause instanceof ApiRequestError && (cause.status === 401 || cause.code === "csrf_required"))) {
        setError("Unlock provider management in Models & Providers to authorize workflow creation. The local draft is preserved.");
      } else {
        setError("Could not create workflow. The local draft is preserved. Check Workflows before submitting again because a network error may occur after the coordinator accepted it.");
      }
      pending.current = false;
      setSubmitting(false);
    }
  }

  function handlePaletteDragStart(event: DragEvent<HTMLButtonElement>, handlerId: string) {
    event.dataTransfer.setData("application/agentrix-handler", handlerId);
    event.dataTransfer.effectAllowed = "copy";
  }

  const categories = useMemo(() => [...new Set(visibleHandlers.map((handler) => handler.split(".")[0] ?? "registered"))], [visibleHandlers]);

  if (handlersQuery.isPending) return <main className="authoring-page authoring-page--loading" id="main-content"><LoadingState title="Loading executable handlers">Reading the coordinator allowlist before enabling workflow authoring.</LoadingState></main>;
  if (handlersQuery.isError) return <main className="authoring-page authoring-page--loading" id="main-content"><ErrorState title="Workflow handlers unavailable" onRetry={() => void handlersQuery.refetch()}>Check the coordinator connection and retry loading its allowlist.</ErrorState></main>;
  if (!handlers.length) return <main className="authoring-page authoring-page--loading" id="main-content"><div className="workflow-empty"><h1>No executable handlers</h1><p>Agentrix only offers handlers registered by the connected coordinator.</p></div></main>;

  return <main className="authoring-page workflow-editor" id="main-content" onKeyDown={onEditorKeyDown}>
    <form className="workflow-editor__form" noValidate onSubmit={(event) => void submit(event)}>
      <header className="workflow-toolbar">
        <div className="workflow-toolbar__identity"><a href="/workflows" className="workflow-toolbar__back" aria-label="Back to workflows">‹</a><label className="workflow-title-field"><span className="sr-only">Workflow name</span><input aria-label="Workflow name" placeholder="Untitled workflow" value={name} maxLength={128} onChange={(event) => { setName(event.target.value); setValidationMessage(null); }} /></label><span className="workflow-toolbar__saved" role="status">{draftMessage}</span></div>
        <div className="workflow-toolbar__actions">
          <button type="button" className="workflow-icon-button" title="Undo (Ctrl+Z)" aria-label="Undo" disabled={!undoStack.length} onClick={undo}><Undo2 size={16} /></button>
          <button type="button" className="workflow-icon-button" title="Redo (Ctrl+Shift+Z)" aria-label="Redo" disabled={!redoStack.length} onClick={redo}><Redo2 size={16} /></button>
          <span className="workflow-toolbar__divider" />
          <button type="button" className="workflow-toolbar__button" onClick={saveDraft}><Save size={15} />Save draft</button>
          <button type="button" className="workflow-toolbar__button" onClick={validateDraft}><Check size={15} />Validate</button>
          <button type="submit" className="workflow-toolbar__run" disabled={submitting}>{submitting ? <span className="workflow-spinner" /> : <Play size={14} fill="currentColor" />}{submitting ? "Creating…" : "Create workflow"}</button>
          <details className="workflow-more"><summary aria-label="More workflow actions"><ChevronDown size={17} /></summary><div className="workflow-more__menu"><button type="button" onClick={exportJson}><Braces size={14} />Advanced JSON</button><button type="button" onClick={() => { setShowPalette((value) => !value); }}><PanelLeftClose size={14} />{showPalette ? "Collapse library" : "Show library"}</button><button type="button" onClick={() => setShowInspector((value) => !value)}><PanelRightClose size={14} />{showInspector ? "Collapse inspector" : "Show inspector"}</button></div></details>
        </div>
      </header>
      <div className="workflow-editor__workarea" data-palette-open={showPalette} data-inspector-open={showInspector}>
        {showPalette ? <aside className="workflow-library" aria-label="Registered handlers">
          <div className="workflow-library__header"><div><p>BUILD</p><h2>Node library</h2></div><button type="button" className="workflow-icon-button" aria-label="Collapse node library" onClick={() => setShowPalette(false)}><PanelLeftClose size={16} /></button></div>
          <button id="add-workflow-step" type="button" className="workflow-library__add" onClick={() => addStep()} disabled={steps.length >= MAX_STEPS}><Plus size={14} />Add step</button>
          <label className="workflow-search"><Search size={15} /><input ref={paletteInputRef} type="search" aria-label="Search handlers" placeholder="Search handlers…  /" value={paletteSearch} onChange={(event) => setPaletteSearch(event.target.value)} /></label>
          <div className="workflow-library__list">{categories.map((category) => {
            const items = visibleHandlers.filter((handler) => (handler.split(".")[0] ?? "registered") === category);
            return <details className="workflow-library__category" key={category} open><summary>{category}<span>{items.length}</span><ChevronDown size={13} /></summary><ul>{items.map((handler) => <li key={handler}><button type="button" className="workflow-handler" draggable onDragStart={(event) => handlePaletteDragStart(event, handler)} onClick={() => addStep(handler)} disabled={steps.length >= MAX_STEPS}><span className="workflow-handler__drag" aria-hidden="true">⠿</span><span><strong>{friendlyHandlerName(handler)}</strong><code title={handler}>{handler}</code></span><Plus size={14} aria-hidden="true" /></button></li>)}</ul></details>;
          })}</div>
          <div className="workflow-library__foot"><span>First 50 coordinator-allowlisted handlers</span><span>{steps.length}/{MAX_STEPS} nodes</span></div>
        </aside> : <button type="button" className="workflow-panel-reveal workflow-panel-reveal--left" onClick={() => setShowPalette(true)} aria-label="Show node library"><PanelLeftClose size={16} /></button>}
        <section className="workflow-center" aria-label="Workflow workspace">
          <div className="workflow-center__caption"><span><span className="workflow-status-dot" />Draft</span><span>One active step per workflow · map data explicitly · submission creates a new immutable run</span><button type="button" className="workflow-quiet" title="Connections control readiness. Map workflow input or a direct dependency into each node explicitly." aria-label="Execution contract information"><CircleHelp size={14} /></button></div>
          <div className="workflow-canvas-wrap">
            <div className="workflow-canvas" role="region" aria-label="Dependency graph">
              {steps.length === 0 ? <div className="workflow-canvas__empty"><div className="workflow-empty-mark" aria-hidden="true">＋</div><h2>Start with a registered handler</h2><p>Drag a handler from the library, or add one with its keyboard-accessible button.</p><button type="button" className="workflow-empty__add" onClick={() => addStep(handlers[0], centerPositionRef.current(), null)}>Add first node</button></div> : null}
              <WorkflowCanvas
                steps={canvasSteps}
                selectedId={selectedStepId}
                onSelect={selectNode}
                onMove={(id, position) => updateStep(id, { position })}
                onConnect={connect}
                onReconnect={reconnect}
                onDelete={deleteSteps}
                onDuplicate={duplicateStep}
                onAddAfter={(id) => {
                  setSelectedStepId(id);
                  setInspectorMode("node");
                  setPickerAnchor(id);
                  setPickerSearch("");
                  requestAnimationFrame(() => pickerInputRef.current?.focus());
                }}
                onDropHandler={handleDropHandler}
                canConnect={canConnect}
                onEdgesDelete={(deleted) => {
                  const byTarget = new Map<string, Set<string>>();
                  for (const edge of deleted) byTarget.set(edge.target, new Set([...(byTarget.get(edge.target) ?? []), edge.source]));
                  commitSteps(steps.map((step) => ({ ...step, depends_on: step.depends_on.filter((id) => !byTarget.get(step.step_id)?.has(id)) })));
                }}
                onCanvasReady={(center) => { centerPositionRef.current = center; }}
              />
            </div>
            {pickerAnchor ? <aside className="workflow-node-picker" aria-label="Add a node">
              <div className="workflow-node-picker__header"><div><p>INSERT AFTER {steps.find((step) => step.step_id === pickerAnchor)?.name ?? "NODE"}</p><h2>Add a handler</h2></div><button type="button" aria-label="Close node picker" className="workflow-icon-button" onClick={() => setPickerAnchor(null)}><X size={16} /></button></div>
              <label className="workflow-search"><Search size={15} /><input ref={pickerInputRef} type="search" aria-label="Search nodes to add" placeholder="Search registered handlers" value={pickerSearch} onChange={(event) => setPickerSearch(event.target.value)} onKeyDown={(event) => { if (event.key === "Enter" && pickerHandlers[0]) addStep(pickerHandlers[0], undefined, pickerAnchor); }} /></label>
              <ul>{pickerHandlers.map((handler) => <li key={handler}><button type="button" className="workflow-handler" onClick={() => addStep(handler, undefined, pickerAnchor)}><span className="workflow-handler__drag" aria-hidden="true">＋</span><span><strong>{friendlyHandlerName(handler)}</strong><code>{handler}</code></span></button></li>)}</ul>
              {pickerHandlers.length === 0 ? <p className="workflow-picker-empty">No registered handlers match this search.</p> : null}
            </aside> : null}
            <button type="button" className="workflow-canvas-add" aria-label="Add node to canvas" title="Add node" onClick={() => { setPickerAnchor(selectedStepId); setPickerSearch(""); requestAnimationFrame(() => pickerInputRef.current?.focus()); }}><Plus size={18} /></button>
          </div>
        </section>
        {showInspector ? <aside className="workflow-inspector" aria-label="Node inspector">
          <div className="workflow-inspector__header"><div><p>CONFIGURATION</p><h2>{inspectorMode === "node" && selectedStep ? "Node inspector" : "Workflow settings"}</h2></div><button type="button" className="workflow-icon-button" aria-label="Collapse inspector" onClick={() => setShowInspector(false)}><PanelRightClose size={16} /></button></div>
          <div className="workflow-inspector__tabs" role="tablist" aria-label="Inspector views"><button type="button" role="tab" aria-selected={inspectorMode === "node" && Boolean(selectedStep)} onClick={() => { if (selectedStep) setInspectorMode("node"); }} disabled={!selectedStep}>Node</button><button type="button" role="tab" aria-selected={inspectorMode === "workflow"} onClick={() => setInspectorMode("workflow")}>Workflow input</button></div>
          {inspectorMode === "node" && selectedStep ? <NodeInspector step={selectedStep} steps={steps} handlers={handlers} onEnableDataflow={() => setDataflowEnabled(true)} onChange={(change) => updateStep(selectedStep.step_id, change)} onConnect={(target, source, connected) => { try { const graph = connected ? addDependency(steps, target, source) : removeDependency(steps, target, source); commitSteps(steps.map((step) => ({ ...step, depends_on: graph.find((node) => node.step_id === step.step_id)!.depends_on }))); setError(null); } catch (cause) { setError(cause instanceof Error ? cause.message : "Connection is invalid."); } }} onRemove={() => deleteSteps([selectedStep.step_id])} /> : <div className="workflow-inspector__body"><label className="workflow-field">Workflow input JSON<textarea aria-label="Workflow input JSON" rows={10} spellCheck={false} value={input} onChange={(event) => { setInput(event.target.value); setValidationMessage(null); }} /></label><p className="workflow-inspector__note">Input is persisted as the coordinator workflow input. Use the node inspector mapping control to pass selected fields.</p><div className="workflow-contract"><span>Execution contract</span><p>Immutable workflow run</p><p>One active step at a time</p><p>First 50 allowlisted handlers</p></div></div>}
        </aside> : <button type="button" className="workflow-panel-reveal workflow-panel-reveal--right" onClick={() => setShowInspector(true)} aria-label="Show node inspector"><PanelRightClose size={16} /></button>}
      </div>
      {error ? <div className="workflow-validation" role="alert"><CircleHelp size={16} /><span>{error}</span><button type="button" aria-label="Dismiss validation message" onClick={() => setError(null)}><X size={14} /></button></div> : null}
      {validationMessage ? <div className="workflow-validation-ok" role="status"><Check size={15} /><span>{validationMessage}</span></div> : null}
      {validationIssues.length ? <div className="workflow-validation-list" role="region" aria-label="Validation summary"><strong>Validation issues</strong><ul>{validationIssues.map((issue, index) => <li key={`${issue.nodeId}-${index}`}><button type="button" onClick={() => { setSelectedStepId(issue.nodeId); setShowInspector(true); }}>{steps.find((step) => step.step_id === issue.nodeId)?.name ?? issue.nodeId}: {issue.message}</button></li>)}</ul></div> : null}
      {showAdvanced ? <section className="workflow-json-panel" aria-label="Advanced JSON editor"><div><div><p>ADVANCED</p><h2>Workflow JSON</h2></div><button type="button" className="workflow-icon-button" aria-label="Close advanced JSON editor" onClick={() => setShowAdvanced(false)}><X size={16} /></button></div><textarea aria-label="Workflow JSON import/export" rows={12} spellCheck={false} value={jsonDraft} onChange={(event) => setJsonDraft(event.target.value)} /><div><button type="button" className="workflow-toolbar__button" onClick={exportJson}><Braces size={14} />Export current draft</button><button type="button" className="workflow-toolbar__button" onClick={importJson}>Import JSON</button></div></section> : null}
      <footer className="workflow-editor__footer"><span><kbd>Space</kbd> + drag to pan</span><span><kbd>Shift</kbd> + drag to select</span><span><kbd>⌘</kbd>/<kbd>Ctrl</kbd> + <kbd>D</kbd> duplicate</span><span>Run uses only registered handlers and explicit JSON inputs</span><span data-revision={revision}>{draftMessage}</span></footer>
    </form>
  </main>;
}
