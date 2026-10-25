import type { ConsoleRouteModule } from "@/app/console-app";
import { SystemPage } from "@/features/system/system-page";

export const systemRoutes: ConsoleRouteModule = {
  id: "system",
  routes: [{ path: "/system", element: <SystemPage /> }],
  navigation: [{ label: "System", to: "/system", section: "System" }],
};
