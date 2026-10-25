import { useQuery } from "@tanstack/react-query";

import { ErrorState, LoadingState, UnavailableState } from "@/components/shared-states";
import { PageHeader } from "@/components/page-header";
import { StatusLabel } from "@/components/status-label";
import { api } from "@/lib/api";
import { formatTimestamp } from "@/lib/format";
import "@/features/system/system-page.css";

export function SystemPage() {
  const live = useQuery({
    queryKey: ["system", "live"],
    queryFn: ({ signal }) => api.getLive(signal),
    refetchInterval: 15_000,
    refetchIntervalInBackground: false,
    retry: false,
  });
  const readiness = useQuery({
    queryKey: ["system", "readiness"],
    queryFn: ({ signal }) => api.getReadiness(signal),
    refetchInterval: 15_000,
    refetchIntervalInBackground: false,
    retry: false,
  });
  const version = useQuery({
    queryKey: ["system", "version"],
    queryFn: ({ signal }) => api.getVersion(signal),
    staleTime: 60_000,
    retry: false,
  });

  const isPending = live.isPending || readiness.isPending || version.isPending;
  const isError = live.isError && readiness.isError;

  return (
    <main className="system-page">
      <PageHeader
        eyebrow="System"
        title="Coordinator status"
        description="Process liveness, readiness, and runtime metadata exposed by the loopback coordinator."
      />

      {isPending ? (
        <LoadingState title="Checking coordinator status" />
      ) : isError ? (
        <ErrorState title="Coordinator health is unavailable" />
      ) : (
        <>
          <section className="system-status-grid" aria-label="Coordinator health checks">
            <article className="panel system-status-panel">
              <div className="system-status-panel__topline">
                <h2>Process liveness</h2>
                {live.data ? <StatusLabel status={live.data.status === "live" ? "ACTIVE" : "UNAVAILABLE"} /> : null}
              </div>
              <p className="system-status-panel__value">
                {live.isError ? "Unavailable" : live.data?.status === "live" ? "Process live" : "Unknown"}
              </p>
              <p className="system-status-panel__note">
                Liveness confirms the HTTP process answered; it does not imply PostgreSQL readiness.
              </p>
              {live.dataUpdatedAt > 0 ? (
                <p className="system-status-panel__timestamp">
                  Last checked {formatTimestamp(new Date(live.dataUpdatedAt))}
                </p>
              ) : null}
            </article>

            <article className="panel system-status-panel">
              <div className="system-status-panel__topline">
                <h2>Service readiness</h2>
                {readiness.data ? (
                  <StatusLabel status={readiness.data.status === "ready" ? "READY" : "UNAVAILABLE"} />
                ) : null}
              </div>
              <p className="system-status-panel__value">
                {readiness.isError
                  ? "Unavailable"
                  : readiness.data?.status === "ready"
                    ? "Service ready"
                    : "Coordinator not ready"}
              </p>
              <p className="system-status-panel__note">
                The coordinator's configured persistence and execution readiness checks passed.
              </p>
              {readiness.dataUpdatedAt > 0 ? (
                <p className="system-status-panel__timestamp">
                  Last checked {formatTimestamp(new Date(readiness.dataUpdatedAt))}
                </p>
              ) : null}
            </article>
          </section>

          <section className="panel" aria-labelledby="runtime-information-title">
            <header className="panel-header">
              <h2 className="panel-title" id="runtime-information-title">Runtime information</h2>
            </header>
            <div className="panel-body system-runtime-grid">
              {version.data ? (
                <div>
                  <span className="system-runtime-label">Service</span>
                  <strong>{version.data.service} · {version.data.version}</strong>
                </div>
              ) : (
                <UnavailableState title="Service version unavailable" />
              )}
              <UnavailableState
                title="Database version unavailable"
                reason="The coordinator version API does not publish PostgreSQL runtime details."
              />
              <UnavailableState
                title="Host resource metrics unavailable"
                reason="CPU, memory, queue depth, and process details are not exposed by these APIs."
              />
            </div>
          </section>
        </>
      )}
    </main>
  );
}
