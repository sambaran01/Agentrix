import { afterEach, describe, expect, it, vi } from "vitest";

import { StudioApiError, studioApi } from "@/lib/studio-api";

describe("Studio API client", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("uses the loopback Studio proxy with bounded, encoded scenario paths", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({
          item: {
            scenario_id: "refund-safe",
            agent_id: "refund-agent",
            schema_version: 1,
            fault_count: 0,
            assertion_count: 1,
          },
          faults: [],
          assertion_types: ["final_state"],
          limits: {
            max_tool_calls: 2,
            max_model_calls: null,
            max_retrieval_calls: null,
            timeout_seconds: 5,
          },
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );
    vi.stubGlobal("fetch", fetchMock);
    const controller = new AbortController();

    const detail = await studioApi.getScenario("refund/../safe", controller.signal);

    expect(detail.item.scenario_id).toBe("refund-safe");
    expect(fetchMock).toHaveBeenCalledWith(
      "/studio-api/api/v1/scenarios/refund%2F..%2Fsafe",
      expect.objectContaining({
        credentials: "omit",
        cache: "no-store",
        signal: controller.signal,
        headers: { Accept: "application/json" },
      }),
    );
  });

  it("sends only the typed run body and omits browser credentials", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({ result: { run_id: "run-id" } }),
        { status: 201, headers: { "Content-Type": "application/json" } },
      ),
    );
    vi.stubGlobal("fetch", fetchMock);
    const controller = new AbortController();
    const body = { scenario_id: "safe-refund", faults: [] };

    await studioApi.runScenario(body, controller.signal);

    expect(fetchMock).toHaveBeenCalledWith(
      "/studio-api/api/v1/runs",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify(body),
        credentials: "omit",
        cache: "no-store",
        signal: controller.signal,
        headers: {
          Accept: "application/json",
          "Content-Type": "application/json",
        },
      }),
    );
    const options = fetchMock.mock.calls[0]?.[1] as RequestInit;
    expect(new Headers(options.headers).has("authorization")).toBe(false);
  });

  it("sends an explicit provider test to the encoded local route without credentials", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({
      provider_id: "ollama/local",
      model_id: "fixture-v1",
      status: "available",
      duration_ms: 4,
      usage: null,
    }), { status: 200, headers: { "Content-Type": "application/json" } }));
    vi.stubGlobal("fetch", fetchMock);

    const result = await studioApi.testProvider("ollama/local", { model_id: "fixture-v1" });

    expect(result.status).toBe("available");
    expect(fetchMock).toHaveBeenCalledWith(
      "/studio-api/api/v1/providers/ollama%2Flocal/test",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ model_id: "fixture-v1" }),
        credentials: "omit",
      }),
    );
  });

  it("submits a groundedness judge only to the local Studio route", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({
      artifact_id: "e8a2605e-7ebd-4aad-9677-c6457d8da4bb",
      artifact_schema_version: 1,
      result: { kind: "groundedness", status: "AVAILABLE", score: 4 },
    }), { status: 201, headers: { "Content-Type": "application/json" } }));
    vi.stubGlobal("fetch", fetchMock);
    const body = {
      provider_id: "judge",
      model_id: "judge-v1",
      dataset_id: "support-cases",
      dataset_version: "1",
      corpus_version: "handbook-1",
      query: "Does the policy allow this?",
      candidate_answer: "Only if the policy says so.",
      evidence: [{ document_id: "policy-1", content: "A bounded local document." }],
    };

    const result = await studioApi.evaluateGroundedness(body);

    expect(result.result.kind).toBe("groundedness");
    expect(fetchMock).toHaveBeenCalledWith(
      "/studio-api/api/v1/evaluations/groundedness",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify(body),
        credentials: "omit",
      }),
    );
  });

  it("uploads the original document bytes to the persistent RAG route without JSON encoding", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({
      document_id: "doc-1", collection_id: "col-1", filename: "guide.md", mime_type: "text/markdown",
      file_size: 12, content_sha256: "a".repeat(64), status: "QUEUED", chunk_count: 0,
      ingestion_job_id: "job-1", created_at: "2026-11-03T00:00:00Z",
    }), { status: 201, headers: { "Content-Type": "application/json" } }));
    vi.stubGlobal("fetch", fetchMock);
    const file = new File(["# guide"], "guide.md", { type: "text/markdown" });

    const response = await studioApi.uploadRagDocument("col/1", file);

    expect(response.ingestion_job_id).toBe("job-1");
    expect(fetchMock).toHaveBeenCalledWith(
      "/studio-api/api/v1/rag/collections/col%2F1/documents",
      expect.objectContaining({ method: "POST", body: file, credentials: "omit", cache: "no-store" }),
    );
    const options = fetchMock.mock.calls[0]?.[1] as RequestInit;
    expect(new Headers(options.headers).get("content-type")).toBe("text/markdown");
    expect(new Headers(options.headers).get("x-filename")).toBe("guide.md");
    expect(new Headers(options.headers).has("authorization")).toBe(false);
  });

  it("reports only bounded status and error code from failures", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({ error: { code: "SCENARIO_NOT_FOUND", message: "private" } }),
        { status: 404, headers: { "Content-Type": "application/json" } },
      ),
    );
    vi.stubGlobal("fetch", fetchMock);

    await expect(studioApi.getScenario("missing")).rejects.toMatchObject({
      name: "StudioApiError",
      status: 404,
      code: "SCENARIO_NOT_FOUND",
      message: "Studio API request failed (404)",
    } satisfies Partial<StudioApiError>);
  });
});
