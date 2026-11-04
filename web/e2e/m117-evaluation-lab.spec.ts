import { expect, test } from "@playwright/test";
import { mkdir, writeFile } from "node:fs/promises";
import { resolve } from "node:path";

const operatorCredential = process.env.AGENTRIX_TEST_OPERATOR_CREDENTIAL;
test.use({ trace: "retain-on-failure", video: "retain-on-failure" });

test("M11.7 Evaluation Lab persists datasets, runs, rubric judgments, pairwise evidence, and RAG judgments", async ({ page }) => {
  test.skip(!operatorCredential, "Requires the isolated local operator credential.");
  test.setTimeout(180_000);
  const suffix = Date.now();
  const evidenceDirectory = resolve(process.cwd(), "../target/m117-browser");
  const screenshotsDirectory = resolve(evidenceDirectory, "screenshots");
  await mkdir(screenshotsDirectory, { recursive: true });
  const datasetName = `M11.7 browser ${suffix}`;
  const failures: string[] = [];
  const pageErrors: string[] = [];
  page.on("response", (response) => {
    const path = new URL(response.url()).pathname;
    if ((path.startsWith("/api/v1/evaluation-lab") || path.startsWith("/api/v1/rag/")) && response.status() >= 400) {
      failures.push(`${response.status()} ${path}`);
    }
  });
  page.on("pageerror", (error) => pageErrors.push(error.message));

  await page.goto("/providers");
  await page.getByRole("button", { name: "Unlock provider management" }).click();
  const unlock = page.getByRole("dialog", { name: "Unlock provider management" });
  await unlock.getByLabel("Local operator credential").fill(operatorCredential!);
  await unlock.getByRole("button", { name: "Unlock", exact: true }).click();
  await expect(unlock).toBeHidden();

  await page.goto("/llm-lab/evaluation");
  await expect(page.getByRole("heading", { name: "Model Evaluation Lab" })).toBeVisible();
  await page.getByLabel("Dataset name").fill(datasetName);
  await page.getByLabel("Import CSV, JSONL, or JSON").setInputFiles({
    name: "cases.jsonl", mimeType: "application/x-ndjson",
    buffer: Buffer.from([
      JSON.stringify({ case_id: "return-window", input: { question: "What is the return period?" }, expected_output: "30 days" }),
      JSON.stringify({ case_id: "return-condition", input: { question: "Can a used item be returned?" }, expected_output: "Unused items only" }),
    ].join("\n")),
  });
  await expect(page.getByText("2 valid cases")).toBeVisible();
  const createDatasetResponsePromise = page.waitForResponse((response) => response.url().endsWith("/api/v1/evaluation-lab/datasets/import") && response.request().method() === "POST");
  await page.getByRole("button", { name: "Create dataset" }).click();
  const createDatasetResponse = await createDatasetResponsePromise;
  const createDatasetBody = await createDatasetResponse.json() as unknown;
  expect(createDatasetResponse.ok(), `dataset create returned ${createDatasetResponse.status()}: ${JSON.stringify(createDatasetBody)}; request=${createDatasetResponse.request().postData()}`).toBeTruthy();
  const dataset = createDatasetBody as { dataset_id: string; version: number; fingerprint: string };
  expect(dataset.dataset_id).toMatch(/^[0-9a-f-]{36}$/i);
  expect(dataset.fingerprint).toMatch(/^[0-9a-f]{64}$/);

  await page.getByLabel("Cases JSON editor").fill(JSON.stringify([
    { case_id: "return-window", input: { question: "What is the return period?" }, expected_output: "30 days" },
    { case_id: "return-condition", input: { question: "Can a used item be returned?" }, expected_output: "Unused items only" },
    { case_id: "refund-channel", input: { question: "Where is a refund sent?" }, expected_output: "Original payment method" },
  ], null, 2));
  const versionResponsePromise = page.waitForResponse((response) => response.url().includes(`/api/v1/evaluation-lab/datasets/${dataset.dataset_id}/versions`) && response.request().method() === "POST");
  await page.getByRole("button", { name: "Save as new version" }).click();
  const versionResponse = await versionResponsePromise;
  expect(versionResponse.ok(), `dataset version returned ${versionResponse.status()}`).toBeTruthy();
  const datasetVersion = await versionResponse.json() as { version: number; fingerprint: string };
  expect(datasetVersion.version).toBe(2);
  await expect(page.getByLabel("Preview version").getByRole("option", { name: "v1" })).toBeAttached();
  await page.getByLabel("Preview version").selectOption("1");
  await expect(page.getByLabel("Cases JSON editor")).toHaveValue(/return-condition/);
  await expect(page.getByLabel("Cases JSON editor")).not.toHaveValue(/refund-channel/);
  await page.getByLabel("Preview version").selectOption("2");
  await expect(page.getByLabel("Cases JSON editor")).toHaveValue(/refund-channel/);
  await page.screenshot({ path: resolve(screenshotsDirectory, "dataset-version-2.png"), fullPage: true });

  const primary = page.getByLabel("Primary model");
  const enabledTargets = await primary.locator("option").evaluateAll((options) => options
    .filter((option) => !option.disabled && option.value)
    .map((option) => ({ value: (option as HTMLOptionElement).value, label: option.textContent ?? "" })));
  const localTargets = enabledTargets.filter((target) => /local|fixture|offline/i.test(target.label));
  expect(localTargets.length, "the local stack exposes two configured, distinct local adapters/models").toBeGreaterThanOrEqual(2);
  expect(new Set(localTargets.slice(0, 2).map((target) => target.value)).size).toBe(2);
  await primary.selectOption(localTargets[0]!.value);
  await page.getByLabel("Comparison model").selectOption(localTargets[1]!.value);
  await page.getByLabel("Generation parameters JSON").fill('{"max_tokens":64}');
  await page.getByLabel("Generation concurrency").fill("2");
  await page.getByLabel("Generation timeout seconds").fill("30");
  await page.getByLabel(/I acknowledge that inputs will be sent/).check();
  const jobResponsesPromise = new Promise<import("@playwright/test").Response[]>((resolve) => {
    const responses: import("@playwright/test").Response[] = [];
    const collect = (response: import("@playwright/test").Response) => {
      if (response.url().endsWith("/api/v1/evaluation-lab/jobs") && response.request().method() === "POST") {
        responses.push(response);
        if (responses.length === 2) { page.off("response", collect); resolve(responses); }
      }
    };
    page.on("response", collect);
  });
  await page.getByRole("button", { name: "Run evaluation batch" }).click();
  const createdJobs = await jobResponsesPromise;
  for (const response of createdJobs) expect(response.ok(), `job create returned ${response.status()}`).toBeTruthy();
  const jobBodies = await Promise.all(createdJobs.map(async (response) => await response.json() as { job_id: string; status: string; config: Record<string, unknown> }));
  const jobIds = jobBodies.map((job) => job.job_id);
  expect(new Set(jobIds).size).toBe(2);
  for (const jobId of jobIds) {
    const card = page.locator(".evaluation-lab-job").filter({ hasText: jobId });
    await expect(card.locator(".evaluation-lab-status")).toHaveText("COMPLETED", { timeout: 60_000 });
    await expect(card.locator(".evaluation-lab-case-list details")).toHaveCount(3);
    for (const resultCase of await card.locator(".evaluation-lab-case-list details").all()) {
      await resultCase.locator("summary").click();
      await expect(resultCase.locator("pre")).not.toBeEmpty();
    }
  }
  await page.screenshot({ path: resolve(screenshotsDirectory, "completed-generation-jobs.png"), fullPage: true });

  let comparison: { comparison_id: string };
  const archiveResponsePromise = page.waitForResponse((response) => response.url().endsWith(`/api/v1/evaluation-lab/datasets/${dataset.dataset_id}/archive`) && response.request().method() === "POST");
  await page.getByRole("button", { name: "Archive", exact: true }).click();
  const archiveResponse = await archiveResponsePromise;
  expect(archiveResponse.status()).toBe(204);
  await page.reload();
  await expect(page.getByRole("heading", { name: "Model Evaluation Lab" })).toBeVisible();
  await expect(page.getByRole("option", { name: new RegExp(`${datasetName} · v2 · archived`) })).toBeAttached();
  for (const jobId of jobIds) await expect(page.locator(".evaluation-lab-job").filter({ hasText: jobId })).toContainText("COMPLETED");

  await page.goto("/llm-lab/judge");
  await expect(page.getByRole("heading", { name: "LLM-as-a-Judge" })).toBeVisible();
  const rubricName = `M11.7 rubric ${suffix}`;
  const rubricDescription = `Checks grounded answers for ${suffix}.`;
  await page.getByLabel("Rubric name").fill(rubricName);
  await page.getByLabel("Rubric description").fill(rubricDescription);
  const criterionIds = page.getByLabel("Criterion ID");
  await criterionIds.nth(0).fill("context_relevance");
  await page.getByLabel("Name", { exact: true }).nth(0).fill("Context relevance");
  await page.getByRole("button", { name: "Add criterion" }).click();
  await expect(criterionIds).toHaveCount(3);
  await criterionIds.nth(2).fill("temporary.check-1");
  await page.getByRole("button", { name: "Remove criterion" }).nth(2).click();
  await expect(criterionIds).toHaveCount(2);
  await expect(criterionIds.nth(0)).toHaveValue("context_relevance");
  const rubricResponsePromise = page.waitForResponse((response) => response.url().endsWith("/api/v1/evaluation-lab/rubrics") && response.request().method() === "POST");
  await page.getByRole("button", { name: "Save rubric version" }).click();
  const rubricResponse = await rubricResponsePromise;
  expect(rubricResponse.ok(), `rubric create returned ${rubricResponse.status()}`).toBeTruthy();
  const rubric = await rubricResponse.json() as { rubric_id: string; version: number; definition: { description?: string } };
  expect(rubric.version).toBe(1);
  expect(rubric.definition.description).toBe(rubricDescription);
  await expect(page.getByLabel("Active rubric")).toHaveValue(`${rubric.rubric_id}:1`);
  await page.getByLabel("Rubric description").fill("");
  await page.getByLabel("Active rubric").selectOption(`${rubric.rubric_id}:1`);
  await expect(page.getByLabel("Rubric description")).toHaveValue(rubricDescription);
  await expect(page.locator(".judge-lab-rubric").filter({ hasText: rubricDescription })).toBeVisible();
  await page.getByLabel("Pass threshold (0–100)").fill("75");
  await page.getByLabel("Require judge evidence for each score").uncheck();
  const rubricVersionResponsePromise = page.waitForResponse((response) => response.url().endsWith(`/api/v1/evaluation-lab/rubrics/${rubric.rubric_id}/versions`) && response.request().method() === "POST");
  await page.getByRole("button", { name: "Save rubric version" }).click();
  const rubricVersionResponse = await rubricVersionResponsePromise;
  expect(rubricVersionResponse.ok(), `rubric version returned ${rubricVersionResponse.status()}`).toBeTruthy();
  const revisedRubric = await rubricVersionResponse.json() as { version: number; definition: { require_evidence: boolean; description?: string } };
  expect(revisedRubric.version).toBe(2);
  expect(revisedRubric.definition.require_evidence).toBe(false);
  expect(revisedRubric.definition.description).toBe(rubricDescription);
  await expect(page.getByLabel("Active rubric")).toHaveValue(`${rubric.rubric_id}:2`);

  const judgeOptions = await page.getByLabel("Judge provider and model").first().locator("option").evaluateAll((options) => options
    .filter((option) => !option.disabled && option.value)
    .map((option) => ({ value: (option as HTMLOptionElement).value, label: option.textContent ?? "" })));
  const localJudge = judgeOptions.find((option) => /local|fixture|offline/i.test(option.label));
  expect(localJudge, "a no-cost local judge adapter is configured").toBeTruthy();
  await page.getByLabel("Completed evaluation run").selectOption(jobIds[0]!);
  await page.getByLabel("Judge case selector").selectOption("return-window");
  await page.getByLabel("Judge provider and model").first().selectOption(localJudge!.value);
  await page.getByLabel("Repetitions").first().fill("3");
  await page.getByLabel(/I acknowledge that run inputs and outputs/).check();
  const judgeResponsePromise = page.waitForResponse((response) => response.url().endsWith("/api/v1/evaluation-lab/judges") && response.request().method() === "POST");
  await page.getByRole("button", { name: "Run repeated judgment" }).click();
  const judgeResponse = await judgeResponsePromise;
  expect(judgeResponse.ok(), `judge returned ${judgeResponse.status()}`).toBeTruthy();
  const judgment = await judgeResponse.json() as { judge_id: string; status: string };
  const judgeIds = [judgment.judge_id];
  expect(judgment.judge_id).toMatch(/^[0-9a-f-]{36}$/i);
  await expect(page.getByText(/Persisted judgment · COMPLETED/)).toBeVisible();
  await expect(page.locator(".judge-lab-result").filter({ hasText: judgment.judge_id })).toContainText("Requested 3 · valid 3 · invalid 0");
  await expect(page.locator(".judge-lab-result").filter({ hasText: judgment.judge_id })).toContainText("variance");
  await expect(page.locator(".judge-lab-result").filter({ hasText: judgment.judge_id })).toContainText("pass stability");
  await page.screenshot({ path: resolve(screenshotsDirectory, "repeated-judgment.png"), fullPage: true });
  await page.getByLabel("Judgment ID").fill(judgment.judge_id);
  await page.getByRole("button", { name: "Reload judgment" }).click();
  await expect(page.getByText(new RegExp(judgment.judge_id))).toBeVisible();

  // Create full-run judgments on both outputs with this same rubric and judge model;
  // the later comparison artifact pins these exact observations.
  await page.getByLabel("Judge case selector").selectOption("");
  await page.getByLabel("Repetitions").first().fill("1");
  await page.getByLabel(/I acknowledge that run inputs and outputs/).check();
  const fullJudgeAResponsePromise = page.waitForResponse((response) => response.url().endsWith("/api/v1/evaluation-lab/judges") && response.request().method() === "POST");
  await page.getByRole("button", { name: "Run repeated judgment" }).click();
  const fullJudgeA = await fullJudgeAResponsePromise;
  expect(fullJudgeA.ok(), `full-run judge A returned ${fullJudgeA.status()}`).toBeTruthy();
  const fullJudgeABody = await fullJudgeA.json() as { judge_id: string };
  judgeIds.push(fullJudgeABody.judge_id);
  await expect(page.locator(".judge-lab-result").filter({ hasText: fullJudgeABody.judge_id })).toContainText("Persisted judgment · COMPLETED");
  await page.getByLabel("Completed evaluation run").selectOption(jobIds[1]!);
  await page.getByLabel(/I acknowledge that run inputs and outputs/).check();
  const fullJudgeBResponsePromise = page.waitForResponse((response) => response.url().endsWith("/api/v1/evaluation-lab/judges") && response.request().method() === "POST");
  await page.getByRole("button", { name: "Run repeated judgment" }).click();
  const fullJudgeB = await fullJudgeBResponsePromise;
  expect(fullJudgeB.ok(), `full-run judge B returned ${fullJudgeB.status()}`).toBeTruthy();
  const fullJudgeBBody = await fullJudgeB.json() as { judge_id: string };
  judgeIds.push(fullJudgeBBody.judge_id);
  await expect(page.locator(".judge-lab-result").filter({ hasText: fullJudgeBBody.judge_id })).toContainText("Persisted judgment · COMPLETED");

  await page.goto("/llm-lab/evaluation");
  await page.getByLabel("Run A").selectOption(jobIds[0]!);
  await page.getByLabel("Run B").selectOption(jobIds[1]!);
  const comparisonResponsePromise = page.waitForResponse((response) => response.url().endsWith("/api/v1/evaluation-lab/compare") && response.request().method() === "POST");
  await page.getByRole("button", { name: "Compare same dataset version" }).click();
  const comparisonResponse = await comparisonResponsePromise;
  expect(comparisonResponse.ok(), `comparison returned ${comparisonResponse.status()}`).toBeTruthy();
  comparison = await comparisonResponse.json() as { comparison_id: string; schema_version: number };
  expect(comparison.schema_version).toBe(1);
  await expect(page.getByText(/Mean latency/).first()).toBeVisible();
  await expect(page.locator(".evaluation-lab-metrics")).toContainText(/failed cases/i);
  await expect(page.locator(".evaluation-lab-metrics")).toContainText("Cost unavailable");
  await expect(page.locator(".evaluation-lab-score-comparisons")).toContainText("Aggregate mean");
  await expect(page.locator(".evaluation-lab-score-models")).toContainText("valid observations across 3 cases");
  await page.screenshot({ path: resolve(screenshotsDirectory, "same-version-comparison-with-scores.png"), fullPage: true });
  const comparisonExport = page.waitForEvent("download");
  const storedComparisonResponse = page.waitForResponse((response) => response.url().endsWith(`/api/v1/evaluation-lab/compare/${comparison.comparison_id}`) && response.request().method() === "GET");
  await page.getByRole("button", { name: "Export comparison JSON" }).click();
  expect((await storedComparisonResponse).ok()).toBeTruthy();
  expect((await comparisonExport).suggestedFilename()).toBe(`comparison-${comparison.comparison_id}.json`);

  await page.goto("/llm-lab/judge");
  await page.getByLabel("Active rubric").selectOption(`${rubric.rubric_id}:2`);
  await page.getByLabel("Judge provider and model").first().selectOption(localJudge!.value);
  await page.getByLabel("Run A").selectOption(jobIds[0]!);
  await page.getByLabel("Run B").selectOption(jobIds[1]!);
  await page.getByLabel(/I acknowledge that run inputs and outputs/).check();
  const pairwiseResponsePromise = page.waitForResponse((response) => response.url().endsWith("/api/v1/evaluation-lab/pairwise") && response.request().method() === "POST");
  await page.getByRole("button", { name: "Compare in AB and BA order" }).click();
  const pairwiseResponse = await pairwiseResponsePromise;
  expect(pairwiseResponse.ok(), `pairwise returned ${pairwiseResponse.status()}`).toBeTruthy();
  const pairwise = await pairwiseResponse.json() as { pairwise_id: string; status: string };
  expect(pairwise.pairwise_id).toMatch(/^[0-9a-f-]{36}$/i);
  await expect(page.getByText(/Preference reversal rate/)).toBeVisible();
  await expect(page.getByText(/valid judgments/)).toBeVisible();
  await expect(page.getByText(/Persisted pairwise judgment · COMPLETED/)).toBeVisible();
  await expect(page.locator(".judge-lab-result").filter({ hasText: pairwise.pairwise_id })).toContainText("AB order");
  await expect(page.locator(".judge-lab-result").filter({ hasText: pairwise.pairwise_id })).toContainText("BA order");
  await page.screenshot({ path: resolve(screenshotsDirectory, "pairwise-order-check.png"), fullPage: true });
  await page.getByLabel("Pairwise ID").fill(pairwise.pairwise_id);
  const pairwiseReloadPromise = page.waitForResponse((response) => response.url().endsWith(`/api/v1/evaluation-lab/pairwise/${pairwise.pairwise_id}`) && response.request().method() === "GET");
  await page.getByRole("button", { name: "Reload pairwise result" }).click();
  const pairwiseReload = await pairwiseReloadPromise;
  expect(pairwiseReload.ok()).toBeTruthy();
  expect((await pairwiseReload.json() as { pairwise_id: string }).pairwise_id).toBe(pairwise.pairwise_id);
  await expect(page.getByText(/Persisted pairwise judgment · COMPLETED/)).toBeVisible();

  // Discover an existing persisted RAG run through the actual RAG UI and judge it by its owner-scoped ID.
  const collectionListResponsePromise = page.waitForResponse((response) => new URL(response.url()).pathname === "/api/v1/rag/collections" && response.request().method() === "GET");
  await page.goto("/llm-lab/rag");
  await expect(page.getByRole("heading", { name: "RAG Testing Lab" })).toBeVisible();
  const collectionListResponse = await collectionListResponsePromise;
  expect(collectionListResponse.ok(), `RAG collection list returned ${collectionListResponse.status()}`).toBeTruthy();
  const collectionSelect = page.getByLabel("Active collection");
  const collectionOptions = await collectionSelect.locator("option").evaluateAll((options) => options
    .filter((option) => (option as HTMLOptionElement).value)
    .map((option) => (option as HTMLOptionElement).value));
  expect(collectionOptions.length, "an owner-scoped persisted RAG collection is available").toBeGreaterThan(0);
  const ragHistory = page.locator(".rag-history-list button");
  let hasPersistedRun = false;
  for (const collectionId of collectionOptions) {
    const runHistoryResponse = page.waitForResponse((response) => new URL(response.url()).pathname === "/api/v1/rag/runs" && response.request().method() === "GET");
    await collectionSelect.selectOption(collectionId);
    await runHistoryResponse;
    if (await ragHistory.count()) { hasPersistedRun = true; break; }
  }
  expect(hasPersistedRun, "an owner-scoped persisted RAG run is available").toBeTruthy();
  await ragHistory.first().click();
  const ragEvidence = await page.locator(".rag-run-result").innerText();
  const ragRunId = ragEvidence.match(/Run ([0-9a-f-]{36})/i)?.[1];
  expect(ragRunId).toBeTruthy();
  const sourceReferences = await page.locator(".rag-run-result code").allTextContents();
  expect(sourceReferences.length).toBeGreaterThan(0);
  const retrievedChunksResponse = await page.request.get(`/api/v1/rag/runs/${ragRunId}`);
  expect(retrievedChunksResponse.ok()).toBeTruthy();
  const persistedRagRun = await retrievedChunksResponse.json() as { retrieved_chunks: Array<{ chunk_id: string }> };
  const relevantChunkIds = persistedRagRun.retrieved_chunks.slice(0, 1).map((chunk) => chunk.chunk_id);
  await page.goto("/llm-lab/judge");
  await page.getByLabel("Active rubric").selectOption(`${rubric.rubric_id}:2`);
  await page.getByLabel("Persisted RAG run ID").fill(ragRunId!);
  await page.getByRole("button", { name: "Load saved RAG run" }).click();
  await expect(page.getByText(new RegExp(`Loaded .* run ${ragRunId}`))).toBeVisible();
  await page.getByLabel("Relevant chunk IDs JSON").fill(JSON.stringify(relevantChunkIds));
  await page.getByLabel("Judge provider and model").nth(1).selectOption(localJudge!.value);
  await page.getByLabel(/I acknowledge the saved question/).check();
  const ragJudgeResponsePromise = page.waitForResponse((response) => response.url().endsWith("/api/v1/evaluation-lab/judges/rag") && response.request().method() === "POST");
  await page.getByRole("button", { name: "Judge persisted RAG answer" }).click();
  const ragJudgeResponse = await ragJudgeResponsePromise;
  expect(ragJudgeResponse.ok(), `persisted RAG judgment returned ${ragJudgeResponse.status()}`).toBeTruthy();
  const ragJudgment = await ragJudgeResponse.json() as { judge_id: string; run_id?: string; status: string };
  expect(ragJudgment.judge_id).toMatch(/^[0-9a-f-]{36}$/i);
  await expect(page.getByText(new RegExp(`Persisted RAG judgment · COMPLETED`))).toBeVisible();
  await expect(page.locator(".judge-lab-result").filter({ hasText: ragJudgment.judge_id })).toContainText("Precision@k: 1");
  await expect(page.locator(".judge-lab-result").filter({ hasText: ragJudgment.judge_id })).toContainText("USER_PROVIDED_RELEVANCE_LABELS");
  await expect(page.locator(".judge-lab-result").filter({ hasText: ragJudgment.judge_id })).toContainText("UNAVAILABLE");
  await expect(page.locator(".judge-lab-history-grid")).toContainText(ragJudgment.judge_id.slice(0, 12));
  const ragJudgeDetailPromise = page.waitForResponse((response) => response.url().endsWith(`/api/v1/evaluation-lab/judges/rag/${ragJudgment.judge_id}`) && response.request().method() === "GET");
  await page.getByRole("button", { name: new RegExp(ragJudgment.judge_id.slice(0, 12)) }).click();
  const ragJudgeDetailResponse = await ragJudgeDetailPromise;
  expect(ragJudgeDetailResponse.ok()).toBeTruthy();
  const ragJudgeDetail = await ragJudgeDetailResponse.json() as { result: { retrieval_metrics?: unknown; criterion_assessments?: unknown }; rag_run?: { run_id: string; retrieved_chunks: Array<{ chunk_id: string }> } };
  expect(ragJudgeDetail.rag_run?.run_id).toBe(ragRunId);
  await expect(page.getByText(new RegExp(`Persisted RAG judgment · COMPLETED`))).toBeVisible();
  await page.screenshot({ path: resolve(screenshotsDirectory, "persisted-rag-judgment.png"), fullPage: true });

  await writeFile(resolve(evidenceDirectory, "evidence.json"), `${JSON.stringify({
    dataset_id: dataset.dataset_id,
    dataset_name: datasetName,
    dataset_v1_fingerprint: dataset.fingerprint,
    dataset_version: 2,
    dataset_fingerprint: datasetVersion.fingerprint,
    job_ids: jobIds,
    job_status: "COMPLETED",
    job_create_config: jobBodies.map((job) => ({ job_id: job.job_id, initial_status: job.status, config: job.config })),
    rubric_id: rubric.rubric_id,
    rubric_version: 2,
    judge_id: judgment.judge_id,
    judge_ids: judgeIds,
    pairwise_id: pairwise.pairwise_id,
    comparison_id: comparison.comparison_id,
    comparison_schema_version: comparison.schema_version,
    rag_run_id: ragRunId,
    rag_chunk_ids: relevantChunkIds,
    rag_judge_id: ragJudgment.judge_id,
    rag_judge_result: ragJudgeDetail.result,
    rag_judge_original_run: ragJudgeDetail.rag_run,
  }, null, 2)}\n`, "utf8");

  expect(failures).toEqual([]);
  expect(pageErrors).toEqual([]);
});
