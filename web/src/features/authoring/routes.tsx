import type { ConsoleRouteModule } from "@/app/console-app";
import { WorkflowEditorPage } from "./workflow-editor-page";

export const authoringRoutes: ConsoleRouteModule = {
  id: "authoring",
  routes: [{ path: "/workflows/new", element: <WorkflowEditorPage /> }],
  navigation: [{ label: "Create workflow", to: "/workflows/new", section: "Execution" }],
};
