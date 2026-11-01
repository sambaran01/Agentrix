import { expect, test } from "@playwright/test";
import { mkdir, readFile } from "node:fs/promises";
import { resolve } from "node:path";

const operatorCredential = process.env.AGENTRIX_TEST_OPERATOR_CREDENTIAL;
const syntheticProviderKey = process.env.AGENTRIX_TEST_PROVIDER_KEY;
const evidenceDirectory = resolve(
  process.env.AGENTRIX_TEST_EVIDENCE_DIR ?? "../target/m11-final-acceptance-private/evidence",
);
const modelId = "agentrix-local-openai-v1";
const executionText = "Agentrix coordinates and observes AI workflow execution.";
const expectAmbiguousRecovery = process.env.AGENTRIX_TEST_EXPECT_AMBIGUOUS === "1";
const providerCounterPath = resolve(process.env.AGENTRIX_TEST_PROVIDER_COUNTER ?? "../target/m11-final-acceptance-private/provider-request-count.txt");
const providerRequestLogPath = resolve(process.env.AGENTRIX_TEST_PROVIDER_REQUEST_LOG ?? "../target/m11-final-acceptance-private/m112-provider-requests.jsonl");
const readArtifact = async (path: string) => {
  try {
    return await readFile(path, "utf8");
  } catch (error) {
    if (typeof error === "object" && error !== null && "code" in error && error.code === "ENOENT") return "";
    throw error;
  }
};
const readProviderCount = async () => Number((await readArtifact(providerCounterPath)).trim() || "0");
const requestLogCount = (value: string) => {
  const trimmed = value.trim();
  return trimmed ? trimmed.split(/\r?\n/).length : 0;
};

// Provider setup submits a synthetic secret; do not persist network bodies in a trace.
test.use({ trace: "off", video: "off", screenshot: "off" });

