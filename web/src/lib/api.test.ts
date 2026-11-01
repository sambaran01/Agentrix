import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiRequestError, api } from "@/lib/api";

function jsonResponse(value: unknown, status = 200): Response {
  return new Response(JSON.stringify(value), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("same-origin coordinator API client", () => {
  beforeEach(() => vi.stubGlobal("fetch", vi.fn()));

  it("uses the same-origin proxy and never adds worker credentials", async () => {
    vi.mocked(fetch).mockResolvedValueOnce(
      jsonResponse({
        items: [],
        limit: 25,
        next_cursor: null,
      }),
    );

    await api.listWorkflows({ limit: 25, status: "FAILED", createdAfter: "2026-10-24T00:00:00Z" });

    expect(fetch).toHaveBeenCalledOnce();
    const [url, options] = vi.mocked(fetch).mock.calls[0] ?? [];
    expect(url).toBe(
      "/api/v1/workflows?limit=25&status=FAILED&created_after=2026-10-24T00%3A00%3A00Z",
    );
    expect(options).toMatchObject({ credentials: "omit", cache: "no-store", method: "GET" });
    expect(new Headers(options?.headers).has("Authorization")).toBe(false);
  });

  it("creates workflows with the existing HttpOnly operator session and CSRF token", async () => {
    vi.mocked(fetch).mockResolvedValueOnce(jsonResponse({ id: "workflow-1" }));

    await api.createWorkflow({ name: "workflow", input: {}, steps: [] }, "b".repeat(64));

    const [url, options] = vi.mocked(fetch).mock.calls[0] ?? [];
    expect(url).toBe("/api/v1/workflows");
    expect(options).toMatchObject({ method: "POST", credentials: "include", cache: "no-store" });
    expect(new Headers(options?.headers).get("X-Agentrix-CSRF")).toBe("b".repeat(64));
    expect(new Headers(options?.headers).has("Authorization")).toBe(false);
  });

  it("uses the existing HttpOnly session for protected replay and recovery reads", async () => {
    vi.mocked(fetch)
      .mockResolvedValueOnce(jsonResponse({ replay: {}, workflow: {} }))
      .mockResolvedValueOnce(jsonResponse({ items: [] }))
      .mockResolvedValueOnce(jsonResponse({ attempt: {}, audit: [] }));

    await api.getStrictReplay("run-1");
    await api.listAmbiguousInferenceAttempts();
    await api.getInferenceRecovery("attempt-1");

    expect(vi.mocked(fetch).mock.calls.map(([url, options]) => [url, options?.credentials])).toEqual([
      ["/api/v1/workflows/run-1/replay", "include"],
      ["/api/v1/inference-attempts/ambiguous", "include"],
      ["/api/v1/inference-attempts/attempt-1/recovery", "include"],
    ]);
  });

  it("rejects malformed workflow CSRF tokens before sending the POST", async () => {
    await expect(api.createWorkflow({ name: "workflow", input: {}, steps: [] }, "bad"))
      .rejects.toMatchObject({ status: 403, code: "csrf_required" });
    expect(fetch).not.toHaveBeenCalled();
  });

  it("encodes identifiers before placing them in request paths", async () => {
    vi.mocked(fetch).mockResolvedValueOnce(
      jsonResponse({
        id: "flow/one",
        name: "flow",
        status: "FAILED",
        created_at: "2026-10-25T00:00:00Z",
        updated_at: "2026-10-25T00:00:01Z",
        completed_at: null,
        version: 1,
      }),
    );

    await api.getWorkflow("flow/one");
    expect(vi.mocked(fetch).mock.calls[0]?.[0]).toBe("/api/v1/workflows/flow%2Fone");
  });

  it("turns HTTP failures into bounded errors without retaining response text", async () => {
    vi.mocked(fetch).mockResolvedValueOnce(
      jsonResponse({ error: { code: "workflow_not_found", message: "internal details" } }, 404),
    );

    await expect(api.getWorkflow("missing")).rejects.toMatchObject({
      name: "ApiRequestError",
      status: 404,
      code: "workflow_not_found",
      message: "Coordinator request failed (404)",
    } satisfies Partial<ApiRequestError>);
  });

  it("keeps readiness HTTP 503 as a real not-ready status", async () => {
    vi.mocked(fetch).mockResolvedValueOnce(jsonResponse({ status: "not_ready" }, 503));
    await expect(api.getReadiness()).resolves.toEqual({ status: "not_ready" });
  });

  it("requests bounded evaluation evidence with explicit filters", async () => {
    vi.mocked(fetch).mockResolvedValueOnce(
      jsonResponse({ items: [], limit: 20, next_cursor: null }),
    );

    await api.listEvaluations({ limit: 20, operation: "retrieval", status: "error", faultInjected: false });

    expect(vi.mocked(fetch).mock.calls[0]?.[0]).toBe(
      "/api/v1/console/evaluations?limit=20&operation=retrieval&status=error&fault_injected=false",
    );
  });

  it("requests bounded persisted console metrics for one selected window", async () => {
    vi.mocked(fetch).mockResolvedValueOnce(jsonResponse({ as_of: "2026-10-26T12:00:00Z" }));

    await api.getConsoleMetrics(3_600, 60);

    expect(vi.mocked(fetch).mock.calls[0]?.[0]).toBe(
      "/api/v1/console/metrics?window_seconds=3600&bucket_seconds=60",
    );
    expect(vi.mocked(fetch).mock.calls[0]?.[1]).toMatchObject({
      credentials: "omit",
      cache: "no-store",
      method: "GET",
    });
  });

  it("rejects unbounded console metrics requests before sending them", () => {
    expect(() => api.getConsoleMetrics(2_592_001, 60)).toThrow(RangeError);
    expect(() => api.getConsoleMetrics(3_600, 1)).toThrow(RangeError);
    expect(fetch).not.toHaveBeenCalled();
  });

  it("requests health and selected-window paginated workflow evidence", async () => {
    vi.mocked(fetch)
      .mockResolvedValueOnce(jsonResponse({ status: "healthy" }))
      .mockResolvedValueOnce(jsonResponse({ items: [], limit: 10, offset: 20, total: 0 }));

    await api.getConsoleHealth();
    await api.listConsoleWorkflows({
      windowSeconds: 3_600,
      asOf: "2026-10-26T12:00:00Z",
      status: "FAILED",
      sort: "completed_at_desc",
      timeBasis: "completed_at",
      limit: 10,
      offset: 20,
    });

    expect(vi.mocked(fetch).mock.calls[0]?.[0]).toBe("/api/v1/console/health");
    expect(vi.mocked(fetch).mock.calls[1]?.[0]).toBe(
      "/api/v1/console/workflows?window_seconds=3600&as_of=2026-10-26T12%3A00%3A00Z&status=FAILED&sort=completed_at_desc&time_basis=completed_at&limit=10&offset=20",
    );
  });

  it("requests bounded attention evidence for the selected Overview window", async () => {
    vi.mocked(fetch).mockResolvedValueOnce(jsonResponse({ items: [], limit: 20 }));

    await api.listConsoleAttention(20, 3_600);

    expect(vi.mocked(fetch).mock.calls[0]?.[0]).toBe(
      "/api/v1/console/attention?window_seconds=3600&limit=20",
    );
  });
});
