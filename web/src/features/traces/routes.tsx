import type { ConsoleRouteModule } from "@/app/console-app";
import { lazyRouteElement } from "@/app/lazy-route-element";

export const traceModule: ConsoleRouteModule = {
  id: "traces",
  routes: [{ path: "/traces", element: lazyRouteElement(() => import("@/features/traces/traces-page").then((module) => ({ default: module.TracesPage }))) }],
  navigation: [{ label: "Traces", to: "/traces", section: "Execution" }],
};
