import type {
  ConsoleWorkerPage,
  ConsoleWorkerSummary,
  ConsoleHealthResponse,
  ConsoleAttentionPage,
  ConsoleMetricsResponse,
  ConsoleWorkflowPage,
  ConsoleWorkflowSort,
  ConsoleWorkflowTimeBasis,
  EvaluationPage,
  ExternalOperationRecord,
  FailureExplanation,
  HealthResponse,
  OverviewResponse,
  StepResultSummary,
  StepAttempt,
  StepSummary,
  TimelinePage,
  TracePage,
  VersionResponse,
  WorkflowEvent,
  WorkflowCreateRequest,
  WorkflowGraph,
  WorkflowHandlerPage,
  WorkflowListItem,
  WorkflowMetricsResponse,
  WorkflowPage,
  WorkflowStatus,
  WorkflowSummary,
  StrictReplayResponse,
  AmbiguousInferenceAttempt,
  InferenceRecoveryDetail,
} from "@/lib/types";

export interface ApiFailureEnvelope {
  error?: {
    code?: unknown;
    message?: unknown;
  };
}

export class ApiRequestError extends Error {
  readonly status: number;
  readonly code: string | null;

  constructor(status: number, code: string | null) {
    super(`Coordinator request failed (${status})`);
    this.name = "ApiRequestError";
    this.status = status;
    this.code = code;
  }
}

export interface WorkflowListQuery {
  limit?: number;
  cursor?: string;
  status?: WorkflowStatus;
  createdAfter?: string;
  createdBefore?: string;
  id?: string;
}

export interface OffsetPageQuery {
  limit?: number;
  offset?: number;
}

export interface SequencePageQuery {
  limit?: number;
  afterSequence?: number;
}

export interface EvaluationListQuery {
  limit?: number;
  cursor?: string;
  operation?: "retrieval" | "evaluation";
  status?: "ok" | "error" | "cancelled";
  faultInjected?: boolean;
}

export interface ConsoleWorkflowListQuery {
  windowSeconds?: number;
  asOf?: string;
  status?: WorkflowStatus;
  sort?: ConsoleWorkflowSort;
  timeBasis?: ConsoleWorkflowTimeBasis;
  limit?: number;
  offset?: number;
}

function queryString(values: Record<string, string | number | undefined>): string {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(values)) {
    if (value !== undefined && value !== "") params.set(key, String(value));
  }
  const serialized = params.toString();
  return serialized ? `?${serialized}` : "";
}

async function get<T>(
  route: string,
  signal?: AbortSignal,
  allowNotReady = false,
  includeSession = false,
): Promise<T> {
  const response = await fetch(`/api${route}`, {
    method: "GET",
    headers: { Accept: "application/json" },
    credentials: includeSession ? "include" : "omit",
    cache: "no-store",
    signal,
  });

  if (!response.ok && !(allowNotReady && response.status === 503)) {
    let code: string | null = null;
    try {
      const body = (await response.json()) as ApiFailureEnvelope;
      if (typeof body.error?.code === "string") code = body.error.code;
    } catch {
      // Keep coordinator error details out of the browser-facing exception.
    }
    throw new ApiRequestError(response.status, code);
  }

  return (await response.json()) as T;
}

async function post<T>(route: string, body: unknown, csrfToken?: string): Promise<T> {
  if (csrfToken !== undefined && !/^[0-9a-f]{64}$/i.test(csrfToken)) {
    throw new ApiRequestError(403, "csrf_required");
  }
  const response = await fetch(`/api${route}`, {
    method: "POST",
    headers: {
      Accept: "application/json",
      "Content-Type": "application/json",
      ...(csrfToken === undefined ? {} : { "X-Agentrix-CSRF": csrfToken }),
    },
    credentials: csrfToken === undefined ? "omit" : "include",
    cache: "no-store",
    body: JSON.stringify(body),
  });

  if (!response.ok) {
    let code: string | null = null;
    try {
      const responseBody = (await response.json()) as ApiFailureEnvelope;
      if (typeof responseBody.error?.code === "string") code = responseBody.error.code;
    } catch {
      // Keep coordinator error details out of the browser-facing exception.
    }
    throw new ApiRequestError(response.status, code);
  }

  return (await response.json()) as T;
}

function pathSegment(value: string): string {
  return encodeURIComponent(value);
}

function offsetQuery(query: OffsetPageQuery = {}): string {
  return queryString({ limit: query.limit, offset: query.offset });
}

