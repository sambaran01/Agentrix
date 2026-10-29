// Measure browser-visible Studio load and API polling against caller-owned
// loopback services. This script never starts services or invokes providers.
const assert = require("node:assert/strict");

const playwrightPath = process.env.AGENTRIX_PLAYWRIGHT_CORE;
const browserPath = process.env.AGENTRIX_M10_BROWSER_PATH;
const frontend = process.env.AGENTRIX_M10_STUDIO_BASE_URL;
const workflowId = process.env.AGENTRIX_M10B_WORKFLOW_ID;
const durationSeconds = Number(process.env.AGENTRIX_M10B_DURATION_SECONDS ?? "15");
const routePath = process.env.AGENTRIX_M10B_STUDIO_PATH ?? (workflowId ? `/workflows/${encodeURIComponent(workflowId)}?tab=graph` : "");

if (!playwrightPath || !browserPath || !frontend || !routePath) {
  throw new Error("Set AGENTRIX_PLAYWRIGHT_CORE, AGENTRIX_M10_BROWSER_PATH, AGENTRIX_M10_STUDIO_BASE_URL, and AGENTRIX_M10B_WORKFLOW_ID or AGENTRIX_M10B_STUDIO_PATH");
}
assert.ok(Number.isFinite(durationSeconds) && durationSeconds >= 5 && durationSeconds <= 60,
  "measurement duration must be between 5 and 60 seconds");

function loopbackUrl(value, label) {
  const url = new URL(value);
  const host = url.hostname.replace(/^\[|\]$/g, "").toLowerCase();
  assert.ok(["127.0.0.1", "::1", "localhost"].includes(host), `${label} must be loopback`);
  assert.ok(["http:", "https:"].includes(url.protocol), `${label} must use HTTP(S)`);
  assert.equal(url.username, "", `${label} must not contain credentials`);
  assert.equal(url.password, "", `${label} must not contain credentials`);
  return url;
}

const frontendUrl = loopbackUrl(frontend, "frontend URL");
const targetUrl = new URL(routePath, frontendUrl);
assert.equal(targetUrl.origin, frontendUrl.origin, "measurement route must stay on the frontend origin");
const { chromium } = require(playwrightPath);

function percentile(sorted, fraction) {
  if (!sorted.length) return null;
  return sorted[Math.min(sorted.length - 1, Math.ceil(sorted.length * fraction) - 1)];
}

