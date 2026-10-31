import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";

import { ProviderCredentialApiError, providerCredentialApi, type ProviderCredentialMetadata, type ProviderSession } from "@/lib/provider-credentials-api";
import type { StudioProviderSummary } from "@/lib/studio-api";

const TOKEN_PATTERN = /^agx_op_v1_[0-9a-f]{64}$/;
const PROVIDERS = [
  ["groq", "GroqCloud"],
  ["openai", "OpenAI"],
  ["anthropic", "Anthropic"],
  ["gemini", "Google Gemini"],
  ["openrouter", "OpenRouter"],
] as const;

function providerName(id: string): string {
  return PROVIDERS.find(([providerId]) => providerId === id)?.[1] ?? id;
}

function safeMessage(error: unknown): string {
  if (!(error instanceof ProviderCredentialApiError)) return "The credential request could not be completed.";
  switch (error.code.toLowerCase()) {
    case "operator_unauthorized": return "Local operator authentication expired or was rejected. Unlock provider management again.";
    case "credential_store_unavailable": return "Encrypted credential storage is unavailable. Check the coordinator key and PostgreSQL health.";
    case "invalid_api_key": return "GroqCloud rejected this credential. Replace the API key and retry.";
    case "provider_unreachable": return "GroqCloud could not be reached. Check the network connection and retry.";
    case "provider_rate_limited": return "GroqCloud rate limited the metadata request. Wait briefly before retrying.";
    case "provider_timeout": case "provider_check_timeout": return "The provider check timed out. Retry when the endpoint is responsive.";
    case "model_unavailable": return "The credential authenticated, but this model is not available to the account.";
    case "verification_unsupported": return "Authenticated metadata verification is not supported for this provider.";
    case "csrf_required": return "The local session expired. Unlock provider management again.";
    case "not_found": return "That provider credential is no longer available to this local operator.";
    case "invalid_request": return "Check the provider, model identifier, and required fields.";
    default: return "The coordinator could not complete this request. No secret value is shown here.";
  }
}

function verificationMessage(code: string | null): string | null {
  if (!code) return null;
  return safeMessage(new ProviderCredentialApiError(200, code));
}

