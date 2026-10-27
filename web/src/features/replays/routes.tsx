import type { ConsoleRouteModule } from "@/app/console-app";
import { lazyRouteElement } from "@/app/lazy-route-element";

export const replayComparisonRoutes: ConsoleRouteModule = {
  id: "replays",
  routes: [{ path: "/replays/compare", element: lazyRouteElement(() => import("./replay-comparison-page").then((module) => ({ default: module.ReplayComparisonPage }))) }],
  navigation: [{ label: "Replay comparison", to: "/replays/compare", section: "Testing" }],
};
