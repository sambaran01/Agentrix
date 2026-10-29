// Bounded local Studio API and browser security probes for M10 Campaign A.
// Requires already-running local services; this script never starts services or
// invokes a provider. Its synthetic XSS/stale-response payloads exist only in
// Playwright's intercepted browser responses.
const assert = require("node:assert/strict");

const playwrightPath = process.env.AGENTRIX_PLAYWRIGHT_CORE;
const browserPath = process.env.AGENTRIX_M10_BROWSER_PATH;
const frontend = process.env.AGENTRIX_M10_STUDIO_BASE_URL;
const studioApi = process.env.AGENTRIX_M10_STUDIO_API_URL;
if (!playwrightPath || !browserPath || !frontend || !studioApi) {
  throw new Error("Set Playwright, Edge, frontend URL, and direct Studio API URL environment variables");
}

function localHttpUrl(value, label) {
  const url = new URL(value);
  const host = url.hostname.replace(/^\[|\]$/g, "").toLowerCase();
  assert.ok(["127.0.0.1", "::1", "localhost"].includes(host), `${label} must be loopback`);
  assert.ok(["http:", "https:"].includes(url.protocol), `${label} must use HTTP(S)`);
  assert.equal(url.username, "", `${label} must not contain credentials`);
  assert.equal(url.password, "", `${label} must not contain credentials`);
  return url;
}

const frontendUrl = localHttpUrl(frontend, "frontend URL");
const studioUrl = localHttpUrl(studioApi, "Studio API URL");
const { chromium } = require(playwrightPath);
const injection = '<img src="x" onerror="window.__agentrixXss=1">';

function jsonResponse(body, status = 200) {
  return { status, contentType: "application/json", body: JSON.stringify(body) };
}

