import { afterEach, describe, expect, it, vi } from "vitest";
import { providerCredentialApi } from "@/lib/provider-credentials-api";

const token = `agx_op_v1_${"a".repeat(64)}`;
const csrf = "b".repeat(64);
const id = "a6ee7f7f-65d4-46bf-8b38-725971b65fc5";
const metadata = {
  id, provider_id: "groq", display_name: "local", model_id: "openai/gpt-oss-120b",
  status: "configured", verification_level: "configured", last_error_code: null,
  created_at: "2026-10-31T00:00:00Z", updated_at: "2026-10-31T00:00:00Z",
  last_verified_at: null, has_credential: true,
};

describe("local session provider credential API", () => {
  afterEach(() => vi.restoreAllMocks());

  it("exchanges the operator token for an HttpOnly-cookie session without persisting the token", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify({ csrf_token: csrf, expires_at: "2026-10-31T00:30:00Z" }), { status: 201 }));
    const result = await providerCredentialApi.startSession(token);
    expect(result.csrf_token).toBe(csrf);
    expect(fetchMock).toHaveBeenCalledWith("/api/v1/provider-sessions", expect.objectContaining({
      method: "POST", credentials: "include", cache: "no-store",
      headers: expect.objectContaining({ Authorization: `Bearer ${token}` }),
    }));
    expect(localStorage.length).toBe(0);
    expect(sessionStorage.length).toBe(0);
  });

  it("uses the HttpOnly session cookie plus CSRF header for secret writes", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify(metadata), { status: 201 }));
    const result = await providerCredentialApi.create(csrf, {
      provider_id: "groq", display_name: "local", model_id: "openai/gpt-oss-120b", api_key: "synthetic-test-key",
    });
    expect(result).not.toHaveProperty("api_key");
    expect(fetchMock).toHaveBeenCalledWith("/api/v1/provider-credentials", expect.objectContaining({
      method: "POST", credentials: "include", cache: "no-store",
      headers: expect.objectContaining({ "X-Agentrix-CSRF": csrf }),
      body: expect.stringContaining("synthetic-test-key"),
    }));
    expect((fetchMock.mock.calls[0]?.[1]?.headers as Record<string, string>).Authorization).toBeUndefined();
  });

  it("sends credential verification as metadata-only session action", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify({
      status: "verified", verification_level: "model_available", model_available: true,
      last_verified_at: "2026-10-31T00:00:00Z", error_code: null,
    }), { status: 200 }));
    const result = await providerCredentialApi.verify(csrf, id);
    expect(result.verification_level).toBe("model_available");
    expect(fetchMock).toHaveBeenCalledWith(`/api/v1/provider-credentials/${id}/verify`, expect.objectContaining({
      method: "POST", credentials: "include", headers: expect.objectContaining({ "X-Agentrix-CSRF": csrf }),
    }));
  });

  it("rejects malformed operator or CSRF credentials before a request", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch");
    await expect(providerCredentialApi.startSession("invalid")).rejects.toMatchObject({ status: 401 });
    await expect(providerCredentialApi.create("bad", { provider_id: "groq", display_name: "x", model_id: "m", api_key: "x" })).rejects.toMatchObject({ status: 403 });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("surfaces only the sanitized server code and rejects secret-bearing metadata", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(new Response(JSON.stringify({ error: { code: "credential_store_unavailable", message: "secret leaked in upstream detail" } }), { status: 503 }));
    await expect(providerCredentialApi.list()).rejects.toMatchObject({ code: "credential_store_unavailable" });
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(new Response(JSON.stringify({ credentials: [{ ...metadata, ciphertext: "must-not-enter-UI-state" }] }), { status: 200 }));
    await expect(providerCredentialApi.list()).rejects.toMatchObject({ code: "invalid_response" });
  });
});
