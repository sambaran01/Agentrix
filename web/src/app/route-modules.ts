import type { ConsoleRouteModule } from "@/app/console-app";
import { approvalNavigation, approvalRoutes } from "@/features/approvals/routes";
import { authoringRoutes } from "@/features/authoring/routes";
import { evaluationRoutes } from "@/features/evaluations/routes";
import { overviewRoutes } from "@/features/overview/routes";
import { replayComparisonRoutes } from "@/features/replays/routes";
import { systemRoutes } from "@/features/system/routes";
import { workflowNavigation, workflowRoutes } from "@/features/workflows/routes";
import { workerRoutes } from "@/features/workers/routes";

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

/** Each visible page is backed by a live coordinator API. */
export const appRouteModules: readonly ConsoleRouteModule[] = [
  overviewRoutes,
  workflowModule,
  approvalModule,
  authoringRoutes,
  workerRoutes,
  evaluationRoutes,
  replayComparisonRoutes,
  systemRoutes,
];