let phase = "startup";
async function main() {
  const browser = await chromium.launch({
    executablePath: browserPath,
    headless: true,
    chromiumSandbox: true,
  });
  const results = [];
  const pageErrors = [];
  const consoleErrors = [];
  let injectingOutage = false;
  let expected503ConsoleErrors = 0;
  let outageResponses = 0;
  try {
    const context = await browser.newContext({ storageState: { cookies: [], origins: [] } });
    const page = await context.newPage();
    page.on("pageerror", (error) => pageErrors.push(error.name));
    page.on("console", (message) => {
      if (message.type() === "error") {
        if (injectingOutage && /^Failed to load resource:.*503/.test(message.text())) expected503ConsoleErrors += 1;
        else consoleErrors.push(message.text().replace(/agx_op_v1_[0-9a-f]{64}/g, "[REDACTED]").slice(0, 180));
      }
    });

    const health = await context.request.get(new URL("/api/v1/health", studioUrl).toString());
    assert.equal(health.status(), 200, "direct Studio health endpoint");
    const healthHeaders = health.headers();
    assert.equal(healthHeaders["x-content-type-options"], "nosniff");
    assert.equal(healthHeaders["x-frame-options"], "DENY");
    assert.match(healthHeaders["content-security-policy"] ?? "", /default-src 'none'/);
    assert.equal(healthHeaders["cache-control"], "no-store");
    assert.equal(healthHeaders["access-control-allow-origin"], undefined);
    phase = "checkpoint " + results.length;
    results.push("direct health headers and no-CORS policy");

    const deniedOrigin = await context.request.post(new URL("/api/v1/scenarios/validate", studioUrl).toString(), {
      headers: { "Content-Type": "application/json", Origin: "https://attacker.example" },
      data: { scenario_id: "../../README.md" },
    });
    assert.equal(deniedOrigin.status(), 403, "cross-origin mutation is rejected");
    assert.equal((await deniedOrigin.json()).error.code, "ORIGIN_NOT_ALLOWED");
    const noOrigin = await context.request.post(new URL("/api/v1/scenarios/validate", studioUrl).toString(), {
      headers: { "Content-Type": "application/json" },
      data: { scenario_id: "synthetic-missing-scenario" },
    });
    assert.equal(noOrigin.status(), 403, "missing Origin mutation is rejected");
    const duplicateOrigin = await context.request.post(new URL("/api/v1/scenarios/validate", studioUrl).toString(), {
      headers: { "Content-Type": "application/json", Origin: `${frontendUrl.origin}, https://attacker.example` },
      data: { scenario_id: "synthetic-missing-scenario" },
    });
    assert.equal(duplicateOrigin.status(), 403, "combined duplicate Origin value is rejected");
    phase = "checkpoint " + results.length;
    results.push("cross-site, missing, and duplicate Origin mutation denial");

    const providersResponse = await context.request.get(new URL("/api/v1/providers", studioUrl).toString());
    assert.equal(providersResponse.status(), 200);
    const providers = await providersResponse.json();
    const providersText = JSON.stringify(providers).toLowerCase();
    assert.equal(/(?:api[_-]?key|access[_-]?token|authorization)\s*[:=]\s*["'][^"']+/i.test(providersText), false,
      "provider metadata contains no serialized credentials");
    let liveCallsGate = "not applicable: no configured provider has a model and live calls disabled";
    const deniedProvider = providers.items.find((provider) =>
      provider.live_calls_enabled === false && Array.isArray(provider.model_ids) && provider.model_ids.length > 0,
    );
    if (deniedProvider) {
      const deniedTest = await context.request.post(
        new URL(`/api/v1/providers/${encodeURIComponent(deniedProvider.provider_id)}/test`, studioUrl).toString(),
        {
          headers: { "Content-Type": "application/json", Origin: frontendUrl.origin },
          data: { model_id: deniedProvider.model_ids[0] },
        },
      );
      assert.equal(deniedTest.status(), 409, "server rejects a direct live test when opt-in is disabled");
      assert.equal((await deniedTest.json()).error.code, "LIVE_CALLS_DISABLED");
      liveCallsGate = "direct provider invocation denied by server live-call gate";
    }
    phase = "checkpoint " + results.length;
    results.push(`provider metadata and ${liveCallsGate}`);

    const frontendHealth = await page.goto(new URL("/", frontendUrl).toString(), { waitUntil: "domcontentloaded" });
    assert.equal(frontendHealth?.status(), 200, "frontend shell loads");
    assert.equal(await page.locator('link[rel="icon"]').getAttribute("href"), "data:,", "explicit icon avoids a missing default resource request");
    await page.goto(new URL("/simulation", frontendUrl).toString(), { waitUntil: "domcontentloaded" });
    await page.getByRole("heading", { name: "Simulation Lab" }).waitFor();
    await page.getByLabel("Scenario", { exact: true }).waitFor();
    phase = "checkpoint " + results.length;
    results.push("real Simulation Lab route and Studio API connection");

    // Deliver untrusted scenario data and out-of-order detail responses through
    // the real React application without modifying server fixtures.
    const scenarios = [
      { scenario_id: "m10-first", agent_id: "first-agent", schema_version: 1, fault_count: 0, assertion_count: 0 },
      { scenario_id: "m10-second", agent_id: injection, schema_version: 1, fault_count: 0, assertion_count: 0 },
    ];
    await page.route("**/studio-api/api/v1/scenarios**", async (route) => {
      const url = new URL(route.request().url());
      if (url.pathname.endsWith("/scenarios/m10-first")) {
        await new Promise((resolve) => setTimeout(resolve, 350));
        await route.fulfill(jsonResponse({ item: scenarios[0], faults: [], assertion_types: [], limits: {
          max_tool_calls: 1, max_model_calls: null, max_retrieval_calls: null, timeout_seconds: 5,
        } }));
      } else if (url.pathname.endsWith("/scenarios/m10-second")) {
        await route.fulfill(jsonResponse({ item: scenarios[1], faults: [], assertion_types: [], limits: {
          max_tool_calls: 1, max_model_calls: null, max_retrieval_calls: null, timeout_seconds: 5,
        } }));
      } else {
        await route.fulfill(jsonResponse({ items: scenarios, limit: 100, offset: 0, total: 2 }));
      }
    });
    await page.reload({ waitUntil: "domcontentloaded" });
    const scenarioSelect = page.getByLabel("Scenario", { exact: true });
    await scenarioSelect.selectOption("m10-first");
    await scenarioSelect.selectOption("m10-second");
    await page.getByText(injection, { exact: true }).waitFor();
    await page.waitForTimeout(450);
    assert.equal(await page.locator("img[src='x']").count(), 0, "injected HTML remains text");
    assert.equal(await page.evaluate(() => window.__agentrixXss ?? null), null, "injected script did not execute");
    assert.equal(await page.getByText("first-agent", { exact: true }).count(), 0, "late stale scenario response did not replace current selection");
    phase = "checkpoint " + results.length;
    results.push("real-browser HTML injection and stale response checks");

    // A simulated poll/API outage must settle into an error state without an
    // uncaught browser exception or unbounded response disclosure.
    await page.unrouteAll({ behavior: "wait" });
    injectingOutage = true;
    await page.route("**/studio-api/api/v1/scenarios?**", (route) => {
      outageResponses += 1;
      return route.fulfill(jsonResponse(
        { error: { code: "INTERNAL_ERROR", message: "synthetic secret: M10_SYNTHETIC_SECRET" } }, 503,
      ));
    });
    await page.goto(new URL("/simulation", frontendUrl).toString(), { waitUntil: "domcontentloaded" });
    await page.getByRole("alert").waitFor();
    assert.equal((await page.locator("body").innerText()).includes("M10_SYNTHETIC_SECRET"), false);
    assert.ok(outageResponses > 0, "synthetic secret error was delivered before testing storage");
    const storage = await page.evaluate(() => ({ local: Object.values(localStorage), session: Object.values(sessionStorage) }));
    assert.equal(JSON.stringify(storage).includes("M10_SYNTHETIC_SECRET"), false, "delivered error canary is not persisted");
    phase = "checkpoint " + results.length;
    results.push("simulated Studio polling/API failure is retryable, redacted, and not persisted");

    assert.deepEqual(pageErrors, [], "no uncaught browser exceptions");
    assert.deepEqual(consoleErrors, [], "no unexpected browser console errors: " + JSON.stringify(consoleErrors));
    console.log(JSON.stringify({ result: "passed", browser: "isolated Edge with chromiumSandbox true", results, page_errors: pageErrors.length, console_errors: consoleErrors.length, expected_503_console_errors: expected503ConsoleErrors, delivered_error_canaries: outageResponses }));
  } finally {
    await browser.close();
  }
}

main().catch((error) => {
  console.error(error instanceof Error ? `M10 Studio security probe failed (${error.name}; ${phase}; ${String(error.message).split("\n")[0].slice(0, 180)})` : "M10 Studio security probe failed");
  process.exitCode = 1;
});
