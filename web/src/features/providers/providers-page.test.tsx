import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ProvidersPage } from "@/features/providers/providers-page";
import { studioApi } from "@/lib/studio-api";
import type { StudioProviderPage, StudioProviderSummary } from "@/lib/studio-api";
import { providerCredentialApi } from "@/lib/provider-credentials-api";

describe("Bedrock authentication configuration", () => {
  it.each([
    ["api_key", "Bedrock API key"],
    ["iam", "AWS IAM credentials"],
    ["aws_profile", "AWS profile / IAM role"],
  ] as const)("shows safe read-only %s configuration without live calls", async (mode, label) => {
    vi.mocked(studioApi.listProviders).mockResolvedValue({ items: [provider("bedrock", {
      model_ids: ["amazon.nova-micro-v1:0"], configured: true,
      auth_mode: mode, aws_region: "us-east-1", credentials_configured: true,
      endpoint_check: false,
    })] });
    vi.mocked(studioApi.checkProviderHealth).mockClear();
    vi.mocked(studioApi.testProvider).mockClear();
    renderPage();
    const card = within(await screen.findByRole("article", { name: "AWS Bedrock" }));
    expect(card.getByText("Authentication method", { selector: "dt" }).parentElement).toHaveTextContent(label);
    expect(card.getByText(/AGENTRIX_BEDROCK_AUTH_MODE/)).toBeInTheDocument();
    expect(card.queryByRole("textbox")).not.toBeInTheDocument();
    if (mode === "api_key") {
      expect(card.getByText(/both short-term and long-term/i)).toBeInTheDocument();
      expect(card.getByRole("button", { name: "Test connection" })).toBeEnabled();
    } else {
      expect(card.getByRole("button", { name: "Test connection" })).toBeEnabled();
    }
    expect(studioApi.checkProviderHealth).not.toHaveBeenCalled();
    expect(studioApi.testProvider).not.toHaveBeenCalled();
  });
});

vi.mock("@/lib/studio-api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/studio-api")>();
  return {
    ...actual,
    studioApi: { listProviders: vi.fn(), checkProviderHealth: vi.fn(), testProvider: vi.fn() },
  };
});

vi.mock("@/lib/provider-credentials-api", () => ({
  ProviderCredentialApiError: class ProviderCredentialApiError extends Error {
    constructor(readonly status: number, readonly code: string) { super(code); }
  },
  providerCredentialApi: {
    currentSession: vi.fn().mockRejectedValue(new Error("not authenticated")), startSession: vi.fn(), endSession: vi.fn(), list: vi.fn().mockResolvedValue({ credentials: [] }), create: vi.fn(), update: vi.fn(), remove: vi.fn(), verify: vi.fn(),
  },
}));

function provider(
  providerId: string,
  overrides: Partial<StudioProviderSummary> = {},
): StudioProviderSummary {
  return {
    provider_id: providerId,
    adapter: `${providerId}-adapter`,
    model_ids: [],
    system_instructions: false,
    multi_turn: false,
    structured_outputs: false,
    tool_calls: false,
    model_listing: false,
    embeddings: false,
    conditional_capabilities: [],
    embedding_profile: null,
    embedding_model_id: null,
    embedding_dimensions: null,
    supports_seed: false,
    configured: false,
    secret_configured: false,
    live_calls_enabled: false,
    health_status: "not_checked",
    last_success_at: null,
    last_error_at: null,
    last_error_code: null,
    ...overrides,
  };
}

const configuredPage: StudioProviderPage = {
  items: [
    provider("openai", {
      adapter: "openai-chat-completions",
      model_ids: ["gpt-test"],
      system_instructions: true,
      multi_turn: true,
      structured_outputs: true,
      tool_calls: true,
      embeddings: true,
      embedding_profile: "openai:text-embedding-3-small:1536",
      embedding_model_id: "text-embedding-3-small",
      embedding_dimensions: 1536,
      supports_seed: true,
      configured: true,
      secret_configured: true,
      endpoint_status: "not_checked",
    }),
    provider("ollama", {
      adapter: "ollama-local",
      model_ids: ["qwen3:0.6b"],
      model_listing: true,
      embeddings: true,
      embedding_profile: "ollama:nomic-embed-text:768",
      embedding_model_id: "nomic-embed-text",
      embedding_dimensions: 768,
      configured: true,
      live_calls_enabled: true,
      endpoint_status: "reachable",
    }),
    provider("gemini", {
      adapter: "google-genai",
      model_ids: ["gemini-3.8-flash"],
      system_instructions: true,
      multi_turn: true,
      structured_outputs: true,
      tool_calls: true,
      model_listing: true,
      embeddings: true,
      conditional_capabilities: ["structured_outputs"],
      embedding_profile: "gemini:gemini-embedding-2:768",
      embedding_model_id: "gemini-embedding-2",
      embedding_dimensions: 768,
      configured: true,
      secret_configured: true,
      last_success_at: "2026-10-27T12:30:00Z",
      endpoint_status: "reachable",
    }),
    provider("anthropic", {
      adapter: "anthropic-messages",
      model_ids: ["claude-opus-5"],
      system_instructions: true,
      multi_turn: true,
      structured_outputs: true,
      tool_calls: true,
      model_listing: true,
      conditional_capabilities: ["structured_outputs"],
      configured: true,
      secret_configured: true,
      live_calls_enabled: true,
      last_error_at: "2026-10-27T12:31:00Z",
      last_error_code: "provider_rate_limit",
      endpoint_status: "unreachable",
    }),
    provider("openrouter", {
      adapter: "openrouter-chat-completions",
      system_instructions: true,
      multi_turn: true,
      structured_outputs: true,
      tool_calls: true,
      model_listing: true,
      conditional_capabilities: ["structured_outputs", "tool_calls"],
      endpoint_status: "unsupported",
    }),
    provider("bedrock", {
      adapter: "aws-bedrock-runtime",
      model_ids: ["amazon.nova-micro-v1:0"],
      system_instructions: true,
      multi_turn: true,
      structured_outputs: false,
      tool_calls: true,
      embeddings: true,
      embedding_profile: "bedrock:amazon.titan-embed-text-v2:0:1024",
      embedding_model_id: "amazon.titan-embed-text-v2:0",
      embedding_dimensions: 1024,
      configured: true,
      secret_configured: false,
      credentials_configured: true,
      aws_region: "us-west-2",
      inference_profile_configured: true,
      invocation_apis: ["converse", "converse_stream", "invoke_model"],
      streaming: true,
      converse: true,
      converse_stream: true,
      invoke_model: true,
      endpoint_check: true,
      endpoint_status: "reachable",
    }),
  ],
};

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  const view = render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <ProvidersPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  const diagnostics = screen.getByText("Advanced provider diagnostics").closest("details");
  if (diagnostics) diagnostics.open = true;
  return view;
}

