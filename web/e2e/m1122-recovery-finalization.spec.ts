import { expect, test } from "@playwright/test";
import { mkdir, readFile } from "node:fs/promises";
import { resolve } from "node:path";

const operatorCredential = process.env.AGENTRIX_TEST_OPERATOR_CREDENTIAL;
const workflowId = process.env.AGENTRIX_TEST_RECOVERY_RUN_ID;
const inferenceAttemptId = process.env.AGENTRIX_TEST_RECOVERY_INFERENCE_ID;
const counterPath = resolve(process.env.AGENTRIX_TEST_PROVIDER_COUNTER ?? "../target/m11-final-acceptance-private/m1122-provider-counter.txt");
const requestLogPath = resolve(process.env.AGENTRIX_TEST_PROVIDER_REQUEST_LOG ?? "../target/m11-final-acceptance-private/m1122-provider-requests.jsonl");
const evidenceDirectory = resolve(process.env.AGENTRIX_TEST_EVIDENCE_DIR ?? "../target/m11-final-acceptance-private/m1122-evidence");
const expectedOutput = "Agentrix coordinates and observes AI workflow execution.";

async function artifact(path: string): Promise<string> {
  try {
    return await readFile(path, "utf8");
  } catch (error) {
    if (typeof error === "object" && error !== null && "code" in error && error.code === "ENOENT") return "";
    throw error;
  }
}

test.use({ trace: "off", video: "off", screenshot: "off" });

test("M11.2.2 finalizes an authorized retry through Studio without changing the unknown attempt", async ({ page }) => {
  test.skip(!operatorCredential || !workflowId || !inferenceAttemptId, "Requires the isolated local operator and ambiguous workflow.");
  test.setTimeout(240_000);
  await mkdir(evidenceDirectory, { recursive: true });

  const counterBefore = Number((await artifact(counterPath)).trim());
  const logBefore = await artifact(requestLogPath);
  const unauthenticated = await page.request.post(
    `http://127.0.0.1:8080/v1/inference-attempts/${inferenceAttemptId}/recovery`,
    { data: { action: "authorize_retry", reason: "unauthorized acceptance probe" } },
  );
  expect(unauthenticated.status()).toBe(401);

  await page.goto("/providers");
  await page.getByRole("button", { name: "Unlock provider management" }).click();
  await page.getByLabel("Local operator credential").fill(operatorCredential!);
  await page.getByRole("button", { name: "Unlock", exact: true }).click();
  await expect(page.getByRole("dialog", { name: "Unlock provider management" })).toBeHidden();

  await page.goto(`/workflows/${workflowId}`);
  const recovery = page.getByRole("region", { name: "Inference recovery" });
  await expect(recovery).toContainText("OUTCOME_UNKNOWN", { timeout: 15_000 });
  await expect(recovery).toContainText("Dispatch may have occurred: yes");
  await expect(recovery).toContainText("agentrix-local-openai-v1");
  await page.screenshot({ path: resolve(evidenceDirectory, "m1122-ambiguous-recovery.png"), fullPage: true });

  const recoveryRecordResponse = await page.request.get(
    `http://127.0.0.1:5173/api/v1/inference-attempts/${inferenceAttemptId}/recovery`,
  );
  expect(recoveryRecordResponse.ok()).toBeTruthy();
  const recoveryRecord = await recoveryRecordResponse.json() as { audit?: Array<{ event_type?: string }> };
  const alreadyAuthorized = recoveryRecord.audit?.some((event) => event.event_type === "recovery_authorized") ?? false;
  await recovery.getByRole("button", { name: "View audit history" }).click();
  if (alreadyAuthorized) {
    await expect(recovery).toContainText("A fresh provider request was authorized.");
    await expect(recovery.getByRole("button", { name: "Authorize new provider attempt" })).toHaveCount(0);
  }
  const reason = "Explicit operator approval for a new local fixture request after reviewing the preserved ambiguous attempt.";
  if (!alreadyAuthorized) {
    await recovery.getByLabel("Decision reason").fill(reason);
    let confirmationMessage = "";
    page.once("dialog", async (dialog) => {
      confirmationMessage = dialog.message();
      await dialog.accept();
    });
    const responsePromise = page.waitForResponse((response) =>
      new URL(response.url()).pathname.endsWith("/recovery") && response.request().method() === "POST",
    );
    await recovery.getByRole("button", { name: "Authorize new provider attempt" }).click();
    expect(confirmationMessage).toContain("Authorize a fresh provider request?");
    expect((await responsePromise).status()).toBe(200);
    await recovery.getByRole("button", { name: "View audit history" }).click();
  }
  await expect(recovery).toContainText("Action: authorize_retry", { timeout: 10_000 });
  await expect(recovery).toContainText(`Reason: ${reason}`);
  await expect(page.locator(".wf-detail__state")).toContainText("COMPLETED", { timeout: 180_000 });
  await expect(page.getByRole("region", { name: "Workflow outputs" })).toContainText(expectedOutput);
  await expect.poll(async () => Number((await artifact(counterPath)).trim())).toBe(counterBefore + (alreadyAuthorized ? 0 : 1));
  const logAfter = await artifact(requestLogPath);
  expect(logAfter.trimEnd().split("\n").length - logBefore.trimEnd().split("\n").length).toBe(alreadyAuthorized ? 0 : 1);
  await page.screenshot({ path: resolve(evidenceDirectory, "m1122-recovered-completed.png"), fullPage: true });

  await page.reload();
  await expect(page.locator(".wf-detail__state")).toContainText("COMPLETED");
  await expect(page.getByRole("region", { name: "Workflow outputs" })).toContainText(expectedOutput);
  await expect(page.getByRole("region", { name: "Inference recovery" })).toContainText("OUTCOME_UNKNOWN");
  console.log(`M1122_RECOVERED_EXECUTION_ID=${workflowId}`);
  console.log(`M1122_PROVIDER_COUNT_BEFORE_RETRY=${counterBefore}`);
  console.log(`M1122_PROVIDER_COUNT_AFTER_RETRY=${(await artifact(counterPath)).trim()}`);
});
