import type { ConsoleRouteModule } from "@/app/console-app";
import { ReplayComparisonPage } from "./replay-comparison-page";

export const replayComparisonRoutes: ConsoleRouteModule = {
  id: "replays",
  routes: [{ path: "/replays/compare", element: <ReplayComparisonPage /> }],
  navigation: [{ label: "Replay comparison", to: "/replays/compare", section: "Testing" }],
};