describe("Models & Providers page", () => {
  it("keeps operator authorization out of the page and opens a separate unlock dialog", async () => {
    vi.mocked(studioApi.listProviders).mockResolvedValue({ items: [provider("groq")] });
    vi.mocked(providerCredentialApi.currentSession).mockRejectedValue(new Error("not authenticated"));
    renderPage();
    const user = userEvent.setup();
    expect(screen.queryByLabelText("Local operator credential")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "+ Add Provider" }));
    expect(await screen.findByRole("dialog", { name: "Unlock provider management" })).toBeInTheDocument();
    expect(screen.getByLabelText("Local operator credential")).toBeInTheDocument();
    expect(studioApi.testProvider).not.toHaveBeenCalled();
  });

  it("exchanges the access token for a local session before provider setup", async () => {
    vi.mocked(studioApi.listProviders).mockResolvedValue({ items: [provider("groq")] });
    vi.mocked(providerCredentialApi.currentSession).mockRejectedValue(new Error("not authenticated"));
    vi.mocked(providerCredentialApi.startSession).mockResolvedValue({ csrf_token: "b".repeat(64), expires_at: "2026-10-31T00:30:00Z" });
    vi.mocked(providerCredentialApi.list).mockResolvedValue({ credentials: [] });
    renderPage();
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "+ Add Provider" }));
    await user.type(await screen.findByLabelText("Local operator credential"), `agx_op_v1_${"a".repeat(64)}`);
    await user.click(screen.getByRole("button", { name: "Unlock" }));
    expect(await screen.findByRole("dialog", { name: "Add provider" })).toBeInTheDocument();
    expect(providerCredentialApi.startSession).toHaveBeenCalledWith(`agx_op_v1_${"a".repeat(64)}`);
    expect(localStorage.length).toBe(0);
    expect(sessionStorage.length).toBe(0);
  });

  it("shows Groq's shared local Campaign C budget and observed rate-limit headers", async () => {
    vi.mocked(studioApi.listProviders).mockResolvedValue({ items: [provider("groq", {
      adapter: "groq-chat-completions",
      model_ids: ["openai/gpt-oss-120b"],
      configured: true,
      campaign_rate_limits: {
        requests_attempted: 3,
        requests_completed: 2,
        requests_failed: 1,
        requests_throttled: 0,
        estimated_tokens: { input: 500, reserved_output: 512, total: 1012 },
        observed_tokens: { input: 450, output: 120, reasoning: 40, total: 570 },
        mean_latency_ms: 587,
        campaign_budget_consumed: { requests: 3, tokens_reserved: 1500 },
        remaining_local_campaign_budget: { requests: 97, tokens: 38500 },
        account_quota_is_estimate: true,
        provider_reported_remaining: {
          requests: 27,
          tokens: 3500,
          requests_limit: 1000,
          tokens_limit: 8000,
        },
        cooldown_until: null,
        headers: { "x-ratelimit-remaining-requests": "27" },
      },
    })] });
    renderPage();
    const card = within(await screen.findByRole("article", { name: "GroqCloud" }));
    expect(card.getByRole("heading", { name: "Campaign C Groq budget" })).toBeInTheDocument();
    expect(card.getByText(/not a provider quota balance/i)).toBeInTheDocument();
    expect(card.getByText("450 / 120 / 40")).toBeInTheDocument();
    expect(card.getByText("27 / 1000 requests; 3500 / 8000 tokens")).toBeInTheDocument();
    expect(card.getByText(/x-ratelimit-remaining-requests: 27/)).toBeInTheDocument();
  });

  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(providerCredentialApi.currentSession).mockRejectedValue(new Error("not authenticated"));
    vi.mocked(providerCredentialApi.list).mockResolvedValue({ credentials: [] });
  });

  it("treats null Bedrock invocation API metadata as unknown", async () => {
    vi.mocked(studioApi.listProviders).mockResolvedValue({
      items: [
        provider("bedrock", {
          adapter: "aws-bedrock-runtime",
          invocation_apis: null,
        }),
      ],
    });

    renderPage();

    const bedrock = within(await screen.findByRole("article", { name: "AWS Bedrock" }));
    expect(bedrock.getByText("Invocation APIs", { selector: "dt" }).parentElement).toHaveTextContent("Unknown");
  });

  it("renders all provider metadata, capability states, and safe status without probing providers", async () => {
    vi.mocked(studioApi.listProviders).mockResolvedValue(configuredPage);

    renderPage();

    expect(await screen.findByRole("heading", { name: "Models & Providers" })).toBeInTheDocument();
    for (const name of ["OpenAI", "Ollama", "Gemini", "Anthropic Claude", "OpenRouter", "AWS Bedrock"]) {
      expect(await screen.findByRole("heading", { name })).toBeInTheDocument();
    }
    const openai = within(screen.getByRole("article", { name: "OpenAI" }));
    const ollama = within(screen.getByRole("article", { name: "Ollama" }));
    const gemini = within(screen.getByRole("article", { name: "Gemini" }));
    const anthropic = within(screen.getByRole("article", { name: "Anthropic Claude" }));
    const openrouter = within(screen.getByRole("article", { name: "OpenRouter" }));
    const bedrock = within(screen.getByRole("article", { name: "AWS Bedrock" }));
    expect(openai.getByText("gpt-test")).toBeInTheDocument();
    expect(openai.getByText("Credential configured (value hidden)")).toBeInTheDocument();
    expect(ollama.getByText("Credential not required (local provider)")).toBeInTheDocument();
    expect(ollama.getByText("Endpoint reachability", { selector: "dt" }).parentElement).toHaveTextContent("Reachable");
    expect(anthropic.getByText("Endpoint reachability", { selector: "dt" }).parentElement).toHaveTextContent("Unreachable");
    expect(openrouter.getByText("Endpoint reachability", { selector: "dt" }).parentElement).toHaveTextContent("Unsupported");
    expect(bedrock.getByText("amazon.nova-micro-v1:0")).toBeInTheDocument();
    expect(bedrock.getByText("AWS region", { selector: "dt" }).parentElement).toHaveTextContent("us-west-2");
    expect(bedrock.getByText("AWS credential chain", { selector: "dt" }).parentElement).toHaveTextContent("Configured (value hidden)");
    expect(bedrock.getByText("Inference profile", { selector: "dt" }).parentElement).toHaveTextContent("Configured");
    expect(bedrock.getByText("Invocation APIs", { selector: "dt" }).parentElement).toHaveTextContent("Converse · ConverseStream · InvokeModel");
    expect(bedrock.getByText("ConverseStream", { selector: "dt" }).parentElement).toHaveTextContent("Supported");
    expect(bedrock.getByText("InvokeModel", { selector: "dt" }).parentElement).toHaveTextContent("Supported");
    expect(bedrock.getByText("Embedding profile", { selector: "dt" }).parentElement).toHaveTextContent("bedrock:amazon.titan-embed-text-v2:0:1024");
    expect(bedrock.getByText("Embedding model", { selector: "dt" }).parentElement).toHaveTextContent("amazon.titan-embed-text-v2:0");
    expect(bedrock.getByText("Endpoint reachability", { selector: "dt" }).parentElement).toHaveTextContent("Not checked");
    expect(openai.getByText("1536 dimensions")).toBeInTheDocument();
    expect(openai.getByText("text-embedding-3-small")).toBeInTheDocument();
    expect(gemini.getByText("gemini-embedding-2")).toBeInTheDocument();
    expect(gemini.getByText("768 dimensions")).toBeInTheDocument();
    expect(anthropic.getByText("Last error", { selector: "dt" }).parentElement).toHaveTextContent("provider_rate_limit");
    expect(gemini.getByText("Last successful test", { selector: "dt" }).parentElement?.querySelector('time[datetime="2026-10-27T12:30:00Z"]')).toBeInTheDocument();
    expect(openai.getByText("Server live-call gate", { selector: "dt" }).parentElement).toHaveTextContent("Disabled");
    expect(openai.getByText("Connection health", { selector: "dt" }).parentElement).toHaveTextContent("Not checked");
    expect(openai.getByText("Eligible for a comparison run", { selector: "dt" }).parentElement).toHaveTextContent("No");
    expect(ollama.getByText("Eligible for a comparison run", { selector: "dt" }).parentElement).toHaveTextContent("Yes");
    expect(openrouter.getByText("Eligible for a comparison run", { selector: "dt" }).parentElement).toHaveTextContent("No");
    expect(gemini.getByText("Structured output", { selector: "dt" }).parentElement).toHaveTextContent("Varies by model");
    expect(openrouter.getByText("Tool calls", { selector: "dt" }).parentElement).toHaveTextContent("Varies by model");
    expect(openai.getByText("System instructions", { selector: "dt" }).parentElement).toHaveTextContent("Supported");
    expect(openai.getByText(/does not verify model behavior or quality/i)).toBeInTheDocument();
    expect(screen.getByText(/No inference call is sent automatically/i)).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Additional provider metrics are not in the metadata response" })).not.toBeInTheDocument();
    expect(screen.queryByText("Observed usage", { selector: "dt" })).not.toBeInTheDocument();
    expect(openai.getByText("Seed support", { selector: "dt" }).parentElement).toHaveTextContent("Supported");
    expect(ollama.getByText("Seed support", { selector: "dt" }).parentElement).toHaveTextContent("Not supported");
    expect(within(screen.getByRole("article", { name: "OpenAI" })).queryByRole("button", { name: "Test connection" })).not.toBeInTheDocument();
    expect(document.body.textContent).not.toContain("sk-");
    expect(studioApi.listProviders).toHaveBeenCalledWith(expect.any(AbortSignal));
    expect(studioApi.checkProviderHealth).not.toHaveBeenCalled();
    expect(studioApi.testProvider).not.toHaveBeenCalled();
    expect(bedrock.getByRole("button", { name: "Test connection" })).toBeInTheDocument();
  });

  it("keeps Bedrock availability unknown until an explicit connection check", async () => {
    vi.mocked(studioApi.listProviders).mockResolvedValue(configuredPage);
    vi.mocked(studioApi.checkProviderHealth).mockResolvedValue({
      provider_id: "bedrock",
      status: "available",
      installed_model_ids: [],
      configured_model_available: null,
      duration_ms: 28,
      endpoint_reachable: null,
      region_available: true,
      entitlement_available: true,
      model_authorized: true,
      agreement_status: "AVAILABLE",
    });

    renderPage();
    const user = userEvent.setup();
    const bedrock = within(await screen.findByRole("article", { name: "AWS Bedrock" }));
    expect(bedrock.getByText("Endpoint reachability", { selector: "dt" }).parentElement).toHaveTextContent("Not checked");
    expect(bedrock.queryByText("Configured model available", { selector: "dt" })).not.toBeInTheDocument();
    expect(studioApi.checkProviderHealth).not.toHaveBeenCalled();
    expect(studioApi.testProvider).not.toHaveBeenCalled();

    await user.click(bedrock.getByRole("button", { name: "Test connection" }));

    expect(await bedrock.findByText("AWS model availability", { selector: "dt" })).toBeInTheDocument();
    expect(bedrock.getByText("AWS model availability", { selector: "dt" }).parentElement).toHaveTextContent("Available");
    expect(bedrock.getByText("AWS region availability", { selector: "dt" }).parentElement).toHaveTextContent("Available");
    expect(bedrock.getByText("AWS entitlement availability", { selector: "dt" }).parentElement).toHaveTextContent("Available");
    expect(bedrock.getByText("AWS model authorization", { selector: "dt" }).parentElement).toHaveTextContent("Authorized");
    expect(bedrock.getByText("AWS model agreement", { selector: "dt" }).parentElement).toHaveTextContent("Available");
    expect(bedrock.getByText("Endpoint reachability", { selector: "dt" }).parentElement).toHaveTextContent("Not checked");
    expect(bedrock.getByText("AWS credential chain", { selector: "dt" }).parentElement).toHaveTextContent("Configured (value hidden)");
    expect(studioApi.checkProviderHealth).toHaveBeenCalledWith("bedrock");
    expect(studioApi.testProvider).not.toHaveBeenCalled();
  });

  it("shows partial Bedrock account availability evidence without claiming runtime reachability", async () => {
    vi.mocked(studioApi.listProviders).mockResolvedValue(configuredPage);
    vi.mocked(studioApi.checkProviderHealth).mockResolvedValue({
      provider_id: "bedrock",
      status: "unavailable",
      installed_model_ids: [],
      configured_model_available: null,
      duration_ms: 31,
      endpoint_reachable: null,
      region_available: false,
      entitlement_available: null,
      model_authorized: false,
      agreement_status: "PENDING",
    });

    renderPage();
    const user = userEvent.setup();
    const bedrock = within(await screen.findByRole("article", { name: "AWS Bedrock" }));
    await user.click(bedrock.getByRole("button", { name: "Test connection" }));

    expect(await bedrock.findByText("AWS model availability", { selector: "dt" })).toBeInTheDocument();
    expect(bedrock.getByText("AWS model availability", { selector: "dt" }).parentElement).toHaveTextContent("Unavailable");
    expect(bedrock.getByText("AWS region availability", { selector: "dt" }).parentElement).toHaveTextContent("Not available");
    expect(bedrock.getByText("AWS entitlement availability", { selector: "dt" }).parentElement).toHaveTextContent("Unknown (not reported)");
    expect(bedrock.getByText("AWS model authorization", { selector: "dt" }).parentElement).toHaveTextContent("Not authorized");
    expect(bedrock.getByText("AWS model agreement", { selector: "dt" }).parentElement).toHaveTextContent("Pending");
    expect(bedrock.getByText("Endpoint reachability", { selector: "dt" }).parentElement).toHaveTextContent("Not checked");
  });

  it("does not infer Bedrock credentials, region, profile, or API support from a provider row", async () => {
    const unconfiguredBedrock = provider("bedrock", { adapter: "aws-bedrock-runtime" });
    vi.mocked(studioApi.listProviders).mockResolvedValue({ items: [unconfiguredBedrock] });

    renderPage();

    const bedrock = within(await screen.findByRole("article", { name: "AWS Bedrock" }));
    expect(bedrock.getByText("AWS region", { selector: "dt" }).parentElement).toHaveTextContent("Unknown");
    expect(bedrock.getByText("AWS credential chain", { selector: "dt" }).parentElement).toHaveTextContent("Unknown");
    expect(bedrock.getByText("Inference profile", { selector: "dt" }).parentElement).toHaveTextContent("Unknown");
    expect(bedrock.getByText("Converse API", { selector: "dt" }).parentElement).toHaveTextContent("Unknown");
    expect(bedrock.queryByRole("button", { name: "Test connection" })).not.toBeInTheDocument();
    expect(studioApi.checkProviderHealth).not.toHaveBeenCalled();
    expect(studioApi.testProvider).not.toHaveBeenCalled();
  });

  it("does not offer a Bedrock availability check without a configured model", async () => {
    const bedrockWithoutModel = provider("bedrock", {
      adapter: "aws-bedrock-runtime",
      model_ids: [],
      configured: false,
      credentials_configured: true,
      aws_region: "us-west-2",
      endpoint_check: true,
    });
    vi.mocked(studioApi.listProviders).mockResolvedValue({ items: [bedrockWithoutModel] });

    renderPage();

    const bedrock = within(await screen.findByRole("article", { name: "AWS Bedrock" }));
    expect(bedrock.queryByRole("button", { name: "Test connection" })).not.toBeInTheDocument();
    expect(bedrock.getByText(/configure a model id before checking/i)).toBeInTheDocument();
    expect(studioApi.checkProviderHealth).not.toHaveBeenCalled();
  });

  it("blocks Bedrock health and invocation actions when the local credential chain is absent", async () => {
    const bedrockWithoutCredentials = provider("bedrock", {
      adapter: "aws-bedrock-runtime",
      model_ids: ["amazon.nova-micro-v1:0"],
      configured: true,
      aws_region: "us-west-2",
      credentials_configured: false,
      endpoint_check: true,
      live_calls_enabled: true,
    });
    vi.mocked(studioApi.listProviders).mockResolvedValue({ items: [bedrockWithoutCredentials] });

    renderPage();

    const bedrock = within(await screen.findByRole("article", { name: "AWS Bedrock" }));
    expect(bedrock.getByText("AWS credential chain", { selector: "dt" }).parentElement).toHaveTextContent("Not configured");
    expect(bedrock.getByRole("button", { name: "Test connection" })).toBeDisabled();
    expect(bedrock.getByRole("button", { name: "Run one-token test" })).toBeDisabled();
    expect(bedrock.getByText("Eligible for a comparison run", { selector: "dt" }).parentElement).toHaveTextContent("No — AWS credentials are not configured");
    expect(studioApi.checkProviderHealth).not.toHaveBeenCalled();
    expect(studioApi.testProvider).not.toHaveBeenCalled();
  });

  it("allows explicit Bedrock checks when role credentials cannot be inspected locally", async () => {
    const roleCredentials = provider("bedrock", {
      adapter: "aws-bedrock-runtime",
      model_ids: ["amazon.nova-micro-v1:0"],
      configured: true,
      secret_configured: false,
      credentials_configured: null,
      aws_region: "us-west-2",
      endpoint_check: true,
      live_calls_enabled: true,
    });
    vi.mocked(studioApi.listProviders).mockResolvedValue({ items: [roleCredentials] });

    renderPage();

    const bedrock = within(await screen.findByRole("article", { name: "AWS Bedrock" }));
    expect(bedrock.getByText("AWS credential chain", { selector: "dt" }).parentElement).toHaveTextContent("Unknown");
    expect(bedrock.getByRole("button", { name: "Test connection" })).toBeEnabled();
    expect(bedrock.getByRole("button", { name: "Run one-token test" })).toBeEnabled();
    expect(studioApi.checkProviderHealth).not.toHaveBeenCalled();
    expect(studioApi.testProvider).not.toHaveBeenCalled();
  });

  it("hides AWS account and resource identifiers embedded in Bedrock model ARNs", async () => {
    const modelArn = "arn:aws:bedrock:us-west-2:123456789012:inference-profile/us.amazon.nova-micro-v1:0";
    const bedrockWithArn = provider("bedrock", {
      adapter: "aws-bedrock-runtime",
      model_ids: [modelArn],
      configured: true,
      aws_region: "us-west-2",
      credentials_configured: true,
    });
    vi.mocked(studioApi.listProviders).mockResolvedValue({ items: [bedrockWithArn] });

    renderPage();

    const bedrock = within(await screen.findByRole("article", { name: "AWS Bedrock" }));
    expect(bedrock.getByText("AWS resource ARN (hidden)")).toBeInTheDocument();
    expect(document.body.textContent).not.toContain("123456789012");
    expect(document.body.innerHTML).not.toContain(modelArn);
  });

  it("shows unknown capability values when older metadata omits the new fields", async () => {
    const olderProvider = provider("openai", {
      model_ids: ["gpt-legacy"],
      configured: true,
      secret_configured: true,
    });
    delete (olderProvider as Partial<StudioProviderSummary>).system_instructions;
    delete (olderProvider as Partial<StudioProviderSummary>).multi_turn;
    delete (olderProvider as Partial<StudioProviderSummary>).structured_outputs;
    delete (olderProvider as Partial<StudioProviderSummary>).embeddings;
    delete (olderProvider as Partial<StudioProviderSummary>).conditional_capabilities;
    delete (olderProvider as Partial<StudioProviderSummary>).embedding_profile;
    delete (olderProvider as Partial<StudioProviderSummary>).embedding_model_id;
    delete (olderProvider as Partial<StudioProviderSummary>).embedding_dimensions;
    delete (olderProvider as Partial<StudioProviderSummary>).endpoint_status;

    vi.mocked(studioApi.listProviders).mockResolvedValue({ items: [olderProvider] });
    renderPage();

    const card = within(await screen.findByRole("article", { name: "OpenAI" }));
    expect(card.getByText("System instructions", { selector: "dt" }).parentElement).toHaveTextContent("Unknown");
    expect(card.getByText("Multi-turn conversations", { selector: "dt" }).parentElement).toHaveTextContent("Unknown");
    expect(card.getByText("Embeddings", { selector: "dt" }).parentElement).toHaveTextContent("Unknown");
    expect(card.getByText("Embedding profile", { selector: "dt" }).parentElement).toHaveTextContent("Unknown");
    expect(card.getByText("Endpoint reachability", { selector: "dt" }).parentElement).toHaveTextContent("Not checked");
  });

  it("uses an endpoint probe result when an older provider summary omits endpoint status", async () => {
    const legacyItems = configuredPage.items.map((item) => {
      const legacyItem = { ...item };
      delete legacyItem.endpoint_status;
      return legacyItem;
    });
    vi.mocked(studioApi.listProviders).mockResolvedValue({ items: legacyItems });
    vi.mocked(studioApi.checkProviderHealth).mockResolvedValue({
      provider_id: "ollama",
      status: "available",
      installed_model_ids: ["qwen3:0.6b"],
      configured_model_available: true,
      duration_ms: 12.5,
      endpoint_reachable: true,
    });

    renderPage();
    const user = userEvent.setup();
    const ollama = within(await screen.findByRole("article", { name: "Ollama" }));
    expect(ollama.getByText("Endpoint reachability", { selector: "dt" }).parentElement).toHaveTextContent("Not checked");

    await user.click(ollama.getByRole("button", { name: "Test connection" }));

    expect(ollama.getByText("Endpoint reachability", { selector: "dt" }).parentElement).toHaveTextContent("Reachable");
  });

  it("requires cloud credentials for comparison while allowing a configured local provider", async () => {
    const pageWithoutCloudCredential: StudioProviderPage = {
      items: configuredPage.items.map((item) =>
        item.provider_id === "openai"
          ? { ...item, secret_configured: false, live_calls_enabled: true }
          : item,
      ),
    };
    vi.mocked(studioApi.listProviders).mockResolvedValue(pageWithoutCloudCredential);

    renderPage();

    const openai = within(await screen.findByRole("article", { name: "OpenAI" }));
    const ollama = within(screen.getByRole("article", { name: "Ollama" }));
    expect(openai.getByText("Eligible for a comparison run", { selector: "dt" }).parentElement).toHaveTextContent("No — credentials are not configured");
    expect(ollama.getByText("Eligible for a comparison run", { selector: "dt" }).parentElement).toHaveTextContent("Yes");
  });

  it("refreshes metadata without checking health or testing a provider", async () => {
    vi.mocked(studioApi.listProviders).mockResolvedValue(configuredPage);

    renderPage();
    const user = userEvent.setup();
    await screen.findByRole("heading", { name: "OpenAI" });
    await user.click(screen.getByRole("button", { name: "Refresh status" }));

    expect(studioApi.listProviders).toHaveBeenCalledTimes(2);
    expect(studioApi.checkProviderHealth).not.toHaveBeenCalled();
    expect(studioApi.testProvider).not.toHaveBeenCalled();
  });

  it("checks local model health only after a user requests it", async () => {
    vi.mocked(studioApi.listProviders).mockResolvedValue(configuredPage);
    vi.mocked(studioApi.checkProviderHealth).mockResolvedValue({
      provider_id: "ollama",
      status: "available",
      installed_model_ids: ["qwen3:0.6b"],
      configured_model_available: true,
      duration_ms: 12.5,
    });

    renderPage();
    const user = userEvent.setup();
    await screen.findByRole("heading", { name: "Ollama" });
    const ollamaCard = within(screen.getByRole("article", { name: "Ollama" }));

    expect(studioApi.checkProviderHealth).not.toHaveBeenCalled();
    expect(ollamaCard.getByRole("button", { name: "Test connection" })).toBeInTheDocument();
    expect(within(screen.getByRole("article", { name: "OpenAI" })).queryByRole("button", { name: /one-token test/i })).not.toBeInTheDocument();

    await user.click(ollamaCard.getByRole("button", { name: "Test connection" }));

    expect(studioApi.checkProviderHealth).toHaveBeenCalledWith("ollama");
    expect(ollamaCard.getAllByText("qwen3:0.6b")).toHaveLength(2);
    expect(screen.getByText("12.5 ms")).toBeInTheDocument();
    expect(screen.getByText("Configured model available").parentElement).toHaveTextContent("Yes");
    expect(studioApi.testProvider).not.toHaveBeenCalled();
  });

  it("refreshes endpoint and test history metadata after a successful health check", async () => {
    const refreshedPage: StudioProviderPage = {
      items: configuredPage.items.map((item) =>
        item.provider_id === "ollama"
          ? { ...item, endpoint_status: "reachable", last_success_at: "2026-10-27T13:00:00Z" }
          : item,
      ),
    };
    vi.mocked(studioApi.listProviders)
      .mockResolvedValueOnce(configuredPage)
      .mockResolvedValueOnce(refreshedPage);
    vi.mocked(studioApi.checkProviderHealth).mockResolvedValue({
      provider_id: "ollama",
      status: "available",
      installed_model_ids: ["qwen3:0.6b"],
      configured_model_available: true,
      duration_ms: 12.5,
    });

    renderPage();
    const user = userEvent.setup();
    const ollama = within(await screen.findByRole("article", { name: "Ollama" }));
    await user.click(ollama.getByRole("button", { name: "Test connection" }));

    expect(await ollama.findByText("Endpoint reachability", { selector: "dt" })).toBeInTheDocument();
    expect(ollama.getByText("Last successful test", { selector: "dt" }).parentElement?.querySelector('time[datetime="2026-10-27T13:00:00Z"]')).toBeInTheDocument();
    expect(studioApi.listProviders).toHaveBeenCalledTimes(2);
  });

  it("refreshes endpoint error metadata after a failed health check", async () => {
    const refreshedPage: StudioProviderPage = {
      items: configuredPage.items.map((item) =>
        item.provider_id === "ollama"
          ? { ...item, endpoint_status: "unreachable", last_error_at: "2026-10-27T13:02:00Z", last_error_code: "provider_connection" }
          : item,
      ),
    };
    vi.mocked(studioApi.listProviders)
      .mockResolvedValueOnce(configuredPage)
      .mockResolvedValueOnce(refreshedPage);
    vi.mocked(studioApi.checkProviderHealth).mockRejectedValue(new Error("private endpoint detail"));

    renderPage();
    const user = userEvent.setup();
    const ollama = within(await screen.findByRole("article", { name: "Ollama" }));
    await user.click(ollama.getByRole("button", { name: "Test connection" }));

    expect(await screen.findByText(/coordinator could not complete the metadata check/i)).toBeInTheDocument();
    expect(ollama.getByText("Endpoint reachability", { selector: "dt" }).parentElement).toHaveTextContent("Unreachable");
    expect(ollama.getByText("Last error", { selector: "dt" }).parentElement).toHaveTextContent("provider_connection");
    expect(document.body.textContent).not.toContain("private endpoint detail");
    expect(studioApi.listProviders).toHaveBeenCalledTimes(2);
  });

  it("requires an explicit confirmation before sending the fixed one-token test", async () => {
    const livePage: StudioProviderPage = {
      items: configuredPage.items.map((provider) =>
        provider.provider_id === "openai" ? { ...provider, live_calls_enabled: true } : provider,
      ),
    };
    vi.mocked(studioApi.listProviders).mockResolvedValue(livePage);
    vi.mocked(studioApi.testProvider).mockResolvedValue({
      provider_id: "openai",
      model_id: "gpt-test",
      status: "available",
      duration_ms: 42,
      usage: { input_tokens: 3, output_tokens: 1, total_tokens: 4 },
    });

    renderPage();
    const user = userEvent.setup();
    await screen.findByRole("heading", { name: "OpenAI" });
    const openaiCard = within(screen.getByRole("article", { name: "OpenAI" }));
    await user.click(openaiCard.getByRole("button", { name: /one-token test/i }));

    expect(studioApi.testProvider).not.toHaveBeenCalled();
    expect(openaiCard.getByText("Reply with OK.")).toBeInTheDocument();
    expect(openaiCard.getByText(/may incur provider charges/i)).toBeInTheDocument();
    expect(openaiCard.getByText(/first checks that the selected model is installed/i)).toBeInTheDocument();
    expect(openaiCard.getByText(/response content is not displayed or stored/i)).toBeInTheDocument();

    await user.click(openaiCard.getByRole("button", { name: "Confirm and send one-token test" }));

    expect(studioApi.testProvider).toHaveBeenCalledWith("openai", { model_id: "gpt-test" });
    expect(await openaiCard.findByText("42 ms")).toBeInTheDocument();
    expect(openaiCard.getByText("Input tokens").parentElement).toHaveTextContent("3");
    expect(openaiCard.getByText("Output tokens").parentElement).toHaveTextContent("1");
    expect(openaiCard.getByText("Total tokens").parentElement).toHaveTextContent("4");
    expect(screen.queryByText(/model response/i)).not.toBeInTheDocument();
  });

  it("refreshes provider history after a successful invocation test", async () => {
    const livePage: StudioProviderPage = {
      items: configuredPage.items.map((item) =>
        item.provider_id === "openai" ? { ...item, live_calls_enabled: true } : item,
      ),
    };
    const refreshedPage: StudioProviderPage = {
      items: livePage.items.map((item) =>
        item.provider_id === "openai" ? { ...item, last_success_at: "2026-10-27T13:04:00Z" } : item,
      ),
    };
    vi.mocked(studioApi.listProviders)
      .mockResolvedValueOnce(livePage)
      .mockResolvedValueOnce(refreshedPage);
    vi.mocked(studioApi.testProvider).mockResolvedValue({
      provider_id: "openai",
      model_id: "gpt-test",
      status: "available",
      duration_ms: 42,
      usage: null,
    });

    renderPage();
    const user = userEvent.setup();
    const openai = within(await screen.findByRole("article", { name: "OpenAI" }));
    await user.click(openai.getByRole("button", { name: /one-token test/i }));
    await user.click(openai.getByRole("button", { name: "Confirm and send one-token test" }));

    expect(openai.getByText("Last successful test", { selector: "dt" }).parentElement?.querySelector('time[datetime="2026-10-27T13:04:00Z"]')).toBeInTheDocument();
    expect(studioApi.listProviders).toHaveBeenCalledTimes(2);
  });

  it("refreshes sanitized provider error metadata after a failed invocation test", async () => {
    const livePage: StudioProviderPage = {
      items: configuredPage.items.map((item) =>
        item.provider_id === "openai" ? { ...item, live_calls_enabled: true } : item,
      ),
    };
    const refreshedPage: StudioProviderPage = {
      items: livePage.items.map((item) =>
        item.provider_id === "openai"
          ? { ...item, last_error_at: "2026-10-27T13:05:00Z", last_error_code: "provider_authentication" }
          : item,
      ),
    };
    vi.mocked(studioApi.listProviders)
      .mockResolvedValueOnce(livePage)
      .mockResolvedValueOnce(refreshedPage);
    vi.mocked(studioApi.testProvider).mockRejectedValue(new Error("sensitive upstream detail"));

    renderPage();
    const user = userEvent.setup();
    const openai = within(await screen.findByRole("article", { name: "OpenAI" }));
    await user.click(openai.getByRole("button", { name: /one-token test/i }));
    await user.click(openai.getByRole("button", { name: "Confirm and send one-token test" }));

    expect(await screen.findByText(/test failed or was denied/i)).toBeInTheDocument();
    expect(openai.getByText("Last error", { selector: "dt" }).parentElement).toHaveTextContent("provider_authentication");
    expect(document.body.textContent).not.toContain("sensitive upstream detail");
    expect(studioApi.listProviders).toHaveBeenCalledTimes(2);
  });

  it("cancels the one-token confirmation without calling the provider", async () => {
    const livePage: StudioProviderPage = {
      items: configuredPage.items.map((provider) =>
        provider.provider_id === "openai" ? { ...provider, live_calls_enabled: true } : provider,
      ),
    };
    vi.mocked(studioApi.listProviders).mockResolvedValue(livePage);

    renderPage();
    const user = userEvent.setup();
    await screen.findByRole("heading", { name: "OpenAI" });
    const openaiCard = within(screen.getByRole("article", { name: "OpenAI" }));
    await user.click(openaiCard.getByRole("button", { name: /one-token test/i }));
    await user.click(openaiCard.getByRole("button", { name: "Cancel test" }));

    expect(studioApi.testProvider).not.toHaveBeenCalled();
    expect(openaiCard.queryByRole("button", { name: "Confirm and send one-token test" })).not.toBeInTheDocument();
  });

  it("shows generic failure messages without reflecting provider error details", async () => {
    const livePage: StudioProviderPage = {
      items: configuredPage.items.map((provider) =>
        provider.provider_id === "openai" ? { ...provider, live_calls_enabled: true } : provider,
      ),
    };
    vi.mocked(studioApi.listProviders).mockResolvedValue(livePage);
    vi.mocked(studioApi.checkProviderHealth).mockRejectedValue(new Error("upstream credential detail"));
    vi.mocked(studioApi.testProvider).mockRejectedValue(new Error("upstream response detail"));

    renderPage();
    const user = userEvent.setup();
    await screen.findByRole("heading", { name: "Ollama" });
    const ollamaCard = within(screen.getByRole("article", { name: "Ollama" }));
    await user.click(ollamaCard.getByRole("button", { name: "Test connection" }));
    expect(await screen.findByText(/coordinator could not complete the metadata check/i)).toBeInTheDocument();

    const openaiCard = within(screen.getByRole("article", { name: "OpenAI" }));
    await user.click(openaiCard.getByRole("button", { name: /one-token test/i }));
    await user.click(openaiCard.getByRole("button", { name: "Confirm and send one-token test" }));
    expect(await screen.findByText(/test failed or was denied by the server/i)).toBeInTheDocument();
    expect(document.body.textContent).not.toContain("upstream credential detail");
    expect(document.body.textContent).not.toContain("upstream response detail");
  });

  it("shows empty and error states with retry", async () => {
    vi.mocked(studioApi.listProviders).mockResolvedValueOnce({ items: [] });
    const empty = renderPage();
    expect(await screen.findByText(/No registered provider adapters/i)).toBeInTheDocument();
    empty.unmount();

    vi.mocked(studioApi.listProviders)
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce(configuredPage);
    const failed = renderPage();
    const user = userEvent.setup();
    await screen.findByText(/could not return provider metadata/i);
    await user.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByRole("heading", { name: "OpenAI" })).toBeInTheDocument();
    failed.unmount();
  });

  it("shows a loading state while the metadata request is pending", () => {
    vi.mocked(studioApi.listProviders).mockReturnValue(new Promise(() => undefined));

    renderPage();

    expect(screen.getByRole("heading", { name: "Loading provider registry" }).closest('[role="status"]')).toBeInTheDocument();
  });
});
