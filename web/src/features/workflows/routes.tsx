import type { RouteObject } from "react-router-dom";
import type { ConsoleNavigationItem } from "@/app/console-app";
import { WorkflowDetailPage } from "./workflow-detail-page";
import { WorkflowExplorerPage } from "./workflow-explorer-page";

// Route manifests must be exported so the console shell can compose feature routes.
// eslint-disable-next-line react-refresh/only-export-components
export const workflowRoutes: RouteObject[] = [
  { path: "/workflows", element: <WorkflowExplorerPage /> },
  { path: "/workflows/:workflowId", element: <WorkflowDetailPage /> },
];

// eslint-disable-next-line react-refresh/only-export-components
export const workflowNavigation: ConsoleNavigationItem[] = [
  { label: "Workflows", to: "/workflows", section: "Execution" },
];

export { WorkflowDetailPage, WorkflowExplorerPage };
