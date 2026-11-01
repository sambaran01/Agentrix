import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useParams, useSearchParams } from "react-router-dom";
import {
  EmptyState,
  ErrorState,
  LoadingState,
  UnavailableState,
} from "@/components/shared-states";
import { StatusLabel } from "@/components/status-label";
import { ApiRequestError, api } from "@/lib/api";
import { providerCredentialApi } from "@/lib/provider-credentials-api";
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
import { PersistedDependencyDiagram } from "./persisted-dependency-diagram";
import { ExecutionDebugger } from "./execution-debugger";
import "./workflows.css";
import "@/features/authoring/workflow-graph.css";

const PAGE_SIZE = 50;
const EVIDENCE_PAGE_SIZE = 100;
const MAX_GRAPH_NODES = 256;
const ACTIVE_STATES = new Set(["PENDING", "RUNNING", "NEEDS_ATTENTION"]);

type DetailTab = "timeline" | "graph" | "steps" | "trace" | "diagnostics" | "explanation";

function recoveryAuditDetails(metadata: unknown): string[] {
  if (metadata === null || typeof metadata !== "object" || Array.isArray(metadata)) return [];
  const record = metadata as Record<string, unknown>;
  return [
    ...(typeof record.action === "string" ? [`Action: ${record.action}`] : []),
    ...(typeof record.reason === "string" ? [`Reason: ${record.reason}`] : []),
  ];
}

