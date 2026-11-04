import { expect, test } from "@playwright/test";

const operatorCredential = process.env.AGENTRIX_TEST_OPERATOR_CREDENTIAL;

async function unlockWorkflowCreation(page: import("@playwright/test").Page) {
  test.skip(!operatorCredential, "Requires the isolated local operator credential to create workflows.");
  await page.goto("/providers");
  await page.getByRole("button", { name: "Unlock provider management" }).click();
  const unlock = page.getByRole("dialog", { name: "Unlock provider management" });
  await unlock.getByLabel("Local operator credential").fill(operatorCredential!);
  await unlock.getByRole("button", { name: "Unlock", exact: true }).click();
  await expect(unlock).toBeHidden();
}

test("implemented Studio pages load against the local coordinator", async ({ page }) => {
  const pageErrors: string[] = [];
  page.on("pageerror", (error) => pageErrors.push(error.message));
  const pages = [
    ["/", "Overview"],
    ["/workflows", "Workflows"],
    ["/simulation", "Simulation Lab"],
    ["/traces", "Traces"],
    ["/replays/compare", "Replay comparison"],
    ["/evaluations", "RAG evaluations"],
    ["/providers", "Models & Providers"],
    ["/workers", "Workers"],
    ["/approvals", "Approvals"],
    ["/system", "Coordinator status"],
  ] as const;

  for (const [route, heading] of pages) {
    await page.goto(route);
    await expect(page.getByRole("heading", { name: heading }).first()).toBeVisible();
    if (route === "/") {
      await page.screenshot({ path: test.info().outputPath("dashboard-healthy.png"), fullPage: true });
    }
  }
  expect(pageErrors).toEqual([]);
});

