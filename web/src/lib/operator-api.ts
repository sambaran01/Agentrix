import type {
  ApprovalStatus,
  ApprovalDetail,
  ApprovalHistoryPage,
  ApprovalPage,
  ApprovalRecord,
  WorkflowPolicyEvidence,
} from "@/lib/types";

const API_PREFIX = "/api";
const TOKEN_PATTERN = /^agx_op_v1_[0-9a-f]{64}$/;

export class OperatorApiError extends Error {
  readonly status: number;
  readonly code: string | null;

  constructor(status: number, code: string | null) {
    super(`Approval authority request failed (${status || "network"})`);
    this.name = "OperatorApiError";
    this.status = status;
    this.code = code;
  }
}

export interface ApprovalDecisionRequest {
  decision_id: string;
  expected_version: number;
}

function safePage(limit: number, offset: number): void {
  if (!Number.isInteger(limit) || limit < 1 || limit > 100) {
    throw new RangeError("Approval page limit must be between 1 and 100");
  }
  if (!Number.isInteger(offset) || offset < 0 || offset > 1_000_000) {
    throw new RangeError("Approval page offset must be between 0 and 1000000");
  }
}

function safeToken(token: string): void {
  if (!TOKEN_PATTERN.test(token)) throw new OperatorApiError(401, "operator_unauthorized");
}

async function request<T>(
  token: string,
  path: string,
  method: "GET" | "POST",
  body?: ApprovalDecisionRequest,
  signal?: AbortSignal,
): Promise<T> {
  safeToken(token);
  let response: Response;
  try {
    response = await fetch(`${API_PREFIX}${path}`, {
      method,
      headers: {
        Accept: "application/json",
        Authorization: `Bearer ${token}`,
        ...(body ? { "Content-Type": "application/json" } : {}),
      },
      credentials: "omit",
      cache: "no-store",
      signal,
      ...(body ? { body: JSON.stringify(body) } : {}),
    });
  } catch {
    // Fetch/network errors may include request internals in their native text.
    // Never retain or expose that text because this request carried a secret.
    throw new OperatorApiError(0, "coordinator_unavailable");
  }

  if (!response.ok) {
    // Do not parse error bodies: a proxy or compromised server must not be
    // able to reflect the bearer credential into a displayed error object.
    throw new OperatorApiError(response.status, null);
  }

  try {
    return (await response.json()) as T;
  } catch {
    throw new OperatorApiError(response.status, "invalid_response");
  }
}

function pagePath(path: string, limit: number, offset: number): string {
  safePage(limit, offset);
  return `${path}?limit=${limit}&offset=${offset}`;
}

function segment(value: string): string {
  return encodeURIComponent(value);
}

/**
 * Operator-only calls live in a dedicated client so ordinary console and
 * worker APIs can never inherit the local approval credential.
 */
export const operatorApi = {
  listPending(token: string, limit = 50, offset = 0, signal?: AbortSignal) {
    return request<ApprovalPage>(
      token,
      pagePath("/v1/approvals", limit, offset),
      "GET",
      undefined,
      signal,
    );
  },

  listApprovals(
    token: string,
    status: "ALL" | ApprovalStatus = "ALL",
    limit = 50,
    offset = 0,
    signal?: AbortSignal,
  ) {
    safePage(limit, offset);
    const query = new URLSearchParams({ status, limit: String(limit), offset: String(offset) });
    return request<ApprovalPage>(
      token,
      `/v1/approvals?${query.toString()}`,
      "GET",
      undefined,
      signal,
    );
  },

  getApproval(token: string, approvalId: string, signal?: AbortSignal) {
    return request<ApprovalDetail>(
      token,
      `/v1/approvals/${segment(approvalId)}`,
      "GET",
      undefined,
      signal,
    );
  },

  listHistory(token: string, approvalId: string, limit = 50, offset = 0, signal?: AbortSignal) {
    return request<ApprovalHistoryPage>(
      token,
      pagePath(`/v1/approvals/${segment(approvalId)}/history`, limit, offset),
      "GET",
      undefined,
      signal,
    );
  },

  getPolicyEvidence(token: string, workflowId: string, signal?: AbortSignal) {
    return request<WorkflowPolicyEvidence>(
      token,
      `/v1/workflows/${segment(workflowId)}/policy`,
      "GET",
      undefined,
      signal,
    );
  },

  approve(token: string, approvalId: string, body: ApprovalDecisionRequest) {
    return request<ApprovalRecord>(
      token,
      `/v1/approvals/${segment(approvalId)}/approve`,
      "POST",
      body,
    );
  },

  reject(token: string, approvalId: string, body: ApprovalDecisionRequest) {
    return request<ApprovalRecord>(
      token,
      `/v1/approvals/${segment(approvalId)}/reject`,
      "POST",
      body,
    );
  },
};
