import { QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query";
import { BrowserRouter, NavLink, useRoutes } from "react-router-dom";
import type { RouteObject } from "react-router-dom";
import type { ReactNode } from "react";

import { api } from "@/lib/api";
import { formatTimestamp } from "@/lib/format";
import { buildRouteRegistry } from "@/app/route-registry";
import "@/styles/app.css";

export interface ConsoleNavigationItem {
  label: string;
  to: string;
  section: string;
}

export interface ConsoleRouteModule {
  id: string;
  routes: RouteObject[];
  navigation: ConsoleNavigationItem[];
}

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 5_000,
      refetchOnWindowFocus: true,
      retry: (failureCount, error) => {
        if (error instanceof Error && error.name === "AbortError") return false;
        if (
          error instanceof Error &&
          "status" in error &&
          typeof error.status === "number" &&
          error.status < 500
        ) {
          return false;
        }
        return failureCount < 1;
      },
    },
  },
});

interface ConsoleAppProps {
  modules: readonly ConsoleRouteModule[];
}

export function ConsoleApp({ modules }: ConsoleAppProps) {
  const routes = [...buildRouteRegistry(modules), { path: "*", element: <NotFoundPage /> }];
  const navigation = modules.flatMap((module) => module.navigation);

  return (
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <ConsoleRouter routes={routes} navigation={navigation} />
      </BrowserRouter>
    </QueryClientProvider>
  );
}

interface ConsoleRouterProps {
  routes: RouteObject[];
  navigation: ConsoleNavigationItem[];
}

function ConsoleRouter({ routes, navigation }: ConsoleRouterProps) {
  const content = useRoutes(routes);
  return <ConsoleShell navigation={navigation}>{content}</ConsoleShell>;
}

interface ConsoleShellProps {
  navigation: ConsoleNavigationItem[];
  children: ReactNode;
}

export function ConsoleShell({ navigation, children }: ConsoleShellProps) {
  const readiness = useQuery({
    queryKey: ["coordinator", "readiness"],
    queryFn: ({ signal }) => api.getReadiness(signal),
    refetchInterval: 15_000,
    refetchIntervalInBackground: false,
    retry: false,
  });
  const version = useQuery({
    queryKey: ["coordinator", "version"],
    queryFn: ({ signal }) => api.getVersion(signal),
    enabled: readiness.data?.status === "ready",
    staleTime: 60_000,
    retry: false,
  });

  const groupedNavigation = groupNavigation(navigation);
  const label = readiness.isPending
    ? "Checking coordinator"
    : readiness.isError
      ? "Coordinator unavailable"
      : readiness.data.status === "ready"
        ? "Coordinator ready"
        : "Coordinator not ready";
  const statusClass = readiness.isError
    ? "status-banner--unavailable"
    : readiness.data?.status === "ready"
      ? "status-banner--ready"
      : "status-banner--not-ready";
  const refreshTime = readiness.dataUpdatedAt
    ? formatTimestamp(new Date(readiness.dataUpdatedAt))
    : "Not yet checked";

  return (
    <div className="console-shell">
      <a className="skip-link" href="#main-content">
        Skip to content
      </a>
      <aside className="console-sidebar" aria-label="Agentrix control plane">
        <div className="brand-lockup">
          <div className="brand-mark" aria-hidden="true">
            AX
          </div>
          <div>
            <p className="brand-name">AGENTRIX</p>
            <p className="brand-caption">Reliability console</p>
          </div>
        </div>

        <nav className="console-nav" aria-label="Primary navigation">
          {groupedNavigation.map(([section, items]) => (
            <div className="nav-group" key={section}>
              <p className="nav-group-label">{section}</p>
              {items.map((item) => (
                <NavLink
                  className="nav-link"
                  end={item.to === "/"}
                  key={`${item.to}:${item.label}`}
                  to={item.to}
                >
                  <span className="nav-mark" aria-hidden="true">
                    /
                  </span>
                  <span>{item.label}</span>
                </NavLink>
              ))}
            </div>
          ))}
        </nav>

        <div className="sidebar-footer">
          <div className={`status-banner ${statusClass}`} role="status" aria-live="polite">
            <span className="status-dot" aria-hidden="true" />
            <span>{label}</span>
          </div>
          <div className="coordinator-refresh">
            <span>Last successful check</span>
            <strong>{readiness.data ? refreshTime : "Unavailable"}</strong>
          </div>
          {version.data ? (
            <p>
              {version.data.service} · v{version.data.version}
            </p>
          ) : null}
        </div>
      </aside>

      <div className="console-main">
        <header className="console-topbar">
          <p className="topbar-context">Local developer control plane</p>
          <div className="topbar-status">
            <span className={`status-banner ${statusClass}`}>
              <span className="status-dot" aria-hidden="true" />
              {label}
            </span>
            <span className="refresh-stamp">Checked {refreshTime}</span>
          </div>
        </header>
        <div className="console-content" id="main-content" tabIndex={-1}>
          {children}
        </div>
      </div>
    </div>
  );
}

function groupNavigation(
  navigation: ConsoleNavigationItem[],
): Array<[string, ConsoleNavigationItem[]]> {
  const groups = new Map<string, ConsoleNavigationItem[]>();
  for (const item of navigation) {
    const group = groups.get(item.section) ?? [];
    group.push(item);
    groups.set(item.section, group);
  }
  return [...groups.entries()];
}

function NotFoundPage() {
  return (
    <section className="not-found" aria-labelledby="not-found-title">
      <p className="page-eyebrow">Route not found</p>
      <h1 id="not-found-title">This view is not available</h1>
      <p>The console only exposes routes backed by the installed Agentrix API.</p>
    </section>
  );
}
