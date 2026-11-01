import { expect, test } from "@playwright/test";
import { readFile, mkdir } from "node:fs/promises";
import { resolve } from "node:path";

const operatorCredential = process.env.AGENTRIX_TEST_OPERATOR_CREDENTIAL;
const originalExecutionId = process.env.AGENTRIX_M112_ORIGINAL_EXECUTION_ID
  ?? "ccaa03c5-0d03-4b4a-89e1-1aaf2ce87f2b";
const expectedOutput = "Agentrix coordinates and observes AI workflow execution.";
const providerCounterPath = resolve(
  process.cwd(),
  "../target/m11-final-acceptance-private/provider-request-count.txt",
);
const providerRequestLogPath = resolve(
  process.cwd(),
  "../target/m11-final-acceptance-private/m112-provider-requests.jsonl",
);
const evidenceDirectory = resolve(
  process.cwd(),
  "../target/m11-final-acceptance-private/evidence",
);

// The operator token is entered into an auth form. Keep browser traces and
// videos disabled so the test runner never serializes credential input.
test.use({ trace: "off", video: "off", screenshot: "off" });

test("M11.2 strict replay restores a BYOK execution without another provider request", async ({ page }) => {
  test.skip(!operatorCredential, "Requires the private local operator credential.");

  const providerCountBefore = (await readFile(providerCounterPath, "utf8")).trim();
  const providerLogBefore = await readFile(providerRequestLogPath, "utf8");
  expect(providerCountBefore).toMatch(/^\d+$/);
  await mkdir(evidenceDirectory, { recursive: true });

  await page.goto("/providers");
  await page.getByRole("button", { name: "Unlock provider management" }).click();
  await page.getByLabel("Local operator credential").fill(operatorCredential!);
  await page.getByRole("button", { name: "Unlock", exact: true }).click();
  await expect(page.getByRole("dialog", { name: "Unlock provider management" })).toBeHidden();

  await page.goto(`/workflows/${originalExecutionId}`);
  await expect(page.getByRole("heading", { name: /M11 encrypted BYOK/ })).toBeVisible();
  await expect(page.getByRole("region", { name: "Workflow outputs" })).toContainText(expectedOutput);

  const replayResponsePromise = page.waitForResponse((response) => {
    const url = new URL(response.url());
    return url.pathname === `/api/v1/workflows/${originalExecutionId}/replay` && response.request().method() === "POST";
  });
  await page.getByRole("button", { name: "Strict replay (recorded outputs)" }).click();
  const replayResponse = await replayResponsePromise;
  expect(replayResponse.status()).toBe(201);
  const replayBody = await replayResponse.json() as {
    replay: { replay_workflow_id: string; original_workflow_id: string };
    workflow: { id: string; status: string };
  };
  const replayId = replayBody.replay.replay_workflow_id;
  expect(replayId).toMatch(/^[0-9a-f-]{36}$/i);
  expect(replayBody.replay.original_workflow_id).toBe(originalExecutionId);
  expect(replayBody.workflow).toMatchObject({ id: replayId, status: "COMPLETED" });
  await expect(page.getByRole("status")).toContainText(`Strict replay ${replayId}`);

  await page.goto(`/workflows/${replayId}`);
  await expect(page.getByText("COMPLETED", { exact: true }).first()).toBeVisible();
  await expect(page.getByRole("region", { name: "Workflow outputs" })).toContainText(expectedOutput);
  await page.reload();
  await expect(page.getByRole("region", { name: "Workflow outputs" })).toContainText(expectedOutput);
  await page.screenshot({ path: resolve(evidenceDirectory, "m112-replay-completed.png"), fullPage: true });

  const providerCountAfter = (await readFile(providerCounterPath, "utf8")).trim();
  expect(providerCountAfter).toBe(providerCountBefore);
  expect(await readFile(providerRequestLogPath, "utf8")).toBe(providerLogBefore);
  console.log(`M11_2_ORIGINAL_EXECUTION_ID=${originalExecutionId}`);
  console.log(`M11_2_REPLAY_EXECUTION_ID=${replayId}`);
  console.log(`M11_2_PROVIDER_REQUEST_COUNT=${providerCountAfter}`);
});
