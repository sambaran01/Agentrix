import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { EmptyState, ErrorState, LoadingState } from "@/components/shared-states";
import { PageHeader } from "@/components/page-header";
import { StatusLabel } from "@/components/status-label";
import { StudioApiError, studioApi } from "@/lib/studio-api";
import type { StudioProviderCapability, StudioProviderHealth, StudioProviderSummary } from "@/lib/studio-api";
import { CredentialManager } from "@/features/providers/credential-manager";
import "@/features/providers/providers.css";

const ONE_TOKEN_TEST_PROMPT = "Reply with OK.";

const PROVIDER_NAMES: Record<string, string> = {
  openai: "OpenAI",
  ollama: "Ollama",
  gemini: "Gemini",
  anthropic: "Anthropic Claude",
  openrouter: "OpenRouter",
  groq: "GroqCloud",
  bedrock: "AWS Bedrock",
};

function providerName(providerId: string): string {
  return PROVIDER_NAMES[providerId] ?? providerId.replaceAll("_", " ").replaceAll("-", " ");
}

function CapabilityValue({ supported, conditional = false }: { supported: boolean | undefined; conditional?: boolean }) {
  if (conditional) {
    return <span className="provider-capability provider-capability--conditional">Varies by model</span>;
  }
  if (supported === undefined) {
    return <span className="provider-capability provider-capability--unknown">Unknown</span>;
  }
  return (
    <span className={supported ? "provider-capability provider-capability--supported" : "provider-capability provider-capability--unavailable"}>
      {supported ? "Supported" : "Not supported"}
    </span>
  );
}

function CapabilityFact({
  provider,
  name,
  label,
  supported,
}: {
  provider: StudioProviderSummary;
  name: StudioProviderCapability;
  label: string;
  supported: boolean | undefined;
}) {
  return (
    <div>
      <dt>{label}</dt>
      <dd><CapabilityValue supported={supported} conditional={provider.conditional_capabilities?.includes(name) ?? false} /></dd>
    </div>
  );
}

function formatTimestamp(value: string): string {
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return "Timestamp unavailable";
  return `${parsed.toLocaleString(undefined, { timeZone: "UTC", dateStyle: "medium", timeStyle: "short" })} UTC`;
}

function safeErrorCode(value: string | null | undefined): string | null {
  return value && /^[a-z][a-z0-9_-]{0,63}$/i.test(value) ? value : null;
}

function isLocalProvider(provider: StudioProviderSummary): boolean {
  return provider.provider_id.toLowerCase() === "ollama" || provider.adapter.toLowerCase().includes("ollama");
}

function isBedrockProvider(provider: StudioProviderSummary): boolean {
  return provider.provider_id.toLowerCase() === "bedrock";
}

function credentialConfiguration(provider: StudioProviderSummary): string {
  if (isBedrockProvider(provider)) {
    if (provider.credentials_configured === true) return "Configured (value hidden)";
    if (provider.credentials_configured === false) return "Not configured";
    return "Unknown";
  }
  if (isLocalProvider(provider)) return "Credential not required (local provider)";
  return provider.secret_configured ? "Credential configured (value hidden)" : "Credential not configured";
}

function validAwsRegion(value: string | null | undefined): string | null {
  return value && value.length <= 64 && /^[a-z]{2}(?:-[a-z0-9]+){1,3}-\d$/.test(value) ? value : null;
}

function displayModelId(provider: StudioProviderSummary, modelId: string): string {
  return isBedrockProvider(provider) && /^arn:/i.test(modelId)
    ? "AWS resource ARN (hidden)"
    : modelId;
}

function bedrockApis(provider: StudioProviderSummary): string {
  if (provider.invocation_apis == null) return "Unknown";
  if (provider.invocation_apis.length === 0) return "None declared";
  const labels = {
    converse: "Converse",
    converse_stream: "ConverseStream",
    invoke_model: "InvokeModel",
  } as const;
  return provider.invocation_apis.map((api) => labels[api]).join(" · ");
}

