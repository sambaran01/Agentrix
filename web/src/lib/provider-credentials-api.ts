export interface ProviderCredentialMetadata {
  id: string;
  provider_id: "openai" | "groq" | "anthropic" | "gemini" | "openrouter";
  display_name: string;
  model_id: string;
  status: "configured" | "verified" | "unavailable";
  verification_level: "configured" | "reachable" | "authenticated" | "model_available" | "inference_verified";
  last_error_code: string | null;
  created_at: string;
  updated_at: string;
  last_verified_at: string | null;
  has_credential: true;
}

export interface ProviderCredentialPage { credentials: ProviderCredentialMetadata[] }
export interface ProviderSession { csrf_token: string; expires_at: string }
export interface ProviderCredentialVerification {
  status: "configured" | "verified" | "unavailable";
  verification_level: ProviderCredentialMetadata["verification_level"];
  model_available: boolean;
  last_verified_at: string | null;
  error_code: string | null;
}

const API_PREFIX = "/api/v1/provider-credentials";
const SESSION_PATH = "/api/v1/provider-sessions";
const TOKEN_PATTERN = /^agx_op_v1_[0-9a-f]{64}$/;
const ID_PATTERN = /^[0-9a-f-]{36}$/i;
const CSRF_PATTERN = /^[0-9a-f]{64}$/;

export class ProviderCredentialApiError extends Error {
  constructor(readonly status: number, readonly code: string) {
    super(`Provider credential request failed (${status || "network"})`);
    this.name = "ProviderCredentialApiError";
  }
}

function validateId(id: string): void {
  if (!ID_PATTERN.test(id)) throw new ProviderCredentialApiError(400, "invalid_request");
}

async function request<T>(url: string, method: "GET" | "POST" | "PUT" | "DELETE", body?: unknown, csrfToken?: string, bearer?: string): Promise<T> {
  if (csrfToken !== undefined && !CSRF_PATTERN.test(csrfToken)) throw new ProviderCredentialApiError(403, "csrf_required");
  let response: Response;
  try {
    response = await fetch(url, {
      method,
      headers: {
        Accept: "application/json",
        ...(bearer === undefined ? {} : { Authorization: `Bearer ${bearer}` }),
        ...(csrfToken === undefined ? {} : { "X-Agentrix-CSRF": csrfToken }),
        ...(body === undefined ? {} : { "Content-Type": "application/json" }),
      },
      credentials: "include",
      cache: "no-store",
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    });
  } catch {
    throw new ProviderCredentialApiError(0, "coordinator_unavailable");
  }
  if (!response.ok) {
    let code = response.status === 401 ? "operator_unauthorized" : "request_failed";
    try {
      const payload: unknown = await response.json();
      if (payload && typeof payload === "object" && "error" in payload) {
        const error = payload.error;
        if (error && typeof error === "object" && "code" in error && typeof error.code === "string" && /^[a-z0-9_]{1,64}$/i.test(error.code)) code = error.code;
      }
    } catch { /* use a stable status-based code */ }
    throw new ProviderCredentialApiError(response.status, code);
  }
  if (response.status === 204) return undefined as T;
  try { return await response.json() as T; }
  catch { throw new ProviderCredentialApiError(response.status, "invalid_response"); }
}

function validateSession(value: unknown): ProviderSession {
  if (!value || typeof value !== "object" || !("csrf_token" in value) || !("expires_at" in value)) throw new ProviderCredentialApiError(0, "invalid_response");
  const session = value as Record<string, unknown>;
  if (typeof session.csrf_token !== "string" || !CSRF_PATTERN.test(session.csrf_token) || typeof session.expires_at !== "string") throw new ProviderCredentialApiError(0, "invalid_response");
  return { csrf_token: session.csrf_token, expires_at: session.expires_at };
}

