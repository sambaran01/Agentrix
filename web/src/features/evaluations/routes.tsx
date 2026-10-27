import type { ConsoleRouteModule } from "@/app/console-app";
import { lazyRouteElement } from "@/app/lazy-route-element";

export const evaluationRoutes: ConsoleRouteModule = {
  id: "evaluations",
  routes: [{ path: "/evaluations", element: lazyRouteElement(() => import("@/features/evaluations/evaluations-page").then((module) => ({ default: module.EvaluationsPage }))) }],
  navigation: [{ label: "Evaluations", to: "/evaluations", section: "Reliability" }],
};
