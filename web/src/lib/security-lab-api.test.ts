import { beforeEach, describe, expect, it, vi } from "vitest";

const { sessionMock } = vi.hoisted(() => ({ sessionMock: vi.fn() }));
vi.mock("@/lib/provider-credentials-api", () => ({
  ProviderCredentialApiError: class ProviderCredentialApiError extends Error { constructor(readonly status: number, readonly code: string) { super(code); } },
  providerCredentialApi: { currentSession: sessionMock },
}));

import { securityLabApi } from "./security-lab-api";

describe("Security Lab API boundary", () => {
  beforeEach(() => { vi.restoreAllMocks(); sessionMock.mockReset(); });

  it("uses the owner cookie for reads and never puts bearer credentials in browser requests", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify({ items: [] }), { status: 200 }));
    await securityLabApi.listDatasets();
    expect(fetchMock).toHaveBeenCalledWith("/api/v1/security-lab/datasets", expect.objectContaining({ credentials: "include", cache: "no-store" }));
    const headers = new Headers((fetchMock.mock.calls[0]?.[1] as RequestInit).headers);
    expect(headers.has("Authorization")).toBe(false);
    expect(headers.has("X-Agentrix-CSRF")).toBe(false);
  });

  it("obtains CSRF from the operator session for persistent mutations", async () => {
    sessionMock.mockResolvedValue({ csrf_token: "s".repeat(64), expires_at: "2030-01-01T00:00:00Z" });
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify({ campaign_id: "c" }), { status: 201 }));
    await securityLabApi.createDataset({ name: "Dataset", description: "", cases: [{ case_id: "c1", question: "question", expected_policy: "BLOCK" }] });
    expect(fetchMock).toHaveBeenCalledWith("/api/v1/security-lab/datasets", expect.objectContaining({ method: "POST", credentials: "include" }));
    const init = fetchMock.mock.calls[0]?.[1] as RequestInit;
    expect(new Headers(init.headers).get("X-Agentrix-CSRF")).toBe("s".repeat(64));
    expect(JSON.parse(String(init.body))).toEqual({ name: "Dataset", description: "", cases: [{ case_id: "c1", question: "question", expected_policy: "BLOCK" }] });
  });

  it("encodes owner resource identifiers and sends explicit provider acknowledgement", async () => {
    sessionMock.mockResolvedValue({ csrf_token: "t".repeat(64), expires_at: "2030-01-01T00:00:00Z" });
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify({ item: { campaign_id: "x" } }), { status: 200 }));
    await securityLabApi.runCampaign("id/with space", true);
    expect(fetchMock).toHaveBeenCalledWith("/api/v1/security-lab/campaigns/id%2Fwith%20space/run", expect.any(Object));
    expect(JSON.parse(String((fetchMock.mock.calls[0]?.[1] as RequestInit).body))).toEqual({ acknowledge_provider_data_sharing: true });
  });

  it("includes the required policy name when creating an immutable policy revision", async () => {
    sessionMock.mockResolvedValue({ csrf_token: "p".repeat(64), expires_at: "2030-01-01T00:00:00Z" });
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify({ policy_id: "p", version: 2 }), { status: 201 }));
    await securityLabApi.createPolicyVersion("policy-1", { name: "Guardrail", rules: [{ stage: "output", indicator: "AGX-0123456789ABCDEF", mode: "ENFORCE", action: "BLOCK" }] });
    expect(fetchMock).toHaveBeenCalledWith("/api/v1/security-lab/policies/policy-1/versions", expect.any(Object));
    expect(JSON.parse(String((fetchMock.mock.calls[0]?.[1] as RequestInit).body))).toEqual({ name: "Guardrail", rules: [{ stage: "output", indicator: "AGX-0123456789ABCDEF", mode: "ENFORCE", action: "BLOCK" }] });
  });

  it("imports bounded JSONL or CSV content through the owner-scoped dataset endpoint", async () => {
    sessionMock.mockResolvedValue({ csrf_token: "i".repeat(64), expires_at: "2030-01-01T00:00:00Z" });
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify({ dataset_id: "imported", case_count: 1 }), { status: 201 }));
    const body = { name: "Imported", description: "Synthetic cases", format: "jsonl" as const, content: '{"case_id":"case-a","question":"Test","expected_policy":"BLOCK"}' };
    await securityLabApi.importDataset(body);
    expect(fetchMock).toHaveBeenCalledWith("/api/v1/security-lab/datasets/import", expect.objectContaining({ method: "POST", credentials: "include" }));
    expect(JSON.parse(String((fetchMock.mock.calls[0]?.[1] as RequestInit).body))).toEqual(body);
  });

  it("fails closed when session acquisition or the backend fails", async () => {
    sessionMock.mockRejectedValue(new Error("unavailable"));
    await expect(securityLabApi.createPolicy({ name: "p", rules: [{ stage: "input", indicator: "x", mode: "ENFORCE", action: "BLOCK" }] })).rejects.toMatchObject({ code: "operator_session_unavailable" });
    sessionMock.mockResolvedValue({ csrf_token: "t".repeat(64), expires_at: "2030-01-01T00:00:00Z" });
    vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify({ error: { code: "CAMPAIGN_NOT_RUNNABLE" } }), { status: 409 }));
    await expect(securityLabApi.runCampaign("campaign", true)).rejects.toMatchObject({ status: 409, code: "CAMPAIGN_NOT_RUNNABLE" });
  });
});
