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

  it("fails closed when the operator session or service request fails", async () => {
    sessionMock.mockRejectedValue(new Error("session unavailable"));
    await expect(evaluationLabApi.archiveDataset("dataset")).rejects.toMatchObject({ code: "operator_session_unavailable" });
    sessionMock.mockResolvedValue({ csrf_token: "b".repeat(64), expires_at: "2030-01-01T00:00:00Z" });
    vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify({ error: { code: "DATASET_ARCHIVED", message: "archived" } }), { status: 409 }));
    await expect(evaluationLabApi.createDatasetVersion("dataset", [{ case_id: "x", input: "x" }])).rejects.toMatchObject({ status: 409, code: "DATASET_ARCHIVED" });
  });
});
