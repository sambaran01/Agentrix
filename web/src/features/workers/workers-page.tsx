import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, useParams } from "react-router-dom";

import { EmptyState, ErrorState, LoadingState } from "@/components/shared-states";
import { PageHeader } from "@/components/page-header";
import { StatusLabel } from "@/components/status-label";
import { api } from "@/lib/api";
import type { ConsoleWorkerSummary } from "@/lib/types";
import { formatCount, formatTimestamp } from "@/lib/format";
import "@/features/workers/workers.css";

const PAGE_SIZE = 50;

function leaseLabel(worker: ConsoleWorkerSummary): string {
  return worker.available ? "Available" : "Unavailable";
}

function attemptCountLabel(value: number): string {
  return `${formatCount(value)} active ${value === 1 ? "attempt" : "attempts"}`;
}

function WorkerRows({ items }: { items: ConsoleWorkerSummary[] }) {
  return (
    <div className="worker-table-scroll">
      <table className="worker-table">
        <caption className="visually-hidden">Registered workers and lease evidence</caption>
        <thead>
          <tr>
            <th scope="col">Worker</th>
            <th scope="col">Runtime</th>
            <th scope="col">Registration</th>
            <th scope="col">Lease</th>
            <th scope="col">Last heartbeat</th>
            <th scope="col">Active attempts</th>
          </tr>
        </thead>
        <tbody>
          {items.map((worker) => (
            <tr key={worker.worker_id}>
              <td>
                <Link className="worker-id-link" to={`/workers/${encodeURIComponent(worker.worker_id)}`}>
                  {worker.worker_id}
                </Link>
                <small>Generation {worker.registration_generation}</small>
              </td>
              <td>{worker.capabilities.runtime}<small>{worker.runtime_version}</small></td>
              <td><StatusLabel status={worker.status} /></td>
              <td>
                <span className={worker.available ? "worker-lease worker-lease--available" : "worker-lease worker-lease--unavailable"}>
                  {leaseLabel(worker)}
                </span>
                <small>Expires {formatTimestamp(worker.lease_expires_at)}</small>
              </td>
              <td>{formatTimestamp(worker.last_heartbeat_at)}</td>
              <td>{attemptCountLabel(worker.active_attempt_count)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function WorkersPage() {
  const [offset, setOffset] = useState(0);
  const query = useQuery({
    queryKey: ["workers", offset],
    queryFn: ({ signal }) => api.listWorkers({ limit: PAGE_SIZE, offset }, signal),
    refetchInterval: 15_000,
    refetchIntervalInBackground: false,
  });

  return (
    <main className="workers-page">
      <PageHeader
        eyebrow="Execution capacity"
        title="Workers"
        description="Inspect registered runtimes, capabilities, lease status, and attempt attribution. A valid lease is not proof that a process is alive."
        actions={
          <button className="button button--quiet" type="button" onClick={() => void query.refetch()} disabled={query.isFetching}>
            {query.isFetching ? "Refreshing…" : "Refresh"}
          </button>
        }
      />

      <section className="worker-note" role="note">
        <strong>Lease evidence only.</strong> Lease availability does not prove process liveness; this registry does not expose host CPU, memory, or queue depth.
      </section>

      {query.isPending ? (
        <LoadingState title="Loading worker registry">Reading one bounded page of worker registrations.</LoadingState>
      ) : query.isError ? (
        <ErrorState title="Worker registry is unavailable" onRetry={() => void query.refetch()} />
      ) : (
        <>
          {query.data.items.length === 0 ? (
            <EmptyState title={offset === 0 ? "No registered workers" : "No workers on this page"}>
              {offset === 0 ? "Workers appear here after they register with the coordinator." : "Return to the previous page to inspect earlier registrations."}
            </EmptyState>
          ) : <WorkerRows items={query.data.items} />}
          <nav className="worker-pagination" aria-label="Worker pages">
            <span>Page {Math.floor(offset / PAGE_SIZE) + 1} · {formatCount(query.data.items.length)} registrations</span>
            <div>
              <button className="button button--quiet" type="button" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}>
                Previous workers
              </button>
              <button className="button button--quiet" type="button" disabled={query.data.items.length < PAGE_SIZE} onClick={() => setOffset(offset + PAGE_SIZE)}>
                Next workers
              </button>
            </div>
          </nav>
        </>
      )}
    </main>
  );
}

export function WorkerDetailPage() {
  const { workerId = "" } = useParams();
  const query = useQuery({
    queryKey: ["worker", workerId],
    queryFn: ({ signal }) => api.getWorker(workerId, signal),
    enabled: workerId.length > 0,
    refetchInterval: 15_000,
    refetchIntervalInBackground: false,
  });

  return (
    <main className="worker-detail-page">
      <p className="page-eyebrow">Execution capacity</p>
      <p className="worker-backlink"><Link to="/workers">← Worker registry</Link></p>
      {query.isPending ? (
        <LoadingState title="Loading worker registration">Reading the coordinator’s current registration projection.</LoadingState>
      ) : query.isError ? (
        <ErrorState title="Worker registration is unavailable" onRetry={() => void query.refetch()}>
          The coordinator could not return this worker. It may have expired or the identifier may be unknown.
        </ErrorState>
      ) : (
        <>
          <PageHeader
            eyebrow="Worker registration"
            title={query.data.worker_id}
            description={`${query.data.capabilities.runtime} runtime · ${query.data.runtime_version}`}
            actions={<StatusLabel status={query.data.status} />}
          />
          <section className="worker-detail-grid" aria-label="Worker registration facts">
            <article className="panel worker-fact">
              <h2>Registration</h2>
              <dl>
                <div><dt>Generation</dt><dd>Generation {query.data.registration_generation}</dd></div>
                <div><dt>Status</dt><dd><StatusLabel status={query.data.status} /></dd></div>
                <div><dt>Registered</dt><dd>{formatTimestamp(query.data.registered_at)}</dd></div>
                <div><dt>Last heartbeat</dt><dd>{formatTimestamp(query.data.last_heartbeat_at)}</dd></div>
                <div><dt>Lease expires</dt><dd>{formatTimestamp(query.data.lease_expires_at)}</dd></div>
                <div><dt>Lease availability</dt><dd>{leaseLabel(query.data)}</dd></div>
                <div><dt>Active attempts</dt><dd>{formatCount(query.data.active_attempt_count)}</dd></div>
              </dl>
            </article>
            <article className="panel worker-fact">
              <h2>Execution capabilities</h2>
              <dl>
                <div><dt>Concurrency limit</dt><dd>{formatCount(query.data.capabilities.max_concurrency)}</dd></div>
                <div>
                  <dt>Registered handlers</dt>
                  <dd>{query.data.capabilities.handler_ids.length ? (
                    <ul className="worker-token-list">{query.data.capabilities.handler_ids.map((handler) => <li key={handler}><code>{handler}</code></li>)}</ul>
                  ) : "None reported"}</dd>
                </div>
                <div>
                  <dt>Protocol features</dt>
                  <dd>{query.data.capabilities.protocol_features.length ? (
                    <ul className="worker-token-list">{query.data.capabilities.protocol_features.map((feature) => <li key={feature}><code>{feature}</code></li>)}</ul>
                  ) : "None reported"}</dd>
                </div>
              </dl>
            </article>
          </section>
          <section className="worker-note" role="note">
            The registration and heartbeat are lease evidence, not proof that the operating-system process is alive. Host resource metrics and per-worker execution history are not available in this projection.
          </section>
        </>
      )}
    </main>
  );
}