export const api = {
  createWorkflow(request: WorkflowCreateRequest, csrfToken: string): Promise<WorkflowSummary> {
    return post("/v1/workflows", request, csrfToken);
  },

  getLive(signal?: AbortSignal): Promise<HealthResponse> {
    return get("/health/live", signal);
  },

  getReadiness(signal?: AbortSignal): Promise<HealthResponse> {
    return get("/health/ready", signal, true);
  },

  getVersion(signal?: AbortSignal): Promise<VersionResponse> {
    return get("/version", signal);
  },

  listWorkflows(query: WorkflowListQuery = {}, signal?: AbortSignal): Promise<WorkflowPage> {
    return get(
      `/v1/workflows${queryString({
        limit: query.limit,
        cursor: query.cursor,
        status: query.status,
        created_after: query.createdAfter,
        created_before: query.createdBefore,
        id: query.id,
      })}`,
      signal,
    );
  },

  getWorkflow(id: string, signal?: AbortSignal): Promise<WorkflowSummary> {
    return get(`/v1/workflows/${pathSegment(id)}`, signal);
  },

  createStrictReplay(id: string, csrfToken: string): Promise<StrictReplayResponse> {
    return post(`/v1/workflows/${pathSegment(id)}/replay`, {}, csrfToken);
  },

  getStrictReplay(id: string, signal?: AbortSignal): Promise<StrictReplayResponse> {
    return get(`/v1/workflows/${pathSegment(id)}/replay`, signal, false, true);
  },

  listAmbiguousInferenceAttempts(signal?: AbortSignal): Promise<{ items: AmbiguousInferenceAttempt[] }> {
    return get("/v1/inference-attempts/ambiguous", signal, false, true);
  },

  getInferenceRecovery(id: string, signal?: AbortSignal): Promise<InferenceRecoveryDetail> {
    return get(`/v1/inference-attempts/${pathSegment(id)}/recovery`, signal, false, true);
  },

  recoverInferenceAttempt(
    id: string,
    csrfToken: string,
    request: { expected_version: number; action: string; reason: string; evidence_reference?: string },
  ): Promise<InferenceRecoveryDetail> {
    return post(`/v1/inference-attempts/${pathSegment(id)}/recovery`, request, csrfToken);
  },

  getWorkflowGraph(id: string, signal?: AbortSignal): Promise<WorkflowGraph> {
    return get(`/v1/workflows/${pathSegment(id)}/graph`, signal);
  },

  listWorkflowHandlers(
    query: OffsetPageQuery = {},
    signal?: AbortSignal,
  ): Promise<WorkflowHandlerPage> {
    const limit = query.limit ?? 50;
    const offset = query.offset ?? 0;
    if (!Number.isInteger(limit) || limit < 1 || limit > 100) {
      throw new RangeError("Workflow handler page limit must be between 1 and 100");
    }
    if (!Number.isInteger(offset) || offset < 0 || offset > 1_000_000) {
      throw new RangeError("Workflow handler page offset must be between 0 and 1000000");
    }
    return get(`/v1/workflow-handlers${queryString({ limit, offset })}`, signal);
  },

  listSteps(
    id: string,
    query: OffsetPageQuery = {},
    signal?: AbortSignal,
  ): Promise<StepSummary[]> {
    return get(`/v1/workflows/${pathSegment(id)}/steps${offsetQuery(query)}`, signal);
  },

  listResults(
    id: string,
    query: OffsetPageQuery = {},
    signal?: AbortSignal,
  ): Promise<StepResultSummary[]> {
    return get(`/v1/workflows/${pathSegment(id)}/results${offsetQuery(query)}`, signal);
  },

  listEvents(
    id: string,
    query: SequencePageQuery = {},
    signal?: AbortSignal,
  ): Promise<WorkflowEvent[]> {
    return get(
      `/v1/workflows/${pathSegment(id)}/events${queryString({
        limit: query.limit,
        after_sequence: query.afterSequence,
      })}`,
      signal,
    );
  },

  listAttempts(
    id: string,
    stepId: string,
    query: Pick<OffsetPageQuery, "limit"> = {},
    signal?: AbortSignal,
  ): Promise<StepAttempt[]> {
    return get(
      `/v1/workflows/${pathSegment(id)}/steps/${pathSegment(stepId)}/attempts${queryString({ limit: query.limit })}`,
      signal,
    );
  },

  getTimeline(
    id: string,
    query: OffsetPageQuery = {},
    signal?: AbortSignal,
  ): Promise<TimelinePage> {
    return get(`/v1/workflows/${pathSegment(id)}/timeline${offsetQuery(query)}`, signal);
  },

  getTrace(
    id: string,
    query: OffsetPageQuery = {},
    signal?: AbortSignal,
  ): Promise<TracePage> {
    return get(`/v1/workflows/${pathSegment(id)}/trace${offsetQuery(query)}`, signal);
  },

  getMetrics(id: string, signal?: AbortSignal): Promise<WorkflowMetricsResponse> {
    return get(`/v1/workflows/${pathSegment(id)}/metrics`, signal);
  },

  explain(id: string, signal?: AbortSignal): Promise<FailureExplanation> {
    return get(`/v1/workflows/${pathSegment(id)}/explain`, signal);
  },

  getExternalOperation(
    id: string,
    stepId: string,
    signal?: AbortSignal,
  ): Promise<ExternalOperationRecord> {
    return get(
      `/v1/workflows/${pathSegment(id)}/steps/${pathSegment(stepId)}/external-operation`,
      signal,
    );
  },

  getOverview(windowSeconds = 86_400, signal?: AbortSignal): Promise<OverviewResponse> {
    return get(`/v1/console/overview${queryString({ window_seconds: windowSeconds })}`, signal);
  },

  getConsoleMetrics(
    windowSeconds = 86_400,
    bucketSeconds = 300,
    signal?: AbortSignal,
  ): Promise<ConsoleMetricsResponse> {
    if (!Number.isInteger(windowSeconds) || windowSeconds < 1 || windowSeconds > 2_592_000) {
      throw new RangeError("Console metrics window must be between 1 second and 30 days");
    }
    if (
      !Number.isInteger(bucketSeconds) ||
      bucketSeconds < 60 ||
      bucketSeconds > windowSeconds ||
      Math.ceil(windowSeconds / bucketSeconds) > 256
    ) {
      throw new RangeError("Console metrics buckets must be between 60 seconds and the selected window, with at most 256 buckets");
    }
    return get(
      `/v1/console/metrics${queryString({ window_seconds: windowSeconds, bucket_seconds: bucketSeconds })}`,
      signal,
    );
  },

  getConsoleHealth(signal?: AbortSignal): Promise<ConsoleHealthResponse> {
    return get("/v1/console/health", signal);
  },

  listConsoleAttention(limit = 20, windowSeconds = 86_400, signal?: AbortSignal): Promise<ConsoleAttentionPage> {
    if (!Number.isInteger(limit) || limit < 1 || limit > 20) {
      throw new RangeError("Console attention page limit must be between 1 and 20");
    }
    if (!Number.isInteger(windowSeconds) || windowSeconds < 1 || windowSeconds > 2_592_000) {
      throw new RangeError("Console attention window must be between 1 second and 30 days");
    }
    return get(`/v1/console/attention${queryString({ window_seconds: windowSeconds, limit })}`, signal);
  },

  listConsoleWorkflows(query: ConsoleWorkflowListQuery = {}, signal?: AbortSignal): Promise<ConsoleWorkflowPage> {
    const limit = query.limit ?? 25;
    const offset = query.offset ?? 0;
    if (!Number.isInteger(limit) || limit < 1 || limit > 100) {
      throw new RangeError("Console workflow page limit must be between 1 and 100");
    }
    if (!Number.isInteger(offset) || offset < 0 || offset > 100_000) {
      throw new RangeError("Console workflow page offset must be between 0 and 100000");
    }
    return get(
      `/v1/console/workflows${queryString({
        window_seconds: query.windowSeconds,
        as_of: query.asOf,
        status: query.status,
        sort: query.sort,
        time_basis: query.timeBasis,
        limit,
        offset,
      })}`,
      signal,
    );
  },

  listWorkers(
    query: OffsetPageQuery = {},
    signal?: AbortSignal,
  ): Promise<ConsoleWorkerPage> {
    return get(`/v1/console/workers${offsetQuery(query)}`, signal);
  },

  getWorker(id: string, signal?: AbortSignal): Promise<ConsoleWorkerSummary> {
    return get(`/v1/console/workers/${pathSegment(id)}`, signal);
  },

  listEvaluations(
    query: EvaluationListQuery = {},
    signal?: AbortSignal,
  ): Promise<EvaluationPage> {
    return get(
      `/v1/console/evaluations${queryString({
        limit: query.limit,
        cursor: query.cursor,
        operation: query.operation,
        status: query.status,
        fault_injected:
          query.faultInjected === undefined ? undefined : String(query.faultInjected),
      })}`,
      signal,
    );
  },

  getWorkflowListItem(id: string, signal?: AbortSignal): Promise<WorkflowListItem> {
    const page = awaitWorkflowListItem(id, signal);
    return page;
  },
};

async function awaitWorkflowListItem(
  id: string,
  signal?: AbortSignal,
): Promise<WorkflowListItem> {
  const response = await api.listWorkflows({ id, limit: 1 }, signal);
  const item = response.items.find((candidate) => candidate.id === id);
  if (!item) throw new ApiRequestError(404, "workflow_not_found");
  return item;
}

export type {
  ConsoleWorkerPage,
  ConsoleWorkerSummary,
  DiagnosticSpan,
  EvaluationEvent,
  EvaluationPage,
  ExternalOperationRecord,
  FailureExplanation,
  HealthResponse,
  OverviewResponse,
  StepAttempt,
  StepSummary,
  TimelinePage,
  TracePage,
  VersionResponse,
  WorkflowEvent,
  WorkflowCreateRequest,
  WorkflowCreateStep,
  WorkflowGraph,
  WorkflowGraphNode,
  WorkflowHandlerPage,
  WorkflowListItem,
  WorkflowMetricsResponse,
  WorkflowPage,
  RetryPolicy,
  WorkflowSummary,
} from "@/lib/types";