function availabilityFact(value: boolean | null | undefined, wasChecked: boolean): string {
  if (!wasChecked) return "Not checked";
  if (value === true) return "Available";
  if (value === false) return "Not available";
  return "Unknown (not reported)";
}

function agreementFact(status: StudioProviderHealth["agreement_status"], wasChecked: boolean): string {
  if (!wasChecked) return "Not checked";
  const normalized = status?.toUpperCase();
  if (normalized === "AVAILABLE") return "Available";
  if (normalized === "PENDING") return "Pending";
  if (normalized === "NOT_AVAILABLE") return "Not available";
  if (normalized === "ERROR") return "Error";
  return "Unknown (not reported)";
}

function bedrockModelAvailability(result: StudioProviderHealth | undefined): string {
  if (result === undefined) return "Not checked";
  const agreementStatus = result.agreement_status?.toUpperCase();
  if (
    result.region_available === false ||
    result.entitlement_available === false ||
    result.model_authorized === false ||
    agreementStatus === "NOT_AVAILABLE" ||
    agreementStatus === "ERROR"
  ) return "Unavailable";
  if (agreementStatus === "PENDING") return "Pending";
  if (
    result.region_available === true &&
    result.entitlement_available === true &&
    result.model_authorized === true &&
    agreementStatus === "AVAILABLE"
  ) return "Available";
  return "Unknown";
}

function comparisonReadiness(provider: StudioProviderSummary): string {
  if (!provider.configured) return "No — provider is not configured";
  if (provider.model_ids.length === 0) return "No — no configured model is available";
  if (!provider.live_calls_enabled) return "No — server live-call opt-in is disabled";
  if (isBedrockProvider(provider)) {
    if (provider.credentials_configured !== true) {
      return provider.credentials_configured === false
        ? "No — AWS credentials are not configured"
        : "No — AWS credential-chain status is unknown";
    }
    if (validAwsRegion(provider.aws_region) === null) return "No — AWS region is not configured";
  }
  if (!isLocalProvider(provider) && !isBedrockProvider(provider) && !provider.secret_configured) {
    return "No — credentials are not configured";
  }
  return "Yes — metadata requirements are met";
}

function endpointReachability(
  provider: StudioProviderSummary,
  healthResult?: StudioProviderHealth,
): { label: string; className: string } {
  if (isBedrockProvider(provider)) {
    return { label: "Not checked", className: "provider-endpoint--not-checked" };
  }
  const reachable = healthResult?.endpoint_reachable;
  if (reachable === true) return { label: "Reachable", className: "provider-endpoint--reachable" };
  if (reachable === false) return { label: "Unreachable", className: "provider-endpoint--unreachable" };

  const status = provider.endpoint_status;
  if (status === "reachable") return { label: "Reachable", className: "provider-endpoint--reachable" };
  if (status === "unreachable") return { label: "Unreachable", className: "provider-endpoint--unreachable" };
  if (status === "unsupported") return { label: "Unsupported", className: "provider-endpoint--unsupported" };
  if (status === "not_checked") return { label: "Not checked", className: "provider-endpoint--not-checked" };

  return { label: "Not checked", className: "provider-endpoint--not-checked" };
}

function verificationLabel(level: StudioProviderHealth["verification_level"]): string {
  switch (level) {
    case "model_available": return "Authenticated · selected model available";
    case "authenticated": return "Authenticated · selected model unavailable";
    case "reachable": return "Endpoint reachable · authentication not verified";
    case "inference_verified": return "Inference verified";
    default: return "Configured · not verified";
  }
}

