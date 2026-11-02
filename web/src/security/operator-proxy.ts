const UUID = "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}";

const OPERATOR_API_ROUTES = [
  { method: "POST", pattern: /^\/v1\/provider-sessions$/ },
  { method: "POST", pattern: /^\/v1\/provider-credentials(?:\/|$)/ },
  { method: "PUT", pattern: new RegExp(`^/v1/provider-credentials/${UUID}$`, "i") },
  { method: "DELETE", pattern: new RegExp(`^/v1/provider-credentials/${UUID}$`, "i") },
  { method: "POST", pattern: new RegExp(`^/v1/provider-credentials/${UUID}/verify$`, "i") },
  { method: "GET", pattern: new RegExp(`^/v1/approvals$`) },
  { method: "GET", pattern: new RegExp(`^/v1/approvals/${UUID}$`, "i") },
  { method: "GET", pattern: new RegExp(`^/v1/approvals/${UUID}/history$`, "i") },
  { method: "POST", pattern: new RegExp(`^/v1/approvals/${UUID}/(?:approve|reject)$`, "i") },
  { method: "GET", pattern: /^\/v1\/inference-attempts\/ambiguous$/ },
  { method: "GET", pattern: new RegExp(`^/v1/inference-attempts/${UUID}/recovery$`, "i") },
  { method: "POST", pattern: new RegExp(`^/v1/inference-attempts/${UUID}/recovery$`, "i") },
  // Workflow creation and effect resolution authenticate conditionally in the
  // coordinator for policy-bearing workflows; the proxy never adds credentials.
  { method: "POST", pattern: /^\/v1\/workflows$/ },
  { method: "POST", pattern: new RegExp(`^/v1/workflows/${UUID}/steps/${UUID}/resolve$`, "i") },
  { method: "GET", pattern: new RegExp(`^/v1/workflows/${UUID}/policy$`, "i") },
] as const;

export function shouldForwardOperatorAuthorization(
  method: string,
  requestPath: string,
): boolean {
  const path = requestPath.split("?", 1)[0]?.replace(/^\/api(?=\/)/, "") ?? "";
  const normalizedMethod = method.toUpperCase();
  return OPERATOR_API_ROUTES.some(
    (route) => route.method === normalizedMethod && route.pattern.test(path),
  );
}
