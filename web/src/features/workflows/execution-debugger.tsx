import { useQuery } from "@tanstack/react-query";
import { useState, type CSSProperties, type KeyboardEvent } from "react";

import { EmptyState, ErrorState, LoadingState, UnavailableState } from "@/components/shared-states";
import { StatusLabel } from "@/components/status-label";
import { api } from "@/lib/api";
import { formatTimestamp } from "@/lib/format";
import type { StepAttempt, StepSummary, WorkflowGraphNode, WorkflowTimelineEntry } from "@/lib/types";
import { AttemptInspector } from "./attempt-inspector";
import { ExecutionTimeline } from "./execution-timeline";
import { PersistedDependencyDiagram } from "./persisted-dependency-diagram";
import "./execution-debugger.css";

const PAGE_SIZE = 100;
const MAX_GRAPH_NODES = 256;
const ACTIVE_STATES = new Set(["PENDING", "RUNNING", "NEEDS_ATTENTION"]);

function statusMap(steps: readonly StepSummary[]): Map<string, string> {
  return new Map(steps.map((step) => [step.id, step.status]));
}

function handleWidthKey(
  event: KeyboardEvent<HTMLInputElement>,
  current: number,
  update: (value: number) => void,
) {
  const next = event.key === "ArrowRight" || event.key === "ArrowUp"
    ? current + 1
    : event.key === "ArrowLeft" || event.key === "ArrowDown"
      ? current - 1
      : event.key === "Home"
        ? 20
        : event.key === "End"
          ? 36
          : null;
  if (next === null) return;
  event.preventDefault();
  update(Math.max(20, Math.min(36, next)));
}

type ExecutionDebuggerProps = {
  workflowId: string;
  workflowStatus: string;
  selectedStepId: string | null;
  selectedAttemptId: string | null;
  onSelectStep: (stepId: string) => void;
  onSelectAttempt: (attemptId: string, stepId: string) => void;
};