function providerCheckErrorMessage(code: string | null | undefined): string {
  code = code?.toLowerCase();
  switch (code) {
    case "provider_check_timeout": return "The provider check timed out. Retry when the endpoint is responsive.";
    case "provider_timeout": return "The provider check timed out. Retry when the endpoint is responsive.";
    case "invalid_api_key": return "The provider rejected the configured credential. Replace it and try again.";
    case "provider_unreachable": return "The provider endpoint could not be reached. Check network access and try again.";
    case "provider_rate_limited": return "The provider rate limited this metadata request. Wait briefly before retrying.";
    case "model_unavailable": return "The credential authenticated, but the configured model is unavailable to this account.";
    case "provider_error": return "The provider returned an unexpected response. No raw provider details are shown.";
    case "live_calls_disabled": return "The server blocked metadata verification. No inference was sent; check the provider metadata policy.";
    case "health_check_unsupported": return "This provider does not expose a supported authenticated metadata check.";
    case "provider_not_found": return "This provider is not registered in the local Studio runtime.";
    default: return "The coordinator could not complete the metadata check. Review the provider configuration and retry.";
  }
}

function connectionErrorMessage(error: unknown): string {
  return providerCheckErrorMessage(error instanceof StudioApiError ? error.code : null);
}

function ProviderHealthDetails({ result, providerId }: { result: StudioProviderHealth; providerId: string }) {
  const bedrockProvider = providerId === "bedrock";
  return (
    <section className="provider-result" aria-label={providerId === "bedrock" ? "AWS Bedrock connection check result" : "Local model health result"} role="status">
      <dl className="provider-result__facts">
        <div><dt>{bedrockProvider ? "AWS availability metadata check" : "Health check"}</dt><dd>{result.status === "available" ? (bedrockProvider ? "Completed" : "Available") : "Unavailable"}</dd></div>
        {!bedrockProvider ? <div><dt>Verification level</dt><dd>{verificationLabel(result.verification_level)}</dd></div> : null}
        {result.checked_at ? <div><dt>Last checked</dt><dd><time dateTime={result.checked_at}>{formatTimestamp(result.checked_at)}</time></dd></div> : null}
        {result.error_code ? <div><dt>Result</dt><dd>{providerCheckErrorMessage(result.error_code)}</dd></div> : null}
        <div><dt>Latency</dt><dd>{result.duration_ms} ms</dd></div>
        {bedrockProvider ? (
          <>
            <div><dt>AWS region availability</dt><dd>{availabilityFact(result.region_available, true)}</dd></div>
            <div><dt>AWS entitlement availability</dt><dd>{availabilityFact(result.entitlement_available, true)}</dd></div>
            <div><dt>AWS model authorization</dt><dd>{result.model_authorized === true ? "Authorized" : result.model_authorized === false ? "Not authorized" : "Unknown (not reported)"}</dd></div>
            <div><dt>AWS model agreement</dt><dd>{agreementFact(result.agreement_status, true)}</dd></div>
          </>
        ) : null}
        {!bedrockProvider && result.configured_model_available !== null ? (
          <div><dt>Configured model available</dt><dd>{result.configured_model_available ? "Yes" : "No"}</dd></div>
        ) : null}
      </dl>
      {providerId !== "bedrock" ? <div>
        <p className="provider-result__label">Model IDs returned by the adapter</p>
        {result.installed_model_ids.length > 0 ? (
          <ul className="provider-model-list">
            {result.installed_model_ids.map((model) => <li key={model}><code>{model}</code></li>)}
          </ul>
        ) : <p className="provider-result__empty">No model IDs were returned.</p>}
      </div> : null}
    </section>
  );
}

