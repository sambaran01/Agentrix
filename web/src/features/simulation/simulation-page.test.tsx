import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { studioApi } from "@/lib/studio-api";
import type {
  StudioRunResponse,
  StudioScenarioDetail,
  StudioScenarioListItem,
} from "@/lib/studio-api";
import { SimulationPage } from "@/features/simulation/simulation-page";
import { createSimulationRecipe } from "@/features/simulation/simulation-model";

vi.mock("@/lib/studio-api", () => ({
  studioApi: {
    listScenarios: vi.fn(),
    getScenario: vi.fn(),
    runScenario: vi.fn(),
  },
}));

const scenario: StudioScenarioListItem = {
  scenario_id: "safe-refund",
  agent_id: "refund-agent",
  schema_version: 1,
  fault_count: 1,
  assertion_count: 1,
};

const detail: StudioScenarioDetail = {
  item: scenario,
  faults: [
    {
      target_type: "tool" as const,
      target: "refund_order",
      occurrence: 1,
      behavior: "timeout_after_commit",
      transforms: [],
      seed: 0,
      latency_ms: 100,
    },
  ],
  assertion_types: ["max_tool_effects"],
  limits: {
    max_tool_calls: 4,
    max_model_calls: 0,
    max_retrieval_calls: 0,
    timeout_seconds: 5,
  },
};

function runSummary(runId: string, status: "PASSED" | "FAILED", passed: boolean): StudioRunResponse {
  return {
    result: {
      run_id: runId,
      scenario_id: scenario.scenario_id,
      status,
      invocation_outcome: status === "PASSED" ? "succeeded" : "error",
      duration_seconds: status === "PASSED" ? 0.14 : 0.23,
      assertions: [
        { assertion_type: "max_tool_effects", passed, evidence_count: 1 },
      ],
      effect_count: passed ? 1 : 2,
      recording_id: null,
      error_code: null,
    },
  };
}

