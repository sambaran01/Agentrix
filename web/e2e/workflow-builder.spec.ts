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

test("visual workflow canvas edits, saves, validates, and submits a real coordinator DAG", async ({ page }) => {
  await unlockWorkflowCreation(page);
  const pageErrors: string[] = [];
  const failedApiResponses: string[] = [];
  let submittedBody: Record<string, unknown> | null = null;
  page.on("pageerror", (error) => pageErrors.push(error.message));
  page.on("response", (response) => {
    if (response.url().includes("/v1/") && response.status() >= 400) failedApiResponses.push(`${response.status()} ${new URL(response.url()).pathname}`);
  });
  page.on("request", (request) => {
    if (request.url().endsWith("/v1/workflows") && request.method() === "POST") submittedBody = request.postDataJSON() as Record<string, unknown>;
  });

  const registry = page.waitForResponse((response) => response.url().includes("/v1/workflow-handlers") && response.request().method() === "GET");
  await page.goto("/workflows/new");
  const handlerResponse = await registry;
  expect(handlerResponse.ok()).toBeTruthy();
  const handlers = (await handlerResponse.json() as { items: string[] }).items;
  expect(handlers.length).toBeGreaterThan(0);
  const handler = handlers.find((id) => id === "python.agent.echo") ?? handlers.find((id) => id === "python.agentrix.workflow_output") ?? handlers.find((id) => id === "json.identity") ?? handlers[0]!;
  const libraryItem = page.locator(".workflow-handler").filter({ has: page.locator("code", { hasText: handler }) });
  const canvas = page.getByRole("application", { name: "Workflow canvas", exact: true });
  await expect(canvas).toBeVisible();
  await page.screenshot({ path: test.info().outputPath("workflow-canvas-empty.png"), fullPage: true });

  await page.getByRole("button", { name: "Add step" }).click();
  await page.getByLabel("Workflow name").fill(`visual-canvas-${Date.now()}`);
  await page.getByLabel("Step 1 name").fill("Source task");
  await page.getByLabel("Step 1 input JSON").fill('{"value":"source"}');

  await libraryItem.dragTo(canvas, { targetPosition: { x: 300, y: 240 } });
  await expect(page.locator(".react-flow__node")).toHaveCount(2);
  await page.getByLabel("Step 2 name").fill("Follow-up task");
  await page.getByLabel("Step 2 input JSON").fill('{"value":"follow-up"}');
  await page.screenshot({ path: test.info().outputPath("workflow-canvas-populated.png"), fullPage: true });

  const sourceHandle = page.getByLabel("Output from Source task");
  const targetHandle = page.getByLabel("Input for Follow-up task");
  const sourceBox = await sourceHandle.boundingBox();
  const targetBox = await targetHandle.boundingBox();
  expect(sourceBox).not.toBeNull();
  expect(targetBox).not.toBeNull();
  await page.mouse.move(sourceBox!.x + sourceBox!.width / 2, sourceBox!.y + sourceBox!.height / 2);
  await page.mouse.down();
  await page.mouse.move(targetBox!.x + targetBox!.width / 2, targetBox!.y + targetBox!.height / 2, { steps: 12 });
  await page.mouse.up();
  await expect(page.locator(".react-flow__edge")).toHaveCount(1);
  await expect(page.getByLabel("Step 2 depends on Step 1")).toBeChecked();
  await page.screenshot({ path: test.info().outputPath("workflow-canvas-connected-inspector.png"), fullPage: true });

  await page.locator(".react-flow__node").nth(0).locator(".workflow-node").click();
  const reverseConnection = page.getByLabel("Step 1 depends on Step 2");
  await reverseConnection.click({ force: true });
  await expect(page.getByRole("alert")).toContainText(/cycle/i);
  await expect(reverseConnection).not.toBeChecked();
  await page.screenshot({ path: test.info().outputPath("workflow-canvas-validation-error.png"), fullPage: true });
  await page.getByRole("button", { name: "Dismiss validation message" }).click();

  await page.getByRole("button", { name: "Save draft" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Saved in this browser" })).toBeVisible();
  const savedNodeTransform = await page.locator(".react-flow__node").nth(1).getAttribute("style");
  await page.reload();
  await expect(page.locator(".react-flow__node")).toHaveCount(2);
  await expect(page.locator(".react-flow__edge")).toHaveCount(1);
  await expect(page.getByLabel("Workflow name")).toHaveValue(/visual-canvas-/);
  expect(await page.locator(".react-flow__node").nth(1).getAttribute("style")).toBe(savedNodeTransform);

  await page.getByRole("button", { name: "Validate" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Workflow is valid" })).toBeVisible();
  await page.screenshot({ path: test.info().outputPath("workflow-canvas-validated.png"), fullPage: true });

  const workflowName = await page.getByLabel("Workflow name").inputValue();
  const created = page.waitForResponse((response) => response.url().endsWith("/v1/workflows") && response.request().method() === "POST");
  await page.getByRole("button", { name: "Create workflow" }).click();
  const response = await created;
  expect(response.ok()).toBeTruthy();
  const submittedWorkflow = await response.json() as { id?: string };
  expect(submittedWorkflow.id).toMatch(/^[0-9a-f-]{36}$/i);
  console.info(`Coordinator DAG execution ID: ${submittedWorkflow.id}; handlers=${handlers[0]},${handler}`);
  const requestBody = submittedBody as { steps: Array<Record<string, unknown>> } | null;
  expect(requestBody?.steps).toHaveLength(2);
  expect(requestBody?.steps[1]?.depends_on).toHaveLength(1);
  expect(requestBody?.steps.every((step) => !Object.hasOwn(step, "position"))).toBeTruthy();
  expect(requestBody?.steps.map((step) => step.handler_id)).toEqual([handlers[0], handler]);
  await expect(page).toHaveURL(/\/workflows\/[^/]+$/);
  await expect(page.getByText(workflowName, { exact: true }).first()).toBeVisible();
  await expect(page.locator(".wf-detail__state")).toContainText("COMPLETED", { timeout: 45_000 });
  await page.getByRole("button", { name: "Execution graph" }).click();
  const persistedStatuses = page.getByRole("table", { name: "Persisted workflow dependencies" });
  await expect(persistedStatuses.getByText("COMPLETED")).toHaveCount(2);
  await page.screenshot({ path: test.info().outputPath("workflow-coordinator-run.png"), fullPage: true });
  expect(pageErrors).toEqual([]);
  expect(failedApiResponses).toEqual([]);
});
