import { defineConfig } from "@playwright/test";
import { resolve } from "node:path";

const outputDir = resolve(process.cwd(), "../target/local-full-stack-browser-acceptance/playwright");

export default defineConfig({
  testDir: "./e2e",
  testMatch: "**/*.spec.ts",
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: 45_000,
  expect: { timeout: 10_000 },
  outputDir: `${outputDir}/test-results`,
  reporter: [["list"], ["html", { outputFolder: `${outputDir}/html-report`, open: "never" }]],
  use: {
    baseURL: process.env.AGENTRIX_STUDIO_URL ?? "http://127.0.0.1:5173",
    browserName: "chromium",
    channel: "msedge",
    headless: true,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    video: "retain-on-failure",
    actionTimeout: 10_000,
    navigationTimeout: 15_000,
  },
  projects: [
    {
      name: "local-stack",
      grepInvert: /@live-llm/,
    },
    ...(process.env.AGENTRIX_E2E_LIVE_LLM === "1"
      ? [{ name: "live-llm", grep: /@live-llm/ }]
      : []),
  ],
});
