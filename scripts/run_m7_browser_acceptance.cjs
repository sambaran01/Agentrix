// Real-browser M7 acceptance against the disposable local stack.
// Requires an installed playwright-core path and an ephemeral operator token.
const assert = require("node:assert/strict");

const playwrightPath = process.env.AGENTRIX_PLAYWRIGHT_CORE;
const token = process.env.AGENTRIX_M7_OPERATOR_TOKEN;
const approvalId = process.env.AGENTRIX_M7_BROWSER_APPROVAL_ID;
const browserPath = process.env.AGENTRIX_M7_BROWSER_PATH;
if (!playwrightPath || !/^agx_op_v1_[0-9a-f]{64}$/.test(token ?? "") || !approvalId || !browserPath) {
  throw new Error("Set the isolated browser, Playwright path, approval ID, and operator credential");
}

const { chromium } = require(playwrightPath);

(async () => {
  const browser = await chromium.launch({
    executablePath: browserPath,
    headless: true,
    chromiumSandbox: true,
  });
  try {
    const context = await browser.newContext({ storageState: { cookies: [], origins: [] } });
    const page = await context.newPage();
    const apiStatuses = [];
    const consoleErrors = [];
    page.on("response", (response) => {
      if (response.url().includes("/api/v1/approvals")) apiStatuses.push(response.status());
    });
    page.on("pageerror", (error) => consoleErrors.push(error.name));

    const url = `http://127.0.0.1:5173/approvals/${approvalId}`;
    await page.goto(url, { waitUntil: "networkidle" });
    assert.equal(await page.getByText("Unlock to inspect this request").count(), 1);
    await page.getByLabel("Local operator credential").fill(token);
    await page.getByRole("button", { name: "Unlock approvals" }).click();
    await page.getByRole("heading", { name: "browser-python" }).waitFor();
    assert.equal(await page.getByText("No handler start is recorded").count(), 1);
    assert.equal(await page.getByText("Not granted").count(), 1);
    assert.equal(await page.getByText("Persisted request exists").count(), 1);
    assert.equal(await page.getByText("REQUESTED", { exact: true }).count(), 1);
    assert.equal(await page.getByText("Exact rule for python.agent.echo").count(), 1);

    await page.getByRole("button", { name: "Approve this operation" }).click();
    await page.getByText(/approval was recorded/i).waitFor();
    await page.getByText("APPROVED", { exact: true }).first().waitFor();
    let completed = false;
    for (let attempt = 0; attempt < 20; attempt++) {
      await page.getByRole("button", { name: "Refresh persisted state" }).click();
      await page.waitForTimeout(250);
      completed = (await page.getByText("Step completed").count()) === 1;
      if (completed) break;
    }
    assert.equal(completed, true, "Approved Python step did not complete in the browser");
    assert.equal(await page.getByText("Handler start is persisted").count(), 1);
    assert.equal(await page.getByText("APPROVED", { exact: true }).count() >= 1, true);

    await page.reload({ waitUntil: "networkidle" });
    assert.equal(await page.getByText("Unlock to inspect this request").count(), 1);
    assert.equal(await page.getByLabel("Local operator credential").inputValue(), "");
    await page.getByLabel("Local operator credential").fill(token);
    await page.getByRole("button", { name: "Unlock approvals" }).click();
    await page.getByRole("heading", { name: "browser-python" }).waitFor();
    assert.equal(await page.getByText("Step completed").count(), 1);
    assert.equal(await page.getByText("APPROVED", { exact: true }).count() >= 1, true);
    assert.equal(await page.getByText("REQUESTED", { exact: true }).count(), 1);
    assert.equal(await page.getByText("APPROVED", { exact: true }).count() >= 1, true);
    assert.equal(await page.evaluate(() => localStorage.length + sessionStorage.length), 0);
    assert.equal(page.url().includes(token), false);
    assert.equal((await page.locator("body").innerText()).includes(token), false);
    assert.deepEqual(consoleErrors, []);
    assert.equal(apiStatuses.some((status) => status !== 200), false);

    console.log(JSON.stringify({ result: "passed", approval_id: approvalId, browser: "Edge headless isolated", refresh: "persisted approval recovered", api_statuses: apiStatuses }));
  } finally {
    await browser.close();
  }
})().catch((error) => {
  // Browser call logs can contain filled values; never print credential-bearing errors.
  console.error(error instanceof Error ? `M7 browser acceptance failed (${error.name})` : "M7 browser acceptance failed");
  process.exitCode = 1;
});
