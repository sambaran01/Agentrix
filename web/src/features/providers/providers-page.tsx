import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { EmptyState, ErrorState, LoadingState, UnavailableState } from "@/components/shared-states";
import { PageHeader } from "@/components/page-header";
import { StatusLabel } from "@/components/status-label";
import { studioApi } from "@/lib/studio-api";
import type { StudioProviderHealth, StudioProviderSummary } from "@/lib/studio-api";
import "@/features/providers/providers.css";

const ONE_TOKEN_TEST_PROMPT = "Reply with OK.";

function CapabilityValue({ supported }: { supported: boolean }) {
  return (
    <span className={supported ? "provider-capability provider-capability--supported" : "provider-capability provider-capability--unavailable"}>
      {supported ? "Supported" : "Not supported"}
    </span>
  );
}

function ProviderHealthDetails({ result }: { result: StudioProviderHealth }) {
  return (
    <section className="provider-result" aria-label="Local model health result" role="status">
      <dl className="provider-result__facts">
        <div><dt>Health check</dt><dd>{result.status === "available" ? "Available" : "Unavailable"}</dd></div>
        <div><dt>Latency</dt><dd>{result.duration_ms} ms</dd></div>
        {result.configured_model_available !== null ? (
          <div><dt>Configured model available</dt><dd>{result.configured_model_available ? "Yes" : "No"}</dd></div>
        ) : null}
      </dl>
      <div>
        <p className="provider-result__label">Installed model IDs returned by the adapter</p>
        {result.installed_model_ids.length > 0 ? (
          <ul className="provider-model-list">
            {result.installed_model_ids.map((model) => <li key={model}><code>{model}</code></li>)}
          </ul>
        ) : <p className="provider-result__empty">No model IDs were returned.</p>}
      </div>
    </section>
  );
}

