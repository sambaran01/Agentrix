import { expect, test } from "@playwright/test";
import { mkdir, readFile } from "node:fs/promises";
import { resolve } from "node:path";

const operatorCredential = process.env.AGENTRIX_TEST_OPERATOR_CREDENTIAL;
const executionId = process.env.AGENTRIX_M1121_RECOVERY_EXECUTION_ID;
const counterPath = resolve(process.env.AGENTRIX_TEST_PROVIDER_COUNTER ?? "../target/m11-final-acceptance-private/m1121-provider-counter.txt");
const requestLogPath = resolve(process.env.AGENTRIX_TEST_PROVIDER_REQUEST_LOG ?? "../target/m11-final-acceptance-private/m1121-provider-requests.jsonl");
const screenshotPath = resolve(process.cwd(), "../target/m11-final-acceptance-private/evidence/m1121-operator-recovery.png");

async function readArtifact(path: string): Promise<string> {
  try {
    return await readFile(path, "utf8");
  } catch (error) {
    if (typeof error === "object" && error !== null && "code" in error && error.code === "ENOENT") return "";
    throw error;
  }
}

test.use({ trace: "retain-on-failure", video: "off", screenshot: "only-on-failure" });

test("M11.2.1 crash ambiguity requires audited operator retry", async ({ page, request }) => {
  test.skip(!operatorCredential || !executionId, "Requires the isolated local operator and crash execution.");
  test.setTimeout(120_000);

  const before = Number((await readArtifact(counterPath)).trim() || "0");
  const requestLinesBefore = (await readArtifact(requestLogPath)).trim().split("\n").filter(Boolean).length;
  expect(before).toBe(1);
  expect(requestLinesBefore).toBe(1);

  const unauthorized = await request.post(
    `http://127.0.0.1:8080/v1/inference-attempts/${process.env.AGENTRIX_M1121_INFERENCE_ATTEMPT_ID}/recovery`,
    { data: { expected_version: 1, action: "authorize_retry", reason: "unauthorized recovery attempt" } },
  );
  expect(unauthorized.status()).toBe(401);

  await page.goto("/providers");
  await page.getByRole("button", { name: "Unlock provider management" }).click();
  await page.getByLabel("Local operator credential").fill(operatorCredential!);
  await page.getByRole("button", { name: "Unlock", exact: true }).click();
  await expect(page.getByRole("dialog", { name: "Unlock provider management" })).toBeHidden();

  await page.goto(`/workflows/${executionId}`);
  const recovery = page.getByRole("region", { name: "Inference recovery" });
  await expect(recovery).toContainText("OUTCOME_UNKNOWN");
  await expect(recovery).toContainText("groq / agentrix-local-openai-v1");
  await expect(recovery).toContainText("Dispatch may have occurred: yes");
  await recovery.getByRole("button", { name: "View audit history" }).click();
  await expect(recovery).toContainText("outcome_unknown · coordinator");

  const reason = "Local provider confirmed request acceptance before worker termination; authorize a separate deterministic retry.";
  await recovery.getByLabel("Decision reason").fill(reason);
  let confirmation = "";
  page.once("dialog", async (dialog) => {
    confirmation = dialog.message();
    await dialog.accept();
  });
  const response = page.waitForResponse((candidate) =>
    new URL(candidate.url()).pathname.endsWith("/recovery") && candidate.request().method() === "POST",
  );
  await recovery.getByRole("button", { name: "Authorize new provider attempt" }).click();
  expect(confirmation).toContain("Authorize a fresh provider request?");
  expect((await response).status()).toBe(200);

  await expect(page.locator(".wf-detail__state")).toContainText("COMPLETED", { timeout: 45_000 });
  const outputs = page.getByRole("region", { name: "Workflow outputs" });
  await expect(outputs).toContainText("Agentrix coordinates and observes AI workflow execution.");
  await recovery.getByRole("button", { name: "View audit history" }).click();
  await expect(recovery).toContainText("Action: authorize_retry");
  await expect(recovery).toContainText(`Reason: ${reason}`);

  const after = Number((await readArtifact(counterPath)).trim());
  const requestLinesAfter = (await readArtifact(requestLogPath)).trim().split("\n").filter(Boolean).length;
  expect(after).toBe(before + 1);
  expect(requestLinesAfter).toBe(requestLinesBefore + 1);
  await mkdir(resolve(screenshotPath, ".."), { recursive: true });
  await page.screenshot({ path: screenshotPath, fullPage: true });
  await page.reload();
  await expect(page.getByRole("region", { name: "Workflow outputs" })).toContainText(
    "Agentrix coordinates and observes AI workflow execution.",
  );
  console.log(`M1121_CRASH_EXECUTION_ID=${executionId}`);
  console.log(`M1121_RECOVERY_SCREENSHOT=${screenshotPath}`);
  console.log(`M1121_PROVIDER_REQUEST_COUNT=${before}->${after}`);
});
