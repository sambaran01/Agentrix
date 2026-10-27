import type { ConsoleRouteModule } from "@/app/console-app";
import { lazyRouteElement } from "@/app/lazy-route-element";

export const workerRoutes: ConsoleRouteModule = {
  id: "workers",
  routes: [
    { path: "/workers", element: lazyRouteElement(() => import("@/features/workers/workers-page").then((module) => ({ default: module.WorkersPage }))) },
    { path: "/workers/:workerId", element: lazyRouteElement(() => import("@/features/workers/workers-page").then((module) => ({ default: module.WorkerDetailPage }))) },
  ],
  navigation: [{ label: "Workers", to: "/workers", section: "Execution" }],
};