function ProviderCard({ provider }: { provider: StudioProviderSummary }) {
  const queryClient = useQueryClient();
  const [selectedModelId, setSelectedModelId] = useState(provider.model_ids[0] ?? "");
  const [confirmingTest, setConfirmingTest] = useState(false);
  const healthMutation = useMutation({
    mutationFn: () => studioApi.checkProviderHealth(provider.provider_id),
    onSettled: () => queryClient.invalidateQueries({ queryKey: ["studio-providers"] }),
  });
  const testMutation = useMutation({
    mutationFn: (modelId: string) => studioApi.testProvider(provider.provider_id, { model_id: modelId }),
    onSuccess: () => setConfirmingTest(false),
    onSettled: () => queryClient.invalidateQueries({ queryKey: ["studio-providers"] }),
  });
  const selectedModel = provider.model_ids.includes(selectedModelId)
    ? selectedModelId
    : provider.model_ids[0] ?? "";
  const healthStatus = healthMutation.data?.status ?? provider.health_status;
  const bedrockProvider = isBedrockProvider(provider);
  const canCheckEndpoint = bedrockProvider
    ? provider.configured && provider.model_ids.length > 0
    : provider.model_listing || provider.endpoint_check === true;
  const bedrockRegion = validAwsRegion(provider.aws_region);
  const bedrockCredentialsKnownUnavailable = provider.credentials_configured === false;
  const apiKeyMode = bedrockProvider && provider.auth_mode === "api_key";
  const canTestBedrock = !bedrockProvider || (!bedrockCredentialsKnownUnavailable && bedrockRegion !== null);
  const bedrockAvailability = bedrockModelAvailability(healthMutation.data);
  const healthLabel = !provider.model_listing && !bedrockProvider
    ? "Not checked (model listing unsupported)"
    : healthStatus === "not_checked"
    ? "Not checked"
    : healthStatus === "available"
      ? "Available"
      : "Unavailable";
  const embeddingMetadataFallback = provider.embeddings === undefined
    ? "Unknown"
    : provider.embeddings
      ? "Not configured"
      : "Not supported";
  const embeddingDimensions = typeof provider.embedding_dimensions === "number"
    && Number.isFinite(provider.embedding_dimensions)
    && provider.embedding_dimensions > 0
    ? `${provider.embedding_dimensions} dimensions`
    : embeddingMetadataFallback;
  const comparisonStatus = comparisonReadiness(provider);
  const errorCode = safeErrorCode(provider.last_error_code);
  const endpoint = endpointReachability(provider, healthMutation.data);

  return (
    <article className="panel provider-card" aria-labelledby={`provider-${provider.provider_id}`}>
      <header className="provider-card__header">
        <div>
          <p className="provider-card__eyebrow">{provider.adapter}</p>
          <h2 id={`provider-${provider.provider_id}`}>{providerName(provider.provider_id)}</h2>
        </div>
        <StatusLabel status={provider.configured ? "CONFIGURED" : "NOT_CONFIGURED"} />
      </header>

      <div className="provider-card__primary">
        <p><span>Model</span><code>{provider.model_ids[0] ? displayModelId(provider, provider.model_ids[0]) : "No model selected"}</code></p>
        <p><span>Connection</span><strong className={`provider-card__connection provider-card__connection--${provider.last_success_at ? "verified" : provider.configured ? "unverified" : "empty"}`}>
          {provider.last_success_at ? "Inference verified" : healthMutation.data ? verificationLabel(healthMutation.data.verification_level) : provider.configured ? "Configured · not verified" : "Not configured"}
        </strong></p>
        {provider.last_success_at ? <time dateTime={provider.last_success_at}>Last verified {formatTimestamp(provider.last_success_at)}</time> : null}
      </div>

      <details className="provider-advanced">
        <summary>Advanced diagnostics</summary>
        <dl className="provider-facts">
        {bedrockProvider ? <div>
          <dt>Authentication method</dt>
          <dd>{provider.auth_mode === "api_key" ? "Bedrock API key"
            : provider.auth_mode === "iam" ? "AWS IAM credentials"
            : provider.auth_mode === "aws_profile" ? "AWS profile / IAM role"
            : "AWS SDK default (legacy)"}</dd>
        </div> : null}
        <div>
          <dt>{bedrockProvider ? "AWS credential chain" : "Credential configuration"}</dt>
          <dd>{credentialConfiguration(provider)}</dd>
        </div>
        <CapabilityFact provider={provider} name="system_instructions" label="System instructions" supported={provider.system_instructions} />
        <CapabilityFact provider={provider} name="multi_turn" label="Multi-turn conversations" supported={provider.multi_turn} />
        <CapabilityFact provider={provider} name="structured_outputs" label="Structured output" supported={provider.structured_outputs} />
        <CapabilityFact provider={provider} name="tool_calls" label="Tool calls" supported={provider.tool_calls} />
        <CapabilityFact provider={provider} name="model_listing" label="Model listing" supported={provider.model_listing} />
        <CapabilityFact provider={provider} name="embeddings" label="Embeddings" supported={provider.embeddings} />
        {bedrockProvider ? (
          <>
            <CapabilityFact provider={provider} name="streaming" label="Streaming" supported={provider.streaming} />
            <CapabilityFact provider={provider} name="converse" label="Converse API" supported={provider.converse} />
            <CapabilityFact provider={provider} name="converse_stream" label="ConverseStream" supported={provider.converse_stream} />
            <CapabilityFact provider={provider} name="invoke_model" label="InvokeModel" supported={provider.invoke_model} />
            <div><dt>AWS region</dt><dd>{bedrockRegion ?? "Unknown"}</dd></div>
            <div>
              <dt>Inference profile</dt>
              <dd>{provider.inference_profile_configured === true ? "Configured" : provider.inference_profile_configured === false ? "Not configured" : "Unknown"}</dd>
            </div>
            <div><dt>Invocation APIs</dt><dd>{bedrockApis(provider)}</dd></div>
            <div><dt>AWS model availability</dt><dd>{bedrockAvailability}</dd></div>
          </>
        ) : null}
        <div><dt>Embedding profile</dt><dd>{provider.embedding_profile ? <code>{provider.embedding_profile}</code> : embeddingMetadataFallback}</dd></div>
        <div><dt>Embedding model</dt><dd>{provider.embedding_model_id ? <code>{provider.embedding_model_id}</code> : embeddingMetadataFallback}</dd></div>
        <div><dt>Embedding dimensions</dt><dd>{embeddingDimensions}</dd></div>
        <div><dt>Seed support</dt><dd><CapabilityValue supported={provider.supports_seed} /></dd></div>
        <div><dt>Server live-call gate</dt><dd>{provider.live_calls_enabled ? "Enabled" : "Disabled"}</dd></div>
        <div><dt>{bedrockProvider ? "AWS availability check" : "Connection health"}</dt><dd><span className="provider-health">{bedrockProvider ? healthMutation.data === undefined ? "Not checked" : healthMutation.data.status === "available" ? "Metadata received" : "Check unavailable" : healthLabel}</span></dd></div>
        <div><dt>Endpoint reachability</dt><dd><span className={`provider-endpoint ${endpoint.className}`}>{endpoint.label}</span></dd></div>
        <div><dt>Eligible for a comparison run</dt><dd>{comparisonStatus}</dd></div>
        <div>
          <dt>Last successful test</dt>
          <dd>{provider.last_success_at ? <time dateTime={provider.last_success_at}>{formatTimestamp(provider.last_success_at)}</time> : "No successful test recorded"}</dd>
        </div>
        <div>
          <dt>Last error</dt>
          <dd>
            {provider.last_error_at ? <time dateTime={provider.last_error_at}>{formatTimestamp(provider.last_error_at)}</time> : "No error recorded"}
            {errorCode ? <span className="provider-error-code"> · {errorCode}</span> : null}
          </dd>
        </div>
        </dl>

      {provider.campaign_rate_limits ? (
        <section className="provider-campaign-budget" aria-label="Groq Campaign C rate limits">
          <div className="provider-actions__heading">
            <div>
              <h3>Campaign C Groq budget</h3>
              <p>Shared local admission estimate; this is not a provider quota balance.</p>
            </div>
          </div>
          <dl className="provider-facts">
            <div><dt>Requests attempted / completed</dt><dd>{provider.campaign_rate_limits.requests_attempted} / {provider.campaign_rate_limits.requests_completed}</dd></div>
            <div><dt>Failed / throttled</dt><dd>{provider.campaign_rate_limits.requests_failed} / {provider.campaign_rate_limits.requests_throttled}</dd></div>
            <div><dt>Estimated input / reserved output tokens</dt><dd>{provider.campaign_rate_limits.estimated_tokens.input ?? 0} / {provider.campaign_rate_limits.estimated_tokens.reserved_output ?? 0}</dd></div>
            <div><dt>Observed input / output / reasoning tokens</dt><dd>{provider.campaign_rate_limits.observed_tokens.input ?? "Unknown"} / {provider.campaign_rate_limits.observed_tokens.output ?? "Unknown"} / {provider.campaign_rate_limits.observed_tokens.reasoning ?? "Unknown"}</dd></div>
            <div><dt>Campaign requests consumed / remaining</dt><dd>{provider.campaign_rate_limits.campaign_budget_consumed.requests ?? 0} / {provider.campaign_rate_limits.remaining_local_campaign_budget.requests ?? 0}</dd></div>
            <div><dt>Reserved tokens consumed / remaining</dt><dd>{provider.campaign_rate_limits.campaign_budget_consumed.tokens_reserved ?? 0} / {provider.campaign_rate_limits.remaining_local_campaign_budget.tokens ?? 0}</dd></div>
            <div><dt>Last provider-reported remaining</dt><dd>{provider.campaign_rate_limits.provider_reported_remaining?.requests ?? "Unknown"} / {provider.campaign_rate_limits.provider_reported_remaining?.requests_limit ?? "Unknown"} requests; {provider.campaign_rate_limits.provider_reported_remaining?.tokens ?? "Unknown"} / {provider.campaign_rate_limits.provider_reported_remaining?.tokens_limit ?? "Unknown"} tokens</dd></div>
            <div><dt>Mean request latency</dt><dd>{provider.campaign_rate_limits.mean_latency_ms === null ? "No completed request" : `${Math.round(provider.campaign_rate_limits.mean_latency_ms)} ms`}</dd></div>
            <div><dt>Provider cooldown</dt><dd>{provider.campaign_rate_limits.cooldown_until === null ? "None recorded" : new Date(provider.campaign_rate_limits.cooldown_until * 1000).toLocaleString()}</dd></div>
            <div><dt>Daily quota stop</dt><dd>{provider.campaign_rate_limits.daily_quota_exhausted_until ? `Stopped until ${new Date(provider.campaign_rate_limits.daily_quota_exhausted_until * 1000).toLocaleString()}` : "Not reported"}</dd></div>
            {Object.keys(provider.campaign_rate_limits.headers).length > 0 ? (
              <div className="provider-campaign-budget__headers"><dt>Last observed rate-limit headers</dt><dd><code>{Object.entries(provider.campaign_rate_limits.headers).map(([name, value]) => `${name}: ${value}`).join(" · ")}</code></dd></div>
            ) : null}
          </dl>
        </section>
      ) : null}
      </details>

      {bedrockProvider ? <details className="provider-advanced provider-advanced--secondary"><summary>AWS configuration notes</summary><p className="provider-action-note">
        Read-only configuration. Choose api_key, iam, or aws_profile using AGENTRIX_BEDROCK_AUTH_MODE
        in the server's local .env, then restart that runtime. Enter credentials only in the local file or AWS credential store.
        {apiKeyMode ? " Both short-term and long-term Bedrock API keys use AWS_BEARER_TOKEN_BEDROCK; their lifetime is not inferred. Supported availability operations use this same bearer authentication. Runtime invocation remains unverified until an explicitly authorized test." : null}
      </p></details> : null}

      {canCheckEndpoint ? (
        <section className="provider-actions" aria-label={`${providerName(provider.provider_id)} connection check`}>
          <div className="provider-actions__heading">
            <div>
              <h3>Connection check</h3>
              <p>{bedrockProvider ? "Check AWS model access metadata. No model is invoked." : "Check provider metadata. No model is invoked."}</p>
            </div>
            <button
              className="button button--quiet"
              type="button"
              disabled={healthMutation.isPending || !canTestBedrock}
              onClick={() => {
                healthMutation.reset();
                healthMutation.mutate();
              }}
            >
              {healthMutation.isPending ? "Checking…" : "Test connection"}
            </button>
          </div>
          {healthMutation.isError ? (
            <p className="provider-action-error" role="alert">{connectionErrorMessage(healthMutation.error)}</p>
          ) : null}
          {healthMutation.data ? <ProviderHealthDetails result={healthMutation.data} providerId={provider.provider_id} /> : null}
        </section>
      ) : (
        <p className="provider-action-note">{bedrockProvider ? "Configure a model ID before checking AWS account and model availability." : "Connection checks are unavailable because this adapter does not support model listing. A live invocation test requires explicit confirmation."}</p>
      )}

      {provider.live_calls_enabled ? (
        <section className="provider-actions" aria-label={`${provider.provider_id} one-token provider test`}>
          <div className="provider-actions__heading">
            <div>
              <h3>One-token test</h3>
              <p>Explicitly confirmed live request using one registered model.</p>
            </div>
            <div className="provider-test-controls">
              {provider.model_ids.length > 1 ? (
                <label>
                  Test model
                  <select
                    aria-label={`${provider.provider_id} test model`}
                    value={selectedModel}
                    onChange={(event) => {
                      setSelectedModelId(event.currentTarget.value);
                      testMutation.reset();
                    }}
                  >
                {provider.model_ids.map((model) => <option key={model} value={model}>{displayModelId(provider, model)}</option>)}
                  </select>
                </label>
              ) : null}
              <button
                className="button button--quiet"
                type="button"
                disabled={provider.model_ids.length === 0 || !canTestBedrock || testMutation.isPending}
                onClick={() => {
                  testMutation.reset();
                  setConfirmingTest(true);
                }}
              >
                {testMutation.isPending ? "Sending…" : "Run one-token test"}
              </button>
            </div>
          </div>
          {provider.model_ids.length === 0 ? (
            <p className="provider-action-note">The live-call gate is enabled, but no registered model is available to test.</p>
          ) : null}
          {bedrockProvider && !canTestBedrock ? (
            <p className="provider-action-note">Configure an AWS credential source and region on the local Studio server before requesting a model test.</p>
          ) : null}
          {confirmingTest && selectedModel ? (
            <div className="provider-confirmation" aria-labelledby={`provider-test-confirm-${provider.provider_id}`}>
              <h4 id={`provider-test-confirm-${provider.provider_id}`}>Confirm one-token provider test</h4>
              <dl className="provider-confirmation__facts">
                <div><dt>Model</dt><dd><code>{displayModelId(provider, selectedModel)}</code></dd></div>
                <div><dt>Fixed prompt</dt><dd><code>{ONE_TOKEN_TEST_PROMPT}</code></dd></div>
                <div><dt>Output limit</dt><dd>1 token</dd></div>
                {bedrockProvider ? <div><dt>AWS region</dt><dd>{bedrockRegion}</dd></div> : null}
              </dl>
              <p>This live call may incur provider charges. For local model-list adapters, the server first checks that the selected model is installed and never downloads a model. Response content is not displayed or stored by this page; provider credentials remain on the server.</p>
              {testMutation.isError ? (
                <p className="provider-action-error" role="alert">The test failed or was denied by the server. No response content is displayed.</p>
              ) : null}
              <div className="provider-confirmation__actions">
                <button
                  className="button button--primary"
                  type="button"
                  disabled={testMutation.isPending}
                  onClick={() => testMutation.mutate(selectedModel)}
                >
                  {testMutation.isPending ? "Sending…" : "Confirm and send one-token test"}
                </button>
                <button
                  className="button button--quiet"
                  type="button"
                  disabled={testMutation.isPending}
                  onClick={() => setConfirmingTest(false)}
                >
                  Cancel test
                </button>
              </div>
            </div>
          ) : null}
          {testMutation.data ? (
            <section className="provider-result" aria-label="One-token test result" role="status">
              <dl className="provider-result__facts">
                <div><dt>Test status</dt><dd>{testMutation.data.status === "available" ? "Available" : "Unavailable"}</dd></div>
                <div><dt>Latency</dt><dd>{testMutation.data.duration_ms} ms</dd></div>
                {testMutation.data.usage ? (
                  <>
                    <div><dt>Input tokens</dt><dd>{testMutation.data.usage.input_tokens}</dd></div>
                    <div><dt>Output tokens</dt><dd>{testMutation.data.usage.output_tokens}</dd></div>
                    <div><dt>Total tokens</dt><dd>{testMutation.data.usage.total_tokens}</dd></div>
                  </>
                ) : null}
              </dl>
            </section>
          ) : null}
        </section>
      ) : (
        <p className="provider-action-note">One-token testing is unavailable because the server live-call gate is disabled.</p>
      )}

      <details className="provider-advanced provider-advanced--secondary"><summary>Provider diagnostics and policy</summary><p className="provider-card__note">
        Comparison eligibility reflects model configuration, cloud credentials, and live-call opt-in only; it does not verify model behavior or quality. Metadata loads without contacting providers. Health checks and live tests run only when you request them; no credential value is sent to the browser.
      </p></details>
    </article>
  );
}

