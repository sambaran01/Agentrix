import type { RouteObject } from "react-router-dom";
import type { ConsoleNavigationItem } from "@/app/console-app";
import { lazyRouteElement } from "@/app/lazy-route-element";

// Route manifests must be exported so the console shell can compose feature routes.
export const workflowRoutes: RouteObject[] = [
  { path: "/workflows", element: lazyRouteElement(() => import("./workflow-explorer-page").then((module) => ({ default: module.WorkflowExplorerPage }))) },
  { path: "/workflows/:workflowId", element: lazyRouteElement(() => import("./workflow-detail-page").then((module) => ({ default: module.WorkflowDetailPage }))) },
];

export const workflowNavigation: ConsoleNavigationItem[] = [
  { label: "Workflows", to: "/workflows", section: "Execution" },
];
