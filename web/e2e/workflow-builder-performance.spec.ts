import { expect, test } from "@playwright/test";
import { writeFile } from "node:fs/promises";
import { resolve } from "node:path";

interface DraftStep {
  step_id: string;
  name: string;
  ordinal: number;
  depends_on: string[];
  handler_id: string;
  inputText: string;
  retry_policy: {
    max_attempts: number;
    initial_delay_ms: number;
    max_delay_ms: number;
    backoff_multiplier_milli: number;
    jitter_percent: number;
    retryable_error_categories: string[];
  };
  position: { x: number; y: number };
}

test("@benchmark graph render at 10, 50, 100, and 256 real allowlisted nodes", async ({ page }) => {
  const responsePromise = page.waitForResponse((response) => response.url().includes("/v1/workflow-handlers") && response.request().method() === "GET");
  await page.goto("/workflows/new");
  const handlers = (await (await responsePromise).json() as { items: string[] }).items;
  expect(handlers.length).toBeGreaterThan(0);
  const environment = await page.evaluate(() => ({
    userAgent: navigator.userAgent,
    logicalCores: navigator.hardwareConcurrency,
    deviceMemoryGiB: (navigator as Navigator & { deviceMemory?: number }).deviceMemory ?? null,
    viewport: { width: innerWidth, height: innerHeight },
  }));
  const handlerId = handlers[0]!;
  const measurements: Array<{ nodes: number; renderReadyMs: number; serializedBytes: number; heapBytes: number | null }> = [];

  for (const count of [10, 50, 100, 256]) {
    const steps: DraftStep[] = Array.from({ length: count }, (_, index) => ({
      step_id: `bench-${count}-${index}`,
      name: `Node ${index + 1}`,
      ordinal: index,
      depends_on: index ? [`bench-${count}-${index - 1}`] : [],
      handler_id: handlerId,
      inputText: "{}",
      retry_policy: { max_attempts: 1, initial_delay_ms: 1000, max_delay_ms: 60_000, backoff_multiplier_milli: 2000, jitter_percent: 0, retryable_error_categories: [] },
      position: { x: (index % 8) * 280, y: Math.floor(index / 8) * 160 },
    }));
    await page.evaluate((draftSteps) => {
      localStorage.setItem("agentrix.workflow-editor.draft.v1", JSON.stringify({ name: `render-benchmark-${draftSteps.length}`, inputText: "{}", steps: draftSteps }));
      sessionStorage.setItem("agentrix.workflow-benchmark-start", String(Date.now()));
    }, steps);
    await page.reload();
    await expect(page.locator(".react-flow__node")).toHaveCount(count, { timeout: 20_000 });
    const result = await page.evaluate(() => {
      const draft = localStorage.getItem("agentrix.workflow-editor.draft.v1") ?? "";
      return {
        renderReadyMs: Date.now() - Number(sessionStorage.getItem("agentrix.workflow-benchmark-start")),
        serializedBytes: new TextEncoder().encode(draft).length,
        heapBytes: "memory" in performance ? (performance as Performance & { memory?: { usedJSHeapSize: number } }).memory?.usedJSHeapSize ?? null : null,
      };
    });
    measurements.push({ nodes: count, ...result });
  }

  console.log("workflow graph render benchmark", JSON.stringify(measurements));
  const artifactPath = resolve(process.cwd(), "../target/local-full-stack-browser-acceptance/workflow-builder-render-benchmark.json");
  await writeFile(artifactPath, JSON.stringify({ environment, measurements }, null, 2), "utf8");
  console.log("workflow graph benchmark artifact", artifactPath);
  expect(measurements.map((measurement) => measurement.nodes)).toEqual([10, 50, 100, 256]);
});
