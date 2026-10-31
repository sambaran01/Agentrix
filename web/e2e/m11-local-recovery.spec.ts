import { expect, test } from "@playwright/test";
import { mkdir } from "node:fs/promises";
import { resolve } from "node:path";

const operatorCredential = process.env.AGENTRIX_TEST_OPERATOR_CREDENTIAL;
const evidenceDirectory = resolve(process.cwd(), "../target/local-environment-recovery");

test("M11.1 four-node offline workflow completes through coordinator and worker", async ({ page }) => {
  test.skip(!operatorCredential, "Set AGENTRIX_TEST_OPERATOR_CREDENTIAL for isolated local acceptance only.");
  await mkdir(evidenceDirectory, { recursive: true });

  const failedApiResponses: string[] = [];
  let expectedUnauthenticatedSessionChecks = 0;
  const pageErrors: string[] = [];
  page.on("response", (response) => {
    if (response.url().includes("/v1/") && response.status() >= 400) {
      const path = new URL(response.url()).pathname;
      if (response.status() === 401 && path.endsWith("/provider-sessions")) {
        expectedUnauthenticatedSessionChecks += 1;
      } else {
        failedApiResponses.push(`${response.status()} ${path}`);
      }
    }
  });
  page.on("pageerror", (error) => pageErrors.push(error.message));

  await page.goto("/providers");
  await page.getByRole("button", { name: "Unlock provider management" }).click();
  await page.getByLabel("Local operator credential").fill(operatorCredential!);
  await page.getByRole("button", { name: "Unlock", exact: true }).click();
  await expect(page.getByRole("button", { name: "+ Add Provider" })).toBeVisible();

  await page.goto("/workflows/new");
  const workflowName = `M11.1 local fixture ${Date.now()}`;
  await page.getByLabel("Workflow name").fill(workflowName);
  await page.getByLabel("Workflow input JSON").fill(JSON.stringify({ question: "Explain what Agentrix does." }));

  const addHandler = async (name: string) => {
    await page.getByRole("button", { name: new RegExp(name) }).click();
  };
  const stepName = (ordinal: number) => page.getByLabel(`Step ${ordinal} name`);
  const stepInput = (ordinal: number) => page.getByLabel(`Step ${ordinal} input JSON`);
  const nodeId = async (ordinal: number) => {
    const ids = await page.locator(".react-flow__node").evaluateAll((elements) =>
      elements.map((element) => element.getAttribute("data-id")),
    );
    expect(ids[ordinal - 1]).toBeTruthy();
    return ids[ordinal - 1]!;
  };

  await addHandler("Workflow Input");
  await stepName(1).fill("Workflow Input");
  const workflowInputDisclosure = page.locator(".workflow-inspector details.workflow-data-mapping").last();
  await workflowInputDisclosure.locator("summary", {}).click();
  await page.getByLabel("Step 1 mapping target").fill("question");
  await page.getByLabel("Step 1 mapping source").selectOption("workflow_input");
  await page.getByLabel("Step 1 mapping path").fill("question");
  await page.getByRole("button", { name: "Add mapping", exact: true }).click();
  const workflowInputId = await nodeId(1);

  await addHandler("Prompt Template");
  await stepName(2).fill("Prompt Template");
  const reference = (stepId: string, path: string[] = []) => ({
    $agentrix_ref: { version: 1, source: { kind: "step_output", step_id: stepId, path } },
  });
  await stepInput(2).fill(JSON.stringify({
    template: "Answer this question: {{question}}",
    values: reference(workflowInputId),
  }, null, 2));
  const promptId = await nodeId(2);

  await addHandler("LLM Model Call · Offline Fixture");
  await stepName(3).fill("LLM Model Call");
  await stepInput(3).fill(JSON.stringify({
    model: "agentrix-fixture-v1",
    max_output_tokens: 128,
    user_prompt: reference(promptId, ["prompt"]),
  }, null, 2));
  const llmId = await nodeId(3);

  await addHandler("Workflow Output");
  await stepName(4).fill("Workflow Output");
  await stepInput(4).fill(JSON.stringify({ value: reference(llmId, ["text"]) }, null, 2));

  await page.getByRole("button", { name: "Validate", exact: true }).click();
  await expect(page.locator(".workflow-validation-ok")).toContainText("Workflow is valid against the coordinator contract.");
  await page.screenshot({ path: resolve(evidenceDirectory, "m11-four-node-validated.png"), fullPage: true });

  const createResponsePromise = page.waitForResponse((response) =>
    new URL(response.url()).pathname.endsWith("/workflows") && response.request().method() === "POST",
  );
  await page.getByRole("button", { name: "Create workflow", exact: true }).click();
  const createResponse = await createResponsePromise;
  expect(createResponse.ok()).toBeTruthy();

  await expect(page.getByText("COMPLETED", { exact: true }).first()).toBeVisible({ timeout: 30_000 });
  await expect(page.getByRole("region", { name: "Workflow outputs" })).toContainText(
    "Agentrix coordinates, executes, and evaluates AI workflows.",
  );
  const match = page.url().match(/\/workflows\/([^/?#]+)/);
  expect(match?.[1]).toBeTruthy();
  const executionId = decodeURIComponent(match![1]!);
  await page.screenshot({ path: resolve(evidenceDirectory, "m11-four-node-completed.png"), fullPage: true });

  const executionGraph = page.getByRole("button", { name: "Execution graph", exact: true });
  await executionGraph.click();
  await expect(page.getByRole("table", { name: "Persisted workflow dependencies" })).toContainText("COMPLETED");
  await page.getByRole("button", { name: "Steps & attempts", exact: true }).click();
  await expect(page.getByRole("region", { name: "Workflow steps" })).toContainText("COMPLETED");
  await page.getByRole("button", { name: "Distributed trace", exact: true }).click();
  await expect(page.getByRole("region", { name: "Three-panel workflow trace debugger" })).toBeVisible();
  await page.screenshot({ path: resolve(evidenceDirectory, "m11-four-node-trace.png"), fullPage: true });
  await page.reload();
  await expect(page.getByText(workflowName, { exact: true })).toBeVisible();
  await expect(page.getByRole("region", { name: "Workflow outputs" })).toContainText(
    "Agentrix coordinates, executes, and evaluates AI workflows.",
  );
  expect(expectedUnauthenticatedSessionChecks).toBeGreaterThan(0);
  expect(failedApiResponses).toEqual([]);
  expect(pageErrors).toEqual([]);
  console.log(`M11_LOCAL_EXECUTION_ID=${executionId}`);
});
