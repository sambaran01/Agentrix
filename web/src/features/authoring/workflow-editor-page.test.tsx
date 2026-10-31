import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useParams } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { api, ApiRequestError } from "@/lib/api";
import { ProviderCredentialApiError, providerCredentialApi } from "@/lib/provider-credentials-api";
import type { WorkflowSummary } from "@/lib/types";
import { WorkflowEditorPage } from "./workflow-editor-page";

vi.mock("./workflow-canvas", () => ({
  friendlyHandlerName: (id: string) => id.split(".").at(-1) ?? id,
  WorkflowCanvas: ({ steps, onSelect, onDropHandler }: {
    steps: Array<{ step_id: string; name: string; handler_id: string; position: { x: number; y: number } }>;
    onSelect: (id: string) => void;
    onDropHandler: (handler: string, position: { x: number; y: number }) => void;
  }) => <div role="application" aria-label="Workflow canvas" onDrop={(event) => {
    event.preventDefault();
    onDropHandler(event.dataTransfer.getData("application/agentrix-handler"), { x: 200, y: 200 });
  }} onDragOver={(event) => event.preventDefault()}>
    {steps.map((step) => <button type="button" key={step.step_id} data-position={JSON.stringify(step.position)} aria-label={`${step.name}, ${step.handler_id}`} onClick={() => onSelect(step.step_id)}>{step.name}</button>)}
  </div>,
}));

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
          <Route path="/workflows/new" element={<WorkflowEditorPage />} />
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
    localStorage.clear();
    vi.spyOn(api, "listWorkflowHandlers").mockResolvedValue({ items: ["json.identity", "python.check"], limit: 50, offset: 0 });
    vi.spyOn(api, "createWorkflow").mockResolvedValue(created);
    vi.spyOn(providerCredentialApi, "currentSession").mockResolvedValue({ csrf_token: "b".repeat(64), expires_at: "2026-10-31T00:30:00Z" });
  });

  it("loads only a bounded coordinator handler page before enabling authoring", async () => {
    vi.mocked(api.listWorkflowHandlers).mockImplementation(() => new Promise(() => {}));
    renderPage();
    expect(screen.getByRole("status")).toHaveTextContent("Loading executable handlers");
    expect(screen.queryByRole("button", { name: "Add step" })).not.toBeInTheDocument();
    expect(api.listWorkflowHandlers).toHaveBeenCalledWith({ limit: 50, offset: 0 }, expect.any(AbortSignal));
  });

  it("selects saved Groq metadata without putting a provider secret in workflow input", async () => {
    vi.spyOn(api, "listWorkflowHandlers").mockResolvedValue({ items: [
      "python.agentrix.llm_model_call",
      "python.agentrix.workflow_input",
      "python.agentrix.prompt_template",
      "python.agentrix.workflow_output",
    ], limit: 50, offset: 0 });
    vi.spyOn(providerCredentialApi, "list").mockResolvedValue({ credentials: [{
      id: "70f49af7-338d-4fef-a0a4-54a5b727a1de",
      provider_id: "groq",
      display_name: "Local acceptance provider",
      model_id: "local-agentrix-test-v1",
      status: "configured",
      verification_level: "configured",
      last_error_code: null,
      created_at: "2026-10-31T00:00:00Z",
      updated_at: "2026-10-31T00:00:00Z",
      last_verified_at: null,
      has_credential: true,
    }] });
    renderPage();
    await addStep();
    await screen.findByRole("option", { name: "Local acceptance provider · GroqCloud" });
    await userEvent.selectOptions(screen.getByLabelText("Step 1 saved provider"), "70f49af7-338d-4fef-a0a4-54a5b727a1de");
    expect(screen.getByLabelText("Step 1 model identifier")).toHaveValue("local-agentrix-test-v1");
    const input = screen.getByLabelText("Step 1 input JSON");
    const value = JSON.parse((input as HTMLTextAreaElement).value) as Record<string, unknown>;
    expect(value).toMatchObject({
      credential_id: "70f49af7-338d-4fef-a0a4-54a5b727a1de",
      provider_id: "groq",
      model_id: "local-agentrix-test-v1",
    });
    expect(JSON.stringify(value)).not.toContain("api_key");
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
    expect(await screen.findByRole("heading", { name: "No executable handlers" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Create workflow" })).not.toBeInTheDocument();
  });

  it("explains serial readiness, explicit mappings, and immutable submitted runs", async () => {
    await readyDraft();
    expect(document.getElementById("main-content")).toBe(screen.getByRole("main"));
    expect(screen.getByText(/one active step per workflow/i)).toBeInTheDocument();
    expect(screen.getByText(/values pass only through explicit mappings/i)).toBeInTheDocument();
    expect(screen.getByText(/creates a new immutable run/i)).toBeInTheDocument();
    expect(within(screen.getByLabelText("Step 1 handler")).getAllByRole("option").map((option) => option.textContent))
      .toEqual(["json.identity", "python.check"]);
  });

  it("adds an explicit workflow-input mapping to the durable create request", async () => {
    await readyDraft();
    await addStep();
    await userEvent.click(screen.getByRole("tab", { name: "Workflow input" }));
    fireEvent.change(screen.getByLabelText("Workflow input JSON"), { target: { value: JSON.stringify({ question: "what?" }) } });
    await userEvent.click(screen.getByRole("button", { name: "Step 2, json.identity" }));
    await userEvent.click(screen.getByText("Map data into this node"));
    fireEvent.change(screen.getByLabelText("Step 2 mapping target"), { target: { value: "question" } });
    fireEvent.change(screen.getByLabelText("Step 2 mapping path"), { target: { value: "question" } });
    fireEvent.change(screen.getByLabelText("Step 2 mapping expected type"), { target: { value: "string" } });
    await userEvent.click(screen.getByRole("button", { name: "Add mapping" }));
    await userEvent.click(screen.getByRole("button", { name: "Create workflow" }));
    await screen.findByRole("heading", { name: /Created workflow/ });
    expect(api.createWorkflow).toHaveBeenCalledWith(expect.objectContaining({
      dataflow_version: 1,
      input: { question: "what?" },
      steps: expect.arrayContaining([expect.objectContaining({
        name: "Step 2",
        input: { question: { $agentrix_ref: { version: 1, source: { kind: "workflow_input", path: ["question"] }, expected_type: "string" } } },
      })]),
    }), "b".repeat(64));
  });

  it("edits dependencies using focusable controls and refuses a cycle", async () => {
    const user = userEvent.setup();
    await readyDraft();
    await addStep();
    const dependency = screen.getByLabelText("Step 2 depends on Step 1");
    expect(dependency).toBeChecked();
    await user.click(screen.getByRole("button", { name: "Step 1, json.identity" }));
    const backEdge = screen.getByLabelText("Step 1 depends on Step 2");
    await user.click(backEdge);
    expect(await screen.findByRole("alert")).toHaveTextContent(/cycle/i);
    expect(backEdge).not.toBeChecked();
    await user.click(screen.getByRole("button", { name: "Step 2, json.identity" }));
    const selectedDependency = screen.getByLabelText("Step 2 depends on Step 1");
    expect(selectedDependency).toBeChecked();
    expect(screen.getByRole("region", { name: "Dependency graph" })).toBeInTheDocument();
  });

  it("offers only live coordinator handlers in a drag-and-drop palette and adds the selected handler", async () => {
    await readyDraft();
    const palette = screen.getByRole("complementary", { name: "Registered handlers" });
    expect(within(palette).getByText("json.identity")).toBeInTheDocument();
    expect(within(palette).getByText("python.check")).toBeInTheDocument();
    await userEvent.click(within(palette).getByRole("button", { name: /checkpython\.check/i }));
    expect(screen.getByRole("button", { name: "Step 2, python.check" })).toBeInTheDocument();
    expect(screen.getByLabelText("Step 2 handler")).toHaveValue("python.check");
    expect(screen.getByRole("application", { name: /Workflow canvas/ })).toBeInTheDocument();
  });

  it("accepts a palette drag on the canvas and maps it to the selected allowlisted handler", async () => {
    renderPage();
    const palette = await screen.findByRole("complementary", { name: "Registered handlers" });
    const item = within(palette).getByRole("button", { name: /checkpython\.check/i });
    const canvas = screen.getByRole("application", { name: "Workflow canvas" });
    const values = new Map<string, string>();
    const dataTransfer = { setData: (key: string, value: string) => values.set(key, value), getData: (key: string) => values.get(key) ?? "", effectAllowed: "" };
    fireEvent.dragStart(item, { dataTransfer });
    fireEvent.drop(canvas, { dataTransfer });
    expect(await screen.findByLabelText("Step 1 handler")).toHaveValue("python.check");
  });

  it("preserves graph coordinates through advanced JSON export and import", async () => {
    await readyDraft();
    await userEvent.click(screen.getByLabelText("More workflow actions"));
    await userEvent.click(screen.getByRole("button", { name: "Advanced JSON" }));
    await userEvent.click(screen.getByRole("button", { name: "Export current draft" }));
    const editor = screen.getByLabelText("Workflow JSON import/export");
    const exported = JSON.parse((editor as HTMLTextAreaElement).value) as { steps: Array<{ position?: { x: number; y: number } }> };
    expect(exported.steps[0]?.position).toEqual({ x: 80, y: 80 });
    await userEvent.click(screen.getByRole("button", { name: "Import JSON" }));
    expect(screen.getByRole("button", { name: "Step 1, json.identity" })).toHaveAttribute("data-position", JSON.stringify({ x: 80, y: 80 }));
  });

  it("removes a step and its edges without leaving dangling references", async () => {
    await readyDraft();
    await addStep();
    await userEvent.click(screen.getByRole("button", { name: "Step 1, json.identity" }));
    await userEvent.click(screen.getByRole("button", { name: "Remove node" }));
    await userEvent.click(screen.getByRole("button", { name: "Create workflow" }));
    await screen.findByRole("heading", { name: /Created workflow/ });
    expect(api.createWorkflow).toHaveBeenCalledWith(expect.objectContaining({
      steps: [expect.objectContaining({ name: "Step 2", depends_on: [] })],
    }), "b".repeat(64));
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
    await userEvent.click(screen.getByRole("button", { name: "Step 1, json.identity" }));
    screen.getByRole("button", { name: "Remove node" }).focus();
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
    await userEvent.click(screen.getByRole("tab", { name: "Workflow input" }));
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
    await userEvent.click(screen.getByRole("button", { name: "Step 1, json.identity" }));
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
    fireEvent.change(screen.getByLabelText("Step 1 input JSON"), { target: { value: JSON.stringify({ value: "a".repeat(530_000) }) } });
    await userEvent.click(screen.getByRole("tab", { name: "Workflow input" }));
    fireEvent.change(screen.getByLabelText("Workflow input JSON"), { target: { value: JSON.stringify({ value: "a".repeat(530_000) }) } });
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

  it("requires an active operator session and does not POST an unauthenticated workflow", async () => {
    vi.mocked(providerCredentialApi.currentSession).mockRejectedValueOnce(new ProviderCredentialApiError(401, "operator_unauthorized"));
    await readyDraft();
    await userEvent.click(screen.getByRole("button", { name: "Create workflow" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/unlock provider management/i);
    expect(api.createWorkflow).not.toHaveBeenCalled();
    expect(screen.getByLabelText("Workflow name")).toHaveValue("Draft run");
  });

  it("submits explicit roots and edited retry policy once, then opens the returned ID", async () => {
    let finish!: (workflow: WorkflowSummary) => void;
    vi.mocked(api.createWorkflow).mockReturnValue(new Promise((resolve) => { finish = resolve; }));
    await readyDraft();
    fireEvent.change(screen.getByLabelText("Step 1 maximum attempts"), { target: { value: "2" } });
    await userEvent.click(screen.getByLabelText("Step 1 retry TIMEOUT"));
    await userEvent.dblClick(screen.getByRole("button", { name: "Create workflow" }));
    expect(screen.getByRole("button", { name: "Creating…" })).toBeDisabled();
    expect(api.createWorkflow).toHaveBeenCalledTimes(1);
    expect(api.createWorkflow).toHaveBeenCalledWith({
      name: "Draft run", input: {}, steps: [expect.objectContaining({
        id: expect.stringMatching(/^[0-9a-f-]{36}$/), name: "Step 1", handler_id: "json.identity", input: {}, depends_on: [],
        retry_policy: expect.objectContaining({ max_attempts: 2, retryable_error_categories: ["TIMEOUT"] }),
      })],
    }, "b".repeat(64));
    finish(created);
    await waitFor(() => expect(screen.getByRole("heading", { name: "Created workflow returned-run-42" })).toBeInTheDocument());
  });
});
