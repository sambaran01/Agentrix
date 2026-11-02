import type { ConsoleRouteModule } from "@/app/console-app";
import { approvalNavigation, approvalRoutes } from "@/features/approvals/routes";
import { authoringRoutes } from "@/features/authoring/routes";
import { evaluationRoutes } from "@/features/evaluations/routes";
import { overviewRoutes } from "@/features/overview/routes";
import { providersRoutes } from "@/features/providers/routes";
import { replayComparisonRoutes } from "@/features/replays/routes";
import { lazyRouteElement } from "@/app/lazy-route-element";
import { systemRoutes } from "@/features/system/routes";
import { traceModule } from "@/features/traces/routes";
import { workflowNavigation, workflowRoutes } from "@/features/workflows/routes";
import { workerRoutes } from "@/features/workers/routes";
import { llmLabRoutes } from "@/features/llm-lab/routes";

const workflowModule: ConsoleRouteModule = {
  id: "workflows",
  routes: workflowRoutes,
  navigation: workflowNavigation,
};

const approvalModule: ConsoleRouteModule = {
  id: "approvals",
  routes: approvalRoutes,
  navigation: approvalNavigation,
};

const simulationModule: ConsoleRouteModule = {
  id: "simulation",
  routes: [{ path: "/simulation", element: lazyRouteElement(() => import("@/features/simulation/simulation-page").then((module) => ({ default: module.SimulationPage }))) }],
  navigation: [{ label: "Simulation Lab", to: "/simulation", section: "Testing" }],
};

/** Each visible page is backed by a live coordinator API. */
export const appRouteModules: readonly ConsoleRouteModule[] = [
  overviewRoutes,
  workflowModule,
  approvalModule,
  authoringRoutes,
  simulationModule,
  workerRoutes,
  traceModule,
  evaluationRoutes,
  llmLabRoutes,
  providersRoutes,
  replayComparisonRoutes,
  systemRoutes,
];
