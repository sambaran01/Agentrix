import { QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query";
import {
  Activity,
  CalendarClock,
  ChevronDown,
  Cpu,
  Database,
  FlaskConical,
  History,
  House,
  Search,
  Server,
  Settings,
  Shield,
  ShieldCheck,
  Workflow,
  type LucideIcon,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState, type FormEvent, type ReactNode } from "react";
import { BrowserRouter, Link, useLocation, useNavigate, useRoutes } from "react-router-dom";
import type { RouteObject } from "react-router-dom";

import { api } from "@/lib/api";
import { CommandPalette } from "@/app/command-palette";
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
  const commands = modules.flatMap((module) => module.navigation);

  return (
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <ConsoleRouter routes={routes} commands={commands} />
      </BrowserRouter>
    </QueryClientProvider>
  );
}

interface ConsoleRouterProps {
  routes: RouteObject[];
  commands: ConsoleNavigationItem[];
}

function ConsoleRouter({ routes, commands }: ConsoleRouterProps) {
  const content = useRoutes(routes);
  return <ConsoleShell commands={commands}>{content}</ConsoleShell>;
}

interface ConsoleShellProps {
  children: ReactNode;
  commands?: readonly ConsoleNavigationItem[];
}

interface NavigationEntry {
  label: string;
  to: string;
  icon: LucideIcon;
  active: (path: string, search: string) => boolean;
}

const CONSOLE_NAVIGATION: NavigationEntry[] = [
  { label: "Overview", to: "/", icon: House, active: (path) => path === "/" },
  {
    label: "Workflows",
    to: "/workflows",
    icon: Workflow,
    active: (path, search) => {
      const tab = new URLSearchParams(search).get("tab");
      const workflowPage = path === "/workflows" || path === "/workflows/new" || /^\/workflows\/[^/]+$/.test(path);
      return workflowPage && tab !== "trace" && tab !== "traces";
    },
  },
  { label: "Simulation Lab", to: "/simulation", icon: FlaskConical, active: (path) => path === "/simulation" },
  { label: "LLM Engineering", to: "/llm-lab", icon: Cpu, active: (path) => path.startsWith("/llm-lab") },
  { label: "Traces", to: "/traces", icon: Activity, active: (path, search) => {
    const tab = new URLSearchParams(search).get("tab");
    return path === "/traces" || (/^\/workflows\/[^/]+$/.test(path) && (tab === "trace" || tab === "traces"));
  } },
  { label: "Replay", to: "/replays/compare", icon: History, active: (path) => path.startsWith("/replays") },
  { label: "Evaluations", to: "/evaluations", icon: ShieldCheck, active: (path) => path.startsWith("/evaluations") },
  { label: "Models & Providers", to: "/providers", icon: Cpu, active: (path) => path.startsWith("/providers") },
  { label: "Workers & Infra", to: "/workers", icon: Server, active: (path) => path.startsWith("/workers") },
  { label: "Approvals", to: "/approvals", icon: Shield, active: (path) => path.startsWith("/approvals") },
  { label: "Settings", to: "/system", icon: Settings, active: (path) => path.startsWith("/system") },
];