export function ProvidersPage() {
  const [addProviderRequested, setAddProviderRequested] = useState(false);
  const query = useQuery({
    queryKey: ["studio-providers"],
    queryFn: ({ signal }) => studioApi.listProviders(signal),
    retry: false,
  });

  return (
    <main className="providers-page">
      <PageHeader
        eyebrow="Inference configuration"
        title="Models & Providers"
        description="Connect your models and manage inference."
        actions={<div className="providers-header-actions">
          <button className="button button--primary" type="button" onClick={() => setAddProviderRequested(true)}>+ Add Provider</button>
          <button className="button button--quiet" type="button" onClick={() => void query.refetch()} disabled={query.isFetching}>{query.isFetching ? "Refreshing…" : "Refresh status"}</button>
        </div>}
      />

      <section className="provider-safety-note" role="note" aria-label="Provider test limitations">
        <strong>No inference call is sent automatically.</strong> Provider status is based on saved configuration and successful verification. Metadata checks do not prove that a model can generate.
      </section>

      <CredentialManager providers={query.data?.items ?? []} addRequested={addProviderRequested} onAddHandled={() => setAddProviderRequested(false)} />

      <details className="provider-runtime-details">
        <summary>Advanced provider diagnostics</summary>
        {query.isPending ? (
          <LoadingState title="Loading provider registry">Reading safe metadata from the local Studio API.</LoadingState>
        ) : query.isError ? (
          <ErrorState title="Provider registry is unavailable" onRetry={() => void query.refetch()}>
            The local Studio API could not return provider metadata.
          </ErrorState>
        ) : query.data.items.length === 0 ? (
          <EmptyState title="No registered provider adapters">No server-configured provider adapters were reported.</EmptyState>
        ) : (
          <section className="provider-card-grid" aria-label="Server-configured provider adapters">
            {query.data.items.map((provider) => <ProviderCard key={provider.provider_id} provider={provider} />)}
          </section>
        )}
      </details>
    </main>
  );
}
