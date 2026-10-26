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
      "/workers",
      "/workers/:workerId",
      "/evaluations",
      "/replays/compare",
      "/system",
    ]);
  });

  it("registers authoring and replay navigation in their intended sections", () => {
    const navigation = appRouteModules.flatMap((module) => module.navigation);
    expect(navigation).toContainEqual({
      label: "Create workflow",
      to: "/workflows/new",
      section: "Execution",
    });
    expect(navigation).toContainEqual({
      label: "Replay comparison",
      to: "/replays/compare",
      section: "Testing",
    });
  });
});
