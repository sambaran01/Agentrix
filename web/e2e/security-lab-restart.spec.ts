import { expect, test } from "@playwright/test";
import { existsSync, readFileSync } from "node:fs";
import { resolve } from "node:path";

const credential = process.env.AGENTRIX_TEST_OPERATOR_CREDENTIAL;
const evidencePath = resolve(process.cwd(), "../target/m118-security-lab-browser/run-evidence.json");

test("Security Lab history survives a Studio API restart", async ({ page }) => {
  test.skip(!credential || !existsSync(evidencePath), "Requires local browser evidence and operator credential.");
  const evidence = JSON.parse(readFileSync(evidencePath, "utf8")) as { campaign_ids: string[] };
  expect(evidence.campaign_ids).toHaveLength(2);
  await page.goto("/providers");
  await page.getByRole("button", { name: "Unlock provider management" }).click();
  const unlock = page.getByRole("dialog", { name: "Unlock provider management" });
  await unlock.getByLabel("Local operator credential").fill(credential!);
  await unlock.getByRole("button", { name: "Unlock", exact: true }).click();
  await expect(unlock).toBeHidden();
  await page.goto("/llm-lab/security");
  for (const id of evidence.campaign_ids) {
    const campaign = page.locator(".security-lab-campaign").filter({ hasText: id });
    await expect(campaign).toContainText("completed", { timeout: 30_000, ignoreCase: true });
    await campaign.click();
    await expect(page.locator(".security-lab-observation")).toHaveCount(1);
  }
  await page.screenshot({ path: resolve(process.cwd(), "../target/m118-security-lab-browser/security-lab-after-restart.png"), fullPage: true });
});
