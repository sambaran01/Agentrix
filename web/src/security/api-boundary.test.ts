import { beforeEach, describe, expect, it, vi } from "vitest";

import { api } from "@/lib/api";

describe("browser API credential boundary", () => {
  beforeEach(() => {
    localStorage.clear();
    sessionStorage.clear();
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation(async () =>
        new Response("{}", { status: 200, headers: { "Content-Type": "application/json" } }),
      ),
    );
  });

  it("uses same-origin read-only routes without worker credentials or browser persistence", async () => {
    await Promise.all([
      api.listWorkflows({ limit: 10 }),
      api.getOverview(3_600),
      api.listWorkers({ limit: 10 }),
      api.getWorker("worker-1"),
      api.listEvaluations({ limit: 10, operation: "retrieval" }),
      api.getTrace("workflow-1", { limit: 10 }),
    ]);

    const calls = vi.mocked(fetch).mock.calls;
    expect(calls).toHaveLength(6);
    for (const [requestUrl, requestOptions] of calls) {
      expect(requestUrl).toEqual(expect.stringMatching(/^\/api\//));
      expect(requestOptions).toMatchObject({
        method: "GET",
        credentials: "omit",
        cache: "no-store",
      });
      expect(new Headers(requestOptions?.headers).has("Authorization")).toBe(false);
    }
    expect(calls.map(([requestUrl]) => requestUrl)).toContain(
      "/api/v1/console/workers/worker-1",
    );
    expect(calls.map(([requestUrl]) => requestUrl)).not.toContain("/api/v1/workers");
    expect(localStorage.length).toBe(0);
    expect(sessionStorage.length).toBe(0);
  });
});
