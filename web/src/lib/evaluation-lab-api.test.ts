import { beforeEach, describe, expect, it, vi } from "vitest";

const { sessionMock } = vi.hoisted(() => ({ sessionMock: vi.fn() }));
vi.mock("@/lib/provider-credentials-api", () => ({
  ProviderCredentialApiError: class ProviderCredentialApiError extends Error { constructor(readonly status: number, readonly code: string) { super(code); } },
  providerCredentialApi: { currentSession: sessionMock },
}));

import { evaluationLabApi } from "./evaluation-lab-api";

describe("evaluation lab API boundary", () => {
  beforeEach(() => { vi.restoreAllMocks(); sessionMock.mockReset(); });

  it("uses the owner session cookie for reads without exposing credentials in browser storage", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify({ items: [] }), { status: 200 }));
    await evaluationLabApi.listDatasets();
    expect(fetchMock).toHaveBeenCalledWith("/api/v1/evaluation-lab/datasets", expect.objectContaining({ credentials: "include", cache: "no-store" }));
    const init = fetchMock.mock.calls[0]?.[1] as RequestInit;
    expect(new Headers(init.headers).has("Authorization")).toBe(false);
    expect(new Headers(init.headers).has("X-Agentrix-CSRF")).toBe(false);
  });

  it("obtains CSRF from the existing operator session for mutations", async () => {
    sessionMock.mockResolvedValue({ csrf_token: "a".repeat(64), expires_at: "2030-01-01T00:00:00Z" });
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify({ items: [] }), { status: 200 }));
    await evaluationLabApi.createDataset({ name: "one", cases: [{ case_id: "c1", input: "question" }] });
    expect(sessionMock).toHaveBeenCalledOnce();
    expect(fetchMock).toHaveBeenCalledWith("/api/v1/evaluation-lab/datasets", expect.objectContaining({ method: "POST", credentials: "include" }));
    const headers = new Headers((fetchMock.mock.calls[0]?.[1] as RequestInit).headers);
    expect(headers.get("X-Agentrix-CSRF")).toBe("a".repeat(64));
    expect(headers.get("Content-Type")).toBe("application/json");
  });

  it("preserves rubric descriptions when creating or versioning a rubric", async () => {
    sessionMock.mockResolvedValue({ csrf_token: "c".repeat(64), expires_at: "2030-01-01T00:00:00Z" });
    const saved = (version: number) => new Response(JSON.stringify({
      rubric_id: "rubric-1", version, name: "Quality", definition: { description: "Checks grounded answers.", criteria: [], pass_threshold: 70, judge_instructions: "Score it.", require_evidence: true }, created_at: "2030-01-01T00:00:00Z",
    }), { status: 201 });
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(saved(1)).mockResolvedValueOnce(saved(2));
    const body = { name: "Quality", description: "Checks grounded answers.", criteria: [], pass_threshold: 70, judge_instructions: "Score it." };

    await evaluationLabApi.createRubric(body);
    await evaluationLabApi.createRubricVersion("rubric-1", body);

    expect(JSON.parse(String((fetchMock.mock.calls[0]?.[1] as RequestInit).body))).toMatchObject({ description: body.description });
    expect(JSON.parse(String((fetchMock.mock.calls[1]?.[1] as RequestInit).body))).toMatchObject({ description: body.description });
  });

  it("fails closed when the operator session or service request fails", async () => {
    sessionMock.mockRejectedValue(new Error("session unavailable"));
    await expect(evaluationLabApi.archiveDataset("dataset")).rejects.toMatchObject({ code: "operator_session_unavailable" });
    sessionMock.mockResolvedValue({ csrf_token: "b".repeat(64), expires_at: "2030-01-01T00:00:00Z" });
    vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify({ error: { code: "DATASET_ARCHIVED", message: "archived" } }), { status: 409 }));
    await expect(evaluationLabApi.createDatasetVersion("dataset", [{ case_id: "x", input: "x" }])).rejects.toMatchObject({ status: 409, code: "DATASET_ARCHIVED" });
  });
});
