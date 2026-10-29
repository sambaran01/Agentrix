// Local full-stack Studio smoke against disposable coordinator and Python Studio API.
const assert = require("node:assert/strict");

const playwrightPath = process.env.AGENTRIX_PLAYWRIGHT_CORE;
const browserPath = process.env.AGENTRIX_M7_BROWSER_PATH;
const workflow = process.env.AGENTRIX_STUDIO_WORKFLOW_ID;
if (!playwrightPath || !browserPath || !/^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i.test(workflow ?? "")) {
  throw new Error("Set isolated Playwright, Edge, and a persisted workflow UUID");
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
    const apiResponses = [];
    const pageErrors = [];
    let simulationResult = null;
    page.on("response", (response) => {
      const url = new URL(response.url());
      if (url.pathname.startsWith("/api/") || url.pathname.startsWith("/studio-api/api/")) {
        apiResponses.push({ path: url.pathname, status: response.status() });
      }
    });
    page.on("pageerror", (error) => pageErrors.push(error.name));

    const base = "http://127.0.0.1:5173";
    const routes = [
      ["Overview", "/", "Overview"],
      ["Workflows", "/workflows", "Workflows"],
      ["Workflow detail", `/workflows/${workflow}`, "m7-release-approve-rust"],
      ["Distributed trace", `/workflows/${workflow}?tab=trace`, "Workflow DAG"],
      ["Workers", "/workers", "Workers"],
      ["Simulation Lab", "/simulation", "Simulation Lab"],
      ["Replay", "/replays/compare", "Choose a regression artifact"],
      ["Evaluations", "/evaluations", "RAG quality metrics"],
      ["Models & Providers", "/providers", "Models & Providers"],
      ["System", "/system", "Coordinator status"],
    ];
    const checked = [];
    for (const [name, route, marker] of routes) {
      const navigation = await page.goto(`${base}${route}`, { waitUntil: "networkidle" });
      assert.equal(navigation?.status(), 200, `${name} navigation`);
      await page.getByText(marker, { exact: name !== "Workflow detail" }).first().waitFor();
      assert.equal(await page.locator(".state-panel--error").count(), 0, `${name} load error`);
      checked.push(name);
      if (name === "Simulation Lab") {
        await page.locator("#sim-scenario").selectOption("support-policy-grounded-001");
        const runResponse = page.waitForResponse((response) => new URL(response.url()).pathname.endsWith("/studio-api/api/v1/runs"));
        await page.getByRole("button", { name: "Run scenario" }).click();
        const response = await runResponse;
        assert.equal(response.status(), 201);
        simulationResult = await response.json();
        await page.locator(".sim-run-card").waitFor({ timeout: 30000 });
        await page.getByText("PASS", { exact: true }).first().waitFor();
        assert.equal(await page.getByText("Running baseline").count(), 0);
      }
      if (name === "System") {
        await page.getByText("Process live", { exact: true }).waitFor();
        await page.getByText("Service ready", { exact: true }).waitFor();
      }
      if (name === "Workers") {
        assert.equal((await page.locator("body").innerText()).includes("ACTIVE"), true, "active workers absent");
      }
      if (name === "Distributed trace") {
        await page.getByText("Diagnostic capture:", { exact: false }).first().waitFor();
        await page.locator(".wf-debugger__attempt-picker button").first().waitFor();
        const evidence = ["graph", "timeline", "trace", "steps", "attempts"];
        for (const suffix of evidence) {
          assert.equal(apiResponses.some((item) => item.path.includes(`/workflows/${workflow}/`) && item.path.includes(suffix) && item.status === 200), true, `persisted ${suffix} response absent`);
        }
      }
    }
    assert.equal(checked.length, 10);
    assert.deepEqual(pageErrors, []);
    assert.equal(apiResponses.length > 0, true, "no live API responses observed");
    assert.deepEqual(apiResponses.filter((item) => item.status < 200 || item.status >= 300), []);
    assert.ok(simulationResult, "Simulation Lab did not invoke the Studio API");
    const simulation = simulationResult;
    assert.equal(simulation.result.status, "PASSED");
    const notices = await context.request.get(`${base}/THIRD_PARTY_NOTICES.txt`);
    assert.equal(notices.status(), 200);
    const noticeText = await notices.text();
    assert.equal(noticeText.includes("react@") || noticeText.includes("React@"), true);
    assert.equal(noticeText.includes("Permission is hereby granted"), true);
    console.log(JSON.stringify({ result: "passed", browser: "isolated Edge with chromiumSandbox true", routes: checked, api_response_count: apiResponses.length, notices_status: notices.status(), simulation: { scenario_id: "support-policy-grounded-001", run_id: simulation.result.run_id, status: simulation.result.status, assertions: simulation.result.assertions.length }, page_errors: pageErrors.length }));
  } finally {
    await browser.close();
  }
})().catch((error) => {
  console.error(error instanceof Error ? `Studio smoke failed (${error.name})` : "Studio smoke failed");
  process.exitCode = 1;
});
