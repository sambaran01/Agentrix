import { useMemo, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, useParams, useSearchParams } from "react-router-dom";
import {
  EmptyState,
  ErrorState,
  LoadingState,
  UnavailableState,
} from "@/components/shared-states";
import { StatusLabel } from "@/components/status-label";
import { ApiRequestError, api } from "@/lib/api";
import {
  durationBetween,
  formatCount,
  formatDuration,
  formatTimestamp,
} from "@/lib/format";
import type { StepAttempt, StepSummary, WorkflowGraphNode, WorkflowTimelineEntry } from "@/lib/types";
import { AttemptInspector } from "./attempt-inspector";
import { ExecutionTimeline } from "./execution-timeline";
import { FailureExplanationPanel } from "./failure-explanation-panel";
import "./workflows.css";
import "@/features/authoring/workflow-graph.css";
import { TraceViewer } from "@/features/traces/trace-viewer";

const PAGE_SIZE = 50;
const EVIDENCE_PAGE_SIZE = 100;
const MAX_GRAPH_NODES = 256;
const ACTIVE_STATES = new Set(["PENDING", "RUNNING", "NEEDS_ATTENTION"]);

type DetailTab = "timeline" | "graph" | "steps" | "trace" | "diagnostics" | "explanation";

const TABS: ReadonlyArray<{ id: DetailTab; label: string }> = [
  { id: "timeline", label: "Timeline" },
  { id: "graph", label: "Execution graph" },
  { id: "steps", label: "Steps & attempts" },
  { id: "trace", label: "Distributed trace" },
  { id: "diagnostics", label: "Diagnostics" },
  { id: "explanation", label: "Failure explanation" },
];

type GraphPosition = { node: WorkflowGraphNode; x: number; y: number; level: number };

function layoutPersistedGraph(nodes: WorkflowGraphNode[]): { positions: GraphPosition[]; width: number; height: number } {
  const byId = new Map(nodes.map((node) => [node.step_id, node]));
  const levels = new Map<string, number>();
  const visiting = new Set<string>();
  const levelOf = (stepId: string): number => {
    const known = levels.get(stepId);
    if (known !== undefined) return known;
    if (visiting.has(stepId)) return 0;
    visiting.add(stepId);
    const node = byId.get(stepId);
    const level = node
      ? node.depends_on.reduce((max, dependencyId) =>
          byId.has(dependencyId) ? Math.max(max, levelOf(dependencyId) + 1) : max, 0)
      : 0;
    visiting.delete(stepId);
    levels.set(stepId, level);
    return level;
  };
  for (const node of nodes) levelOf(node.step_id);

  const columns = new Map<number, WorkflowGraphNode[]>();
  for (const node of nodes) {
    const level = levels.get(node.step_id) ?? 0;
    const column = columns.get(level) ?? [];
    column.push(node);
    columns.set(level, column);
  }
  for (const column of columns.values()) column.sort((left, right) => left.ordinal - right.ordinal);

  const positions = [...columns.entries()].flatMap(([level, column]) =>
    column.map((node, index) => ({ node, level, x: 24 + level * 260, y: 24 + index * 104 })),
  );
  const width = Math.max(640, 48 + ((Math.max(0, ...columns.keys()) + 1) * 260));
  const height = Math.max(180, 48 + Math.max(0, ...[...columns.values()].map((column) => column.length)) * 104);
  return { positions, width, height };
}

function PersistedDependencyDiagram({
  nodes,
  statuses,
  selectedNodeId,
  onSelectNode,
}: {
  nodes: WorkflowGraphNode[];
  statuses: ReadonlyMap<string, string>;
  selectedNodeId: string | null;
  onSelectNode: (node: WorkflowGraphNode) => void;
}) {
  const viewportRef = useRef<HTMLDivElement>(null);
  const layout = useMemo(() => layoutPersistedGraph(nodes), [nodes]);
  const [zoom, setZoom] = useState(1);
  const positions = new Map(layout.positions.map((position) => [position.node.step_id, position]));

  function fitToView() {
    const viewport = viewportRef.current;
    if (!viewport) return;
    const widthScale = (viewport.clientWidth - 24) / layout.width;
    const heightScale = (viewport.clientHeight - 24) / layout.height;
    setZoom(Math.max(0.01, Math.min(1, widthScale, heightScale)));
    viewport.scrollLeft = 0;
    viewport.scrollTop = 0;
  }

  return (
    <div className="authoring-graph wf-execution-graph">
      <div className="wf-execution-graph__toolbar" aria-label="Dependency graph controls">
        <button type="button" className="wf-button wf-button--quiet" aria-label="Zoom out dependency graph" onClick={() => setZoom((value) => Math.max(0.01, Math.round((value - 0.15) * 100) / 100))} disabled={zoom <= 0.01}>−</button>
        <span aria-live="polite">{Math.round(zoom * 100)}%</span>
        <button type="button" className="wf-button wf-button--quiet" aria-label="Zoom in dependency graph" onClick={() => setZoom((value) => Math.min(2, Math.round((value + 0.15) * 100) / 100))} disabled={zoom >= 2}>+</button>
        <button type="button" className="wf-button wf-button--quiet" onClick={fitToView}>Fit to view</button>
        <span className="wf-muted">Scroll to pan · nodes and edges come from the persisted workflow definition.</span>
      </div>
      <div ref={viewportRef} className="authoring-graph__viewport wf-execution-graph__viewport" tabIndex={0} role="region" aria-label="Scrollable dependency diagram">
        <svg role="group" aria-label="Persisted dependency diagram" viewBox={`0 0 ${layout.width} ${layout.height}`} width={Math.round(layout.width * zoom)} height={Math.round(layout.height * zoom)}>
          <defs><marker id="persisted-arrow" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto"><path d="M0,0 L8,4 L0,8 Z" /></marker></defs>
          {layout.positions.flatMap(({ node, x, y }) => node.depends_on.map((id) => {
            const from = positions.get(id);
            if (!from) return null;
            const targetY = y + 35;
            const sourceY = from.y + 35;
            return (
              <path className="authoring-graph__edge" key={`${id}:${node.step_id}`} d={`M ${from.x + 208} ${sourceY} C ${from.x + 238} ${sourceY}, ${x - 30} ${targetY}, ${x} ${targetY}`} markerEnd="url(#persisted-arrow)">
                <title>{id} → {node.step_id}</title>
              </path>
            );
          }))}
          {layout.positions.map(({ node, x, y }) => {
            const status = statuses.get(node.step_id) ?? "UNAVAILABLE";
            return (
            <g key={node.step_id} className={`wf-execution-graph__node${selectedNodeId === node.step_id ? " is-selected" : ""}`} transform={`translate(${x} ${y})`} role="button" tabIndex={0} aria-pressed={selectedNodeId === node.step_id} aria-label={`${node.name}, ${status}, ${node.depends_on.length} prerequisites`} onClick={() => onSelectNode(node)} onKeyDown={(event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); onSelectNode(node); } }}>
              <rect width="208" height="70" rx="8" />
              <text x="12" y="24">{node.ordinal}. {node.name.slice(0, 32)}</text>
              <text className="authoring-graph__handler" x="12" y="45">{status.replaceAll("_", " ")}</text>
              <text className="authoring-graph__handler" x="12" y="62">{node.depends_on.length} prerequisite{node.depends_on.length === 1 ? "" : "s"}</text>
            </g>
          );})}
        </svg>
      </div>
    </div>
  );
}

