import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiRequestError, api } from "@/lib/api";
import type {
  DiagnosticSpan,
  FailureExplanation,
  StepAttempt,
  StepResultSummary,
  StepSummary,
  TimelinePage,
  TracePage,
  WorkflowGraph,
  WorkflowListItem,
  WorkflowSummary,
} from "@/lib/types";
import { WorkflowDetailPage } from "./workflow-detail-page";

function LocationLabel() {
  const location = useLocation();
  return <output aria-label="Current route">{location.pathname}{location.search}</output>;
}

const workflowId = "workflow-42";
const workflow: WorkflowSummary = {
  id: workflowId,
  name: "dispatch run",
  status: "COMPLETED",
  created_at: "2026-10-25T10:00:00Z",
  updated_at: "2026-10-25T10:00:04Z",
  completed_at: "2026-10-25T10:00:04Z",
  version: 3,
};
const listItem: WorkflowListItem = {
  ...workflow,
  error_code: null,
  step_count: 1,
  attempt_count: 1,
  retry_count: 0,
};
const step: StepSummary = {
  id: "step-1",
  workflow_run_id: workflowId,
  ordinal: 1,
  name: "reserve inventory",
  handler_id: "agentrix.python.pure.v1",
  status: "COMPLETED",
  retry_policy: {},
  next_eligible_at: null,
  created_at: "2026-10-25T10:00:00Z",
  updated_at: "2026-10-25T10:00:04Z",
  completed_at: "2026-10-25T10:00:04Z",
  version: 2,
};
const attempt: StepAttempt = {
  id: "attempt-1",
  workflow_run_id: workflowId,
  step_id: step.id,
  attempt_number: 1,
  worker_id: "python-worker-7",
  fencing_token: 41,
  status: "COMPLETED",
  started_at: "2026-10-25T10:00:01Z",
  heartbeat_at: "2026-10-25T10:00:03Z",
  lease_expires_at: "2026-10-25T10:00:15Z",
  completed_at: "2026-10-25T10:00:04Z",
  error_code: null,
  outcome_category: "success",
  retry_decision: null,
  next_eligible_at: null,
  lease_lost_at: null,
  handler_started_at: "2026-10-25T10:00:01Z",
};
const span: DiagnosticSpan = {
  event_id: "span-event-1",
  workflow_run_id: workflowId,
  step_id: step.id,
  attempt_id: attempt.id,
  operation_ref: "operation-1",
  worker_id: attempt.worker_id,
  registration_generation: 7,
  fencing_token: attempt.fencing_token,
  trace_id: "trace-42",
  span_id: "span-1",
  parent_span_id: null,
  span_sequence: 1,
  operation: "step",
  target: step.handler_id,
  status: "ok",
  duration_ms: 3,
  error_category: null,
  fault_injected: false,
  result_count: null,
  top_k: null,
  dropped_count: 0,
  capture_complete: true,
  recorded_at: "2026-10-25T10:00:04Z",
};

function timelinePage(entries: TimelinePage["entries"] = []): TimelinePage {
  return {
    workflow_id: workflowId,
    trace_id: "trace-42",
    entries,
    limit: 100,
    offset: 0,
    diagnostic_status: "complete",
    diagnostic_reason_codes: [],
    diagnostic_known_limitations: [],
  };
}

function tracePage(spans: DiagnosticSpan[] = [span]): TracePage {
  return {
    workflow_id: workflowId,
    trace_id: "trace-42",
    spans,
    limit: 100,
    offset: 0,
    status: "complete",
    reason_codes: [],
    known_limitations: [],
  };
}

