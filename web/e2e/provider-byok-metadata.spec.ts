import { expect, test } from "@playwright/test";

test.use({ trace: "off", screenshot: "off", video: "off" });

test("@byok-metadata stores and verifies a saved Groq key without inference", async ({ page }) => {
  const operatorToken = process.env.AGENTRIX_E2E_OPERATOR_TOKEN;
  const groqKey = process.env.AGENTRIX_E2E_GROQ_KEY;
  test.skip(!operatorToken || !groqKey, "Requires an isolated local M7 session and configured Groq key.");

  const inferenceRequests: string[] = [];
  page.on("request", (request) => {
    if (/\/providers\/groq\/test(?:\?|$)/.test(request.url())) inferenceRequests.push(request.url());
  });

  await page.goto("/providers");
  await page.getByRole("button", { name: "+ Add Provider" }).click();
  const unlock = page.getByRole("dialog", { name: "Unlock provider management" });
  await unlock.getByLabel("Local operator credential").fill(operatorToken!);
  await unlock.getByRole("button", { name: "Unlock", exact: true }).click();

  const add = page.getByRole("dialog", { name: "Add provider" });
  await expect(add).toBeVisible();
  await add.getByLabel("Provider").selectOption("groq");
  await add.getByLabel("Display name").fill("Local metadata acceptance");
  await add.getByLabel("Model identifier").fill("openai/gpt-oss-120b");
  await add.getByLabel("API key").fill(groqKey!);
  await add.getByRole("button", { name: "Save provider" }).click();

  const credential = page.getByRole("article", { name: "GroqCloud saved credential" });
  await expect(credential).toContainText("openai/gpt-oss-120b");
  await expect(credential).toContainText("Configured · not verified");
  expect(await page.evaluate(() => ({ local: localStorage.length, session: sessionStorage.length }))).toEqual({ local: 0, session: 0 });
  expect(await page.locator("body").innerText()).not.toContain(groqKey!);

  const verificationRequest = page.waitForResponse((response) =>
    response.url().includes("/api/v1/provider-credentials/") &&
    response.url().endsWith("/verify") &&
    response.request().method() === "POST",
  );
  await credential.getByRole("button", { name: "Test connection" }).click();
  const response = await verificationRequest;
  expect(response.status()).toBe(200);
  const verification = await response.json() as {
    status?: string;
    verification_level?: string;
    model_available?: boolean;
    error_code?: string | null;
  };
  expect(verification).toMatchObject({
    status: "verified",
    verification_level: "model_available",
    model_available: true,
    error_code: null,
  });
  await expect(credential).toContainText("Authenticated · model available");
  await expect(credential).toContainText("Last checked");
  expect(inferenceRequests).toEqual([]);
});
