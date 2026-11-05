import { describe, expect, it } from "vitest";

import { buildRouteRegistry } from "@/app/route-registry";
import { appRouteModules } from "@/app/route-modules";
import type { ConsoleRouteModule } from "@/app/console-app";

const moduleWithPath = (path: string): ConsoleRouteModule => ({
  id: path,
  routes: [{ path, element: null }],
  navigation: [],
});

describe("console route registry", () => {
  it("combines module routes and appends a not-found route", () => {
    const routes = buildRouteRegistry([moduleWithPath("/workflows"), moduleWithPath("/workers")]);
    expect(routes.map((route) => route.path)).toEqual(["/workflows", "/workers"]);
  });

  it("rejects duplicate page paths so modules cannot silently shadow one another", () => {
    expect(() => buildRouteRegistry([moduleWithPath("/workflows"), moduleWithPath("/workflows")])).toThrow(
      "Duplicate console route path: /workflows",
    );
  });

  it("registers every implemented local control-plane page exactly once", () => {
    expect(buildRouteRegistry(appRouteModules).map((route) => route.path)).toEqual([
      "/",
      "/workflows",
      "/workflows/:workflowId",
      "/approvals",
      "/workflows/new",
      "/simulation",
      "/workers",
      "/workers/:workerId",
      "/traces",
      "/evaluations",
      "/llm-lab",
      "/llm-lab/evaluation",
      "/llm-lab/judge",
      "/llm-lab/rag",
      "/llm-lab/prompt-injection",
      "/llm-lab/security",
      "/llm-lab/failure-recovery",
      "/providers",
      "/replays/compare",
      "/system",
    ]);
  });

  it("keeps workflow creation available as a page action instead of a navigation sub-item", () => {
    const navigation = appRouteModules.flatMap((module) => module.navigation);
    expect(navigation).not.toContainEqual(expect.objectContaining({ label: "Create workflow" }));
    expect(buildRouteRegistry(appRouteModules).map((route) => route.path)).toContain("/workflows/new");
    expect(navigation).toContainEqual({
      label: "Replay comparison",
      to: "/replays/compare",
      section: "Testing",
    });
    expect(navigation).toContainEqual({
      label: "Simulation Lab",
      to: "/simulation",
      section: "Testing",
    });
    expect(navigation).toContainEqual({
      label: "LLM Engineering",
      to: "/llm-lab",
      section: "Testing",
    });
  });
});