function displayTime(value: string): string {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "Time unavailable" : date.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

function credentialStatus(credential: ProviderCredentialMetadata): string {
  if (credential.verification_level === "model_available") return "Authenticated · model available";
  if (credential.verification_level === "inference_verified") return "Inference verified";
  if (credential.verification_level === "authenticated") return "Authenticated · model unavailable";
  if (credential.verification_level === "reachable") return "Provider reachable";
  return credential.status === "unavailable" ? "Unavailable" : "Configured · not verified";
}

export function CredentialManager({ providers, addRequested, onAddHandled }: {
  providers: StudioProviderSummary[];
  addRequested: boolean;
  onAddHandled: () => void;
}) {
  const [tokenDraft, setTokenDraft] = useState("");
  const [session, setSession] = useState<ProviderSession | null>(null);
  const [credentials, setCredentials] = useState<ProviderCredentialMetadata[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [unlockOpen, setUnlockOpen] = useState(false);
  const [dialog, setDialog] = useState<ProviderCredentialMetadata | "new" | null>(null);
  const [providerId, setProviderId] = useState<(typeof PROVIDERS)[number][0]>("groq");
  const [displayName, setDisplayName] = useState("");
  const [modelId, setModelId] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [showKey, setShowKey] = useState(false);
  const [saving, setSaving] = useState(false);
  const [verifyingId, setVerifyingId] = useState<string | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);

  const savedModelOptions = useMemo(() => {
    const current = providers.find((provider) => provider.provider_id === providerId);
    return current?.model_ids ?? [];
  }, [providerId, providers]);

  const refresh = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const page = await providerCredentialApi.list();
      setCredentials(page.credentials);
    } catch (cause) {
      if (cause instanceof ProviderCredentialApiError && cause.status === 401) {
        setSession(null);
        setCredentials([]);
      }
      setError(safeMessage(cause));
    } finally { setLoading(false); }
  }, []);

  useEffect(() => {
    let current = true;
    void providerCredentialApi.currentSession().then(async (activeSession) => {
      if (!current) return;
      setSession(activeSession);
      await refresh();
    }).catch(() => {
      if (current) setSession(null);
    }).finally(() => {
      if (current) setLoading(false);
    });
    return () => { current = false; };
  }, [refresh]);

  const activeDialog = dialog ?? (addRequested && session ? "new" : null);
  const unlockDialog = unlockOpen || (addRequested && !session && !loading);

  function openEdit(credential: ProviderCredentialMetadata) {
    setDialog(credential);
    setProviderId(credential.provider_id);
    setDisplayName(credential.display_name);
    setModelId(credential.model_id);
    setApiKey("");
    setShowKey(false);
    setConfirmDelete(false);
    setError("");
  }

  async function unlock(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!TOKEN_PATTERN.test(tokenDraft)) {
      setError("Enter the locally provisioned operator credential. Loopback access alone does not authorize provider management.");
      return;
    }
    setSaving(true);
    setError("");
    const token = tokenDraft;
    setTokenDraft("");
    try {
      const activeSession = await providerCredentialApi.startSession(token);
      setSession(activeSession);
      setUnlockOpen(false);
      if (addRequested) setDialog("new");
      onAddHandled();
      await refresh();
    } catch (cause) {
      setError(safeMessage(cause));
    } finally { setSaving(false); }
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!session || saving) return;
    const editing = activeDialog !== "new" && activeDialog !== null ? activeDialog : null;
    setSaving(true);
    setError("");
    try {
      if (editing) {
        await providerCredentialApi.update(session.csrf_token, editing.id, {
          display_name: displayName.trim(), model_id: modelId.trim(), ...(apiKey ? { api_key: apiKey } : {}),
        });
      } else {
        await providerCredentialApi.create(session.csrf_token, {
          provider_id: providerId, display_name: displayName.trim(), model_id: modelId.trim(), api_key: apiKey,
        });
      }
      setApiKey("");
      setDialog(null);
      onAddHandled();
      await refresh();
    } catch (cause) {
      if (cause instanceof ProviderCredentialApiError && cause.status === 401) {
        setSession(null);
        setCredentials([]);
      }
      setError(safeMessage(cause));
    } finally { setSaving(false); }
  }

  async function verify(credential: ProviderCredentialMetadata) {
    if (!session || verifyingId) return;
    setVerifyingId(credential.id);
    setError("");
    try {
      const result = await providerCredentialApi.verify(session.csrf_token, credential.id);
      setCredentials((rows) => rows.map((row) => row.id === credential.id ? {
        ...row,
        status: result.status,
        verification_level: result.verification_level,
        last_error_code: result.error_code,
        last_verified_at: result.last_verified_at,
      } : row));
    } catch (cause) {
      if (cause instanceof ProviderCredentialApiError && cause.status === 401) {
        setSession(null);
        setCredentials([]);
      }
      setError(safeMessage(cause));
    } finally { setVerifyingId(null); }
  }

  async function removeCredential() {
    if (!session || activeDialog === null || activeDialog === "new" || saving) return;
    setSaving(true);
    setError("");
    try {
      await providerCredentialApi.remove(session.csrf_token, activeDialog.id);
      setDialog(null);
      onAddHandled();
      setApiKey("");
      await refresh();
    } catch (cause) {
      if (cause instanceof ProviderCredentialApiError && cause.status === 401) {
        setSession(null);
        setCredentials([]);
      }
      setError(safeMessage(cause));
    } finally { setSaving(false); }
  }

  function closeDialog() {
    setDialog(null);
    setApiKey("");
    setError("");
    onAddHandled();
  }

  async function lock() {
    const active = session;
    setSession(null);
    setCredentials([]);
    setDialog(null);
    onAddHandled();
    setApiKey("");
    setTokenDraft("");
    setError("");
    if (active) {
      try { await providerCredentialApi.endSession(active.csrf_token); }
      catch { /* local UI locks immediately even when the coordinator is unavailable */ }
    }
  }

  return (
    <section className="credential-manager panel" aria-labelledby="saved-providers-title">
      <header className="credential-manager__header">
        <div><p className="credential-manager__eyebrow">Bring your own key</p><h2 id="saved-providers-title">Your providers</h2><p>Provider keys are encrypted by the local coordinator and never returned to Studio.</p></div>
        {session ? <button className="button button--quiet" type="button" onClick={() => void lock()}>Lock provider management</button> : <button className="button button--quiet" type="button" onClick={() => setUnlockOpen(true)}>Unlock provider management</button>}
      </header>
      {loading ? <p role="status">Checking local provider session…</p> : null}
      {!loading && session && credentials.length === 0 ? <div className="credential-manager__empty"><strong>No models connected yet</strong><span>Add a provider to start configuring agent workflows.</span></div> : null}
      {session && credentials.length > 0 ? <div className="credential-manager__grid">{credentials.map((credential) => (
        <article className="credential-card" key={credential.id} aria-label={`${providerName(credential.provider_id)} saved credential`}>
          <div><p className="credential-manager__eyebrow">{providerName(credential.provider_id)}</p><h3>{credential.display_name}</h3></div>
          <p className="credential-card__model"><span>Model</span><code>{credential.model_id}</code></p>
          <p className="credential-card__status"><span className={credential.verification_level === "model_available" ? "is-verified" : "is-unverified"}>{credentialStatus(credential)}</span><small>{credential.last_verified_at ? `Last checked ${displayTime(credential.last_verified_at)}` : "No successful metadata verification"}</small></p>
          {credential.last_error_code ? <p className="credential-manager__error" role="status">{verificationMessage(credential.last_error_code)}</p> : null}
          <div className="credential-card__actions"><button className="button button--quiet" type="button" onClick={() => openEdit(credential)}>Manage</button><button className="button button--quiet" type="button" disabled={verifyingId !== null || credential.provider_id !== "groq"} title={credential.provider_id === "groq" ? "Checks authentication and model availability only. No inference call is sent." : "Authenticated metadata verification is not supported for this provider yet."} onClick={() => void verify(credential)}>{verifyingId === credential.id ? "Checking…" : "Test connection"}</button></div>
        </article>
      ))}</div> : null}
      {error ? <p className="credential-manager__error" role="alert">{error}</p> : null}

      {unlockDialog ? (
        <div className="credential-dialog-backdrop">
          <section className="credential-dialog panel" role="dialog" aria-modal="true" aria-labelledby="provider-unlock-title">
            <header><div><p className="credential-manager__eyebrow">Local security</p><h2 id="provider-unlock-title">Unlock provider management</h2></div><button className="button button--quiet" type="button" onClick={() => { setUnlockOpen(false); setTokenDraft(""); onAddHandled(); }}>Close</button></header>
            <form onSubmit={(event) => void unlock(event)} noValidate>
              <label>Local operator credential<input type="password" autoComplete="off" spellCheck={false} maxLength={128} value={tokenDraft} onChange={(event) => setTokenDraft(event.target.value)} /></label>
              <p className="credential-dialog__note">This is the local Agentrix access credential, not a provider API key. It creates a 30-minute HttpOnly session protected by a CSRF token. The credential is not stored in browser storage.</p>
              {error ? <p className="credential-manager__error" role="alert">{error}</p> : null}
              <div className="credential-dialog__actions"><button className="button button--primary" type="submit" disabled={saving || !tokenDraft}>{saving ? "Unlocking…" : "Unlock"}</button></div>
            </form>
          </section>
        </div>
      ) : null}

      {activeDialog && session ? (
        <div className="credential-dialog-backdrop">
          <section className="credential-dialog panel" role="dialog" aria-modal="true" aria-labelledby="credential-dialog-title">
            <header><div><p className="credential-manager__eyebrow">Provider setup</p><h2 id="credential-dialog-title">{activeDialog === "new" ? "Add provider" : `Manage ${activeDialog.display_name}`}</h2></div><button className="button button--quiet" type="button" onClick={closeDialog}>Close</button></header>
            <form onSubmit={(event) => void save(event)} noValidate>
              <label>Provider<select value={providerId} disabled={activeDialog !== "new"} onChange={(event) => { setProviderId(event.currentTarget.value as typeof providerId); setModelId(""); }}>
                {PROVIDERS.map(([id, label]) => <option value={id} key={id}>{label}</option>)}
              </select></label>
              <label>Display name<input value={displayName} maxLength={100} onChange={(event) => setDisplayName(event.currentTarget.value)} required /></label>
              <label>Model identifier<input list={`models-${providerId}`} value={modelId} maxLength={200} onChange={(event) => setModelId(event.currentTarget.value)} placeholder="Select or enter model name" required /><datalist id={`models-${providerId}`}>{savedModelOptions.map((model) => <option value={model} key={model} />)}</datalist></label>
              <label>{activeDialog === "new" ? "API key" : "Replace API key (optional)"}
                <span className="credential-key-input"><input type={showKey ? "text" : "password"} autoComplete="new-password" spellCheck={false} maxLength={4096} value={apiKey} onChange={(event) => setApiKey(event.currentTarget.value)} required={activeDialog === "new"} /><button type="button" className="button button--quiet" onClick={() => setShowKey((value) => !value)}>{showKey ? "Hide" : "Show"}</button></span>
              </label>
              <p className="credential-dialog__note">The key is sent only to the loopback coordinator, encrypted before PostgreSQL storage, and never shown again. This development connection uses localhost HTTP, not TLS; do not expose it to a network.</p>
              {error ? <p className="credential-manager__error" role="alert">{error}</p> : null}
              <div className="credential-dialog__actions">
                <button className="button button--primary" type="submit" disabled={saving || !displayName.trim() || !modelId.trim() || (activeDialog === "new" && !apiKey)}>{saving ? "Saving encrypted credential…" : "Save provider"}</button>
                {activeDialog !== "new" ? <button className="button button--quiet" type="button" disabled={saving} onClick={() => setConfirmDelete(true)}>Remove</button> : null}
              </div>
            </form>
            {confirmDelete ? <div className="credential-delete-confirm" role="alertdialog" aria-label="Confirm provider removal"><p>Remove this encrypted provider credential? This cannot be undone.</p><button className="button button--quiet" type="button" disabled={saving} onClick={() => void removeCredential()}>Confirm remove</button><button className="button button--quiet" type="button" onClick={() => setConfirmDelete(false)}>Keep provider</button></div> : null}
          </section>
        </div>
      ) : null}
    </section>
  );
}
