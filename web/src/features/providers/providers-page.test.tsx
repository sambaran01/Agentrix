import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ProvidersPage } from "@/features/providers/providers-page";
import { studioApi } from "@/lib/studio-api";
import type { StudioProviderPage, StudioProviderSummary } from "@/lib/studio-api";

vi.mock("@/lib/studio-api", () => ({
  studioApi: { listProviders: vi.fn(), checkProviderHealth: vi.fn(), testProvider: vi.fn() },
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
  ],
};

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <ProvidersPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("Models & Providers page", () => {
  beforeEach(() => vi.clearAllMocks());

  it("renders all provider metadata, capability states, and safe status without probing providers", async () => {
    vi.mocked(studioApi.listProviders).mockResolvedValue(configuredPage);

    renderPage();

    expect(await screen.findByRole("heading", { name: "Models & Providers" })).toBeInTheDocument();
    for (const name of ["OpenAI", "Ollama", "Gemini", "Anthropic Claude", "OpenRouter"]) {
      expect(await screen.findByRole("heading", { name })).toBeInTheDocument();
    }
    const openai = within(screen.getByRole("article", { name: "OpenAI" }));
    const ollama = within(screen.getByRole("article", { name: "Ollama" }));
    const gemini = within(screen.getByRole("article", { name: "Gemini" }));
    const anthropic = within(screen.getByRole("article", { name: "Anthropic Claude" }));
    const openrouter = within(screen.getByRole("article", { name: "OpenRouter" }));
    expect(openai.getByText("gpt-test")).toBeInTheDocument();
    expect(openai.getByText("Credential configured (value hidden)")).toBeInTheDocument();
    expect(ollama.getByText("Credential not required (local provider)")).toBeInTheDocument();
    expect(ollama.getByText("Endpoint reachability", { selector: "dt" }).parentElement).toHaveTextContent("Reachable");
    expect(anthropic.getByText("Endpoint reachability", { selector: "dt" }).parentElement).toHaveTextContent("Unreachable");
    expect(openrouter.getByText("Endpoint reachability", { selector: "dt" }).parentElement).toHaveTextContent("Unsupported");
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
    expect(screen.getByText(/No provider test is sent automatically/i)).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Additional provider metrics are not in the metadata response" })).not.toBeInTheDocument();
    expect(screen.queryByText("Observed usage", { selector: "dt" })).not.toBeInTheDocument();
    expect(openai.getByText("Seed support", { selector: "dt" }).parentElement).toHaveTextContent("Supported");
    expect(ollama.getByText("Seed support", { selector: "dt" }).parentElement).toHaveTextContent("Not supported");
    expect(within(screen.getByRole("article", { name: "OpenAI" })).queryByRole("button", { name: "Test connection" })).not.toBeInTheDocument();
    expect(document.body.textContent).not.toContain("sk-");
    expect(studioApi.listProviders).toHaveBeenCalledWith(expect.any(AbortSignal));
    expect(studioApi.checkProviderHealth).not.toHaveBeenCalled();
    expect(studioApi.testProvider).not.toHaveBeenCalled();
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
    await user.click(screen.getByRole("button", { name: "Refresh metadata" }));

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

    expect(await screen.findByText(/connection check failed/i)).toBeInTheDocument();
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
    expect(await screen.findByText(/connection check failed/i)).toBeInTheDocument();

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

    expect(screen.getByRole("status")).toHaveTextContent("Loading provider registry");
  });
});
