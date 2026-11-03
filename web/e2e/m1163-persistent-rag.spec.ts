import { expect, test } from "@playwright/test";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { resolve } from "node:path";

const operatorCredential = process.env.AGENTRIX_TEST_OPERATOR_CREDENTIAL;
const evidenceDirectory = resolve("../target/m1163-rag-browser");

test.use({ trace: "off", video: "off", screenshot: "off" });

test("M11.6.3 persistent RAG upload, retrieval, generation, and reload", async ({ page }) => {
  test.skip(!operatorCredential, "Requires the isolated local operator credential.");
  await mkdir(evidenceDirectory, { recursive: true });
  const collectionName = `M11.6.3 browser ${Date.now()}`;
  const question = "What is the return window?";
  const expectedEvidence = "Our standard return window is thirty days from delivery.";
  const ragFailures: string[] = [];
  const pageErrors: string[] = [];
  page.on("response", (response) => {
    if (new URL(response.url()).pathname.startsWith("/api/v1/rag/") && response.status() >= 400) {
      ragFailures.push(`${response.status()} ${new URL(response.url()).pathname}`);
    }
  });
  page.on("pageerror", (error) => pageErrors.push(error.message));

  await page.goto("/providers");
  await page.getByRole("button", { name: "Unlock provider management" }).click();
  const unlock = page.getByRole("dialog", { name: "Unlock provider management" });
  await unlock.getByLabel("Local operator credential").fill(operatorCredential!);
  await unlock.getByRole("button", { name: "Unlock", exact: true }).click();
  await expect(unlock).toBeHidden();

  await page.goto("/llm-lab/rag");
  await expect(page.getByRole("heading", { name: "RAG Testing Lab" })).toBeVisible();
  await page.getByLabel("Collection name").fill(collectionName);
  const collectionResponsePromise = page.waitForResponse((response) => {
    const url = new URL(response.url());
    return url.pathname === "/api/v1/rag/collections" && response.request().method() === "POST";
  });
  await page.getByRole("button", { name: "Create collection" }).click();
  const collectionResponse = await collectionResponsePromise;
  expect(collectionResponse.ok(), `collection creation returned ${collectionResponse.status()}`).toBeTruthy();
  const createdCollection = await collectionResponse.json() as { collection_id: string };
  const collectionSelect = page.getByLabel("Active collection");
  const collectionId = createdCollection.collection_id;
  expect(collectionId).toMatch(/^[0-9a-f-]{36}$/i);
  await expect(collectionSelect.locator("option").filter({ hasText: collectionName })).toBeAttached();
  await expect(collectionSelect).toHaveValue(collectionId);

  await page.getByLabel("Upload TXT, Markdown, or PDF").setInputFiles({
    name: "returns-policy.md",
    mimeType: "text/markdown",
    buffer: Buffer.from(`# Returns policy\n\n${expectedEvidence}\n`, "utf8"),
  });
  await page.getByRole("button", { name: "Upload and index" }).click();
  const documentRow = page.locator(".rag-document-list article").filter({ hasText: "returns-policy.md" });
  await expect(documentRow).toContainText("COMPLETED", { timeout: 15_000 });
  const jobText = await documentRow.locator("small").innerText();
  const jobId = jobText.match(/Job ([0-9a-f-]{36})/i)?.[1];
  expect(jobId).toBeTruthy();

  await page.getByRole("textbox", { name: "Question" }).fill(question);
  await page.getByRole("button", { name: "Search pgvector" }).click();
  await expect(page.getByText(expectedEvidence)).toBeVisible();
  const answerModel = page.getByLabel("Answer model");
  const fixtureOption = answerModel.locator("option").filter({ hasText: "local-fixture" });
  const fixtureTarget = await fixtureOption.getAttribute("value");
  expect(fixtureTarget).toBeTruthy();
  await answerModel.selectOption(fixtureTarget!);
  await page.getByRole("checkbox", { name: /I acknowledge that the question/ }).check();
  await page.getByRole("button", { name: "Generate and save answer" }).click();
  await expect(page.getByText("The return window is thirty days.")).toBeVisible({ timeout: 20_000 });
  await expect(page.getByText("Persisted answer · COMPLETED")).toBeVisible();
  const resultText = await page.locator(".rag-run-result").innerText();
  const runId = resultText.match(/Run ([0-9a-f-]{36})/i)?.[1];
  expect(runId).toBeTruthy();
  await expect(page.getByText(/Source references/)).toBeVisible();
  await expect(page.locator(".rag-run-result")).toContainText("chunk_");
  await expect(page.locator(".rag-history-list")).toContainText(question);

  await page.screenshot({ path: resolve(evidenceDirectory, "rag-result.png"), fullPage: true });
  await page.reload();
  await expect(page.getByRole("heading", { name: "RAG Testing Lab" })).toBeVisible();
  const restoredCollection = page.getByLabel("Active collection");
  await restoredCollection.selectOption(collectionId);
  await expect(page.locator(".rag-document-list article").filter({ hasText: "returns-policy.md" }))
    .toContainText("COMPLETED");
  const historyRun = page.getByRole("button", { name: new RegExp(question) });
  await expect(historyRun).toBeVisible();
  await historyRun.click();
  await expect(page.locator(".rag-run-result")).toContainText("The return window is thirty days.");
  await page.screenshot({ path: resolve(evidenceDirectory, "rag-reloaded.png"), fullPage: true });

  await writeFile(
    resolve(evidenceDirectory, "run-evidence.json"),
    JSON.stringify({ collection_id: collectionId, ingestion_job_id: jobId, run_id: runId }, null, 2),
    { encoding: "utf8", mode: 0o600 },
  );
  expect(ragFailures).toEqual([]);
  expect(pageErrors).toEqual([]);
});

test("M11.6.3 saved RAG artifact remains accessible after Studio API restart", async ({ page }) => {
  test.skip(!operatorCredential, "Requires the isolated local operator credential.");
  const evidence = JSON.parse(
    await readFile(resolve(evidenceDirectory, "run-evidence.json"), "utf8"),
  ) as { collection_id: string; run_id: string };
  const pageErrors: string[] = [];
  page.on("pageerror", (error) => pageErrors.push(error.message));

  await page.goto("/providers");
  await page.getByRole("button", { name: "Unlock provider management" }).click();
  const unlock = page.getByRole("dialog", { name: "Unlock provider management" });
  await unlock.getByLabel("Local operator credential").fill(operatorCredential!);
  await unlock.getByRole("button", { name: "Unlock", exact: true }).click();
  await expect(unlock).toBeHidden();

  await page.goto("/llm-lab/rag");
  const collection = page.getByLabel("Active collection");
  await collection.selectOption(evidence.collection_id);
  const interruptedDocument = page.locator(".rag-document-list article").filter({ hasText: "returns-policy.md" });
  await expect(interruptedDocument).toContainText("FAILED", { timeout: 10_000 });
  await interruptedDocument.getByRole("button", { name: "Retry ingestion" }).click();
  await expect(interruptedDocument).toContainText("COMPLETED", { timeout: 15_000 });
  const historyRun = page.getByRole("button", { name: /What is the return window\?/ });
  await expect(historyRun).toBeVisible();
  await historyRun.click();
  await expect(page.locator(".rag-run-result")).toContainText(evidence.run_id);
  await expect(page.locator(".rag-run-result")).toContainText("The return window is thirty days.");
  await page.screenshot({ path: resolve(evidenceDirectory, "rag-after-api-restart.png"), fullPage: true });
  expect(pageErrors).toEqual([]);
});
