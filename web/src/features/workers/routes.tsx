import type { ConsoleRouteModule } from "@/app/console-app";
import { WorkerDetailPage, WorkersPage } from "@/features/workers/workers-page";

export const workerRoutes: ConsoleRouteModule = {
  id: "workers",
  routes: [
    { path: "/workers", element: <WorkersPage /> },
    { path: "/workers/:workerId", element: <WorkerDetailPage /> },
  ],
  navigation: [{ label: "Workers", to: "/workers", section: "Execution" }],
};
