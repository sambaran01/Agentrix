import type { ConsoleRouteModule } from "@/app/console-app";
import { OverviewPage } from "@/features/overview/overview-page";

export const overviewRoutes: ConsoleRouteModule = {
  id: "overview",
  routes: [{ path: "/", element: <OverviewPage /> }],
  navigation: [{ label: "Overview", to: "/", section: "Workspace" }],
};