const TABS: ReadonlyArray<{ id: DetailTab; label: string }> = [
  { id: "timeline", label: "Timeline" },
  { id: "graph", label: "Execution graph" },
  { id: "steps", label: "Steps & attempts" },
  { id: "trace", label: "Distributed trace" },
  { id: "diagnostics", label: "Diagnostics" },
  { id: "explanation", label: "Failure explanation" },
];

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
  const normalizedTab = requestedTab === "traces" ? "trace" : requestedTab;
  const tab: DetailTab = TABS.some((item) => item.id === normalizedTab)
    ? (normalizedTab as DetailTab)
    : "timeline";
  const [stepsOffset, setStepsOffset] = useState(0);
  const [timelineOffset, setTimelineOffset] = useState(0);
  const selectedStepId = searchParams.get("step");
  const selectedAttemptId = searchParams.get("attempt");
  const focusedAttempt = selectedStepId && selectedAttemptId
    ? { attemptId: selectedAttemptId, stepId: selectedStepId }
    : null;
  const [selectedTimelineKey, setSelectedTimelineKey] = useState<string | null>(null);
  const [selectedRecoveryId, setSelectedRecoveryId] = useState<string | null>(null);
  const [recoveryReason, setRecoveryReason] = useState("");
  const [recoveryEvidence, setRecoveryEvidence] = useState("");
  const queryClient = useQueryClient();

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
  const ambiguousQuery = useQuery({
    queryKey: ["ambiguous-inference-attempts"],
    queryFn: ({ signal }) => api.listAmbiguousInferenceAttempts(signal),
    refetchInterval: () =>
      workflowQuery.data && ACTIVE_STATES.has(workflowQuery.data.status) ? 5_000 : false,
    retry: false,
  });
  const recoveryQuery = useQuery({
    queryKey: ["inference-recovery", selectedRecoveryId],
    queryFn: ({ signal }) => api.getInferenceRecovery(selectedRecoveryId!, signal),
    enabled: Boolean(selectedRecoveryId),
    retry: false,
  });
  const replayMutation = useMutation({
    mutationFn: async () => {
      const session = await providerCredentialApi.currentSession();
      return api.createStrictReplay(workflowId, session.csrf_token);
    },
    onSuccess: async ({ workflow: replay }) => {
      await queryClient.invalidateQueries({ queryKey: ["workflow", replay.id] });
      await queryClient.invalidateQueries({ queryKey: ["workflow-results", replay.id] });
    },
  });
  const recoveryMutation = useMutation({
    mutationFn: async ({ id, version, action, reason, evidence }: {
      id: string; version: number; action: string; reason: string; evidence?: string;
    }) => {
      const session = await providerCredentialApi.currentSession();
      return api.recoverInferenceAttempt(id, session.csrf_token, {
        expected_version: version,
        action,
        reason,
        ...(evidence ? { evidence_reference: evidence } : {}),
      });
    },
    onSuccess: async (detail) => {
      setRecoveryReason("");
      setRecoveryEvidence("");
      await queryClient.invalidateQueries({ queryKey: ["ambiguous-inference-attempts"] });
      await queryClient.invalidateQueries({ queryKey: ["inference-recovery", detail.attempt.id] });
      await queryClient.invalidateQueries({ queryKey: ["workflow", workflowId] });
    },
  });
  const listItemQuery = useQuery({
    queryKey: ["workflow-list-item", workflowId],
    queryFn: ({ signal }) => api.getWorkflowListItem(workflowId, signal),
    enabled: workflowId.length > 0,
    refetchInterval: (query) =>
      query.state.data && ACTIVE_STATES.has(query.state.data.status) ? 5_000 : false,
    retry: false,
  });
  const resultsQuery = useQuery({
    queryKey: ["workflow-results", workflowId],
    queryFn: ({ signal }) => api.listResults(workflowId, { limit: 100, offset: 0 }, signal),
    enabled: workflowId.length > 0,
    refetchInterval: (query) =>
      query.state.data?.some((result) => result.status === "PENDING" || result.status === "RUNNING")
        ? 5_000
        : false,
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
    enabled: Boolean(attemptStepId && tab !== "graph" && tab !== "trace" && (tab === "steps" || focusedAttempt)),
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
    queryKey: ["workflow-trace", workflowId],
    queryFn: ({ signal }) =>
      api.getTrace(workflowId, { limit: EVIDENCE_PAGE_SIZE, offset: 0 }, signal),
    enabled: tab === "diagnostics" || tab === "explanation" || (Boolean(focusedAttempt) && tab !== "graph" && tab !== "trace"),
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
    updateEvidenceQuery(entry.step_id, entry.attempt_id, "timeline");
  }

  function openAttempt(attemptIdValue: string, stepIdValue: string) {
    updateEvidenceQuery(stepIdValue, attemptIdValue, "trace");
  }

  function selectGraphNode(node: WorkflowGraphNode) {
    updateEvidenceQuery(node.step_id, null, "graph");
  }

  function selectGraphAttempt(attempt: StepAttempt, node: WorkflowGraphNode) {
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
          <button
            className="wf-button wf-button--quiet"
            type="button"
            disabled={workflow.status !== "COMPLETED" || replayMutation.isPending}
            onClick={() => replayMutation.mutate()}
          >
            {replayMutation.isPending ? "Creating strict replay…" : "Strict replay (recorded outputs)"}
          </button>
          <Link className="wf-button wf-button--quiet" to="/workflows">Back to workflows</Link>
        </div>
      </header>
      {replayMutation.data ? (
        <p role="status" className="wf-unsupported-action">
          Strict replay {replayMutation.data.workflow.id} restored persisted outputs from {replayMutation.data.replay.original_workflow_id}. No provider call is made by this replay path.
        </p>
      ) : null}
      {replayMutation.isError ? (
        <p role="alert" className="wf-unsupported-action">Strict replay was rejected. The coordinator requires a complete, authorized recording.</p>
      ) : null}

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

      <section className="wf-detail__panel" aria-label="Inference recovery">
        <div className="wf-section-heading">
          <h2>Inference recovery</h2>
          <p>Ambiguous provider attempts require an audited operator decision. Retrying may make another provider request.</p>
        </div>
        {ambiguousQuery.isPending ? <p role="status">Checking for ambiguous inference attempts…</p> : null}
        {ambiguousQuery.isError ? <p role="alert">Recovery status is unavailable from the coordinator.</p> : null}
        {(ambiguousQuery.data?.items ?? []).filter((item) => item.workflow_id === workflowId).length === 0 && !ambiguousQuery.isPending && !ambiguousQuery.isError
          ? <p>No ambiguous inference attempts are recorded for this workflow.</p>
          : null}
        {(ambiguousQuery.data?.items ?? []).filter((item) => item.workflow_id === workflowId).map((item) => (
          <article className="wf-output" key={item.id}>
            <h3>{item.status} · {item.provider_id} / {item.model_id}</h3>
            <p>Step {item.step_name} · Request ID {item.request_id ?? "unknown"} · Dispatch may have occurred: {item.dispatch_may_have_occurred ? "yes" : "no"}</p>
            <p>Recovery revision {item.version}</p>
            {item.replacement_attempt_id ? (
              <p role="status">
                Authorized replacement attempt {item.replacement_attempt_status ?? "status unavailable"}
                {item.replacement_attempt_request_id ? ` · Request ID ${item.replacement_attempt_request_id}` : ""}
                {item.replacement_attempt_error_code ? ` · Error ${item.replacement_attempt_error_code}` : ""}
                {item.replacement_attempt_updated_at ? ` · Updated ${formatTimestamp(item.replacement_attempt_updated_at)}` : ""}
              </p>
            ) : null}
            <button className="wf-link-button" type="button" onClick={() => setSelectedRecoveryId(item.id)}>View audit history</button>
            {selectedRecoveryId === item.id && recoveryQuery.data ? (
              <div aria-label="Recovery audit history">
                <h4>Audit history</h4>
                {recoveryQuery.data.audit.map((event, index) => (
                  <div key={`${event.event_type}-${index}`}>
                    <p>{event.event_type} · {event.actor} · {formatTimestamp(event.occurred_at)}</p>
                    {recoveryAuditDetails(event.metadata).map((detail) => <p key={detail}>{detail}</p>)}
                  </div>
                ))}
              </div>
            ) : null}
            {item.status === "OUTCOME_UNKNOWN" && item.recovery_decision?.action === "authorize_retry" ? (
              <p role="status">A fresh provider request was authorized. The original request remains marked unknown. Replacement status appears here after a worker consumes the authorization and refreshes while the workflow is active.</p>
            ) : item.status === "OUTCOME_UNKNOWN" ? (
              <div>
                <label>Decision reason <input value={recoveryReason} onChange={(event) => setRecoveryReason(event.target.value)} /></label>
                <label>Evidence reference for confirmed no-effect <input value={recoveryEvidence} onChange={(event) => setRecoveryEvidence(event.target.value)} /></label>
                <div className="wf-detail__actions">
                  <button type="button" className="wf-button wf-button--quiet" disabled={recoveryReason.trim().length < 8 || recoveryMutation.isPending} onClick={() => recoveryMutation.mutate({ id: item.id, version: item.version, action: "acknowledge_unknown", reason: recoveryReason.trim() })}>Acknowledge unknown</button>
                  <button type="button" className="wf-button wf-button--quiet" disabled={recoveryReason.trim().length < 8 || recoveryEvidence.trim().length < 4 || recoveryMutation.isPending} onClick={() => {
                    if (window.confirm("Confirm that independent evidence proves the provider did not perform this request?")) recoveryMutation.mutate({ id: item.id, version: item.version, action: "confirm_failed_no_effect", reason: recoveryReason.trim(), evidence: recoveryEvidence.trim() });
                  }}>Confirm no effect</button>
                  <button type="button" className="wf-button" disabled={recoveryReason.trim().length < 8 || recoveryMutation.isPending} onClick={() => {
                    if (window.confirm("Authorize a fresh provider request? The earlier request may already have been processed and this can cause duplicate charges or side effects.")) recoveryMutation.mutate({ id: item.id, version: item.version, action: "authorize_retry", reason: recoveryReason.trim() });
                  }}>Authorize new provider attempt</button>
                </div>
              </div>
            ) : null}
          </article>
        ))}
        {recoveryMutation.isError ? <p role="alert">The recovery decision was rejected. Refresh the attempt and verify its version and authorization.</p> : null}
      </section>

      <section className="wf-detail__panel" aria-label="Workflow outputs">
        <div className="wf-section-heading">
          <h2>Execution outputs</h2>
          <p>Persisted step results returned by the coordinator.</p>
        </div>
        {resultsQuery.isPending ? <p role="status">Loading persisted workflow outputs…</p> : null}
        {resultsQuery.isError ? (
          <ErrorState title="Workflow outputs are unavailable" onRetry={() => void resultsQuery.refetch()}>
            The coordinator could not return persisted step results.
          </ErrorState>
        ) : null}
        {resultsQuery.data && resultsQuery.data.filter((result) => result.has_output).length === 0 ? (
          <EmptyState title="No persisted outputs">Completed step outputs are not available for this workflow.</EmptyState>
        ) : null}
        {resultsQuery.data?.filter((result) => result.has_output).map((result, index) => (
          <article className="wf-output" key={result.step_id} aria-label={`Step result ${index + 1}`}>
            <h3>Step result {index + 1}</h3>
            <code>{result.step_id}</code>
            <pre>{JSON.stringify(result.output, null, 2)}</pre>
          </article>
        ))}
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
        <ExecutionDebugger
          workflowId={workflowId}
          workflowStatus={workflow.status}
          selectedStepId={selectedStepId}
          selectedAttemptId={selectedAttemptId}
          onSelectStep={(stepId) => {
            updateEvidenceQuery(stepId, null, "trace");
          }}
          onSelectAttempt={(attemptIdValue, stepIdValue) => {
            updateEvidenceQuery(stepIdValue, attemptIdValue, "trace");
          }}
        />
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
