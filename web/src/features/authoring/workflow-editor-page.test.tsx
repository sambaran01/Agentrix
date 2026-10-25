import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useParams } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { api, ApiRequestError } from "@/lib/api";
import type { WorkflowSummary } from "@/lib/types";
import { authoringRoutes } from "./routes";

const created: WorkflowSummary = {
  id: "returned-run-42", name: "Draft run", status: "PENDING", version: 1,
  created_at: "2026-10-25T10:00:00Z", updated_at: "2026-10-25T10:00:00Z", completed_at: null,
};

function CreatedWorkflow() {
  return <h1>Created workflow {useParams().workflowId}</h1>;
}

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/workflows/new"]}>
        <Routes>
          {authoringRoutes.routes.map((route) => <Route key={route.path} path={route.path} element={route.element} />)}
          <Route path="/workflows/:workflowId" element={<CreatedWorkflow />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

async function addStep() {
  await userEvent.click(await screen.findByRole("button", { name: "Add step" }));
}

async function readyDraft() {
  renderPage();
  await addStep();
  fireEvent.change(screen.getByLabelText("Workflow name"), { target: { value: "Draft run" } });
}

describe("workflow authoring", () => {
  beforeEach(() => {
    vi.spyOn(api, "listWorkflowHandlers").mockResolvedValue({ items: ["json.identity", "python.check"], limit: 50, offset: 0 });
    vi.spyOn(api, "createWorkflow").mockResolvedValue(created);
  });

  it("loads only a bounded coordinator handler page before enabling authoring", async () => {
    vi.mocked(api.listWorkflowHandlers).mockImplementation(() => new Promise(() => {}));
    renderPage();
    expect(screen.getByRole("status")).toHaveTextContent("Loading workflow handlers");
    expect(screen.queryByRole("button", { name: "Add step" })).not.toBeInTheDocument();
    expect(api.listWorkflowHandlers).toHaveBeenCalledWith({ limit: 50, offset: 0 }, expect.any(AbortSignal));
  });

  it("shows coordinator errors with an explicit read retry", async () => {
    vi.mocked(api.listWorkflowHandlers).mockRejectedValueOnce(new Error("unreachable"));
    renderPage();
    expect(await screen.findByRole("alert")).toHaveTextContent("Workflow handlers unavailable");
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByRole("button", { name: "Add step" })).toBeEnabled();
  });

  it("does not invent choices when the allowlist is empty", async () => {
    vi.mocked(api.listWorkflowHandlers).mockResolvedValue({ items: [], limit: 50, offset: 0 });
    renderPage();
    expect(await screen.findByRole("heading", { name: "No workflow handlers available" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Create workflow" })).not.toBeInTheDocument();
  });

  it("explains serial readiness, explicit inputs, and immutable submitted runs", async () => {
    await readyDraft();
    expect(document.getElementById("main-content")).toBe(screen.getByRole("main"));
    expect(screen.getByText(/one active step per workflow/i)).toBeInTheDocument();
    expect(screen.getByText(/outputs are not passed automatically/i)).toBeInTheDocument();
    expect(screen.getByText(/creates a new immutable run/i)).toBeInTheDocument();
    expect(within(screen.getByLabelText("Step 1 handler")).getAllByRole("option").map((option) => option.textContent))
      .toEqual(["json.identity", "python.check"]);
  });

  it("edits dependencies using focusable controls and refuses a cycle", async () => {
    const user = userEvent.setup();
    await readyDraft();
    await addStep();
    const dependency = screen.getByLabelText("Step 2 depends on Step 1");
    dependency.focus();
    await user.keyboard(" ");
    expect(dependency).toBeChecked();
    const backEdge = screen.getByLabelText("Step 1 depends on Step 2");
    backEdge.focus();
    await user.keyboard(" ");
    expect(await screen.findByRole("alert")).toHaveTextContent(/cycle/i);
    expect(backEdge).not.toBeChecked();
    dependency.focus();
    await user.keyboard(" ");
    expect(dependency).not.toBeChecked();
    expect(screen.getByRole("list", { name: "Ordered steps" })).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Dependency graph" })).toBeInTheDocument();
  });

  it("removes a step and its edges without leaving dangling references", async () => {
    await readyDraft();
    await addStep();
    await userEvent.click(screen.getByLabelText("Step 2 depends on Step 1"));
    await userEvent.click(screen.getByRole("button", { name: "Remove Step 1" }));
    await userEvent.click(screen.getByRole("button", { name: "Create workflow" }));
    await screen.findByRole("heading", { name: /Created workflow/ });
    expect(api.createWorkflow).toHaveBeenCalledWith(expect.objectContaining({
      steps: [expect.objectContaining({ name: "Step 2", depends_on: [] })],
    }));
  });

  it("restores keyboard focus to the remaining step after removing the first of two steps", async () => {
    const user = userEvent.setup();
    renderPage();
    const add = await screen.findByRole("button", { name: "Add step" });
    add.focus();
    await user.keyboard("{Enter}");
    expect(screen.getByLabelText("Step 1 name")).toHaveFocus();
    add.focus();
    await user.keyboard("{Enter}");
    const remainingName = screen.getByLabelText("Step 2 name");
    expect(remainingName).toHaveFocus();
    screen.getByRole("button", { name: "Remove Step 1" }).focus();
    await user.keyboard("{Enter}");
    expect(remainingName).toHaveFocus();
    expect(screen.queryByLabelText("Step 2 name")).not.toBeInTheDocument();
  });

  it.each(["{bad", "[]", '{"value": 1e400}'])("blocks invalid JSON object input: %s", async (input) => {
    await readyDraft();
    fireEvent.change(screen.getByLabelText("Step 1 input JSON"), { target: { value: input } });
    await userEvent.click(screen.getByRole("button", { name: "Create workflow" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/JSON|finite/i);
    expect(api.createWorkflow).not.toHaveBeenCalled();
  });

  it("rejects inputs beyond the UTF-8 byte budget", async () => {
    await readyDraft();
    fireEvent.change(screen.getByLabelText("Workflow input JSON"), { target: { value: JSON.stringify({ value: "é".repeat(530_000) }) } });
    await userEvent.click(screen.getByRole("button", { name: "Create workflow" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/1 MiB/i);
    expect(api.createWorkflow).not.toHaveBeenCalled();
  });

  it("rejects duplicate names and invalid retry delay relationships", async () => {
    await readyDraft();
    await addStep();
    fireEvent.change(screen.getByLabelText("Step 2 name"), { target: { value: "Step 1" } });
    await userEvent.click(screen.getByRole("button", { name: "Create workflow" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/unique/i);
    fireEvent.change(screen.getByLabelText("Step 2 name"), { target: { value: "Step 2" } });
    fireEvent.change(screen.getByLabelText("Step 1 maximum delay (ms)"), { target: { value: "50" } });
    await userEvent.click(screen.getByRole("button", { name: "Create workflow" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/maximum delay/i);
    expect(api.createWorkflow).not.toHaveBeenCalled();
  });

  it.each(["x".repeat(129), "invalid\u007fname"])("rejects a workflow name outside the coordinator contract", async (name) => {
    await readyDraft();
    fireEvent.change(screen.getByLabelText("Workflow name"), { target: { value: name } });
    await userEvent.click(screen.getByRole("button", { name: "Create workflow" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/name/i);
    expect(api.createWorkflow).not.toHaveBeenCalled();
  });

  it("bounds the combined inputs, including multiple individually valid JSON objects", async () => {
    await readyDraft();
    fireEvent.change(screen.getByLabelText("Workflow input JSON"), { target: { value: JSON.stringify({ value: "a".repeat(530_000) }) } });
    fireEvent.change(screen.getByLabelText("Step 1 input JSON"), { target: { value: JSON.stringify({ value: "a".repeat(530_000) }) } });
    await userEvent.click(screen.getByRole("button", { name: "Create workflow" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/combined.*1 MiB/i);
    expect(api.createWorkflow).not.toHaveBeenCalled();
  });

  it("bounds nested JSON before submission", async () => {
    await readyDraft();
    fireEvent.change(screen.getByLabelText("Step 1 input JSON"), { target: { value: '{"value":'.repeat(66) + "0" + "}".repeat(66) } });
    await userEvent.click(screen.getByRole("button", { name: "Create workflow" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/nesting/i);
    expect(api.createWorkflow).not.toHaveBeenCalled();
  });

  it("retains the draft after submission rejection without automatically retrying the POST", async () => {
    vi.mocked(api.createWorkflow).mockRejectedValue(new ApiRequestError(400, "bad_request"));
    await readyDraft();
    await userEvent.click(screen.getByRole("button", { name: "Create workflow" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/could not create/i);
    expect(screen.getByLabelText("Workflow name")).toHaveValue("Draft run");
    expect(api.createWorkflow).toHaveBeenCalledTimes(1);
  });

  it("submits explicit roots and edited retry policy once, then opens the returned ID", async () => {
    let finish!: (workflow: WorkflowSummary) => void;
    vi.mocked(api.createWorkflow).mockReturnValue(new Promise((resolve) => { finish = resolve; }));
    await readyDraft();
    fireEvent.change(screen.getByLabelText("Step 1 maximum attempts"), { target: { value: "2" } });
    await userEvent.click(screen.getByLabelText("Step 1 retry TIMEOUT"));
    await userEvent.dblClick(screen.getByRole("button", { name: "Create workflow" }));
    expect(screen.getByRole("button", { name: "Creating workflow…" })).toBeDisabled();
    expect(api.createWorkflow).toHaveBeenCalledTimes(1);
    expect(api.createWorkflow).toHaveBeenCalledWith({
      name: "Draft run", input: {}, steps: [expect.objectContaining({
        id: expect.stringMatching(/^[0-9a-f-]{36}$/), name: "Step 1", handler_id: "json.identity", input: {}, depends_on: [],
        retry_policy: expect.objectContaining({ max_attempts: 2, retryable_error_categories: ["TIMEOUT"] }),
      })],
    });
    finish(created);
    await waitFor(() => expect(screen.getByRole("heading", { name: "Created workflow returned-run-42" })).toBeInTheDocument());
  });
});