function metadata(value: unknown): ProviderCredentialMetadata {
  if (!value || typeof value !== "object" || Array.isArray(value)) throw new ProviderCredentialApiError(0, "invalid_response");
  const raw = value as Record<string, unknown>;
  if (["api_key", "secret", "plaintext", "ciphertext", "nonce"].some((field) => field in raw)) throw new ProviderCredentialApiError(0, "invalid_response");
  const providers = ["openai", "groq", "anthropic", "gemini", "openrouter"];
  const statuses = ["configured", "verified", "unavailable"];
  const verificationLevels = ["configured", "reachable", "authenticated", "model_available", "inference_verified"];
  if (typeof raw.id !== "string" || !ID_PATTERN.test(raw.id)
    || typeof raw.provider_id !== "string" || !providers.includes(raw.provider_id)
    || typeof raw.display_name !== "string" || typeof raw.model_id !== "string"
    || typeof raw.status !== "string" || !statuses.includes(raw.status)
    || typeof raw.verification_level !== "string" || !verificationLevels.includes(raw.verification_level)
    || (raw.last_error_code !== null && typeof raw.last_error_code !== "string")
    || typeof raw.created_at !== "string" || typeof raw.updated_at !== "string"
    || (raw.last_verified_at !== null && typeof raw.last_verified_at !== "string")
    || raw.has_credential !== true) throw new ProviderCredentialApiError(0, "invalid_response");
  return {
    id: raw.id,
    provider_id: raw.provider_id as ProviderCredentialMetadata["provider_id"],
    display_name: raw.display_name,
    model_id: raw.model_id,
    status: raw.status as ProviderCredentialMetadata["status"],
    verification_level: raw.verification_level as ProviderCredentialMetadata["verification_level"],
    last_error_code: raw.last_error_code as string | null,
    created_at: raw.created_at,
    updated_at: raw.updated_at,
    last_verified_at: raw.last_verified_at,
    has_credential: true,
  };
}

function page(value: unknown): ProviderCredentialPage {
  if (!value || typeof value !== "object" || Array.isArray(value) || !Array.isArray((value as { credentials?: unknown }).credentials)) throw new ProviderCredentialApiError(0, "invalid_response");
  return { credentials: (value as { credentials: unknown[] }).credentials.map(metadata) };
}

export const providerCredentialApi = {
  startSession(operatorToken: string): Promise<ProviderSession> {
    if (!TOKEN_PATTERN.test(operatorToken)) return Promise.reject(new ProviderCredentialApiError(401, "operator_unauthorized"));
    return request<unknown>(SESSION_PATH, "POST", undefined, undefined, operatorToken).then(validateSession);
  },
  currentSession(): Promise<ProviderSession> {
    return request<unknown>(SESSION_PATH, "GET").then(validateSession);
  },
  endSession(csrfToken: string): Promise<void> {
    return request(SESSION_PATH, "DELETE", undefined, csrfToken);
  },
  list(): Promise<ProviderCredentialPage> {
    return request<unknown>(API_PREFIX, "GET").then(page);
  },
  create(csrfToken: string, body: { provider_id: string; display_name: string; model_id: string; api_key: string }): Promise<ProviderCredentialMetadata> {
    return request<unknown>(API_PREFIX, "POST", body, csrfToken).then(metadata);
  },
  update(csrfToken: string, id: string, body: { display_name: string; model_id: string; api_key?: string }): Promise<ProviderCredentialMetadata> {
    validateId(id);
    return request<unknown>(`${API_PREFIX}/${encodeURIComponent(id)}`, "PUT", body, csrfToken).then(metadata);
  },
  remove(csrfToken: string, id: string): Promise<void> {
    validateId(id);
    return request(`${API_PREFIX}/${encodeURIComponent(id)}`, "DELETE", undefined, csrfToken);
  },
  verify(csrfToken: string, id: string): Promise<ProviderCredentialVerification> {
    validateId(id);
    return request(`${API_PREFIX}/${encodeURIComponent(id)}/verify`, "POST", undefined, csrfToken);
  },
};