function ExecutionGraphPanel({
  workflowId,
  active,
  selectedNodeId,
  selectedAttemptId,
  onSelectNode,
  onSelectAttempt,
  onOpenTrace,
}: {
  workflowId: string;
  active: boolean;
  selectedNodeId: string | null;
  selectedAttemptId: string | null;
  onSelectNode: (node: WorkflowGraphNode) => void;
  onSelectAttempt: (attempt: StepAttempt, node: WorkflowGraphNode) => void;
  onOpenTrace: () => void;
}) {
  const graphQuery = useQuery({
    queryKey: ["workflow-graph", workflowId],
    queryFn: ({ signal }) => api.getWorkflowGraph(workflowId, signal),
    retry: false,
  });
  const statusesQuery = useQuery({
    // A terminal transition must fetch final statuses before polling stops.
    queryKey: ["workflow-graph-step-statuses", workflowId, active],
    queryFn: async ({ signal }) => {
      const steps: StepSummary[] = [];
      for (let offset = 0; offset < MAX_GRAPH_NODES; offset += EVIDENCE_PAGE_SIZE) {
        const limit = Math.min(EVIDENCE_PAGE_SIZE, MAX_GRAPH_NODES - offset);
        const page = await api.listSteps(workflowId, { limit, offset }, signal);
        steps.push(...page);
        if (page.length < limit) break;
      }
      return steps;
    },
    enabled: Boolean(graphQuery.data?.nodes.length),
    refetchInterval: active ? 5_000 : false,
    retry: false,
  });
  const stepsById = new Map(statusesQuery.isError ? [] : statusesQuery.data?.map((step) => [step.id, step]));
  const statuses = new Map([...stepsById].map(([id, step]) => [id, step.status]));
  const nodes = [...(graphQuery.data?.nodes ?? [])].sort((a, b) => a.ordinal - b.ordinal);
  const selectedNode = nodes.find((node) => node.step_id === selectedNodeId);
  const attemptsQuery = useQuery({
    queryKey: ["workflow-graph-step-attempts", workflowId, selectedNode?.step_id],
    queryFn: ({ signal }) => api.listAttempts(workflowId, selectedNode!.step_id, { limit: 100 }, signal),
    enabled: Boolean(selectedNode),
    retry: false,
  });
  const traceQuery = useQuery({
    queryKey: ["workflow-graph-step-trace", workflowId, selectedNode?.step_id],
    queryFn: ({ signal }) => api.getTrace(workflowId, { limit: EVIDENCE_PAGE_SIZE, offset: 0 }, signal),
    enabled: Boolean(selectedNode),
    retry: false,
  });
  const attempts = attemptsQuery.data ?? [];
  const selectedAttempt = selectedAttemptId
    ? attempts.find((attempt) => attempt.id === selectedAttemptId)
    : attempts.at(-1);
  const selectedStep = selectedNode ? stepsById.get(selectedNode.step_id) : undefined;
  const selectedSpans = traceQuery.data?.spans.filter((span) => span.attempt_id === selectedAttempt?.id) ?? [];

  return (
    <section className="wf-detail__panel" aria-label="Execution graph">
      <div className="wf-section-heading">
        <h2>Execution graph</h2>
        <p>Persisted prerequisite edges and current step statuses. Dependencies determine readiness; only one step runs at a time.</p>
      </div>
      {graphQuery.isPending ? (
        <LoadingState title="Loading execution graph">Reading the persisted workflow definition.</LoadingState>
      ) : graphQuery.isError ? (
        <ErrorState title="Execution graph is unavailable" onRetry={() => void graphQuery.refetch()}>
          The coordinator could not return graph evidence. Dependencies cannot be inferred from timeline or trace records.
        </ErrorState>
      ) : nodes.length === 0 ? (
        <EmptyState title="No execution graph">The coordinator returned no persisted graph nodes for this workflow.</EmptyState>
      ) : (
        <>
          <PersistedDependencyDiagram nodes={nodes} statuses={statuses} selectedNodeId={selectedNodeId} onSelectNode={onSelectNode} />
          {statusesQuery.isPending ? (
            <LoadingState title="Loading graph step statuses">Reading bounded pages of persisted step records.</LoadingState>
          ) : statusesQuery.isError ? (
            <ErrorState title="Graph step statuses are unavailable" onRetry={() => void statusesQuery.refetch()}>
              Persisted dependencies remain visible. No status is inferred from workflow, timeline, or trace evidence.
            </ErrorState>
          ) : null}
          <div className="wf-table-scroll">
            <table className="wf-step-table" aria-label="Persisted workflow dependencies">
              <thead><tr><th>Ordinal</th><th>Step</th><th>Prerequisite edges</th><th>Step status</th></tr></thead>
              <tbody>
                {nodes.map((node) => (
                  <tr key={node.step_id}>
                    <td>{node.ordinal}</td>
                    <td><button className="wf-link-button" type="button" aria-pressed={selectedNodeId === node.step_id} onClick={() => onSelectNode(node)}>{node.name}</button><div><code>{node.step_id}</code></div></td>
                    <td>
                      {node.depends_on.length === 0 ? "Root · no prerequisites" : node.depends_on.map((id) => (
                        <div key={id}><code>{id} → {node.step_id}</code></div>
                      ))}
                    </td>
                    <td>{statusesQuery.isPending ? "Loading…" : <StatusLabel status={statuses.get(node.step_id) ?? "UNAVAILABLE"} />}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="wf-muted">Statuses match persisted step IDs. A missing step record remains unavailable. Timeline and distributed trace are separate evidence views.</p>
          {selectedNode && (
            <section className="wf-panel wf-execution-graph__selection" aria-label="Selected graph step evidence">
              <header className="wf-panel__heading"><h3>{selectedNode.name}</h3><StatusLabel status={selectedStep?.status ?? "UNAVAILABLE"} /></header>
              <div className="wf-panel__body">
                <p className="wf-muted"><code>{selectedNode.step_id}</code> · {selectedNode.depends_on.length} persisted prerequisite{selectedNode.depends_on.length === 1 ? "" : "s"}</p>
                {attemptsQuery.isPending ? (
                  <LoadingState title="Loading step attempts">Reading up to 100 persisted attempts for this step.</LoadingState>
                ) : attemptsQuery.isError ? (
                  <ErrorState title="Step attempts are unavailable" onRetry={() => void attemptsQuery.refetch()}>The coordinator could not return attempt evidence for the selected graph node.</ErrorState>
                ) : attempts.length === 0 ? (
                  <EmptyState title="No attempts recorded">This step has no persisted attempts.</EmptyState>
                ) : (
                  <div className="wf-split">
                    <div className="wf-table-scroll wf-table-scroll--compact">
                      <table className="wf-attempt-table" aria-label="Selected graph step attempts">
                        <thead><tr><th>Attempt</th><th>Status</th><th>Worker</th><th>Duration</th><th>Error code</th></tr></thead>
                        <tbody>{attempts.map((attempt) => (
                          <tr key={attempt.id}>
                            <td><button className={`wf-attempt-row${selectedAttempt?.id === attempt.id ? " is-selected" : ""}`} type="button" aria-pressed={selectedAttempt?.id === attempt.id} onClick={() => onSelectAttempt(attempt, selectedNode)}>#{attempt.attempt_number}</button></td>
                            <td>{attempt.status.replaceAll("_", " ")}</td>
                            <td>{attempt.worker_id || "Unavailable"}</td>
                            <td>{durationBetween(attempt.started_at, attempt.completed_at) === null ? "Unavailable" : formatDuration(durationBetween(attempt.started_at, attempt.completed_at)!)}</td>
                            <td>{attempt.error_code ?? "—"}</td>
                          </tr>
                        ))}</tbody>
                      </table>
                    </div>
                    {traceQuery.isPending ? (
                      <div className="wf-inline-state" role="status">Loading correlated persisted trace spans…</div>
                    ) : traceQuery.isError ? (
                      <ErrorState title="Correlated trace evidence is unavailable" onRetry={() => void traceQuery.refetch()}>
                        Attempt status, worker, duration, and failure code are available above. No trace details are inferred.
                      </ErrorState>
                    ) : (
                      <AttemptInspector attempt={selectedAttempt} spans={selectedSpans} onOpenTrace={onOpenTrace} />
                    )}
                  </div>
                )}
              </div>
            </section>
          )}
        </>
      )}
    </section>
  );
}

function TimelineEventInspector({ entry }: { entry: WorkflowTimelineEntry }) {
  const time = entry.occurred_at ?? entry.recorded_at;
  const label = entry.occurred_at === null ? "Recorded at" : "Occurred at";
  return (
    <section className="wf-panel" aria-label="Selected timeline evidence">
      <header className="wf-panel__heading">
        <h3>{entry.event_type.replaceAll(".", " · ")}</h3>
        <span>{entry.source.replaceAll("_", " ")}</span>
      </header>
      <div className="wf-panel__body">
        <dl className="wf-detail-list">
          <div className="wf-detail-list__row"><dt>Evidence ID</dt><dd><code>{entry.event_id ?? entry.sort_id}</code></dd></div>
          <div className="wf-detail-list__row"><dt>{label}</dt><dd>{formatTimestamp(time)}</dd></div>
          <div className="wf-detail-list__row"><dt>Status</dt><dd>{entry.status ?? "Not recorded"}</dd></div>
          <div className="wf-detail-list__row"><dt>Step</dt><dd>{entry.step_id ?? "Not associated with a step"}</dd></div>
          <div className="wf-detail-list__row"><dt>Worker</dt><dd>{entry.worker_id ?? "Not recorded"}</dd></div>
          <div className="wf-detail-list__row"><dt>Attempt</dt><dd>{entry.attempt_id ?? "Not recorded"}</dd></div>
          <div className="wf-detail-list__row"><dt>Error category</dt><dd>{entry.error_category ?? "None recorded"}</dd></div>
          <div className="wf-detail-list__row"><dt>Fault injected</dt><dd>{entry.fault_injected === null ? "Not recorded" : entry.fault_injected ? "Yes" : "No"}</dd></div>
          <div className="wf-detail-list__row"><dt>Results / top-k</dt><dd>{formatCount(entry.result_count)} / {formatCount(entry.top_k)}</dd></div>
          <div className="wf-detail-list__row"><dt>Duration</dt><dd>{entry.duration_ms === null ? "Unavailable" : formatDuration(entry.duration_ms)}</dd></div>
        </dl>
        <p className="wf-muted">Diagnostic timestamps are database receipt times when no occurrence timestamp is present.</p>
      </div>
    </section>
  );
}

function WorkflowDetailContent({ workflowId }: { workflowId: string }) {
  const [searchParams, setSearchParams] = useSearchParams();
  const requestedTab = searchParams.get("tab");
  const tab: DetailTab = TABS.some((item) => item.id === requestedTab)
    ? (requestedTab as DetailTab)
    : "timeline";
  const [stepsOffset, setStepsOffset] = useState(0);
  const [timelineOffset, setTimelineOffset] = useState(0);
  const [traceOffset, setTraceOffset] = useState(0);
  const [selectedStepId, setSelectedStepId] = useState<string | null>(() => searchParams.get("step"));
  const [selectedAttemptId, setSelectedAttemptId] = useState<string | null>(() => searchParams.get("attempt"));
  const [focusedAttempt, setFocusedAttempt] = useState<{ attemptId: string; stepId: string } | null>(() => {
    const stepId = searchParams.get("step");
    const attemptId = searchParams.get("attempt");
    return stepId && attemptId ? { attemptId, stepId } : null;
  });
  const [selectedTimelineKey, setSelectedTimelineKey] = useState<string | null>(null);

  function selectTab(nextTab: DetailTab) {
    const nextParams = new URLSearchParams(searchParams);
    if (nextTab === "timeline") nextParams.delete("tab");
    else nextParams.set("tab", nextTab);
    setSearchParams(nextParams, { replace: true });
  }

  function updateEvidenceQuery(stepId: string | null, attemptId: string | null, nextTab?: DetailTab) {
    const nextParams = new URLSearchParams(searchParams);
    if (stepId) nextParams.set("step", stepId);
    else nextParams.delete("step");
    if (attemptId) nextParams.set("attempt", attemptId);
    else nextParams.delete("attempt");
    if (nextTab && nextTab !== "timeline") nextParams.set("tab", nextTab);
    else if (nextTab === "timeline") nextParams.delete("tab");
    setSearchParams(nextParams, { replace: true });
  }

  const workflowQuery = useQuery({
    queryKey: ["workflow", workflowId],
    queryFn: ({ signal }) => api.getWorkflow(workflowId, signal),
    enabled: workflowId.length > 0,
    refetchInterval: (query) =>
      query.state.data && ACTIVE_STATES.has(query.state.data.status) ? 5_000 : false,
    retry: false,
  });
  const listItemQuery = useQuery({
    queryKey: ["workflow-list-item", workflowId],
    queryFn: ({ signal }) => api.getWorkflowListItem(workflowId, signal),
    enabled: workflowId.length > 0,
    refetchInterval: (query) =>
      query.state.data && ACTIVE_STATES.has(query.state.data.status) ? 5_000 : false,
    retry: false,
  });
  const stepsQuery = useQuery({
    queryKey: ["workflow-steps", workflowId, stepsOffset],
    queryFn: ({ signal }) => api.listSteps(workflowId, { limit: PAGE_SIZE, offset: stepsOffset }, signal),
    enabled: tab === "steps",
  });
  const steps = stepsQuery.data ?? [];
  const selectedStep = steps.find((step) => step.id === selectedStepId) ?? (selectedStepId ? undefined : steps[0]);
  const attemptStepId = focusedAttempt?.stepId ?? ((tab === "steps" || tab === "graph") ? selectedStepId ?? selectedStep?.id : undefined);
  const attemptId = focusedAttempt?.attemptId ?? selectedAttemptId;
  const attemptsQuery = useQuery({
    queryKey: ["workflow-attempts", workflowId, attemptStepId],
    queryFn: ({ signal }) =>
      api.listAttempts(workflowId, attemptStepId ?? "", { limit: 100 }, signal),
    enabled: Boolean(attemptStepId && tab !== "graph" && (tab === "steps" || focusedAttempt)),
  });
  const attempts = attemptsQuery.data ?? [];
  const selectedAttempt = attemptId
    ? attempts.find((attempt) => attempt.id === attemptId)
    : attempts.at(-1);
  const timelineQuery = useQuery({
    queryKey: ["workflow-timeline", workflowId, timelineOffset],
    queryFn: ({ signal }) =>
      api.getTimeline(workflowId, { limit: EVIDENCE_PAGE_SIZE, offset: timelineOffset }, signal),
    enabled: tab === "timeline" || tab === "diagnostics" || tab === "explanation",
  });
  const traceQuery = useQuery({
    queryKey: ["workflow-trace", workflowId, traceOffset],
    queryFn: ({ signal }) =>
      api.getTrace(workflowId, { limit: EVIDENCE_PAGE_SIZE, offset: traceOffset }, signal),
    enabled: tab === "trace" || tab === "diagnostics" || tab === "explanation" || (Boolean(focusedAttempt) && tab !== "graph"),
  });
  const metricsQuery = useQuery({
    queryKey: ["workflow-metrics", workflowId],
    queryFn: ({ signal }) => api.getMetrics(workflowId, signal),
    enabled: tab === "diagnostics",
  });
  const explanationQuery = useQuery({
    queryKey: ["workflow-explanation", workflowId],
    queryFn: ({ signal }) => api.explain(workflowId, signal),
    enabled: tab === "explanation",
  });

  if (workflowQuery.isPending) {
    return <main><LoadingState title="Loading workflow">Reading coordinator state and attempt metadata.</LoadingState></main>;
  }
  if (workflowQuery.isError || !workflowQuery.data) {
    const notFound = workflowQuery.error instanceof ApiRequestError &&
      (workflowQuery.error.status === 400 || workflowQuery.error.status === 404);
    return (
      <main>
        {notFound ? (
          <EmptyState title="Workflow not found">The coordinator has no workflow matching this ID.</EmptyState>
        ) : (
          <ErrorState title="Workflow data is unavailable" onRetry={() => void workflowQuery.refetch()}>
            Confirm the local coordinator is reachable and try again.
          </ErrorState>
        )}
        <Link className="wf-back-link" to="/workflows">Back to workflows</Link>
      </main>
    );
  }

  const workflow = workflowQuery.data;
  const listItem = listItemQuery.data;
  const timeline = timelineQuery.data;
  const trace = traceQuery.data;
  const startedAt = listItemQuery.isError ? null : listItem?.started_at ?? null;
  const duration = durationBetween(startedAt, workflow.completed_at);
  const selectedTimelineEntry = timeline?.entries.find(
    (entry) => (entry.event_id ?? entry.attempt_id ?? entry.sort_id) === selectedTimelineKey,
  );

  function chooseTimelineEntry(entry: WorkflowTimelineEntry) {
    setSelectedTimelineKey(entry.event_id ?? entry.attempt_id ?? entry.sort_id);
    setFocusedAttempt(
      entry.attempt_id && entry.step_id
        ? { attemptId: entry.attempt_id, stepId: entry.step_id }
        : null,
    );
    setSelectedStepId(entry.step_id);
    setSelectedAttemptId(entry.attempt_id);
    updateEvidenceQuery(entry.step_id, entry.attempt_id, "timeline");
  }

  function openAttempt(attemptIdValue: string, stepIdValue: string) {
    setFocusedAttempt({ attemptId: attemptIdValue, stepId: stepIdValue });
    setSelectedStepId(stepIdValue);
    setSelectedAttemptId(attemptIdValue);
    updateEvidenceQuery(stepIdValue, attemptIdValue, "trace");
  }

  function selectGraphNode(node: WorkflowGraphNode) {
    setSelectedStepId(node.step_id);
    setSelectedAttemptId(null);
    setFocusedAttempt(null);
    updateEvidenceQuery(node.step_id, null, "graph");
  }

  function selectGraphAttempt(attempt: StepAttempt, node: WorkflowGraphNode) {
    setSelectedStepId(node.step_id);
    setSelectedAttemptId(attempt.id);
    setFocusedAttempt({ attemptId: attempt.id, stepId: node.step_id });
    updateEvidenceQuery(node.step_id, attempt.id, "graph");
  }

  return (
    <main className="wf-detail">
      <header className="wf-detail__heading">
        <div className="wf-detail__title">
          <p className="wf-eyebrow"><Link to="/workflows">Workflows</Link> / Execution record</p>
          <h1>{workflow.name}</h1>
          <code className="wf-detail__id">{workflow.id}</code>
          <div className="wf-detail__state"><StatusLabel status={workflow.status} /></div>
        </div>
        <div className="wf-detail__actions">
          <Link className="wf-button wf-button--quiet" to="/workflows">Back to workflows</Link>
        </div>
      </header>

      <section className="wf-summary" aria-label="Workflow summary">
        <SummaryValue label="Created" value={formatTimestamp(workflow.created_at)} />
        <SummaryValue label="Started" value={startedAt ? formatTimestamp(startedAt) : "Unavailable · no workflow.started evidence loaded"} />
        <SummaryValue label="Completed" value={formatTimestamp(workflow.completed_at)} />
        <SummaryValue
          label="Duration"
          value={duration === null ? "Unavailable · start or completion evidence is missing" : formatDuration(duration)}
        />
        <SummaryValue label="Steps" value={listItemQuery.isError ? "Unavailable" : formatCount(listItem?.step_count)} />
        <SummaryValue label="Attempts" value={listItemQuery.isError ? "Unavailable" : formatCount(listItem?.attempt_count)} />
        <SummaryValue label="Retries" value={listItemQuery.isError ? "Unavailable" : formatCount(listItem?.retry_count)} />
        <SummaryValue label="Last updated" value={formatTimestamp(workflow.updated_at)} />
      </section>

      <nav className="wf-detail__tabs" aria-label="Workflow inspection sections">
        {TABS.map((item) => (
          <button
            className="wf-detail__tab"
            key={item.id}
            type="button"
            aria-pressed={tab === item.id}
            onClick={() => selectTab(item.id)}
          >
            {item.label}
          </button>
        ))}
      </nav>

      {tab === "graph" && (
        <ExecutionGraphPanel
          workflowId={workflowId}
          active={ACTIVE_STATES.has(workflow.status)}
          selectedNodeId={selectedStepId}
          selectedAttemptId={selectedAttemptId}
          onSelectNode={selectGraphNode}
          onSelectAttempt={selectGraphAttempt}
          onOpenTrace={() => selectTab("trace")}
        />
      )}

      {tab === "timeline" && (
        <section className="wf-detail__panel">
          <div className="wf-section-heading">
            <h2>Execution timeline</h2>
            <p>Persisted event order with separate execution and receipt time evidence.</p>
          </div>
          {timelineOffset > 0 && (
            <div className="wf-pagination-inline">
              <span>Showing entries from offset {timelineOffset}</span>
              <button className="wf-button wf-button--quiet" type="button" onClick={() => setTimelineOffset((offset) => Math.max(0, offset - EVIDENCE_PAGE_SIZE))}>Previous page</button>
            </div>
          )}
          <ExecutionTimeline
            page={timeline}
            loading={timelineQuery.isPending}
            error={timelineQuery.isError}
            loadingMore={timelineQuery.isFetching}
            hasMore={(timeline?.entries.length ?? 0) === EVIDENCE_PAGE_SIZE}
            selectedEventId={selectedTimelineKey}
            onRetry={() => void timelineQuery.refetch()}
            onLoadMore={() => setTimelineOffset((offset) => offset + EVIDENCE_PAGE_SIZE)}
            onSelect={chooseTimelineEntry}
          />
          <div className="wf-split">
            {focusedAttempt ? (
              <AttemptInspector
                attempt={selectedAttempt}
                spans={trace?.spans ?? []}
                loading={attemptsQuery.isPending || (focusedAttempt !== null && traceQuery.isPending)}
                error={attemptsQuery.isError}
                onRetry={() => void attemptsQuery.refetch()}
                onOpenTrace={() => selectTab("trace")}
              />
            ) : selectedTimelineEntry ? (
              <TimelineEventInspector entry={selectedTimelineEntry} />
            ) : (
              <EmptyState title="Select timeline evidence">
                Choose a persisted event, attempt, or diagnostic marker to inspect its evidence.
              </EmptyState>
            )}
            <section className="wf-panel">
              <header className="wf-panel__heading"><h3>Trace correlation</h3><span>{trace?.status ?? "not loaded"}</span></header>
              <div className="wf-panel__body">
                <p className="wf-muted">
                  Timeline entries preserve workflow event and attempt records. Diagnostic spans are separate evidence and may be incomplete.
                </p>
                <button className="wf-button wf-button--quiet" type="button" onClick={() => selectTab("trace")}>Open distributed trace</button>
              </div>
            </section>
          </div>
        </section>
      )}

      {tab === "steps" && (
        <section className="wf-detail__panel">
          <div className="wf-section-heading">
            <h2>Steps and attempts</h2>
            <p>Attempts belong to a step; retries do not create a new workflow.</p>
          </div>
          {stepsQuery.isPending ? (
            <LoadingState title="Loading steps">The coordinator returns at most {PAGE_SIZE} step rows per page.</LoadingState>
          ) : stepsQuery.isError ? (
            <ErrorState title="Step history is unavailable" onRetry={() => void stepsQuery.refetch()}>
              The coordinator could not return persisted step history.
            </ErrorState>
          ) : steps.length === 0 ? (
            <EmptyState title="No step rows on this page">The coordinator returned no step records for this page.</EmptyState>
          ) : (
            <div className="wf-split">
              <section className="wf-panel" aria-label="Workflow steps">
                <header className="wf-panel__heading"><h3>Steps</h3><span>{stepsOffset + 1}–{stepsOffset + steps.length}{listItem ? ` of ${listItem.step_count}` : ""}</span></header>
                <div className="wf-table-scroll">
                  <table className="wf-step-table">
                    <thead><tr><th>Ordinal</th><th>Step</th><th>Handler</th><th>Status</th><th>Next eligibility</th></tr></thead>
                    <tbody>
                      {steps.map((step) => (
                        <tr key={step.id}>
                          <td>{step.ordinal}</td>
                          <td>
                            <button
                              className={`wf-step-row${selectedStep?.id === step.id ? " is-selected" : ""}`}
                              type="button"
                              aria-pressed={selectedStep?.id === step.id}
                              onClick={() => {
                                setSelectedStepId(step.id);
                                setSelectedAttemptId(null);
                                setFocusedAttempt(null);
                                updateEvidenceQuery(step.id, null, "steps");
                              }}
                            >
                              {step.name}
                            </button>
                            <div><code>{step.id}</code></div>
                          </td>
                          <td>{step.handler_id ?? "Not recorded"}</td>
                          <td><StatusLabel status={step.status} /></td>
                          <td>{formatTimestamp(step.next_eligible_at)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                <div className="wf-pagination-inline">
                  <button className="wf-button wf-button--quiet" type="button" onClick={() => setStepsOffset((offset) => Math.max(0, offset - PAGE_SIZE))} disabled={stepsOffset === 0 || stepsQuery.isFetching}>Previous</button>
                  <span>Offset {stepsOffset}</span>
                  <button className="wf-button wf-button--quiet" type="button" onClick={() => setStepsOffset((offset) => offset + PAGE_SIZE)} disabled={steps.length < PAGE_SIZE || stepsQuery.isFetching}>Next</button>
                </div>
              </section>
              <section className="wf-panel" aria-label="Selected step attempt history">
                <header className="wf-panel__heading"><h3>{selectedStep?.name ?? "Attempts"}</h3><span>{attempts.length} attempts</span></header>
                {attemptsQuery.isPending ? (
                  <div className="wf-panel__body" role="status">Loading bounded attempt history…</div>
                ) : attemptsQuery.isError ? (
                  <div className="wf-panel__body"><ErrorState title="Attempts are unavailable" onRetry={() => void attemptsQuery.refetch()} /></div>
                ) : attempts.length === 0 ? (
                  <div className="wf-panel__body"><EmptyState title="No attempts recorded">This step has not produced a persisted attempt.</EmptyState></div>
                ) : (
                  <>
                    <div className="wf-table-scroll wf-table-scroll--compact">
                      <table className="wf-attempt-table">
                        <thead><tr><th>Attempt</th><th>Status</th><th>Worker</th><th>Fencing</th><th>Retry</th></tr></thead>
                        <tbody>
                          {attempts.map((attempt) => (
                            <tr key={attempt.id}>
                              <td>
                                <button
                                  className={`wf-attempt-row${selectedAttempt?.id === attempt.id ? " is-selected" : ""}`}
                                  type="button"
                                  aria-pressed={selectedAttempt?.id === attempt.id}
                                  onClick={() => {
                                    setSelectedAttemptId(attempt.id);
                                    setFocusedAttempt({ attemptId: attempt.id, stepId: attempt.step_id });
                                    setSelectedStepId(attempt.step_id);
                                    updateEvidenceQuery(attempt.step_id, attempt.id, "steps");
                                  }}
                                >#{attempt.attempt_number}</button>
                              </td>
                              <td>{attempt.status.replaceAll("_", " ")}</td>
                              <td><Link to={`/workers/${encodeURIComponent(attempt.worker_id)}`}>{attempt.worker_id}</Link></td>
                              <td>{attempt.fencing_token}</td>
                              <td>{attempt.retry_decision ?? "—"}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                    <div className="wf-panel__body">
                      <AttemptInspector
                        attempt={selectedAttempt}
                        spans={trace?.spans ?? []}
                        loading={attemptsQuery.isPending || traceQuery.isPending}
                        error={attemptsQuery.isError}
                        onRetry={() => void attemptsQuery.refetch()}
                onOpenTrace={() => selectTab("trace")}
                      />
                    </div>
                  </>
                )}
              </section>
            </div>
          )}
        </section>
      )}

      {tab === "trace" && (
        <section className="wf-detail__panel">
          <div className="wf-section-heading">
            <h2>Distributed trace</h2>
            <p>Diagnostic span hierarchy, correlated to persisted attempts where available.</p>
          </div>
          {traceOffset > 0 && (
            <div className="wf-pagination-inline">
              <span>Showing span page from offset {traceOffset}</span>
              <button className="wf-button wf-button--quiet" type="button" onClick={() => setTraceOffset((offset) => Math.max(0, offset - EVIDENCE_PAGE_SIZE))}>Previous page</button>
            </div>
          )}
          <TraceViewer
            page={trace}
            loading={traceQuery.isPending}
            error={traceQuery.isError}
            hasMore={(trace?.spans.length ?? 0) === EVIDENCE_PAGE_SIZE}
            loadingMore={traceQuery.isFetching}
            onRetry={() => void traceQuery.refetch()}
            onLoadMore={() => setTraceOffset((offset) => offset + EVIDENCE_PAGE_SIZE)}
            onSelectAttempt={openAttempt}
          />
          {focusedAttempt && (
            <AttemptInspector
              attempt={selectedAttempt}
              spans={trace?.spans ?? []}
              loading={attemptsQuery.isPending}
              error={attemptsQuery.isError}
              onRetry={() => void attemptsQuery.refetch()}
            />
          )}
        </section>
      )}

      {tab === "diagnostics" && (
        <section className="wf-detail__panel">
          <div className="wf-section-heading">
            <h2>Diagnostics and operational metrics</h2>
            <p>Per-workflow counters and bounded persisted diagnostic spans only.</p>
          </div>
          {metricsQuery.isPending ? (
            <LoadingState title="Loading workflow metrics">Reading one-workflow aggregates.</LoadingState>
          ) : metricsQuery.isError ? (
            <ErrorState title="Workflow metrics are unavailable" onRetry={() => void metricsQuery.refetch()}>
              The coordinator could not return per-workflow aggregates.
            </ErrorState>
          ) : metricsQuery.data ? (
            <WorkflowDiagnostics
              metrics={metricsQuery.data.metrics}
              trace={trace}
              traceLoading={traceQuery.isPending}
              traceError={traceQuery.isError}
              onRetryTrace={() => void traceQuery.refetch()}
              onSelectAttempt={openAttempt}
            />
          ) : null}
        </section>
      )}

      {tab === "explanation" && (
        <section className="wf-detail__panel">
          <div className="wf-section-heading">
            <h2>Failure explanation</h2>
            <p>The coordinator classifies only persisted evidence and identifies gaps.</p>
          </div>
          <FailureExplanationPanel
            workflowId={workflowId}
            explanation={explanationQuery.data}
            timeline={timeline}
            trace={trace}
            loading={explanationQuery.isPending}
            error={explanationQuery.isError}
            onRetry={() => void explanationQuery.refetch()}
          />
        </section>
      )}
    </main>
  );
}

function SummaryValue({ label, value }: { label: string; value: string }) {
  return (
    <dl className="wf-summary__item">
      <dt>{label}</dt>
      <dd>{value}</dd>
    </dl>
  );
}

function WorkflowDiagnostics({
  metrics,
  trace,
  traceLoading,
  traceError,
  onRetryTrace,
  onSelectAttempt,
}: {
  metrics: Awaited<ReturnType<typeof api.getMetrics>>["metrics"];
  trace?: Awaited<ReturnType<typeof api.getTrace>>;
  traceLoading: boolean;
  traceError: boolean;
  onRetryTrace: () => void;
  onSelectAttempt: (attemptId: string, stepId: string) => void;
}) {
  const ragSpans = trace?.spans.filter((span) => span.operation === "retrieval" || span.operation === "evaluation") ?? [];
  const citationFailures = ragSpans.filter(
    (span) => span.operation === "evaluation" &&
      span.status === "error" &&
      (span.error_category === "citation_validation" || span.error_category === "citation_validation_failed"),
  );

  return (
    <div className="wf-diagnostics">
      <section className="wf-panel" aria-label="Persisted workflow metrics">
        <header className="wf-panel__heading"><h3>Execution and operation metrics</h3><span>One workflow · not a global rate</span></header>
        <div className="wf-panel__body">
          <div className="wf-availability-grid">
            <MetricValue label="Attempts" value={formatCount(metrics.attempt_count)} />
            <MetricValue label="Scheduled retries" value={formatCount(metrics.scheduled_retry_count)} />
            <MetricValue label="Lease losses" value={formatCount(metrics.worker_lease_expiration_count)} />
            <MetricValue label="Mean attempt duration" value={formatNullableDuration(metrics.mean_attempt_duration_ms)} />
            <MetricValue label="Mean claim latency" value={formatNullableDuration(metrics.mean_claim_latency_ms)} />
            <MetricValue label="Mean step execution" value={formatNullableDuration(metrics.mean_step_execution_duration_ms)} />
            <MetricValue label="Queue wait" value={formatNullableDuration(metrics.mean_queue_wait_ms)} />
            <MetricValue label="Result submission latency" value={formatNullableDuration(metrics.mean_result_submission_latency_ms)} />
            <MetricValue label="Tool spans / mean" value={`${formatCount(metrics.tool_count)} / ${formatNullableDuration(metrics.mean_tool_duration_ms)}`} />
            <MetricValue label="Model spans / mean" value={`${formatCount(metrics.model_count)} / ${formatNullableDuration(metrics.mean_model_duration_ms)}`} />
            <MetricValue label="Retrieval spans / mean" value={`${formatCount(metrics.retrieval_count)} / ${formatNullableDuration(metrics.mean_retrieval_duration_ms)}`} />
            <MetricValue label="Retrieval failures" value={formatCount(metrics.retrieval_failure_count)} />
            <MetricValue label="Evaluation failures" value={formatCount(metrics.evaluation_failure_count)} />
          </div>
        </div>
      </section>

      <section className="wf-panel" aria-label="RAG diagnostic evidence">
        <header className="wf-panel__heading"><h3>Retrieval and evaluation evidence</h3><span>{trace?.status ?? (traceLoading ? "loading" : "unavailable")}</span></header>
        <div className="wf-panel__body">
          {traceLoading ? (
            <LoadingState title="Loading RAG diagnostics">Fetching a bounded page of persisted spans.</LoadingState>
          ) : traceError ? (
            <ErrorState title="RAG diagnostics are unavailable" onRetry={onRetryTrace}>
              The trace endpoint could not return persisted diagnostic evidence.
            </ErrorState>
          ) : ragSpans.length === 0 ? (
            <UnavailableState title="No retrieval or evaluation spans in this page">
              This is not evidence that retrieval or evaluation succeeded; the diagnostic page may be empty or incomplete.
            </UnavailableState>
          ) : (
            <div className="wf-rag-evidence">
              {ragSpans.map((span) => (
                <article className="wf-rag-evidence__row" key={span.event_id}>
                  <div className="wf-rag-evidence__title">
                    <strong>{span.operation}</strong>
                    <span className={`wf-event-status ${span.status === "error" ? "is-error" : ""}`}>{span.status}</span>
                    {span.fault_injected && <span className="wf-fault-label">Fault injected</span>}
                  </div>
                  <dl className="wf-rag-evidence__details">
                    <MetricInline label="Target" value={span.target ?? "Not recorded"} />
                    <MetricInline label="Recorded at" value={formatTimestamp(span.recorded_at)} />
                    <MetricInline label="Duration" value={formatNullableDuration(span.duration_ms)} />
                    <MetricInline label="Error category" value={span.error_category ?? "None recorded"} />
                    <MetricInline label="Results / top-k" value={`${formatCount(span.result_count)} / ${formatCount(span.top_k)}`} />
                    <MetricInline label="Worker" value={span.worker_id} />
                    <MetricInline label="Generation / fence" value={`${span.registration_generation} / ${span.fencing_token}`} />
                    <MetricInline label="Attempt" value={span.attempt_id} />
                  </dl>
                  <button className="wf-link-button" type="button" onClick={() => onSelectAttempt(span.attempt_id, span.step_id)}>
                    Inspect correlated attempt
                  </button>
                </article>
              ))}
            </div>
          )}
          <div className="wf-rag-metrics-unavailable">
            <h4>RAG quality scores</h4>
            <p>Distributed diagnostics persist retrieval counts, durations, faults, and evaluation failures; numeric relevance scores are not part of this API.</p>
            <div className="wf-availability-grid">
              {(["Recall@k", "Precision@k", "Hit Rate@k", "MRR", "nDCG@k"] as const).map((label) => (
                <MetricValue key={label} label={label} value="Unavailable · not persisted" />
              ))}
              <MetricValue
                label="Citation validation"
                value={citationFailures.length > 0
                  ? `${citationFailures.length} validation failure span${citationFailures.length === 1 ? "" : "s"}`
                  : "Unavailable · no explicit result persisted"}
              />
            </div>
          </div>
        </div>
      </section>
    </div>
  );
}

function formatNullableDuration(value: number | null): string {
  return value === null ? "Unavailable" : formatDuration(value);
}

function MetricValue({ label, value }: { label: string; value: string }) {
  return (
    <div className="wf-availability-item">
      <strong>{label}</strong>
      <span>{value}</span>
    </div>
  );
}

function MetricInline({ label, value }: { label: string; value: string }) {
  return <div><dt>{label}</dt><dd>{value}</dd></div>;
}

export function WorkflowDetailPage() {
  const { workflowId } = useParams();
  if (!workflowId) {
    return <main><EmptyState title="Workflow ID is missing">Open a workflow from the bounded explorer page.</EmptyState></main>;
  }
  return <WorkflowDetailContent key={workflowId} workflowId={workflowId} />;
}
