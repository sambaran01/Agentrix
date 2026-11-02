import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiRequestError, api } from "@/lib/api";
import type { AmbiguousInferenceAttempt } from "@/lib/types";
import { FailureRecoveryPage } from "./failure-recovery-page";
import { llmLabRoutes } from "./routes";

function attempt(overrides: Partial<AmbiguousInferenceAttempt> = {}): AmbiguousInferenceAttempt {
  return {
    id: "inference-attempt-1",
    workflow_id: "workflow-1",
    workflow_name: "Invoice workflow",
    step_id: "step-llm",
    step_name: "Classify invoice",
    status: "OUTCOME_UNKNOWN",
    provider_id: "groq",
    model_id: "fixture-model",
    request_id: null,
    dispatched_at: "2026-11-01T10:00:00Z",
    error_code: "provider_timeout",
    version: 3,
    recovery_decision: {
      action: "acknowledge_unknown",
      actor_credential_id: "operator-1",
      evidence_reference: null,
      reason: "Provider outcome remains unknown",
    },
    dispatch_may_have_occurred: true,
    replacement_attempt_id: null,
    replacement_attempt_status: null,
    replacement_attempt_request_id: null,
    replacement_attempt_updated_at: null,
    replacement_attempt_error_code: null,
    created_at: "2026-11-01T09:59:00Z",
    updated_at: "2026-11-01T10:01:00Z",
    ...overrides,
  };
}

function renderPage() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter><FailureRecoveryPage /></MemoryRouter>
    </QueryClientProvider>,
  );
}

afterEach(() => vi.restoreAllMocks());

describe("failure and recovery evidence matrix", () => {
  it("shows real ambiguous provider attempts and links to workflow evidence", async () => {
    vi.spyOn(api, "listAmbiguousInferenceAttempts").mockResolvedValue({ items: [attempt()] });
    renderPage();

    const record = await screen.findByRole("row", { name: /Invoice workflow/ });
    expect(record).toHaveTextContent("OUTCOME_UNKNOWN");
    expect(record).toHaveTextContent("groq");
    expect(record).toHaveTextContent("Yes");
    expect(record).toHaveTextContent("acknowledge_unknown");
    expect(within(record).getByRole("link", { name: "Open workflow evidence" })).toHaveAttribute(
      "href",
      "/workflows/workflow-1?tab=steps",
    );
    expect(screen.getByText("Unavailable from current APIs")).toBeInTheDocument();
    expect(screen.getByText(/No endpoint returns scenario-by-scenario/)).toBeInTheDocument();
    expect(api.listAmbiguousInferenceAttempts).toHaveBeenCalledWith(expect.any(AbortSignal));
  });

  it("loads persisted recovery audit events for a selected attempt", async () => {
    const user = userEvent.setup();
    const record = attempt();
    vi.spyOn(api, "listAmbiguousInferenceAttempts").mockResolvedValue({ items: [record] });
    vi.spyOn(api, "getInferenceRecovery").mockResolvedValue({
      attempt: record,
      audit: [{
        event_type: "recovery_authorized",
        actor: "local_operator",
        metadata: { reason: "Verified with independent evidence" },
        occurred_at: "2026-11-01T10:02:00Z",
      }],
    });
    renderPage();

    await user.click(await screen.findByRole("button", { name: "View recovery audit" }));
    expect(await screen.findByText("recovery_authorized")).toBeInTheDocument();
    expect(screen.getByText("local_operator")).toBeInTheDocument();
    expect(api.getInferenceRecovery).toHaveBeenCalledWith(record.id, expect.any(AbortSignal));
  });

  it("distinguishes an empty response from unavailable recovery evidence", async () => {
    vi.spyOn(api, "listAmbiguousInferenceAttempts").mockResolvedValue({ items: [] });
    renderPage();

    expect(await screen.findByText("No ambiguous inference attempts were returned.")).toBeInTheDocument();
    expect(screen.getByText(/latest 100 matching records/)).toBeInTheDocument();
  });

  it("shows a retryable error when the coordinator cannot return attempt evidence", async () => {
    vi.spyOn(api, "listAmbiguousInferenceAttempts").mockRejectedValue(new Error("offline"));
    renderPage();

    expect(await screen.findByRole("alert")).toHaveTextContent("Inference recovery evidence is unavailable");
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });

  it("explains how to restore an expired operator session", async () => {
    vi.spyOn(api, "listAmbiguousInferenceAttempts").mockRejectedValue(
      new ApiRequestError(401, "operator_unauthorized"),
    );
    renderPage();

    expect(await screen.findByRole("alert")).toHaveTextContent("Operator session required");
    expect(screen.getByRole("link", { name: "Unlock operator session" })).toHaveAttribute(
      "href",
      "/providers",
    );
  });

  it("registers the failure-recovery matrix route", () => {
    expect(llmLabRoutes.routes.some((route) => route.path === "/llm-lab/failure-recovery")).toBe(true);
  });
});