export function ConsoleShell({ children, commands = [] }: ConsoleShellProps) {
  const navigate = useNavigate();
  const location = useLocation();
  const [search, setSearch] = useState("");
  const [submittedSearch, setSubmittedSearch] = useState("");
  const [paletteOpen, setPaletteOpen] = useState(false);
  const searchInput = useRef<HTMLInputElement>(null);

  useEffect(() => {
    function focusSearch(event: KeyboardEvent) {
      const target = event.target;
      const editing = target instanceof HTMLElement && (target.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName));
      const shortcut = (event.metaKey || event.ctrlKey) && event.key.toLocaleLowerCase() === "k";
      if (shortcut) {
        event.preventDefault();
        setPaletteOpen(true);
      } else if (event.key === "/" && !editing && !event.metaKey && !event.ctrlKey && !event.altKey) {
        event.preventDefault();
        searchInput.current?.focus();
      }
    }
    window.addEventListener("keydown", focusSearch);
    return () => window.removeEventListener("keydown", focusSearch);
  }, []);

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
  const consoleHealth = useQuery({
    queryKey: ["console-health"],
    queryFn: ({ signal }) => api.getConsoleHealth(signal),
    refetchInterval: 30_000,
    refetchIntervalInBackground: false,
    retry: false,
  });
  const workflowSearch = useQuery({
    queryKey: ["console-shell-search", submittedSearch],
    queryFn: ({ signal }) => api.listConsoleWorkflows({ windowSeconds: 2_592_000, limit: 100 }, signal),
    enabled: submittedSearch.trim().length > 0,
    staleTime: 60_000,
    refetchOnWindowFocus: false,
    retry: false,
  });

  const searchResults = useMemo(() => {
    const query = submittedSearch.trim().toLocaleLowerCase();
    if (!query) return [];
    return [...(workflowSearch.data?.items ?? [])]
      .filter((item) => item.name.toLocaleLowerCase().includes(query) || item.id.toLocaleLowerCase().includes(query))
      .slice(0, 5);
  }, [submittedSearch, workflowSearch.data]);

  function submitSearch(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const query = search.trim();
    if (/^[0-9a-f-]{36}$/i.test(query)) {
      navigate("/workflows/" + encodeURIComponent(query));
      setSearch("");
      setSubmittedSearch("");
      return;
    }
    setSubmittedSearch(query);
  }

  const healthComponent = (key: keyof NonNullable<typeof consoleHealth.data>["components"]) => {
    const component = consoleHealth.data?.components[key];
    if (!consoleHealth.isError && component) return component;
    return {
      status: consoleHealth.isError ? "unavailable" as const : "unknown" as const,
      detail: consoleHealth.isError ? "Health unavailable" : "Checking coordinator",
    };
  };
  const statusLabel = (status: string) => status.replaceAll("_", " ").replace(/^./, letter => letter.toUpperCase());
  const workerDetail = (key: "rust_workers" | "python_workers") => {
    const component = healthComponent(key);
    return component.healthy_count === undefined || component.registered_count === undefined
      ? component.detail
      : `${component.healthy_count}/${component.registered_count} healthy`;
  };
  const workerCount = ["rust_workers", "python_workers"].reduce((total, key) => total + (healthComponent(key as "rust_workers" | "python_workers").registered_count ?? 0), 0);
  const engineSummary = !consoleHealth.isError && consoleHealth.data
    ? `${statusLabel(consoleHealth.data.status)} · ${workerCount} workers`
    : consoleHealth.isError ? "Unavailable" : "Checking";

  return (
    <div className="console-shell">
      <a className="skip-link" href="#main-content">Skip to content</a>
      <header className="console-topbar">
        <Link className="brand-lockup" to="/" aria-label="Agentrix overview">
          <svg className="brand-mark" viewBox="0 0 36 36" aria-hidden="true">
            <defs>
              <linearGradient id="agentrix-mark" x1="2" y1="34" x2="33" y2="2" gradientUnits="userSpaceOnUse">
                <stop stopColor="#19D3B6" />
                <stop offset="1" stopColor="#3ABDF4" />
              </linearGradient>
            </defs>
            <path d="M16.4 4.5a2.3 2.3 0 0 1 4 0l13 23.2a2.3 2.3 0 0 1-2 3.4h-7.8l-5.2-9.2-5.1 9.2H5.6a2.3 2.3 0 0 1-2-3.4L16.4 4.5Z" fill="url(#agentrix-mark)" />
            <path d="m18.4 14.7 3.2 5.7-3.2 5.8-3.2-5.8 3.2-5.7Z" fill="#0B1118" />
          </svg>
          <span className="brand-text">
            <strong>Agentrix</strong>
            <small>Agent Testing · Durable Execution · Observability</small>
          </span>
        </Link>

        <form className="global-search" role="search" onSubmit={submitSearch}>
          <Search size={16} aria-hidden="true" />
          <label className="sr-only" htmlFor="global-search-input">Search the latest 100 workflows</label>
          <input
            id="global-search-input"
            ref={searchInput}
            type="search"
            value={search}
            onChange={(event) => {
              setSearch(event.target.value);
              setSubmittedSearch("");
            }}
            placeholder="Search recent workflow runs..."
            autoComplete="off"
          />
          <kbd className="global-search__shortcut">/</kbd>
          {submittedSearch && searchResults.length > 0 && (
            <div className="global-search__results" role="listbox" aria-label="Matching workflow runs">
              {searchResults.map((result) => (
                <button
                  key={result.id}
                  type="button"
                  role="option"
                  aria-selected="false"
                  onClick={() => {
                    navigate("/workflows/" + encodeURIComponent(result.id));
                    setSearch("");
                    setSubmittedSearch("");
                  }}
                >
                  <Workflow size={14} aria-hidden="true" />
                  <span>{result.name}</span>
                  <small>{result.status}</small>
                </button>
              ))}
            </div>
          )}
          {submittedSearch && !workflowSearch.isPending && searchResults.length === 0 && (
            <div className="global-search__results" role="status">
              {workflowSearch.isError ? "Workflow search is unavailable." : "No match in the latest 100 workflows."}
            </div>
          )}
        </form>

        <div className="topbar-actions">
          <button
            className="command-palette-trigger"
            type="button"
            aria-haspopup="dialog"
            aria-expanded={paletteOpen}
            onClick={() => setPaletteOpen(true)}
          >
            <Search size={14} aria-hidden="true" />
            <span>Commands</span>
            <kbd>Ctrl K</kbd>
          </button>
          <div className="operator-identity" aria-label="Local Operator">
            <span className="operator-avatar">S</span>
            <span>Local Operator</span>
          </div>
        </div>
      </header>

      <aside className="console-sidebar" aria-label="Agentrix control plane">
        <nav className="console-nav" aria-label="Primary navigation">
          {CONSOLE_NAVIGATION.map(({ label, to, icon: Icon, active }) => (
            <div className="nav-entry" key={label}>
              <Link
                className={active(location.pathname, location.search) ? "nav-link nav-link--active" : "nav-link"}
                to={to}
                aria-current={active(location.pathname, location.search) ? "page" : undefined}
                title={label}
              >
                <Icon size={17} strokeWidth={1.8} aria-hidden="true" />
                <span className="nav-link__label">{label}</span>
              </Link>
            </div>
          ))}
        </nav>

        <div className="sidebar-footer">
          <details className="sidebar-services">
            <summary aria-label={`Local Engine · ${engineSummary}`}>
              <span className={"status-dot" + (!consoleHealth.isError && consoleHealth.data?.status === "healthy" ? " status-dot--healthy" : "")} aria-hidden="true" />
              <strong>Local Engine</strong><span>{engineSummary}</span><ChevronDown size={13} aria-hidden="true" />
            </summary>
            <div className="service-list" aria-label="Local services">
              <ServiceRow icon={Server} name="Coordinator" value={statusLabel(healthComponent("coordinator").status)} healthy={healthComponent("coordinator").status === "healthy"} />
              <ServiceRow icon={CalendarClock} name="PostgreSQL" value={statusLabel(healthComponent("postgres").status)} healthy={healthComponent("postgres").status === "healthy"} />
              <ServiceRow icon={Database} name="pgvector" value={statusLabel(healthComponent("pgvector").status)} healthy={healthComponent("pgvector").status === "healthy"} />
              <ServiceRow icon={Activity} name="Redis" value={healthComponent("redis").status === "degraded" && healthComponent("redis").polling_fallback_active ? "Polling fallback active" : statusLabel(healthComponent("redis").status)} healthy={healthComponent("redis").status === "healthy"} />
              <ServiceRow icon={Workflow} name="Rust workers" value={workerDetail("rust_workers")} healthy={healthComponent("rust_workers").status === "healthy"} />
              <ServiceRow icon={Workflow} name="Python workers" value={workerDetail("python_workers")} healthy={healthComponent("python_workers").status === "healthy"} />
            </div>
          </details>
          {version.data ? <p className="sidebar-version">{version.data.service} · v{version.data.version}</p> : null}
        </div>
      </aside>

      <main className="console-main" id="main-content" tabIndex={-1}>
        <div className="console-content">{children}</div>
      </main>
      {paletteOpen && (
        <CommandPalette
          commands={commands}
          onClose={() => setPaletteOpen(false)}
          onNavigate={(path) => navigate(path)}
        />
      )}
    </div>
  );
}

function ServiceRow({
  icon: Icon,
  name,
  value,
  healthy,
}: {
  icon: LucideIcon;
  name: string;
  value: string;
  healthy: boolean;
}) {
  return (
    <div className="service-row">
      <span className="service-icon"><Icon size={15} aria-hidden="true" /></span>
      <span className="service-copy"><strong>{name}</strong><small className={healthy ? "is-healthy" : ""}><i />{value}</small></span>
    </div>
  );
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

function buildRouteRegistry(modules: readonly ConsoleRouteModule[]): RouteObject[] {
  const registry: RouteObject[] = [];
  const seen = new Set<string>();
  for (const module of modules) {
    for (const route of module.routes) {
      if (!route.path) throw new Error("Console routes must have explicit paths.");
      if (seen.has(route.path)) throw new Error("Duplicate console route path: " + route.path);
      seen.add(route.path);
      registry.push(route);
    }
  }
  return registry;
}
