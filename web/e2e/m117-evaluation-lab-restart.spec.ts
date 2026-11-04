import { expect, test } from "@playwright/test";
import { readFile } from "node:fs/promises";
import { resolve } from "node:path";

interface M117Evidence {
  dataset_id: string;
  dataset_name: string;
  dataset_version: number;
  job_ids: string[];
  rubric_id: string;
  rubric_version: number;
  judge_ids: string[];
  pairwise_id: string;
  comparison_id: string;
  rag_run_id: string;
  rag_judge_id: string;
}

const operatorCredential = process.env.AGENTRIX_TEST_OPERATOR_CREDENTIAL;

test("M11.7 persisted dataset, generation, judge, pairwise, comparison, and RAG history survives API restart", async ({ page }) => {
  test.skip(process.env.AGENTRIX_M117_AFTER_RESTART !== "1", "Run this spec after restarting the local Studio API.");
  test.skip(!operatorCredential, "Requires the isolated local operator credential.");
  const evidencePath = resolve(process.cwd(), "../target/m117-browser/evidence.json");
  const evidence = JSON.parse(await readFile(evidencePath, "utf8")) as M117Evidence;

  await page.goto("/providers");
  await page.getByRole("button", { name: "Unlock provider management" }).click();
  const unlock = page.getByRole("dialog", { name: "Unlock provider management" });
  await unlock.getByLabel("Local operator credential").fill(operatorCredential!);
  await unlock.getByRole("button", { name: "Unlock", exact: true }).click();
  await expect(unlock).toBeHidden();

  await page.goto("/llm-lab/evaluation");
  await expect(page.getByRole("option", { name: new RegExp(`${evidence.dataset_name} · v${evidence.dataset_version} · archived`) })).toBeAttached();
  for (const jobId of evidence.job_ids) {
    await expect(page.locator(".evaluation-lab-job").filter({ hasText: jobId })).toContainText("COMPLETED");
  }
  await page.screenshot({ path: resolve(process.cwd(), "../target/m117-browser/screenshots/evaluation-history-after-api-restart.png"), fullPage: true });
  await page.locator(".evaluation-lab-history").filter({ hasText: "Saved comparison history" }).locator("summary").click();
  const comparisonEntry = page.getByRole("button", { name: new RegExp(evidence.comparison_id.slice(0, 12)) });
  await expect(comparisonEntry).toBeVisible();
  await comparisonEntry.click();
  await expect(page.locator(".evaluation-lab-score-comparisons")).toContainText("Aggregate mean");
  await expect(page.locator(".evaluation-lab-score-models")).toContainText("valid observations across 3 cases");

  await page.goto("/llm-lab/judge");
  await expect(page.locator(".judge-lab-history-grid")).toContainText(evidence.judge_ids[0]!.slice(0, 12));
  await expect(page.locator(".judge-lab-history-grid")).toContainText(evidence.pairwise_id.slice(0, 12));
  await expect(page.locator(".judge-lab-history-grid")).toContainText(evidence.rag_judge_id.slice(0, 12));
  for (const judgeId of evidence.judge_ids) {
    await page.getByRole("button", { name: new RegExp(judgeId.slice(0, 12)) }).click();
    await expect(page.locator(".judge-lab-result").filter({ hasText: judgeId })).toBeVisible();
  }
  await page.getByRole("button", { name: new RegExp(evidence.pairwise_id.slice(0, 12)) }).click();
  await expect(page.locator(".judge-lab-result").filter({ hasText: evidence.pairwise_id })).toContainText("AB order");
  await page.getByRole("button", { name: new RegExp(evidence.rag_judge_id.slice(0, 12)) }).click();
  await expect(page.locator(".judge-lab-result").filter({ hasText: evidence.rag_judge_id })).toContainText("Original persisted RAG evidence");
  await expect(page.locator(".judge-lab-result").filter({ hasText: evidence.rag_run_id })).toBeVisible();
  await page.screenshot({ path: resolve(process.cwd(), "../target/m117-browser/screenshots/history-after-api-restart.png"), fullPage: true });
});