test("creates, executes, persists, and opens trace for a dependent Rust/Python workflow", async ({ page }) => {
  await unlockWorkflowCreation(page);
  const failedResponses: string[] = [];
  page.on("response", (response) => {
    if (response.url().includes("/v1/") && response.status() >= 400) {
      failedResponses.push(`${response.status()} ${response.url()}`);
    }
  });

  await page.goto("/workflows");
  await page.getByRole("link", { name: "Create workflow" }).click();
  await page.getByRole("button", { name: "Create workflow" }).click();
  await expect(page.getByRole("alert")).toContainText("Workflow name must contain");

  const name = `playwright-e2e-${Date.now()}`;
  await page.getByLabel("Workflow name").fill(name);
  await expect(page.getByRole("application", { name: "Workflow canvas", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Add step", exact: true }).click();
  await page.getByLabel("Step 1 name").fill("Identity step");
  await page.getByLabel("Step 1 handler").selectOption("json.identity");
  await page.getByLabel("Step 1 input JSON").fill('{"value":"from-rust"}');
  await page.getByRole("button", { name: "Add step", exact: true }).click();
  await page.getByLabel("Step 2 name").fill("Echo step");
  const pythonHandler = page.getByLabel("Step 2 handler");
  await expect(pythonHandler.locator('option[value="python.agentrix.workflow_output"]')).toHaveCount(1);
  await pythonHandler.selectOption("python.agentrix.workflow_output");
  await page.getByLabel("Step 2 input JSON").fill('{"value":"from-python"}');
  await expect(page.getByLabel("Step 2 depends on Step 1")).toBeChecked();
  await page.getByRole("button", { name: "Validate" }).click();
  await expect(page.getByRole("alert")).toHaveCount(0);

  const created = page.waitForResponse((response) => response.url().endsWith("/v1/workflows") && response.request().method() === "POST");
  await page.getByRole("button", { name: "Create workflow" }).click();
  const createResponse = await created;
  expect(createResponse.ok()).toBeTruthy();
  const submittedWorkflow = await createResponse.json() as { id?: string };
  expect(submittedWorkflow.id).toMatch(/^[0-9a-f-]{36}$/i);
  console.info(`Local-stack workflow ID: ${submittedWorkflow.id}; handlers=json.identity,python.agentrix.workflow_output`);
  await expect(page.getByText("COMPLETED", { exact: true }).first()).toBeVisible({ timeout: 20_000 });
  await expect(page.getByText(name, { exact: true }).first()).toBeVisible();

  await page.screenshot({ path: test.info().outputPath("workflow-completed.png"), fullPage: true });
  const graphTab = page.getByRole("button", { name: "Execution graph", exact: true });
  await graphTab.click();
  await expect(page.getByRole("table", { name: "Persisted workflow dependencies" })).toContainText("COMPLETED");
  const traceTab = page.getByRole("button", { name: "Distributed trace", exact: true });
  await traceTab.click();
  await expect(traceTab).toHaveAttribute("aria-pressed", "true");
  await expect(page.getByRole("region", { name: "Three-panel workflow trace debugger" })).toBeVisible();
  expect(failedResponses).toEqual([]);
});

test("runs a registered simulation baseline and fault comparison", async ({ page }) => {
  await page.goto("/simulation");
  const scenario = page.getByLabel("Scenario", { exact: true });
  await expect(scenario.locator("option")).not.toHaveCount(1);
  await scenario.selectOption("refund-safe-001");
  const run = page.getByRole("button", { name: "Run comparison" });
  await expect(run).toBeEnabled();
  await run.click();
  await expect(page.getByText("Baseline", { exact: true })).toBeVisible({ timeout: 20_000 });
  await expect(page.getByText("Fault injected", { exact: true })).toBeVisible({ timeout: 20_000 });
  await expect(page.getByText("max_tool_effects", { exact: true })).toHaveCount(3);
  await expect(page.getByRole("button", { name: "Export regression recipe" })).toBeVisible();
});

test("records a deterministic supplied-evidence RAG evaluation through Studio API", async ({ page }) => {
  await page.goto("/evaluations");
  await page.getByRole("button", { name: "Evaluation workbench" }).click();
  await page.getByLabel("RAG dataset JSON").fill(JSON.stringify({
    dataset_id: "browser-local-check",
    dataset_version: "1",
    corpus_version: "1",
    k: 2,
    samples: [{ query_id: "q1", ranked_document_ids: ["doc-a", "doc-b"], relevance: { "doc-a": 2, "doc-b": 0 } }],
  }));
  const evaluation = page.waitForResponse((response) => response.url().includes("/evaluations/rag") && response.request().method() === "POST");
  await page.getByRole("button", { name: "Evaluate supplied RAG evidence" }).click();
  const response = await evaluation;
  expect(response.ok()).toBeTruthy();
  await expect(page.getByText(/Recall@k/i).last()).toBeVisible();
  await expect(page.getByRole("heading", { name: "Returned deterministic RAG evaluation" })).toBeVisible();
  await expect(page.getByText("browser-local-check", { exact: true })).toBeVisible();
});

test("worker refresh and invalid approval credentials remain bounded and explicit", async ({ page }) => {
  const workersResponsePromise = page.waitForResponse((response) => response.url().includes("/v1/console/workers") && response.request().method() === "GET");
  await page.goto("/workers");
  const workersTable = page.getByRole("table", { name: "Registered workers and lease evidence" });
  await expect(workersTable).toBeVisible();
  const initialWorkers = await workersResponsePromise;
  expect(initialWorkers.ok()).toBeTruthy();
  const initialWorkerItems = (await initialWorkers.json() as { items: unknown[] }).items;
  await expect(workersTable.getByRole("row")).toHaveCount(initialWorkerItems.length + 1);
  const workersRefresh = page.waitForResponse((response) => response.url().includes("/v1/console/workers"));
  await page.getByRole("button", { name: "Refresh" }).click();
  const refreshedWorkers = await workersRefresh;
  expect(refreshedWorkers.ok()).toBeTruthy();
  const refreshedWorkerItems = (await refreshedWorkers.json() as { items: unknown[] }).items;
  await expect(workersTable.getByRole("row")).toHaveCount(refreshedWorkerItems.length + 1);

  await page.goto("/approvals");
  await page.getByLabel("Local operator credential").fill("invalid-browser-credential");
  await page.getByRole("button", { name: "Unlock approvals" }).click();
  await expect(page.getByRole("alert")).toContainText("versioned local operator credential");
  await expect(page.getByRole("heading", { name: "Unlock to inspect approvals" })).toBeVisible();
});

test("provider registry exposes configured Groq metadata without invoking inference", async ({ page }) => {
  await page.goto("/providers");
  await expect(page.getByRole("heading", { name: "Your providers" })).toBeVisible();
  await page.getByRole("button", { name: "+ Add Provider" }).click();
  const unlock = page.getByRole("dialog", { name: "Unlock provider management" });
  await expect(unlock).toBeVisible();
  await unlock.getByRole("button", { name: "Close" }).click();
  const advanced = page.getByText("Advanced provider diagnostics", { exact: true });
  await advanced.click();
  const groq = page.locator("article.provider-card").filter({ has: page.getByRole("heading", { name: "GroqCloud" }) });
  await expect(groq).toContainText("openai/gpt-oss-120b");
  await expect(groq).toContainText("Server live-call gate");
  await expect(groq).toContainText("Disabled");
  await expect(page.getByText(/No inference call is sent automatically/)).toBeVisible();
  const connectionCheck = page.waitForResponse((response) => response.url().includes("/providers/groq/health") && response.request().method() === "POST");
  await groq.getByRole("button", { name: "Test connection" }).click();
  const result = await connectionCheck;
  expect(result.status()).toBe(200);
  const verification = await result.json() as { verification_level?: string; configured_model_available?: boolean | null; error_code?: string | null; provider_http_status?: number | null; checked_at?: string | null };
  expect(["reachable", "authenticated", "model_available"]).toContain(verification.verification_level);
  expect(verification.provider_http_status).toBe(200);
  await expect(groq.getByRole("status")).toBeVisible();
  await page.screenshot({ path: test.info().outputPath("groq-metadata-verified.png"), fullPage: true });
  console.info(`Groq metadata case=groq-env-model-check checked_at=${verification.checked_at}; ${result.request().method()} ${new URL(result.url()).pathname} HTTP ${result.status()}; upstream GET https://api.groq.com/openai/v1/models HTTP ${verification.provider_http_status}; verification=${verification.verification_level}; model_available=${verification.configured_model_available}; error_code=${verification.error_code ?? "none"}; no inference request was made.`);
});

test("strict replay page remains a local artifact viewer and rejects invalid input", async ({ page }) => {
  await page.goto("/replays/compare");
  await expect(page.getByText(/browser reads evidence only; it never executes an agent/)).toBeVisible();
  const input = page.getByLabel("Regression artifact JSON file");
  await input.setInputFiles({ name: "invalid.json", mimeType: "application/json", buffer: Buffer.from("not-json") });
  await expect(page.getByRole("alert")).toBeVisible();
  await expect(page.getByText(/not uploaded or stored in browser storage/)).toBeVisible();
});

test("@live-llm Groq inference is opt-in and must show a visible response", async ({ page }) => {
  test.skip(process.env.AGENTRIX_E2E_LIVE_LLM !== "1", "Live inference requires explicit opt-in and available shared quota.");
  await page.goto("/evaluations");
  await page.getByRole("button", { name: "Evaluation workbench" }).click();
  await page.getByRole("button", { name: "Groundedness judge" }).click();
  await expect(page.getByText(/live provider judgment/i)).toBeVisible();
  // This live test is deliberately not submitted by routine regressions; use only after checking the shared limiter.
});
