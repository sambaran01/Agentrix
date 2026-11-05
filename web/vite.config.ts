import { fileURLToPath } from "node:url";
import { configDefaults, defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";
import type { ProxyOptions } from "vite";
import { shouldForwardOperatorAuthorization } from "./src/security/operator-proxy.ts";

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

function studioTarget(): string {
  const configured = process.env.AGENTRIX_CONSOLE_STUDIO_URL;
  const target = configured ?? "http://127.0.0.1:8765";
  let parsed: URL;

  try {
    parsed = new URL(target);
  } catch {
    throw new Error("AGENTRIX_CONSOLE_STUDIO_URL must be a valid loopback URL");
  }

  const hostname = parsed.hostname.replace(/^\[|\]$/g, "").toLowerCase();
  if (
    !["127.0.0.1", "::1", "localhost"].includes(hostname) ||
    !["http:", "https:"].includes(parsed.protocol) ||
    parsed.username !== "" ||
    parsed.password !== "" ||
    (parsed.pathname !== "" && parsed.pathname !== "/") ||
    parsed.search !== "" ||
    parsed.hash !== ""
  ) {
    throw new Error(
      "The local Studio proxy accepts only credential-free loopback URLs without a path",
    );
  }

  return parsed.origin;
}

const proxy: Record<string, ProxyOptions> = {
  // The coordinator's HttpOnly provider-session cookie is scoped to /api/v1.
  // Route RAG requests through that same path so the Studio API can validate
  // the existing session without exposing a bearer credential to JavaScript.
  "/api/v1/rag": {
    target: studioTarget(),
    changeOrigin: false,
    configure: (proxyServer) => {
      proxyServer.on("proxyReq", (proxyRequest) => {
        proxyRequest.removeHeader("authorization");
      });
    },
  },
  "/api/v1/evaluation-lab": {
    target: studioTarget(),
    changeOrigin: false,
    configure: (proxyServer) => {
      proxyServer.on("proxyReq", (proxyRequest) => {
        proxyRequest.removeHeader("authorization");
      });
    },
  },
  "/api/v1/security-lab": {
    target: studioTarget(),
    changeOrigin: false,
    configure: (proxyServer) => {
      proxyServer.on("proxyReq", (proxyRequest) => {
        proxyRequest.removeHeader("authorization");
      });
    },
  },
  "/api": {
    target: coordinatorTarget(),
    changeOrigin: false,
    rewrite: (path: string) => path.replace(/^\/api/, ""),
    configure: (proxyServer) => {
      proxyServer.on("proxyReq", (proxyRequest, request) => {
        if (!shouldForwardOperatorAuthorization(request.method ?? "GET", request.url ?? "/")) {
          proxyRequest.removeHeader("authorization");
        }
      });
    },
  },
  "/studio-api": {
    target: studioTarget(),
    changeOrigin: false,
    rewrite: (path: string) => path.replace(/^\/studio-api/, ""),
    configure: (proxyServer) => {
      proxyServer.on("proxyReq", (proxyRequest) => {
        proxyRequest.removeHeader("authorization");
      });
    },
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
    exclude: [...configDefaults.exclude, "e2e/**"],
    css: true,
    // Keep jsdom startup from saturating the local test host; the default is
    // every reported CPU, which made time-bounded UI tests flaky on Windows.
    maxWorkers: 4,
    clearMocks: true,
    restoreMocks: true,
  },
});
