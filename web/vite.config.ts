import { fileURLToPath } from "node:url";
import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";

function coordinatorTarget(): string {
  const configured = process.env.AGENTRIX_CONSOLE_COORDINATOR_URL;
  const target = configured ?? "http://127.0.0.1:8080";
  let parsed: URL;

  try {
    parsed = new URL(target);
  } catch {
    throw new Error("AGENTRIX_CONSOLE_COORDINATOR_URL must be a valid loopback URL");
  }

  const hostname = parsed.hostname.replace(/^\[|\]$/g, "").toLowerCase();
  if (
    !["127.0.0.1", "::1", "localhost"].includes(hostname) ||
    !["http:", "https:"].includes(parsed.protocol) ||
    parsed.username !== "" ||
    parsed.password !== ""
  ) {
    throw new Error(
      "The local control-plane proxy accepts only credential-free loopback coordinator URLs",
    );
  }

  return parsed.origin;
}

const proxy = {
  "/api": {
    target: coordinatorTarget(),
    changeOrigin: false,
    rewrite: (path: string) => path.replace(/^\/api/, ""),
  },
};

export default defineConfig({
  plugins: [react()],
  resolve: { alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) } },
  server: {
    host: "127.0.0.1",
    strictPort: true,
    proxy,
  },
  preview: {
    host: "127.0.0.1",
    strictPort: true,
    proxy,
  },
  test: {
    environment: "jsdom",
    setupFiles: ["./src/test/setup.ts"],
    css: true,
    clearMocks: true,
    restoreMocks: true,
  },
});
