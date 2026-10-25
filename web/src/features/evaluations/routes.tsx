import type { ConsoleRouteModule } from "@/app/console-app";
import { EvaluationsPage } from "@/features/evaluations/evaluations-page";

export const evaluationRoutes: ConsoleRouteModule = {
  id: "evaluations",
  routes: [{ path: "/evaluations", element: <EvaluationsPage /> }],
  navigation: [{ label: "Evaluations", to: "/evaluations", section: "Reliability" }],
};