async function main() {
  const browser = await chromium.launch({ executablePath: browserPath, headless: true, chromiumSandbox: true });
  const context = await browser.newContext({ storageState: { cookies: [], origins: [] } });
  const page = await context.newPage();
  const requests = new Map();
  const apiSamples = [];
  const responseReads = [];
  const apiStatusCounts = {};
  let pageErrors = 0;
  let blockedExternalRequests = 0;
  page.on("pageerror", () => { pageErrors += 1; });
  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.origin === frontendUrl.origin || ["127.0.0.1", "::1", "localhost"].includes(url.hostname.replace(/^\[|\]$/g, "").toLowerCase())) {
      await route.continue();
    } else {
      blockedExternalRequests += 1;
      await route.abort();
    }
  });
  page.on("request", (request) => requests.set(request, performance.now()));
  page.on("response", (response) => {
    const request = response.request();
    const url = new URL(response.url());
    if (!url.pathname.includes("/v1/")) return;
    const started = requests.get(request);
    const completed = performance.now();
    const sample = { path: url.pathname, method: request.method(), status: response.status(), ms: started === undefined ? null : completed - started, completed, bytes: null };
    if (started !== undefined) apiSamples.push(sample);
    responseReads.push(response.body().then((body) => { sample.bytes = body.byteLength; }).catch(() => {}));
  });

  try {
    const started = performance.now();
    const response = await page.goto(targetUrl.toString(), { waitUntil: "domcontentloaded", timeout: 30_000 });
    assert.equal(response?.status(), 200, "Studio route should return HTTP 200");
    const navigationMs = performance.now() - started;
    await page.getByRole("heading", { name: /execution graph|workflow/i }).first().waitFor({ timeout: 30_000 });
    await page.waitForFunction(() => document.querySelectorAll('table[aria-label="Persisted workflow dependencies"] tbody tr').length === 256, undefined, { timeout: 30_000 });
    const graphRows = await page.getByRole("table", { name: "Persisted workflow dependencies" }).locator("tbody tr").count();
    const renderMs = performance.now() - started;

    if (workflowId) {
      await page.waitForFunction((id) => {
        const body = document.body.innerText;
        return body.includes(id) || body.includes("Workflow not found");
      }, workflowId, { timeout: 30_000 });
      assert.equal((await page.locator("body").innerText()).includes("Workflow not found"), false,
        "requested workflow must exist");
    }

    const measurementStart = performance.now();
    await page.waitForTimeout(durationSeconds * 1_000);
    const measurementEnd = performance.now();
    const interactionStarted = performance.now();
    const traceResponse = page.waitForResponse((response) => response.url().includes(`/v1/workflows/${workflowId}/trace`) && response.status() === 200);
    await page.getByRole("button", { name: "Distributed trace", exact: true }).click();
    await traceResponse;
    const traceResponseMs = performance.now() - interactionStarted;
    assert.equal(await page.getByRole("button", { name: "Distributed trace", exact: true }).getAttribute("aria-pressed"), "true");
    await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    const traceFrameMs = performance.now() - interactionStarted;
    await Promise.all(responseReads);
    const during = apiSamples.filter((sample) => sample.completed >= measurementStart && sample.completed <= measurementEnd);
    assert.ok(during.length > 0, "route should make measurable coordinator API requests");
    for (const sample of during) apiStatusCounts[sample.status] = (apiStatusCounts[sample.status] ?? 0) + 1;
    assert.deepEqual(Object.entries(apiStatusCounts).filter(([status]) => Number(status) >= 400), [],
      "coordinator API returned an error status");
    assert.equal(pageErrors, 0, "Studio route raised a browser page error");

    const groups = new Map();
    for (const sample of during) {
      const key = `${sample.method} ${sample.path}`;
      const group = groups.get(key) ?? [];
      group.push(sample.ms);
      groups.set(key, group);
    }
    const latencyMs = during.map((sample) => sample.ms).sort((a, b) => a - b);
    const perPath = Object.fromEntries([...groups].sort(([a], [b]) => a.localeCompare(b)).map(([key, values]) => {
      const sorted = values.sort((a, b) => a - b);
      return [key, { count: sorted.length, p50_ms: percentile(sorted, 0.50), p95_ms: percentile(sorted, 0.95), max_ms: sorted.at(-1) }];
    }));
    const intervalSeconds = (measurementEnd - measurementStart) / 1_000;
    console.log(JSON.stringify({
      result: "passed",
      scope: "one isolated Edge page; loopback-only; read-only browser navigation",
      route: `${targetUrl.pathname}${targetUrl.search}`,
      workflow_id: workflowId ?? null,
      duration_seconds: Number(intervalSeconds.toFixed(2)),
      navigation_domcontentloaded_ms: Number(navigationMs.toFixed(1)),
      rendered_graph_nodes: graphRows,
      route_render_ms: Number(renderMs.toFixed(1)),
      interaction: { boundary: "Playwright click to successful trace API response and following animation frames; not INP", trace_response_ms: Number(traceResponseMs.toFixed(1)), trace_next_frame_ms: Number(traceFrameMs.toFixed(1)) },
      coordinator_api_requests: during.length,
      coordinator_api_requests_per_second: Number((during.length / intervalSeconds).toFixed(2)),
      coordinator_api_response_bytes: during.reduce((total, sample) => total + (sample.bytes ?? 0), 0),
      api_latency_ms: { count: latencyMs.length, p50: percentile(latencyMs, 0.50), p95: percentile(latencyMs, 0.95), p99: percentile(latencyMs, 0.99), max: latencyMs.at(-1) },
      api_status_counts: apiStatusCounts,
      requests_by_path: perPath,
      blocked_external_requests: blockedExternalRequests,
      page_errors: pageErrors,
    }));
  } finally {
    await context.close();
    await browser.close();
  }
}

main().catch((error) => {
  console.error(error instanceof Error ? `Studio performance probe failed (${error.name}; ${String(error.message).split("\n")[0].slice(0, 180)})` : "Studio performance probe failed");
  process.exitCode = 1;
});