test("M11 final encrypted BYOK workflow uses the local managed provider path", async ({ page }) => {
  test.skip(!operatorCredential || !syntheticProviderKey, "Requires isolated local acceptance credentials.");
  if (expectAmbiguousRecovery) test.setTimeout(300_000);
  await mkdir(evidenceDirectory, { recursive: true });

  const failedApiResponses: string[] = [];
  const pageErrors: string[] = [];
  const secretEchoResponses: string[] = [];
  const secretResponseChecks: Promise<void>[] = [];
  page.on("response", (response) => {
    const url = new URL(response.url());
    if (
      url.pathname.includes("provider-credential") ||
      url.pathname.endsWith("/provider-sessions")
    ) {
      secretResponseChecks.push(
        response.text().then((body) => {
          if (syntheticProviderKey && body.includes(syntheticProviderKey)) {
            secretEchoResponses.push(url.pathname);
          }
        }).catch(() => undefined),
      );
    }
    if (url.pathname.startsWith("/api/v1/") || url.pathname.startsWith("/v1/")) {
      if (response.status() >= 400 && !(response.status() === 401 && url.pathname.endsWith("/provider-sessions"))) {
        failedApiResponses.push(`${response.status()} ${url.pathname}`);
      }
    }
  });
  page.on("pageerror", (error) => pageErrors.push(error.message));

  await page.goto("/providers");
  const unlock = page.getByRole("button", { name: "Unlock provider management" });
  await expect(unlock).toBeVisible();
  await unlock.click();
  await page.getByLabel("Local operator credential").fill(operatorCredential!);
  await page.getByRole("button", { name: "Unlock", exact: true }).click();
  await expect(page.getByRole("dialog", { name: "Unlock provider management" })).toBeHidden();
  await expect(page.getByRole("button", { name: "+ Add Provider" })).toBeVisible();
  await page.getByRole("button", { name: "+ Add Provider" }).click();
  const providerDialog = page.getByRole("dialog", { name: "Add provider" });
  await expect(providerDialog).toBeVisible();
  await providerDialog.getByLabel("Provider").selectOption("groq");
  await providerDialog.getByLabel("Display name").fill("M11 local BYOK acceptance");
  await providerDialog.getByLabel("Model identifier").fill(modelId);
  await providerDialog.getByLabel("API key").fill(syntheticProviderKey!);
  const credentialResponsePromise = page.waitForResponse((response) =>
    new URL(response.url()).pathname.endsWith("/api/v1/provider-credentials") && response.request().method() === "POST",
  );
  await providerDialog.getByRole("button", { name: "Save provider" }).click();
  const credentialResponse = await credentialResponsePromise;
  expect(credentialResponse.ok()).toBeTruthy();
  const credentialMetadata = await credentialResponse.json() as Record<string, unknown>;
  await expect(
    page.getByRole("article", { name: "GroqCloud saved credential" }).filter({ hasText: "M11 local BYOK acceptance" }).first(),
  ).toContainText("M11 local BYOK acceptance");
  expect(credentialMetadata).toBeTruthy();
  expect(JSON.stringify(credentialMetadata)).not.toContain(syntheticProviderKey!);
  const credentialId = credentialMetadata!.id as string;
  expect(credentialId).toMatch(/^[0-9a-f-]{36}$/i);

  await page.goto("/workflows/new");
  const workflowName = `M11 encrypted BYOK ${Date.now()}`;
  await page.getByLabel("Workflow name").fill(workflowName);
  await page.getByLabel("Workflow input JSON").fill(JSON.stringify({ question: "Explain what Agentrix does." }));

  const handlers = [
    "python.agentrix.workflow_input",
    "python.agentrix.prompt_template",
    "python.agentrix.llm_model_call",
    "python.agentrix.workflow_output",
  ];
  const nodeLabels = ["Workflow Input", "Prompt Template", "LLM Model Call", "Workflow Output"];
  const selectStep = async (ordinal: number) => {
    await page.getByRole("group", { name: `${nodeLabels[ordinal - 1]}, ${handlers[ordinal - 1]}` }).click();
  };
  const openMapping = async (ordinal: number) => {
    if (!(await page.getByLabel(`Step ${ordinal} mapping target`).isVisible())) {
      await page.getByText("Map data into this node").click();
    }
  };
  for (let ordinal = 1; ordinal <= handlers.length; ordinal += 1) {
    await page.getByRole("button").filter({ hasText: handlers[ordinal - 1]! }).first().click();
    await page.getByLabel(`Step ${ordinal} handler`).selectOption(handlers[ordinal - 1]!);
    await page.getByLabel(`Step ${ordinal} name`).fill([
      "Workflow Input",
      "Prompt Template",
      "LLM Model Call",
      "Workflow Output",
    ][ordinal - 1]!);
  }

  await selectStep(1);
  await openMapping(1);
  await page.getByLabel("Step 1 mapping target").fill("question");
  await page.getByLabel("Step 1 mapping source").selectOption("workflow_input");
  await page.getByLabel("Step 1 mapping path").fill("question");
  await page.getByLabel("Step 1 mapping expected type").selectOption("string");
  await page.getByRole("button", { name: "Add mapping", exact: true }).click();

  await selectStep(2);
  await page.getByLabel("Step 2 input JSON").fill(JSON.stringify({ template: "Answer this question: {{question}}", values: {} }, null, 2));
  await openMapping(2);
  await page.getByLabel("Step 2 mapping target").fill("values");
  await page.getByLabel("Step 2 mapping source").selectOption({ label: "Workflow Input output" });
  await page.getByLabel("Step 2 mapping path").fill("");
  await page.getByLabel("Step 2 mapping expected type").selectOption("object");
  await page.getByRole("button", { name: "Add mapping", exact: true }).click();

  await selectStep(3);
  await expect(page.getByRole("option", { name: "M11 local BYOK acceptance · GroqCloud" }).first()).toBeAttached();
  await page.getByLabel("Step 3 saved provider").selectOption(credentialId);
  await page.getByLabel("Step 3 input JSON").fill(JSON.stringify({
    credential_id: credentialId,
    provider_id: "groq",
    model_id: modelId,
    user_prompt: "",
    max_output_tokens: 128,
  }, null, 2));
  await openMapping(3);
  await page.getByLabel("Step 3 mapping target").fill("user_prompt");
  await page.getByLabel("Step 3 mapping source").selectOption({ label: "Prompt Template output" });
  await page.getByLabel("Step 3 mapping path").fill("prompt");
  await page.getByLabel("Step 3 mapping expected type").selectOption("string");
  await page.getByRole("button", { name: "Add mapping", exact: true }).click();

  await selectStep(4);
  await page.getByLabel("Step 4 input JSON").fill(JSON.stringify({ value: "" }, null, 2));
  await openMapping(4);
  await page.getByLabel("Step 4 mapping target").fill("value");
  await page.getByLabel("Step 4 mapping source").selectOption({ label: "LLM Model Call output" });
  await page.getByLabel("Step 4 mapping path").fill("text");
  await page.getByLabel("Step 4 mapping expected type").selectOption("string");
  await page.getByRole("button", { name: "Add mapping", exact: true }).click();

  await page.getByRole("button", { name: "Validate", exact: true }).click();
  await expect(page.locator(".workflow-validation-ok")).toContainText("Workflow is valid against the coordinator contract.");
  await page.screenshot({ path: resolve(evidenceDirectory, "m11-byok-validated.png"), fullPage: true });

  const providerCountBefore = await readProviderCount();
  const providerLogBefore = await readArtifact(providerRequestLogPath);
  const createResponsePromise = page.waitForResponse((response) =>
    new URL(response.url()).pathname.endsWith("/v1/workflows") && response.request().method() === "POST",
  );
  await page.getByRole("button", { name: "Create workflow", exact: true }).click();
  expect((await createResponsePromise).ok()).toBeTruthy();
  await page.waitForURL((url) => /^\/workflows\/[0-9a-f-]{36}$/i.test(url.pathname), { timeout: 10_000 });
  const runId = decodeURIComponent(page.url().match(/\/workflows\/([^/?#]+)/)?.[1] ?? "");
  expect(runId).toMatch(/^[0-9a-f-]{36}$/i);
  if (expectAmbiguousRecovery) {
    console.log(`M1122_EXECUTION_ID=${runId}`);
    await expect(page.getByText("NEEDS ATTENTION", { exact: true }).first()).toBeVisible({ timeout: 90_000 });
    const providerCountAtAmbiguity = await readProviderCount();
    expect(providerCountAtAmbiguity).toBe(providerCountBefore + 1);
    const providerLogAtAmbiguity = await readArtifact(providerRequestLogPath);
    expect(requestLogCount(providerLogAtAmbiguity) - requestLogCount(providerLogBefore))
      .toBe(1);
    await page.goto(`/workflows/${runId}`);
    const recovery = page.getByRole("region", { name: "Inference recovery" });
    await expect(recovery).toContainText("OUTCOME_UNKNOWN", { timeout: 30_000 });
    await expect(recovery).toContainText("Dispatch may have occurred: yes");
    await page.screenshot({ path: resolve(evidenceDirectory, "m1122-ambiguous-recovery.png"), fullPage: true });

    const workerReadyMarker = process.env.AGENTRIX_M1122_WORKER_READY_MARKER;
    if (workerReadyMarker) {
      await expect.poll(async () => readArtifact(workerReadyMarker), { timeout: 90_000 })
        .toContain("ready");
    }

    await recovery.getByLabel("Decision reason").fill(
      "Provider accepted the local request but dropped its response; retry authorized against the deterministic test endpoint.",
    );
    let confirmationMessage = "";
    page.once("dialog", async (confirmation) => {
      confirmationMessage = confirmation.message();
      await confirmation.accept();
    });
    const recoveryResponsePromise = page.waitForResponse((response) =>
      new URL(response.url()).pathname.endsWith("/recovery") && response.request().method() === "POST",
    );
    await recovery.getByRole("button", { name: "Authorize new provider attempt" }).click();
    expect(confirmationMessage).toContain("Authorize a fresh provider request?");
    const recoveryResponse = await recoveryResponsePromise;
    expect(recoveryResponse.status()).toBe(200);
    await recovery.getByRole("button", { name: "View audit history" }).click();
    await expect(recovery).toContainText("Action: authorize_retry");
    await expect(recovery).toContainText("Reason: Provider accepted the local request but dropped its response; retry authorized against the deterministic test endpoint.");
    await expect(page.locator(".wf-detail__state")).toContainText("COMPLETED", { timeout: 180_000 });
    await expect(page.getByRole("region", { name: "Workflow outputs" })).toContainText(executionText, { timeout: 30_000 });
    await page.screenshot({ path: resolve(evidenceDirectory, "m1122-recovered-completed.png"), fullPage: true });
  } else {
    await expect(page.getByText("COMPLETED", { exact: true }).first()).toBeVisible({ timeout: 30_000 });
    await expect(page.getByRole("region", { name: "Workflow outputs" })).toContainText(executionText, { timeout: 30_000 });
    await page.screenshot({ path: resolve(evidenceDirectory, "m11-byok-completed.png"), fullPage: true });
  }

  await page.reload();
  await expect(page.getByText(workflowName, { exact: true })).toBeVisible();
  await expect(page.getByRole("region", { name: "Workflow outputs" })).toContainText(executionText);
  const providerCountAfter = await readProviderCount();
  expect(providerCountAfter).toBe(providerCountBefore + (expectAmbiguousRecovery ? 2 : 1));
  const providerLogAfter = await readArtifact(providerRequestLogPath);
  expect(requestLogCount(providerLogAfter) - requestLogCount(providerLogBefore))
    .toBe(expectAmbiguousRecovery ? 2 : 1);
  await Promise.all(secretResponseChecks);
  const browserStorage = await page.evaluate(() => JSON.stringify({
    local: Object.fromEntries(Object.entries(localStorage)),
    session: Object.fromEntries(Object.entries(sessionStorage)),
  }));
  expect(browserStorage).not.toContain(syntheticProviderKey!);
  expect(secretEchoResponses).toEqual([]);
  expect(failedApiResponses).toEqual([]);
  expect(pageErrors).toEqual([]);
  console.log(`M11_BYOK_EXECUTION_ID=${runId}`);
  console.log(`M11_BYOK_CREDENTIAL_ID=${credentialId}`);
});
