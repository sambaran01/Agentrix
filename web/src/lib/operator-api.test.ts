import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import { operatorApi, OperatorApiError } from "@/lib/operator-api";

const token = `agx_op_v1_${"a".repeat(64)}`;

afterEach(() => vi.unstubAllGlobals());

describe("operator-only API boundary", () => {
  it("attaches the credential only to the explicitly selected approval call and disables browser persistence", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ items: [], limit: 50, offset: 0 }),
    });
    vi.stubGlobal("fetch", fetchMock);

    await operatorApi.listPending(token);

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/v1/approvals?limit=50&offset=0");
    expect(init.headers).toEqual({ Accept: "application/json", Authorization: `Bearer ${token}` });
    expect(init.credentials).toBe("omit");
    expect(init.cache).toBe("no-store");
    expect(url).not.toContain(token);
  });

  it("does not attach operator credentials to ordinary console APIs", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ service: "agentrix-coordinator", version: "0.1.0" }),
    });
    vi.stubGlobal("fetch", fetchMock);

    await api.getVersion();

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/version");
    expect(init.headers).toEqual({ Accept: "application/json" });
    expect(init.headers).not.toHaveProperty("Authorization");
  });

  it("uses an explicit bounded status filter for the persisted approval history", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ items: [], limit: 50, offset: 0 }),
    });
    vi.stubGlobal("fetch", fetchMock);

    await operatorApi.listApprovals(token, "ALL", 50, 100);

    const [url] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/v1/approvals?status=ALL&limit=50&offset=100");
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("preserves a null policy for legacy workflows in policy evidence", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ workflow_id: "workflow-1", policy: null }),
    });
    vi.stubGlobal("fetch", fetchMock);

    await expect(operatorApi.getPolicyEvidence(token, "workflow-1")).resolves.toEqual({
      workflow_id: "workflow-1",
      policy: null,
    });
  });

  it("makes one decision POST and redacts echoed response bodies from errors", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: false,
      status: 503,
      json: async () => ({ error: { code: token, message: token } }),
    });
    vi.stubGlobal("fetch", fetchMock);

    const failure = operatorApi.approve(token, "approval-1", {
      decision_id: "decision-1",
      expected_version: 1,
    });
    await expect(failure).rejects.toMatchObject({ status: 503, code: null });

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const error = await failure.catch((caught: unknown) => caught);
    expect(error).toBeInstanceOf(OperatorApiError);
    expect((error as Error).message).not.toContain(token);
  });

  it("does not send malformed credentials and bounds pagination", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);

    await expect(operatorApi.listPending("not-a-token")).rejects.toMatchObject({ status: 401 });
    expect(() => operatorApi.listPending(token, 101, 0)).toThrow(RangeError);
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
