import { expect, test } from "@playwright/test";
import { mkdir } from "node:fs/promises";
import { resolve } from "node:path";

const operatorCredential = process.env.AGENTRIX_TEST_OPERATOR_CREDENTIAL;
const executionId = process.env.AGENTRIX_M112_RECOVERY_EXECUTION_ID;
const screenshotPath = resolve(
  process.cwd(),
  "../target/m11-final-acceptance-private/evidence/m112-recovery-audit.png",
);

test.use({ trace: "off", video: "off", screenshot: "off" });

test("M11.2 recovery audit is visible only after an operator session", async ({ page, request }) => {
  test.skip(!operatorCredential || !executionId, "Requires the isolated local operator and recovery execution.");
  const unauthenticated = await request.get(
    `http://127.0.0.1:8080/v1/inference-attempts/ambiguous`,
  );
  expect(unauthenticated.status()).toBe(401);

  await page.goto("/providers");
  await page.getByRole("button", { name: "Unlock provider management" }).click();
  await page.getByLabel("Local operator credential").fill(operatorCredential!);
  await page.getByRole("button", { name: "Unlock", exact: true }).click();
  await expect(page.getByRole("dialog", { name: "Unlock provider management" })).toBeHidden();

  await page.goto(`/workflows/${executionId}`);
  const recovery = page.getByRole("region", { name: "Inference recovery" });
  await expect(recovery).toContainText("OUTCOME_UNKNOWN");
  await expect(recovery).toContainText("Dispatch may have occurred: yes");
  await recovery.getByRole("button", { name: "View audit history" }).click();
  await expect(recovery).toContainText("Action: authorize_retry");
  await expect(recovery).toContainText(
    "Reason: Operator explicitly authorizes a fresh local provider attempt after inspecting the unknown outcome.",
  );
  await mkdir(resolve(screenshotPath, ".."), { recursive: true });
  await page.screenshot({ path: screenshotPath, fullPage: true });
  console.log(`M11_2_RECOVERY_EXECUTION_ID=${executionId}`);
  console.log(`M11_2_RECOVERY_AUDIT_SCREENSHOT=${screenshotPath}`);
});