function renderPage() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <SimulationPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("Simulation Lab", () => {
  beforeEach(() => vi.clearAllMocks());

  async function chooseScenario(user: ReturnType<typeof userEvent.setup>) {
    await user.selectOptions(
      await screen.findByLabelText("Scenario"),
      scenario.scenario_id,
    );
  }

  it("loads registered scenario metadata and renders it as text", async () => {
    vi.mocked(studioApi.listScenarios).mockResolvedValue({
      items: [scenario],
      limit: 100,
      offset: 0,
      total: 1,
    });
    vi.mocked(studioApi.getScenario).mockResolvedValue({
      ...detail,
      item: { ...scenario, agent_id: "<img src=x onerror=alert(1)>" },
    });

    renderPage();
    await chooseScenario(userEvent.setup());

    expect((await screen.findAllByText("timeout_after_commit")).length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText("<img src=x onerror=alert(1)>")).toBeInTheDocument();
    expect(document.querySelector("img[src='x']")).toBeNull();
    expect(screen.getByText("max_tool_effects")).toBeInTheDocument();
    expect(screen.getByText(/Scenario metadata map/i)).toBeInTheDocument();
    expect(studioApi.getScenario).toHaveBeenCalledWith(
      scenario.scenario_id,
      expect.any(AbortSignal),
    );
  });

  it("runs an explicit no-fault baseline and the selected registered fault", async () => {
    vi.mocked(studioApi.listScenarios).mockResolvedValue({
      items: [scenario],
      limit: 100,
      offset: 0,
      total: 1,
    });
    vi.mocked(studioApi.getScenario).mockResolvedValue(detail);
    vi.mocked(studioApi.runScenario)
      .mockResolvedValueOnce(runSummary("baseline-run", "PASSED", true))
      .mockResolvedValueOnce(runSummary("faulted-run", "FAILED", false));

    renderPage();
    const user = userEvent.setup();
    await chooseScenario(user);
    await screen.findByLabelText("Fault behavior for refund_order");
    await user.click(screen.getByRole("button", { name: "Run comparison" }));

    expect(await screen.findByText("baseline-run")).toBeInTheDocument();
    expect(await screen.findByText("faulted-run")).toBeInTheDocument();
    expect(screen.getByText("Baseline")).toBeInTheDocument();
    expect(screen.getByText("Fault injected")).toBeInTheDocument();
    expect(screen.getAllByText("max_tool_effects")).toHaveLength(3);
    expect(studioApi.runScenario).toHaveBeenNthCalledWith(
      1,
      { scenario_id: scenario.scenario_id, faults: [] },
      expect.any(AbortSignal),
    );
    expect(studioApi.runScenario).toHaveBeenNthCalledWith(
      2,
      {
        scenario_id: scenario.scenario_id,
        faults: [
          {
            target_type: "tool",
            target: "refund_order",
            occurrence: 1,
            behavior: "timeout_after_commit",
            transforms: [],
            seed: 0,
            latency_ms: 100,
          },
        ],
      },
      expect.any(AbortSignal),
    );
  });

  it("allows supported fault behavior and occurrence controls", async () => {
    vi.mocked(studioApi.listScenarios).mockResolvedValue({
      items: [scenario],
      limit: 100,
      offset: 0,
      total: 1,
    });
    vi.mocked(studioApi.getScenario).mockResolvedValue(detail);
    vi.mocked(studioApi.runScenario)
      .mockResolvedValueOnce(runSummary("baseline-run", "PASSED", true))
      .mockResolvedValueOnce(runSummary("faulted-run", "FAILED", false));

    renderPage();
    const user = userEvent.setup();
    await chooseScenario(user);
    await screen.findByLabelText("Fault behavior for refund_order");
    await user.selectOptions(
      screen.getByLabelText("Fault behavior for refund_order"),
      "error_response",
    );
    await user.clear(screen.getByLabelText("Occurrence for refund_order"));
    await user.type(screen.getByLabelText("Occurrence for refund_order"), "2");
    await user.click(screen.getByRole("button", { name: "Run comparison" }));

    await screen.findByText("faulted-run");
    expect(studioApi.runScenario).toHaveBeenNthCalledWith(
      2,
      {
        scenario_id: scenario.scenario_id,
        faults: [
          expect.objectContaining({ occurrence: 2, behavior: "error_response" }),
        ],
      },
      expect.any(AbortSignal),
    );
  });

  it("passes retrieval seed, latency, and transform controls as configured", async () => {
    const retrievalScenario = { ...scenario, scenario_id: "rag-retrieval" };
    const retrievalDetail: StudioScenarioDetail = {
      ...detail,
      item: retrievalScenario,
      faults: [
        {
          target_type: "retriever",
          target: "document_search",
          occurrence: 1,
          behavior: "increased_latency",
          transforms: ["empty_results"],
          seed: 12,
          latency_ms: 50,
        },
      ],
    };
    vi.mocked(studioApi.listScenarios).mockResolvedValue({
      items: [retrievalScenario],
      limit: 100,
      offset: 0,
      total: 1,
    });
    vi.mocked(studioApi.getScenario).mockResolvedValue(retrievalDetail);
    vi.mocked(studioApi.runScenario)
      .mockResolvedValueOnce(runSummary("baseline-run", "PASSED", true))
      .mockResolvedValueOnce(runSummary("faulted-run", "FAILED", false));

    renderPage();
    const user = userEvent.setup();
    await user.selectOptions(await screen.findByLabelText("Scenario"), "rag-retrieval");
    await screen.findByLabelText("Seed for document_search");
    await user.clear(screen.getByLabelText("Seed for document_search"));
    await user.type(screen.getByLabelText("Seed for document_search"), "99");
    await user.clear(screen.getByLabelText("Latency for document_search"));
    await user.type(screen.getByLabelText("Latency for document_search"), "250");
    await user.click(screen.getByLabelText("empty_results"));
    await user.click(screen.getByRole("button", { name: "Run comparison" }));
    await screen.findByText("faulted-run");

    expect(studioApi.runScenario).toHaveBeenNthCalledWith(
      2,
      {
        scenario_id: "rag-retrieval",
        faults: [
          expect.objectContaining({
            target_type: "retriever",
            target: "document_search",
            behavior: "increased_latency",
            transforms: [],
            seed: 99,
            latency_ms: 250,
          }),
        ],
      },
      expect.any(AbortSignal),
    );
  });

  it("requires at least one selected registered fault before a comparison", async () => {
    vi.mocked(studioApi.listScenarios).mockResolvedValue({
      items: [scenario],
      limit: 100,
      offset: 0,
      total: 1,
    });
    vi.mocked(studioApi.getScenario).mockResolvedValue(detail);

    renderPage();
    const user = userEvent.setup();
    await chooseScenario(user);
    await user.click(await screen.findByLabelText("Enable tool fault"));
    await user.click(screen.getByRole("button", { name: "Run comparison" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(/Enable at least one registered fault/i);
    expect(studioApi.runScenario).not.toHaveBeenCalled();
  });

  it("rejects invalid controls before making a simulation request", async () => {
    vi.mocked(studioApi.listScenarios).mockResolvedValue({
      items: [scenario],
      limit: 100,
      offset: 0,
      total: 1,
    });
    vi.mocked(studioApi.getScenario).mockResolvedValue(detail);

    renderPage();
    const user = userEvent.setup();
    await chooseScenario(user);
    await user.clear(await screen.findByLabelText("Occurrence for refund_order"));
    await user.type(screen.getByLabelText("Occurrence for refund_order"), "0");
    await user.click(screen.getByRole("button", { name: "Run comparison" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(/Occurrence must be a positive safe whole number/i);
    expect(studioApi.runScenario).not.toHaveBeenCalled();
  });

  it("shows empty and backend error states without enabling a run", async () => {
    vi.mocked(studioApi.listScenarios).mockResolvedValue({
      items: [],
      limit: 100,
      offset: 0,
      total: 0,
    });

    const { unmount } = renderPage();
    expect(await screen.findByText(/No registered scenarios/i)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Run comparison" })).toBeNull();
    unmount();

    vi.mocked(studioApi.listScenarios).mockRejectedValueOnce(
      new Error("Studio API unavailable"),
    );
    renderPage();
    expect(await screen.findByRole("alert")).toHaveTextContent(/Studio API unavailable/i);
  });

  it("surfaces cancellation and preserves a completed baseline row", async () => {
    vi.mocked(studioApi.listScenarios).mockResolvedValue({
      items: [scenario],
      limit: 100,
      offset: 0,
      total: 1,
    });
    vi.mocked(studioApi.getScenario).mockResolvedValue(detail);
    vi.mocked(studioApi.runScenario)
      .mockResolvedValueOnce(runSummary("baseline-run", "PASSED", true))
      .mockImplementationOnce((_request, signal) => new Promise((_resolve, reject) => {
        signal?.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")));
      }));

    renderPage();
    const user = userEvent.setup();
    await chooseScenario(user);
    await screen.findByLabelText("Fault behavior for refund_order");
    await user.click(screen.getByRole("button", { name: "Run comparison" }));
    await screen.findByText("baseline-run");
    await user.click(await screen.findByRole("button", { name: "Cancel run" }));

    expect(await screen.findByRole("status")).toHaveTextContent(/cancelled/i);
    expect(screen.getByText("baseline-run")).toBeInTheDocument();
    expect(studioApi.runScenario).toHaveBeenCalledTimes(2);
  });

  it("keeps pending injected runs locked and cancellable after attempted edits and reruns", async () => {
    vi.mocked(studioApi.listScenarios).mockResolvedValue({
      items: [scenario],
      limit: 100,
      offset: 0,
      total: 1,
    });
    vi.mocked(studioApi.getScenario).mockResolvedValue(detail);
    let injectedSignal: AbortSignal | undefined;
    vi.mocked(studioApi.runScenario)
      .mockResolvedValueOnce(runSummary("baseline-run", "PASSED", true))
      .mockImplementationOnce((_request, signal) => {
        injectedSignal = signal;
        return new Promise<StudioRunResponse>((_resolve, reject) => {
          signal?.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")));
        });
      });

    renderPage();
    const user = userEvent.setup();
    await chooseScenario(user);
    await screen.findByLabelText("Fault behavior for refund_order");
    await user.click(screen.getByRole("button", { name: "Run comparison" }));
    await waitFor(() => expect(studioApi.runScenario).toHaveBeenCalledTimes(2));
    expect(await screen.findByText("baseline-run")).toBeInTheDocument();

    const behavior = screen.getByLabelText("Fault behavior for refund_order");
    expect(behavior).toBeDisabled();
    fireEvent.change(behavior, { target: { value: "error_response" } });
    fireEvent.click(screen.getByRole("button", { name: "Running comparison…" }));
    expect(behavior).toHaveValue("timeout_after_commit");
    expect(studioApi.runScenario).toHaveBeenCalledTimes(2);

    await user.click(screen.getByRole("button", { name: "Cancel run" }));
    expect(await screen.findByRole("status")).toHaveTextContent(/cancelled/i);
    expect(injectedSignal?.aborted).toBe(true);
    expect(screen.getByText("baseline-run")).toBeInTheDocument();
    expect(screen.queryByText("faulted-run")).toBeNull();
    expect(studioApi.runScenario).toHaveBeenCalledTimes(2);
  });

  it("exports a bounded recipe that contains only registered identifiers and chosen faults", () => {
    const recipe = createSimulationRecipe({
      scenario: { ...scenario, schema_version: 3 },
      faults: detail.faults,
    });

    expect(recipe.schema_version).toBe(1);
    expect(recipe.artifact_type).toBe("agentrix_simulation_recipe");
    expect(recipe.scenario).toEqual({
      scenario_id: scenario.scenario_id,
      schema_version: 3,
      agent_id: scenario.agent_id,
    });
    expect(recipe.baseline).toEqual({ scenario_id: scenario.scenario_id, faults: [] });
    expect(recipe.injected.faults).toEqual([
      expect.objectContaining({ target: "refund_order", behavior: "timeout_after_commit" }),
    ]);
    expect(recipe).not.toHaveProperty("scenario.initial_state");
    expect(recipe).not.toHaveProperty("scenario.input");
    expect(new TextEncoder().encode(JSON.stringify(recipe)).byteLength).toBeLessThanOrEqual(65_536);
  });
});
