import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ProvidersPage } from "@/features/providers/providers-page";
import { studioApi } from "@/lib/studio-api";
import type { StudioProviderPage } from "@/lib/studio-api";

vi.mock("@/lib/studio-api", () => ({
  studioApi: { listProviders: vi.fn(), checkProviderHealth: vi.fn(), testProvider: vi.fn() },
}));

const configuredPage: StudioProviderPage = {
  items: [
    {
      provider_id: "openai",
      adapter: "openai-chat-completions",
      model_ids: ["gpt-test"],
      tool_calls: true,
      model_listing: false,
      supports_seed: true,
      configured: true,
      secret_configured: true,
      live_calls_enabled: false,
      health_status: "not_checked",
    },
    {
      provider_id: "ollama",
      adapter: "ollama-local",
      model_ids: [],
      tool_calls: false,
      model_listing: true,
      supports_seed: false,
      configured: false,
      secret_configured: false,
      live_calls_enabled: false,
      health_status: "not_checked",
    },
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

  it("renders registered models and capabilities while keeping secret values absent", async () => {
    vi.mocked(studioApi.listProviders).mockResolvedValue(configuredPage);

    renderPage();

    expect(await screen.findByRole("heading", { name: "Models & Providers" })).toBeInTheDocument();
    expect(await screen.findByRole("heading", { name: "openai" })).toBeInTheDocument();
    expect(screen.getByText("gpt-test")).toBeInTheDocument();
    expect(screen.getByText("Configured (value hidden)")).toBeInTheDocument();
    expect(screen.getAllByText("Server live-call gate", { selector: "dt" })[0]?.parentElement).toHaveTextContent("Disabled");
    expect(screen.getAllByText("Not checked").length).toBe(2);
    expect(screen.getByText(/No provider test is sent automatically/i)).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Additional provider metrics are not in the metadata response" })).toBeInTheDocument();
    expect(screen.queryByText("Embedding dimensions", { selector: "dt" })).not.toBeInTheDocument();
    expect(screen.queryByText("Observed usage", { selector: "dt" })).not.toBeInTheDocument();
    expect(screen.getAllByText("Supported")).toHaveLength(3);
    expect(screen.getAllByText("Not supported")).toHaveLength(3);
    expect(screen.getAllByText("Seed support", { selector: "dt" })[0]?.parentElement).toHaveTextContent("Supported");
    expect(screen.getAllByText("Seed support", { selector: "dt" })[1]?.parentElement).toHaveTextContent("Not supported");
    expect(within(screen.getByRole("article", { name: "openai" })).queryByRole("button", { name: "Check local model health" })).not.toBeInTheDocument();
    expect(document.body.textContent).not.toContain("sk-");
    expect(studioApi.listProviders).toHaveBeenCalledWith(expect.any(AbortSignal));
  });

  it("refreshes metadata without checking health or testing a provider", async () => {
    vi.mocked(studioApi.listProviders).mockResolvedValue(configuredPage);

    renderPage();
    const user = userEvent.setup();
    await screen.findByRole("heading", { name: "openai" });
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
    await screen.findByRole("heading", { name: "ollama" });

    expect(studioApi.checkProviderHealth).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Check local model health" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /one-token test/i })).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Check local model health" }));

    expect(studioApi.checkProviderHealth).toHaveBeenCalledWith("ollama");
    expect(await screen.findByText("qwen3:0.6b")).toBeInTheDocument();
    expect(screen.getByText("12.5 ms")).toBeInTheDocument();
    expect(screen.getByText("Configured model available").parentElement).toHaveTextContent("Yes");
    expect(studioApi.testProvider).not.toHaveBeenCalled();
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
    await screen.findByRole("heading", { name: "openai" });
    await user.click(screen.getByRole("button", { name: /one-token test/i }));

    expect(studioApi.testProvider).not.toHaveBeenCalled();
    expect(screen.getByText("Reply with OK.")).toBeInTheDocument();
    expect(screen.getAllByText(/may incur provider charges/i)).toHaveLength(2);
    expect(screen.getByText(/first checks that the selected model is installed/i)).toBeInTheDocument();
    expect(screen.getAllByText(/response content is not displayed or stored/i)).toHaveLength(2);

    await user.click(screen.getByRole("button", { name: "Confirm and send one-token test" }));

    expect(studioApi.testProvider).toHaveBeenCalledWith("openai", { model_id: "gpt-test" });
    expect(await screen.findByText("42 ms")).toBeInTheDocument();
    expect(screen.getByText("Input tokens").parentElement).toHaveTextContent("3");
    expect(screen.getByText("Output tokens").parentElement).toHaveTextContent("1");
    expect(screen.getByText("Total tokens").parentElement).toHaveTextContent("4");
    expect(screen.queryByText(/model response/i)).not.toBeInTheDocument();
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
    await screen.findByRole("heading", { name: "openai" });
    await user.click(screen.getByRole("button", { name: /one-token test/i }));
    await user.click(screen.getByRole("button", { name: "Cancel test" }));

    expect(studioApi.testProvider).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "Confirm and send one-token test" })).not.toBeInTheDocument();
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
    await screen.findByRole("heading", { name: "ollama" });
    await user.click(screen.getByRole("button", { name: "Check local model health" }));
    expect(await screen.findByText(/local model health check failed/i)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /one-token test/i }));
    await user.click(screen.getByRole("button", { name: "Confirm and send one-token test" }));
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
    expect(await screen.findByRole("heading", { name: "openai" })).toBeInTheDocument();
    failed.unmount();
  });

  it("shows a loading state while the metadata request is pending", () => {
    vi.mocked(studioApi.listProviders).mockReturnValue(new Promise(() => undefined));

    renderPage();

    expect(screen.getByRole("status")).toHaveTextContent("Loading provider registry");
  });
});