function ProviderCard({ provider }: { provider: StudioProviderSummary }) {
  const [selectedModelId, setSelectedModelId] = useState(provider.model_ids[0] ?? "");
  const [confirmingTest, setConfirmingTest] = useState(false);
  const healthMutation = useMutation({
    mutationFn: () => studioApi.checkProviderHealth(provider.provider_id),
  });
  const testMutation = useMutation({
    mutationFn: (modelId: string) => studioApi.testProvider(provider.provider_id, { model_id: modelId }),
    onSuccess: () => setConfirmingTest(false),
  });
  const selectedModel = provider.model_ids.includes(selectedModelId)
    ? selectedModelId
    : provider.model_ids[0] ?? "";
  const healthStatus = healthMutation.data?.status ?? provider.health_status;
  const healthLabel = healthStatus === "not_checked"
    ? "Not checked"
    : healthStatus === "available"
      ? "Available"
      : "Unavailable";

  return (
    <article className="panel provider-card" aria-labelledby={`provider-${provider.provider_id}`}>
      <header className="provider-card__header">
        <div>
          <p className="provider-card__eyebrow">{provider.adapter}</p>
          <h2 id={`provider-${provider.provider_id}`}>{provider.provider_id}</h2>
        </div>
        <StatusLabel status={provider.configured ? "CONFIGURED" : "NOT_CONFIGURED"} />
      </header>

      <dl className="provider-facts">
        <div>
          <dt>Configured models</dt>
          <dd>
            {provider.model_ids.length > 0 ? (
              <ul className="provider-model-list">
                {provider.model_ids.map((model) => <li key={model}><code>{model}</code></li>)}
              </ul>
            ) : "No model is registered"}
          </dd>
        </div>
        <div><dt>Server secret</dt><dd>{provider.secret_configured ? "Configured (value hidden)" : "Not configured"}</dd></div>
        <div><dt>Tool calls</dt><dd><CapabilityValue supported={provider.tool_calls} /></dd></div>
        <div><dt>Model listing</dt><dd><CapabilityValue supported={provider.model_listing} /></dd></div>
        <div><dt>Seed support</dt><dd><CapabilityValue supported={provider.supports_seed} /></dd></div>
        <div><dt>Server live-call gate</dt><dd>{provider.live_calls_enabled ? "Enabled" : "Disabled"}</dd></div>
        <div><dt>Connection health</dt><dd><span className="provider-health">{healthLabel}</span></dd></div>
      </dl>

      {provider.model_listing ? (
        <section className="provider-actions" aria-label={`${provider.provider_id} local model health`}>
          <div className="provider-actions__heading">
            <div>
              <h3>Local model health</h3>
              <p>Lists installed model IDs on request; it does not generate a response.</p>
            </div>
            <button
              className="button button--quiet"
              type="button"
              disabled={healthMutation.isPending}
              onClick={() => {
                healthMutation.reset();
                healthMutation.mutate();
              }}
            >
              {healthMutation.isPending ? "Checking…" : "Check local model health"}
            </button>
          </div>
          {healthMutation.isError ? (
            <p className="provider-action-error" role="alert">The local model health check failed. Review the provider configuration and try again.</p>
          ) : null}
          {healthMutation.data ? <ProviderHealthDetails result={healthMutation.data} /> : null}
        </section>
      ) : (
        <p className="provider-action-note">Local model health checks are unavailable because this adapter does not support model listing.</p>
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
                    {provider.model_ids.map((model) => <option key={model} value={model}>{model}</option>)}
                  </select>
                </label>
              ) : null}
              <button
                className="button button--quiet"
                type="button"
                disabled={provider.model_ids.length === 0 || testMutation.isPending}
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
          {confirmingTest && selectedModel ? (
            <div className="provider-confirmation" aria-labelledby={`provider-test-confirm-${provider.provider_id}`}>
              <h4 id={`provider-test-confirm-${provider.provider_id}`}>Confirm one-token provider test</h4>
              <dl className="provider-confirmation__facts">
                <div><dt>Model</dt><dd><code>{selectedModel}</code></dd></div>
                <div><dt>Fixed prompt</dt><dd><code>{ONE_TOKEN_TEST_PROMPT}</code></dd></div>
                <div><dt>Output limit</dt><dd>1 token</dd></div>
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

      <p className="provider-card__note">
        Metadata loads without contacting providers. Health checks and live tests run only when you request them; no credential value is sent to the browser.
      </p>
    </article>
  );
}

export function ProvidersPage() {
  const query = useQuery({
    queryKey: ["studio-providers"],
    queryFn: ({ signal }) => studioApi.listProviders(signal),
    retry: false,
  });

  return (
    <main className="providers-page">
      <PageHeader
        eyebrow="Local provider registry"
        title="Models & Providers"
        description="Inspect server-side provider registration, then opt in to local model checks or a confirmed one-token test."
        actions={
          <button className="button button--quiet" type="button" onClick={() => void query.refetch()} disabled={query.isFetching}>
            {query.isFetching ? "Refreshing…" : "Refresh metadata"}
          </button>
        }
      />

      <section className="provider-safety-note" role="note" aria-label="Provider test limitations">
        <strong>No provider test is sent automatically.</strong> Health checks are local model-list requests. A one-token test uses the fixed prompt “{ONE_TOKEN_TEST_PROMPT}”; it may incur provider charges, and response content is not displayed or stored.
      </section>

      {query.isPending ? (
        <LoadingState title="Loading provider registry">Reading safe metadata from the local Studio API.</LoadingState>
      ) : query.isError ? (
        <ErrorState title="Provider registry is unavailable" onRetry={() => void query.refetch()}>
          The local Studio API could not return provider metadata.
        </ErrorState>
      ) : query.data.items.length === 0 ? (
        <EmptyState title="No registered provider adapters">
          Configure a trusted provider binding on the local Studio server to list its adapter and model identifiers.
        </EmptyState>
      ) : (
        <>
          <section className="provider-summary" aria-label="Provider registry summary">
            <div><span>Provider bindings</span><strong>{query.data.items.length}</strong></div>
            <div><span>Configured</span><strong>{query.data.items.filter((provider) => provider.configured).length}</strong></div>
            <div><span>Live-call gate enabled</span><strong>{query.data.items.filter((provider) => provider.live_calls_enabled).length}</strong></div>
          </section>
          <section className="provider-card-grid" aria-label="Available provider adapters">
            {query.data.items.map((provider) => <ProviderCard key={provider.provider_id} provider={provider} />)}
          </section>
          <UnavailableState
            title="Additional provider metrics are not in the metadata response"
            reason="The current endpoint does not return embedding dimensions or observed usage, so this page shows no values for them."
            className="provider-unavailable"
          />
        </>
      )}
    </main>
  );
}
