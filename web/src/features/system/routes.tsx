import type { ConsoleRouteModule } from "@/app/console-app";
import { lazyRouteElement } from "@/app/lazy-route-element";

export const systemRoutes: ConsoleRouteModule = {
  id: "system",
  routes: [{ path: "/system", element: lazyRouteElement(() => import("@/features/system/system-page").then((module) => ({ default: module.SystemPage }))) }],
  navigation: [{ label: "System", to: "/system", section: "System" }],
};
