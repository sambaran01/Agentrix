import type { ConsoleRouteModule } from "@/app/console-app";
import { lazyRouteElement } from "@/app/lazy-route-element";

export const authoringRoutes: ConsoleRouteModule = {
  id: "authoring",
  routes: [{ path: "/workflows/new", element: lazyRouteElement(() => import("./workflow-editor-page").then((module) => ({ default: module.WorkflowEditorPage }))) }],
  navigation: [],
};
