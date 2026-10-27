import type { ConsoleRouteModule } from "@/app/console-app";
import { lazyRouteElement } from "@/app/lazy-route-element";

export const providersRoutes: ConsoleRouteModule = {
  id: "providers",
  routes: [{ path: "/providers", element: lazyRouteElement(() => import("@/features/providers/providers-page").then((module) => ({ default: module.ProvidersPage }))) }],
  navigation: [{ label: "Models & Providers", to: "/providers", section: "Configuration" }],
};
