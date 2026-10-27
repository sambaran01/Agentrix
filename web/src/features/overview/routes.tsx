import type { ConsoleRouteModule } from "@/app/console-app";
import { lazyRouteElement } from "@/app/lazy-route-element";

export const overviewRoutes: ConsoleRouteModule = {
  id: "overview",
  routes: [{ path: "/", element: lazyRouteElement(() => import("@/features/overview/overview-page").then((module) => ({ default: module.OverviewPage }))) }],
  navigation: [{ label: "Overview", to: "/", section: "Workspace" }],
};