function renderPage(path = `/workflows/${workflowId}`) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <LocationLabel />
        <Routes>
          <Route path="/workflows/:workflowId" element={<WorkflowDetailPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("workflow detail inspection", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(api, "getWorkflow").mockResolvedValue(workflow);
    vi.spyOn(api, "getWorkflowListItem").mockResolvedValue(listItem);
    vi.spyOn(api, "listResults").mockResolvedValue([]);
    vi.spyOn(api, "listAmbiguousInferenceAttempts").mockResolvedValue({ items: [] });
  });

  it("creates a coordinator strict replay and shows its persisted replay identifier", async () => {
    const user = userEvent.setup();
    const { providerCredentialApi } = await import("@/lib/provider-credentials-api");
    vi.spyOn(providerCredentialApi, "currentSession").mockResolvedValue({ csrf_token: "b".repeat(64), expires_at: "2026-10-31T00:30:00Z" });
    vi.spyOn(api, "createStrictReplay").mockResolvedValue({
      replay: {
        replay_workflow_id: "replay-1",
        original_workflow_id: workflowId,
        recording_sha256: "a".repeat(64),
        created_at: "2026-10-25T10:00:05Z",
      },
      workflow: { ...workflow, id: "replay-1" },
    });
    renderPage();
    await user.click(await screen.findByRole("button", { name: "Strict replay (recorded outputs)" }));
    expect(await screen.findByText(/Strict replay replay-1 restored persisted outputs/)).toBeInTheDocument();
    expect(api.createStrictReplay).toHaveBeenCalledWith(workflowId, "b".repeat(64));
  });

  it("does not claim there are no ambiguous attempts when recovery status failed to load", async () => {
    vi.spyOn(api, "listAmbiguousInferenceAttempts").mockRejectedValue(new Error("coordinator unavailable"));
    renderPage();
    expect(await screen.findByText("Recovery status is unavailable from the coordinator.")).toBeInTheDocument();
    expect(screen.queryByText("No ambiguous inference attempts are recorded for this workflow.")).not.toBeInTheDocument();
  });

  it("shows the audited recovery action and reason to the operator", async () => {
    const attempt = {
      id: "inference-1",
      workflow_id: workflowId,
      workflow_name: workflow.name,
      step_id: "step-llm",
      step_name: "Model call",
      status: "OUTCOME_UNKNOWN",
      provider_id: "groq",
      model_id: "agentrix-local-openai-v1",
      request_id: null,
      dispatched_at: null,
      error_code: "provider_connection",
      version: 2,
      recovery_decision: null,
      dispatch_may_have_occurred: true,
      replacement_attempt_id: "retry-inference-1",
      replacement_attempt_status: "DISPATCH_RESERVED",
      replacement_attempt_request_id: null,
      replacement_attempt_updated_at: "2026-11-01T10:02:00Z",
      replacement_attempt_error_code: null,
      created_at: "2026-11-01T10:00:00Z",
      updated_at: "2026-11-01T10:00:00Z",
    };
    vi.spyOn(api, "listAmbiguousInferenceAttempts").mockResolvedValue({ items: [attempt] });
    vi.spyOn(api, "getInferenceRecovery").mockResolvedValue({
      attempt,
      audit: [{
        event_type: "recovery_authorized",
        actor: "local_operator",
        metadata: { action: "authorize_retry", reason: "Verified loopback crash test" },
        occurred_at: "2026-11-01T10:01:00Z",
      }],
    });
    const user = userEvent.setup();

    renderPage();
    const recovery = await screen.findByRole("region", { name: "Inference recovery" });
    expect(recovery).toHaveTextContent("OUTCOME_UNKNOWN");
    expect(recovery).toHaveTextContent("Dispatch may have occurred: yes");
    expect(recovery).toHaveTextContent("Authorized replacement attempt DISPATCH_RESERVED");
    expect(recovery).toHaveTextContent(/Updated .*UTC/);
    await user.click(within(recovery).getByRole("button", { name: "View audit history" }));

    expect(await within(recovery).findByText("Action: authorize_retry")).toBeInTheDocument();
    expect(within(recovery).getByText("Reason: Verified loopback crash test")).toBeInTheDocument();
  });

  it("displays the durable output returned by the coordinator", async () => {
    const results: StepResultSummary[] = [{
      step_id: "output-step",
      status: "COMPLETED",
      has_output: true,
      output: { result: "Agentrix fixture response" },
    }];
    vi.spyOn(api, "listResults").mockResolvedValue(results);

    renderPage();

    const outputs = await screen.findByRole("region", { name: "Workflow outputs" });
    expect(outputs).toHaveTextContent("Agentrix fixture response");
    expect(api.listResults).toHaveBeenCalledWith(
      workflowId,
      { limit: 100, offset: 0 },
      expect.any(AbortSignal),
    );
  });

  it("shows persisted timeline evidence and keeps start-derived duration unavailable when no start event exists", async () => {
    vi.spyOn(api, "getTimeline").mockResolvedValue(timelinePage([
      {
        event_id: "event-completed",
        sort_id: "event-completed",
        occurred_at: "2026-10-25T10:00:04Z",
        recorded_at: "2026-10-25T10:00:04Z",
        event_type: "workflow.completed",
        step_id: null,
        attempt_id: null,
        operation_ref: null,
        worker_id: null,
        sequence: 3,
        status: "COMPLETED",
        source: "workflow_event",
        trace_id: "trace-42",
        span_id: null,
        parent_span_id: null,
        duration_ms: null,
        error_category: null,
        fault_injected: null,
        result_count: null,
        top_k: null,
        span_sequence: null,
      },
    ]));

    renderPage();

    expect(await screen.findByRole("heading", { name: "dispatch run" })).toBeInTheDocument();
    expect(screen.getByText("Unavailable · no workflow.started evidence loaded")).toBeInTheDocument();
    expect(screen.getByText("Unavailable · start or completion evidence is missing")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /workflow · completed/i }));
    expect(await screen.findByRole("region", { name: "Selected timeline evidence" })).toBeInTheDocument();
    expect(screen.getByText("event-completed")).toBeInTheDocument();
    expect(api.getTimeline).toHaveBeenCalledWith(workflowId, { limit: 100, offset: 0 }, expect.any(AbortSignal));
  });

  it("loads a bounded attempt and uses only correlated persisted spans for generation", async () => {
    vi.spyOn(api, "listSteps").mockResolvedValue([step]);
    vi.spyOn(api, "listAttempts").mockResolvedValue([attempt]);
    vi.spyOn(api, "getTrace").mockResolvedValue(tracePage());
    const user = userEvent.setup();

    renderPage();

    expect(await screen.findByRole("heading", { name: "dispatch run" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Steps & attempts" }));
    await user.click(await screen.findByRole("button", { name: "reserve inventory" }));
    const attemptButton = await screen.findByRole("button", { name: "#1" });
    await user.click(attemptButton);

    const attemptPanel = await screen.findByRole("region", { name: "Attempt 1 details" });
    expect(within(attemptPanel).getByText("python-worker-7")).toBeInTheDocument();
    expect(within(attemptPanel).getByText("7")).toBeInTheDocument();
    expect(within(attemptPanel).getByText("41")).toBeInTheDocument();
    expect(api.listAttempts).toHaveBeenCalledWith(workflowId, step.id, { limit: 100 }, expect.any(AbortSignal));
    expect(api.getTrace).toHaveBeenCalledWith(workflowId, { limit: 100, offset: 0 }, expect.any(AbortSignal));
  });

  it("keeps an insufficient-evidence explanation explicit", async () => {
    const explanation: FailureExplanation = {
      workflow_id: workflowId,
      status: "FAILED",
      reason_code: "insufficient_evidence",
      message: "Available records do not support a specific cause.",
      evidence_status: "insufficient",
      evidence_ids: [],
    };
    vi.spyOn(api, "explain").mockResolvedValue(explanation);
    vi.spyOn(api, "getTimeline").mockResolvedValue(timelinePage());
    vi.spyOn(api, "getTrace").mockResolvedValue(tracePage([]));
    const user = userEvent.setup();

    renderPage();

    expect(await screen.findByRole("heading", { name: "dispatch run" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Failure explanation" }));
    expect(await screen.findByText("Evidence is insufficient")).toBeInTheDocument();
    expect(screen.getByText("The coordinator did not identify a specific supported cause. This view will not infer one.")).toBeInTheDocument();
    expect(screen.getByText("No evidence IDs were returned by the explanation API.")).toBeInTheDocument();
  });

  it("opens the three-panel debugger from the trace alias and deep-links selected attempts", async () => {
    const graph: WorkflowGraph = {
      workflow_id: workflowId,
      nodes: [{ step_id: step.id, name: step.name, ordinal: 1, depends_on: [] }],
    };
    vi.spyOn(api, "getWorkflowGraph").mockResolvedValue(graph);
    vi.spyOn(api, "listSteps").mockResolvedValue([step]);
    vi.spyOn(api, "listAttempts").mockResolvedValue([attempt]);
    vi.spyOn(api, "getTimeline").mockResolvedValue(timelinePage([
      {
        event_id: "attempt-event-1",
        sort_id: "attempt-event-1",
        occurred_at: attempt.started_at,
        recorded_at: attempt.started_at,
        event_type: "attempt.started",
        step_id: step.id,
        attempt_id: attempt.id,
        operation_ref: null,
        worker_id: attempt.worker_id,
        sequence: 1,
        status: "RUNNING",
        source: "attempt_record",
        trace_id: "trace-42",
        span_id: null,
        parent_span_id: null,
        duration_ms: null,
        error_category: null,
        fault_injected: null,
        result_count: null,
        top_k: null,
        span_sequence: null,
      },
    ]));
    vi.spyOn(api, "getTrace").mockResolvedValue(tracePage());

    const user = userEvent.setup();
    renderPage(`/workflows/${workflowId}?tab=traces&step=${step.id}&attempt=${attempt.id}`);

    expect(await screen.findByRole("region", { name: "Three-panel workflow trace debugger" })).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Workflow DAG panel" })).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Attempt timeline panel" })).toBeInTheDocument();
    expect(screen.getByRole("complementary", { name: "Selected-step inspector panel" })).toBeInTheDocument();
    expect(screen.getByRole("slider", { name: "Graph panel width" })).toHaveValue("26");
    expect(await screen.findByRole("button", { name: /attempt · started/i })).toBeInTheDocument();
    expect(within(await screen.findByRole("region", { name: "Attempt 1 details" })).getByText("python-worker-7")).toBeInTheDocument();

    const graphNode = await screen.findByRole("button", { name: "reserve inventory, COMPLETED, 0 prerequisites" });
    await user.click(graphNode);
    expect(screen.getByLabelText("Current route")).toHaveTextContent(`?tab=trace&step=${step.id}`);
    await user.click(await screen.findByRole("button", { name: "#1 · COMPLETED" }));
    expect(screen.getByLabelText("Current route")).toHaveTextContent(`?tab=trace&step=${step.id}&attempt=${attempt.id}`);

    const attemptPanel = await screen.findByRole("region", { name: "Attempt 1 details" });
    expect(within(attemptPanel).getByText("python-worker-7")).toBeInTheDocument();
    expect(api.getWorkflowGraph).toHaveBeenCalledWith(workflowId, expect.any(AbortSignal));
    expect(api.listSteps).toHaveBeenCalledWith(workflowId, { limit: 100, offset: 0 }, expect.any(AbortSignal));
    expect(api.getTimeline).toHaveBeenCalledWith(workflowId, { limit: 100, offset: 0 }, expect.any(AbortSignal));
    expect(api.getTrace).toHaveBeenCalledWith(workflowId, { limit: 100, offset: 0 }, expect.any(AbortSignal));
    expect(api.listAttempts).toHaveBeenCalledWith(workflowId, step.id, { limit: 100 }, expect.any(AbortSignal));
  });

  it("qualifies missing attempt spans when the fetched trace page may be truncated", async () => {
    const graph: WorkflowGraph = {
      workflow_id: workflowId,
      nodes: [{ step_id: step.id, name: step.name, ordinal: 1, depends_on: [] }],
    };
    vi.spyOn(api, "getWorkflowGraph").mockResolvedValue(graph);
    vi.spyOn(api, "listSteps").mockResolvedValue([step]);
    vi.spyOn(api, "listAttempts").mockResolvedValue([attempt]);
    vi.spyOn(api, "getTrace").mockResolvedValue(tracePage(
      Array.from({ length: 100 }, (_, index) => ({
        ...span,
        event_id: `other-span-event-${index}`,
        span_id: `other-span-${index}`,
        attempt_id: "another-attempt",
      })),
    ));

    renderPage(`/workflows/${workflowId}?tab=trace&step=${step.id}&attempt=${attempt.id}`);

    const attemptPanel = await screen.findByRole("region", { name: "Attempt 1 details" });
    expect(within(attemptPanel).getByText(/No correlated spans on the first fetched page; additional pages may contain them/)).toBeInTheDocument();
    expect(within(attemptPanel).queryByText(/No correlated spans persisted/)).not.toBeInTheDocument();
  });

  it("reports missing attempt spans when the trace query returned its final short page", async () => {
    const graph: WorkflowGraph = {
      workflow_id: workflowId,
      nodes: [{ step_id: step.id, name: step.name, ordinal: 1, depends_on: [] }],
    };
    vi.spyOn(api, "getWorkflowGraph").mockResolvedValue(graph);
    vi.spyOn(api, "listSteps").mockResolvedValue([step]);
    vi.spyOn(api, "listAttempts").mockResolvedValue([attempt]);
    vi.spyOn(api, "getTrace").mockResolvedValue(tracePage([]));

    renderPage(`/workflows/${workflowId}?tab=trace&step=${step.id}&attempt=${attempt.id}`);

    const attemptPanel = await screen.findByRole("region", { name: "Attempt 1 details" });
    expect(within(attemptPanel).getByText(/No correlated spans persisted/)).toBeInTheDocument();
    expect(within(attemptPanel).queryByText(/additional pages may contain/)).not.toBeInTheDocument();
  });

  it("keeps panel resize keyboard-accessible and reports missing timeline and attempt evidence", async () => {
    const graph: WorkflowGraph = {
      workflow_id: workflowId,
      nodes: [{ step_id: step.id, name: step.name, ordinal: 1, depends_on: [] }],
    };
    vi.spyOn(api, "getWorkflowGraph").mockResolvedValue(graph);
    vi.spyOn(api, "listSteps").mockResolvedValue([step]);
    vi.spyOn(api, "listAttempts").mockRejectedValue(new Error("attempts unavailable"));
    vi.spyOn(api, "getTimeline").mockRejectedValue(new Error("timeline unavailable"));
    vi.spyOn(api, "getTrace").mockRejectedValue(new Error("trace unavailable"));
    const user = userEvent.setup();

    renderPage(`/workflows/${workflowId}?tab=trace&step=${step.id}`);

    const resize = await screen.findByRole("slider", { name: "Graph panel width" });
    await user.click(resize);
    await user.keyboard("{ArrowRight}");
    expect(resize).toHaveValue("27");
    expect(await screen.findByText("Timeline data could not be loaded.")).toBeInTheDocument();
    expect(await screen.findByText("Step attempts are unavailable")).toBeInTheDocument();
    expect(screen.getByText("Diagnostic spans are unavailable. Persisted step and attempt evidence remains above.")).toBeInTheDocument();
  });

  it("derives workflow duration from the persisted workflow.started projection, never creation time", async () => {
    vi.mocked(api.getWorkflowListItem).mockResolvedValue({
      ...listItem,
      started_at: "2026-10-25T10:00:01Z",
      duration_ms: 3_000,
    });

    renderPage();

    const summary = await screen.findByRole("region", { name: "Workflow summary" });
    expect(within(summary).getByText("Started").nextElementSibling).not.toHaveTextContent("Unavailable");
    expect(within(summary).getByText("Duration").nextElementSibling).toHaveTextContent("3.00 s");
  });
});

describe("persisted workflow graph inspection", () => {
  const graph: WorkflowGraph = {
    workflow_id: workflowId,
    nodes: [
      { step_id: "join", name: "finish", ordinal: 3, depends_on: ["root-a"] },
      { step_id: "root-a", name: "first root", ordinal: 1, depends_on: [] },
      { step_id: "root-b", name: "second root", ordinal: 2, depends_on: [] },
    ],
  };

  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(api, "getWorkflow").mockResolvedValue(workflow);
    vi.spyOn(api, "getWorkflowListItem").mockResolvedValue(listItem);
    vi.spyOn(api, "listResults").mockResolvedValue([]);
    vi.spyOn(api, "getWorkflowGraph").mockResolvedValue(graph);
    vi.spyOn(api, "listSteps").mockResolvedValue([
      { ...step, id: "root-b", status: "FAILED" },
      { ...step, id: "join", status: "CANCELLED" },
      { ...step, id: "root-a", status: "COMPLETED" },
    ]);
    vi.spyOn(api, "getTimeline").mockResolvedValue(timelinePage());
    vi.spyOn(api, "getTrace").mockResolvedValue(tracePage());
  });

  it("shows persisted dependencies and matches statuses by step ID independently of timeline and trace", async () => {
    const user = userEvent.setup();
    renderPage();
    await screen.findByRole("heading", { name: "dispatch run" });
    expect(api.getWorkflowGraph).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Execution graph" }));

    const panel = await screen.findByRole("region", { name: "Execution graph" });
    const diagram = await within(panel).findByRole("group", { name: "Persisted dependency diagram" });
    expect(within(diagram).getByText("root-a → join")).toBeInTheDocument();
    expect(within(diagram).queryByText("root-b → join")).not.toBeInTheDocument();
    const table = await within(panel).findByRole("table", { name: "Persisted workflow dependencies" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(3);
    expect(within(rows[0]!).getByText("first root")).toBeInTheDocument();
    expect(await within(rows[0]!).findByText("COMPLETED")).toBeInTheDocument();
    expect(within(rows[1]!).getByText("second root")).toBeInTheDocument();
    expect(within(rows[1]!).getByText("FAILED")).toBeInTheDocument();
    expect(within(rows[1]!).getByText("Root · no prerequisites")).toBeInTheDocument();
    expect(within(rows[2]!).getByText("CANCELLED")).toBeInTheDocument();
    expect(within(rows[2]!).getByText("root-a → join")).toBeInTheDocument();
    expect(within(panel).queryByText("root-b → join")).not.toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Execution timeline" })).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Distributed trace" })).not.toBeInTheDocument();
    expect(api.getWorkflowGraph).toHaveBeenCalledWith(workflowId, expect.any(AbortSignal));
    expect(api.getTrace).not.toHaveBeenCalled();
  });

  it("loads step status evidence beyond the 100-row API page limit up to 256 nodes", async () => {
    const nodes = Array.from({ length: 256 }, (_, ordinal) => ({
      step_id: `node-${ordinal}`, name: `Node ${ordinal}`, ordinal, depends_on: [],
    }));
    const steps = nodes.map((node) => ({
      ...step, id: node.step_id, status: node.ordinal === 255 ? "FAILED" : "COMPLETED",
    }));
    vi.mocked(api.getWorkflowGraph).mockResolvedValue({ workflow_id: workflowId, nodes });
    vi.mocked(api.listSteps).mockImplementation(async (_id, query = {}) =>
      steps.slice(query.offset ?? 0, (query.offset ?? 0) + (query.limit ?? 100)));

    renderPage(`/workflows/${workflowId}?tab=graph`);

    const table = await screen.findByRole("table", { name: "Persisted workflow dependencies" });
    const lastRow = within(table).getAllByRole("row").at(-1)!;
    expect(await within(lastRow).findByText("FAILED")).toBeInTheDocument();
    expect(api.listSteps).toHaveBeenCalledTimes(3);
    for (const [, query] of vi.mocked(api.listSteps).mock.calls) {
      expect(query!.limit).toBeLessThanOrEqual(100);
    }
  });

  it("keeps a missing matching step status unavailable", async () => {
    vi.mocked(api.listSteps).mockResolvedValue([{ ...step, id: "different-step", status: "RUNNING" }]);
    renderPage(`/workflows/${workflowId}?tab=graph`);

    const table = await screen.findByRole("table", { name: "Persisted workflow dependencies" });
    expect(await within(table).findAllByText("UNAVAILABLE")).toHaveLength(3);
    expect(within(table).queryByText("RUNNING")).not.toBeInTheDocument();
  });

  it("shows an explicit loading state while graph evidence is pending", async () => {
    vi.mocked(api.getWorkflowGraph).mockReturnValue(new Promise(() => {}));
    renderPage(`/workflows/${workflowId}?tab=graph`);
    expect(await screen.findByRole("heading", { name: "Loading execution graph" })).toBeInTheDocument();
    expect(api.listSteps).not.toHaveBeenCalled();
  });

  it("shows an explicit empty graph without inferring edges from step or timeline records", async () => {
    vi.mocked(api.getWorkflowGraph).mockResolvedValue({ workflow_id: workflowId, nodes: [] });
    renderPage(`/workflows/${workflowId}?tab=graph`);

    expect(await screen.findByRole("heading", { name: "No execution graph" })).toBeInTheDocument();
    expect(screen.queryByRole("table", { name: "Persisted workflow dependencies" })).not.toBeInTheDocument();
    expect(api.listSteps).not.toHaveBeenCalled();
    expect(api.getTimeline).not.toHaveBeenCalled();
  });

  it("selects a persisted DAG node and inspects its bounded attempt evidence", async () => {
    vi.spyOn(api, "listAttempts").mockResolvedValue([{ ...attempt, step_id: "join" }]);
    vi.spyOn(api, "getTrace").mockResolvedValue(tracePage([{ ...span, step_id: "join" }]));
    const user = userEvent.setup();
    renderPage(`/workflows/${workflowId}?tab=graph`);

    const diagram = await screen.findByRole("group", { name: "Persisted dependency diagram" });
    const initialWidth = Number(diagram.getAttribute("width"));
    await user.click(screen.getByRole("button", { name: "Zoom in dependency graph" }));
    expect(Number(diagram.getAttribute("width"))).toBeGreaterThan(initialWidth);
    await user.click(screen.getByRole("button", { name: "Fit to view" }));

    const node = await screen.findByRole("button", { name: "finish, CANCELLED, 1 prerequisites" });
    await user.click(node);
    expect(await screen.findByRole("region", { name: "Selected graph step evidence" })).toBeInTheDocument();
    expect(await screen.findByRole("table", { name: "Selected graph step attempts" })).toBeInTheDocument();
    expect(await screen.findByRole("region", { name: "Attempt 1 details" })).toBeInTheDocument();
    expect(api.listAttempts).toHaveBeenCalledWith(workflowId, "join", { limit: 100 }, expect.any(AbortSignal));
  });

  it("keeps unavailable graph evidence explicit and supports retry", async () => {
    vi.mocked(api.getWorkflowGraph).mockRejectedValueOnce(new ApiRequestError(503, "unavailable"));
    renderPage(`/workflows/${workflowId}?tab=graph`);

    expect(await screen.findByRole("heading", { name: "Execution graph is unavailable" })).toBeInTheDocument();
    expect(api.listSteps).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByRole("table", { name: "Persisted workflow dependencies" })).toBeInTheDocument();
  });

  it("preserves persisted edges when a later status page fails without claiming partial statuses", async () => {
    vi.mocked(api.listSteps)
      .mockResolvedValueOnce(Array.from({ length: 100 }, (_, index) => ({ ...step, id: `node-${index}` })))
      .mockRejectedValueOnce(new ApiRequestError(503, "unavailable"));
    renderPage(`/workflows/${workflowId}?tab=graph`);

    expect(await screen.findByRole("heading", { name: "Graph step statuses are unavailable" })).toBeInTheDocument();
    const table = screen.getByRole("table", { name: "Persisted workflow dependencies" });
    expect(within(table).getByText("root-a → join")).toBeInTheDocument();
    expect(within(table).getAllByText("UNAVAILABLE")).toHaveLength(3);
  });

  it("fetches final graph statuses when the workflow becomes terminal before the next status poll", async () => {
    vi.useFakeTimers();
    vi.mocked(api.getWorkflow).mockResolvedValueOnce({ ...workflow, status: "RUNNING", completed_at: null });
    vi.mocked(api.getWorkflowListItem).mockResolvedValueOnce({ ...listItem, status: "RUNNING", completed_at: null });
    vi.mocked(api.getWorkflowGraph).mockImplementation(() => new Promise((resolve) => {
      setTimeout(() => resolve({
        workflow_id: workflowId,
        nodes: [{ step_id: step.id, name: step.name, ordinal: step.ordinal, depends_on: [] }],
      }), 1_000);
    }));
    vi.mocked(api.listSteps)
      .mockResolvedValueOnce([{ ...step, status: "RUNNING", completed_at: null }])
      .mockResolvedValue([step]);
    const view = renderPage(`/workflows/${workflowId}?tab=graph`);

    try {
      await act(async () => { await vi.advanceTimersByTimeAsync(10); });
      await act(async () => { await vi.advanceTimersByTimeAsync(1_000); });
      const table = screen.getByRole("table", { name: "Persisted workflow dependencies" });
      expect(within(table).getByText("RUNNING")).toBeInTheDocument();
      expect(api.listSteps).toHaveBeenCalledTimes(1);

      await act(async () => { await vi.advanceTimersByTimeAsync(4_000); });
      await act(async () => { await vi.advanceTimersByTimeAsync(10); });
      expect(within(screen.getByRole("banner")).getByText("COMPLETED")).toBeInTheDocument();
      expect(within(table).getByText("COMPLETED")).toBeInTheDocument();
      expect(api.listSteps).toHaveBeenCalledTimes(2);

      await act(async () => { await vi.advanceTimersByTimeAsync(15_000); });
      expect(api.listSteps).toHaveBeenCalledTimes(2);
      expect(api.getWorkflow).toHaveBeenCalledTimes(2);
    } finally {
      view.unmount();
      vi.useRealTimers();
    }
  });
});
