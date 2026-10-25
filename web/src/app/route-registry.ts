import type { RouteObject } from "react-router-dom";

import type { ConsoleRouteModule } from "@/app/console-app";

export function buildRouteRegistry(modules: readonly ConsoleRouteModule[]): RouteObject[] {
  const routes: RouteObject[] = [];
  const seenPaths = new Set<string>();

  for (const module of modules) {
    for (const route of module.routes) {
      if (route.path && seenPaths.has(route.path)) {
        throw new Error(`Duplicate console route path: ${route.path}`);
      }
      if (route.path) seenPaths.add(route.path);
      routes.push(route);
    }
  }

  return routes;
}