export function ExecutionDebugger({
  workflowId,
  workflowStatus,
  selectedStepId,
  selectedAttemptId,
  onSelectStep,
  onSelectAttempt,
}: ExecutionDebuggerProps) {
  const [graphWidth, setGraphWidth] = useState(26);
  const [inspectorWidth, setInspectorWidth] = useState(28);
  const [selectedTimelineKey, setSelectedTimelineKey] = useState<string | null>(selectedAttemptId);
  const active = ACTIVE_STATES.has(workflowStatus);

  const graphQuery = useQuery({
    queryKey: ["workflow-graph", workflowId],
    queryFn: ({ signal }) => api.getWorkflowGraph(workflowId, signal),
    retry: false,
  });
  const nodes = graphQuery.data?.nodes.slice(0, MAX_GRAPH_NODES) ?? [];
  const statusesQuery = useQuery({
    queryKey: ["workflow-debugger-step-statuses", workflowId, active],
    queryFn: async ({ signal }) => {
      const steps: StepSummary[] = [];
      for (let offset = 0; offset < MAX_GRAPH_NODES; offset += PAGE_SIZE) {
        const limit = Math.min(PAGE_SIZE, MAX_GRAPH_NODES - offset);
        const page = await api.listSteps(workflowId, { limit, offset }, signal);
        steps.push(...page);
        if (page.length < limit) break;
      }
      return steps;
    },
    enabled: nodes.length > 0,
    refetchInterval: active ? 5_000 : false,
    refetchIntervalInBackground: false,
    retry: false,
  });
  const timelineQuery = useQuery({
    queryKey: ["workflow-debugger-timeline", workflowId],
    queryFn: ({ signal }) => api.getTimeline(workflowId, { limit: PAGE_SIZE, offset: 0 }, signal),
    refetchInterval: active ? 5_000 : false,
    refetchIntervalInBackground: false,
    retry: false,
  });
  const traceQuery = useQuery({
    queryKey: ["workflow-debugger-trace", workflowId],
    queryFn: ({ signal }) => api.getTrace(workflowId, { limit: PAGE_SIZE, offset: 0 }, signal),
    refetchInterval: active ? 5_000 : false,
    refetchIntervalInBackground: false,
    retry: false,
  });

  const selectedNode = nodes.find((node) => node.step_id === selectedStepId) ??
    (selectedStepId ? undefined : nodes[0]);
  const selectedStep = statusesQuery.data?.find((step) => step.id === selectedNode?.step_id);
  const attemptsQuery = useQuery({
    queryKey: ["workflow-debugger-attempts", workflowId, selectedNode?.step_id, active],
    queryFn: ({ signal }) => api.listAttempts(workflowId, selectedNode!.step_id, { limit: PAGE_SIZE }, signal),
    enabled: Boolean(selectedNode),
    refetchInterval: active ? 5_000 : false,
    refetchIntervalInBackground: false,
    retry: false,
  });
  const attempts = attemptsQuery.data ?? [];
  const selectedAttempt = selectedAttemptId
    ? attempts.find((attempt) => attempt.id === selectedAttemptId)
    : attempts.at(-1);
  const selectedSpans = traceQuery.data?.spans.filter((span) => span.attempt_id === selectedAttempt?.id) ?? [];
  const graphStatuses = statusesQuery.isError ? new Map<string, string>() : statusMap(statusesQuery.data ?? []);
  const middleWidth = Math.max(28, 100 - graphWidth - inspectorWidth);
  const gridStyle = {
    "--wf-debugger-columns": `${graphWidth}fr minmax(20rem, ${middleWidth}fr) ${inspectorWidth}fr`,
  } as CSSProperties;

  function chooseTimelineEntry(entry: WorkflowTimelineEntry) {
    setSelectedTimelineKey(entry.event_id ?? entry.attempt_id ?? entry.sort_id);
    if (entry.attempt_id && entry.step_id) {
      onSelectAttempt(entry.attempt_id, entry.step_id);
    } else if (entry.step_id) {
      onSelectStep(entry.step_id);
    }
  }

  function selectGraphNode(node: WorkflowGraphNode) {
    setSelectedTimelineKey(null);
    onSelectStep(node.step_id);
  }

  function selectAttempt(attempt: StepAttempt, node: WorkflowGraphNode) {
    setSelectedTimelineKey(attempt.id);
    onSelectAttempt(attempt.id, node.step_id);
  }

  return (
    <section className="wf-debugger" aria-label="Three-panel workflow trace debugger">
      <header className="wf-debugger__toolbar">
        <div>
          <p className="wf-eyebrow">Persisted workflow evidence</p>
          <p className="wf-debugger__description">The graph is the stored definition; the timeline uses persisted events and attempts. Diagnostic spans keep their own completeness status.</p>
        </div>
        <div className="wf-debugger__resizers" aria-label="Debugger panel widths">
          <label>
            <span>Graph width</span>
            <input aria-label="Graph panel width" type="range" min="20" max="36" step="1" value={graphWidth} onChange={(event) => setGraphWidth(Number(event.target.value))} onKeyDown={(event) => handleWidthKey(event, graphWidth, setGraphWidth)} />
          </label>
          <label>
            <span>Inspector width</span>
            <input aria-label="Inspector panel width" type="range" min="20" max="36" step="1" value={inspectorWidth} onChange={(event) => setInspectorWidth(Number(event.target.value))} onKeyDown={(event) => handleWidthKey(event, inspectorWidth, setInspectorWidth)} />
          </label>
        </div>
      </header>

      <div className="wf-debugger__panels" style={gridStyle}>
        <section className="wf-debugger__panel wf-debugger__panel--graph" aria-label="Workflow DAG panel">
          <header className="wf-debugger__panel-heading"><h2>Workflow DAG</h2><span>{graphQuery.data ? `${nodes.length} steps` : "not loaded"}</span></header>
          {graphQuery.isPending ? <LoadingState title="Loading workflow DAG">Reading persisted workflow dependencies.</LoadingState> : null}
          {graphQuery.isError ? <ErrorState title="Workflow DAG is unavailable" onRetry={() => void graphQuery.refetch()}>Dependencies are not inferred from timeline events or diagnostic spans.</ErrorState> : null}
          {graphQuery.data && nodes.length === 0 ? <EmptyState title="No workflow DAG">The coordinator returned no persisted workflow steps.</EmptyState> : null}
          {graphQuery.data && nodes.length > 0 ? (
            <>
              <label className="wf-debugger__step-filter">
                <span>Find a step</span>
                <select value={selectedNode?.step_id ?? ""} onChange={(event) => {
                  const node = nodes.find((item) => item.step_id === event.target.value);
                  if (node) selectGraphNode(node);
                }}>
                  {nodes.map((node) => <option key={node.step_id} value={node.step_id}>{node.ordinal}. {node.name}</option>)}
                </select>
              </label>
              {nodes.length < graphQuery.data.nodes.length ? <p className="wf-debugger__notice">Only the first {MAX_GRAPH_NODES} persisted nodes are shown; the workflow graph exceeds this view’s bound.</p> : null}
              <PersistedDependencyDiagram nodes={nodes} statuses={graphStatuses} selectedNodeId={selectedNode?.step_id ?? null} onSelectNode={selectGraphNode} />
              {statusesQuery.isError ? <ErrorState title="Step status is unavailable" onRetry={() => void statusesQuery.refetch()}>Persisted edges remain visible; no status is inferred from the workflow or trace.</ErrorState> : null}
              {statusesQuery.isPending ? <p className="wf-debugger__muted" role="status">Loading persisted step statuses…</p> : null}
            </>
          ) : null}
        </section>

        <section className="wf-debugger__panel wf-debugger__panel--timeline" aria-label="Attempt timeline panel">
          <header className="wf-debugger__panel-heading"><h2>Attempt timeline</h2><span>{timelineQuery.data ? `${timelineQuery.data.entries.length} persisted entries` : "not loaded"}</span></header>
          {timelineQuery.data && timelineQuery.data.diagnostic_status !== "complete" ? (
            <p className="wf-debugger__notice">Diagnostic capture is {timelineQuery.data.diagnostic_status}. Workflow and attempt records remain separate evidence.</p>
          ) : null}
          <ExecutionTimeline
            page={timelineQuery.data}
            loading={timelineQuery.isPending}
            error={timelineQuery.isError}
            onRetry={() => void timelineQuery.refetch()}
            selectedEventId={selectedTimelineKey ?? selectedAttemptId}
            onSelect={chooseTimelineEntry}
          />
          {timelineQuery.data?.entries.length === PAGE_SIZE ? <p className="wf-debugger__muted">Showing the first {PAGE_SIZE} persisted timeline entries.</p> : null}
        </section>

        <aside className="wf-debugger__panel wf-debugger__panel--inspector" aria-label="Selected-step inspector panel">
          <header className="wf-debugger__panel-heading"><h2>Selected-step inspector</h2><span>{selectedAttempt ? "attempt selected" : "step evidence"}</span></header>
          {!selectedNode && graphQuery.data ? <UnavailableState title="Selected step is unavailable">The URL step identifier is not present in the persisted workflow graph.</UnavailableState> : null}
          {selectedNode ? (
            <>
              <dl className="wf-debugger__step-facts">
                <div><dt>Step</dt><dd>{selectedNode.name}</dd></div>
                <div><dt>Step ID</dt><dd><code>{selectedNode.step_id}</code></dd></div>
                <div><dt>Status</dt><dd>{statusesQuery.isError ? "Unavailable · status query failed" : selectedStep ? <StatusLabel status={selectedStep.status} /> : "Unavailable · no persisted step record"}</dd></div>
                <div><dt>Handler</dt><dd>{selectedStep?.handler_id ?? "Not recorded"}</dd></div>
                <div><dt>Prerequisites</dt><dd>{selectedNode.depends_on.length === 0 ? "None" : selectedNode.depends_on.join(", ")}</dd></div>
                <div><dt>Updated at</dt><dd>{selectedStep ? formatTimestamp(selectedStep.updated_at) : "Unavailable · no persisted step record"}</dd></div>
              </dl>
              {attemptsQuery.isPending ? <LoadingState title="Loading attempts">Reading persisted attempts for the selected step.</LoadingState> : null}
              {attemptsQuery.isError ? <ErrorState title="Step attempts are unavailable" onRetry={() => void attemptsQuery.refetch()}>Attempt details are not inferred from diagnostic spans.</ErrorState> : null}
              {!attemptsQuery.isPending && !attemptsQuery.isError && attempts.length === 0 ? <EmptyState title="No attempts recorded">This persisted step has not produced an attempt record.</EmptyState> : null}
              {attempts.length > 0 ? (
                <>
                  {attempts.length === PAGE_SIZE ? (
                    <p className="wf-debugger__notice" role="status">The attempt request reached its 100-record bound; the API does not report whether more attempts exist.</p>
                  ) : null}
                  <fieldset className="wf-debugger__attempt-picker">
                    <legend>Persisted attempts</legend>
                    {attempts.map((attempt) => (
                      <button key={attempt.id} className="wf-button wf-button--quiet" type="button" aria-pressed={selectedAttempt?.id === attempt.id} onClick={() => selectAttempt(attempt, selectedNode)}>
                        #{attempt.attempt_number} · {attempt.status.replaceAll("_", " ")}
                      </button>
                    ))}
                  </fieldset>
                  <AttemptInspector
                    attempt={selectedAttempt}
                    spans={selectedSpans}
                    loading={attemptsQuery.isPending}
                    error={attemptsQuery.isError}
                    spansLoading={traceQuery.isPending}
                    spansUnavailable={traceQuery.isError && !traceQuery.data}
                    spansMayBeIncomplete={Boolean(
                      traceQuery.data && traceQuery.data.spans.length >= traceQuery.data.limit,
                    )}
                  />
                </>
              ) : null}
              {traceQuery.isError ? (
                <p className="wf-debugger__notice" role="status">
                  {traceQuery.data
                    ? "Diagnostic spans could not be refreshed; the cached first-page evidence remains visible."
                    : "Diagnostic spans are unavailable. Persisted step and attempt evidence remains above."}
                </p>
              ) : null}
              {traceQuery.data ? <p className="wf-debugger__muted">Diagnostic capture: {traceQuery.data.status}; {traceQuery.data.spans.length} spans on the first page.</p> : null}
              {selectedAttempt && <p className="wf-debugger__muted">Attempt times are coordinator timestamps. Span recorded times are receipt timestamps and do not imply execution start.</p>}
            </>
          ) : null}
          {!graphQuery.data && !graphQuery.isPending && !graphQuery.isError ? <UnavailableState title="Step inspection unavailable">A persisted workflow graph is required to select a step.</UnavailableState> : null}
        </aside>
      </div>
    </section>
  );
}
