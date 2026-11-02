import { describe, expect, it } from "vitest";

import { shouldForwardOperatorAuthorization } from "./operator-proxy";

const approvalId = "8e04c6ea-3c56-442b-88f0-a451a906af93";
const workflowId = "8e04c6ea-3c56-442b-88f0-a451a906af93";
const stepId = "cc9fa3f0-ae44-4ec4-a4b7-003c7e93fcfd";

describe("operator authorization proxy allowlist", () => {
  it("forwards only caller-supplied credentials to explicit operator routes", () => {
    expect(shouldForwardOperatorAuthorization("GET", "/api/v1/approvals")).toBe(true);
    expect(
      shouldForwardOperatorAuthorization(
        "POST",
        `/api/v1/approvals/${approvalId}/approve`,
      ),
    ).toBe(true);
    expect(
      shouldForwardOperatorAuthorization(
        "POST",
        `/v1/workflows/${workflowId}/steps/${stepId}/resolve`,
      ),
    ).toBe(true);
    expect(
      shouldForwardOperatorAuthorization("GET", "/api/v1/inference-attempts/ambiguous"),
    ).toBe(true);
    expect(
      shouldForwardOperatorAuthorization(
        "GET",
        `/api/v1/inference-attempts/${approvalId}/recovery`,
      ),
    ).toBe(true);
    expect(
      shouldForwardOperatorAuthorization(
        "POST",
        `/api/v1/inference-attempts/${approvalId}/recovery`,
      ),
    ).toBe(true);
  });

  it("strips operator credentials from ordinary and worker routes", () => {
    const blockedRoutes = [
      ["GET", "/api/v1/workflows"],
      ["POST", "/api/v1/workers/register"],
      ["POST", "/api/v1/workflows/not-a-uuid/steps/not-a-uuid/resolve"],
      ["GET", `/api/v1/approvals/${approvalId}/history/extra`],
      ["POST", `/api/v1/approvals/${approvalId}/history`],
    ] as const;
    for (const [method, path] of blockedRoutes) {
      expect(shouldForwardOperatorAuthorization(method, path)).toBe(false);
    }
  });

  it("accepts canonical UUIDs without depending on hex letter casing", () => {
    expect(
      shouldForwardOperatorAuthorization(
        "GET",
        `/api/v1/approvals/${approvalId.toUpperCase()}`,
      ),
    ).toBe(true);
  });
});
