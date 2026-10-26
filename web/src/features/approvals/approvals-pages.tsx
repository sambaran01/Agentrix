import { useEffect, useState, type FormEvent } from "react";
import { Link, Outlet, useNavigate, useOutletContext, useParams } from "react-router-dom";
import { EmptyState, ErrorState, LoadingState } from "@/components/shared-states";
import { PageHeader } from "@/components/page-header";
import { StatusLabel } from "@/components/status-label";
import { formatTimestamp } from "@/lib/format";
import { operatorApi, OperatorApiError } from "@/lib/operator-api";
import type { ApprovalDetail, ApprovalEvent, ApprovalRecord } from "@/lib/types";
import "./approvals.css";

const TOKEN_PATTERN = /^agx_op_v1_[0-9a-f]{64}$/;
const PAGE_SIZE = 50;
const HISTORY_FILTERS = ["ALL", "PENDING", "APPROVED", "REJECTED", "EXPIRED", "SUPERSEDED"] as const;

interface ApprovalContext {
  token: string | null;
  lock: () => void;
  unauthorized: () => void;
}

export function ApprovalsLayout() {
  const [token, setToken] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  const [credentialError, setCredentialError] = useState("");
  const [notice, setNotice] = useState("");

  function lock() {
    setToken(null);
    setDraft("");
  }

  function unauthorized() {
    lock();
    setCredentialError("");
    setNotice("The approval credential was rejected or has been rotated. Enter the active credential to continue.");
  }

  function unlock(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!TOKEN_PATTERN.test(draft)) {
      setCredentialError("Enter the versioned local operator credential exactly as provisioned.");
      return;
    }
    setCredentialError("");
    setNotice("");
    setToken(draft);
    setDraft("");
  }

  const context: ApprovalContext = { token, lock, unauthorized };

  return (
    <main className="approval-page">
      <PageHeader
        eyebrow="Local operator"
        title="Approvals"
        description="Review policy-gated operations backed by PostgreSQL. Approval authorizes an attempt; it does not guarantee execution or an external effect."
      />
      <section className="approval-lock-panel" aria-label="Local approval authority">
        {token ? (
          <div className="approval-unlocked">
            <div>
              <strong>Approval authority unlocked for this tab</strong>
              <p className="approval-lock-copy">The credential is held in memory and cleared when you lock or leave this view.</p>
            </div>
            <button className="button button--quiet" onClick={lock} type="button">Lock approval authority</button>
          </div>
        ) : (
          <form className="approval-credential-form" noValidate onSubmit={unlock}>
            <label htmlFor="operator-credential">
              Local operator credential
              <input
                autoComplete="off"
                id="operator-credential"
                maxLength={128}
                onChange={(event) => setDraft(event.target.value)}
                spellCheck={false}
                type="password"
                value={draft}
              />
            </label>
            <button className="button button--primary" type="submit">Unlock approvals</button>
            {credentialError ? <p className="approval-lock-error" role="alert">{credentialError}</p> : null}
          </form>
        )}
      </section>
      {notice ? <p className="approval-lock-error" role="status">{notice}</p> : null}
      <Outlet context={context} key={token ?? "locked"} />
    </main>
  );
}

export function ApprovalQueuePage() {
  const { token, unauthorized } = useApprovalContext();
  const [page, setPage] = useState({ items: [] as ApprovalRecord[], limit: PAGE_SIZE, offset: 0 });
  const [loadedKey, setLoadedKey] = useState<string | null>(null);
  const [errorState, setErrorState] = useState<{ key: string; error: Error } | null>(null);
  const [refresh, setRefresh] = useState(0);
  const [offset, setOffset] = useState(0);

  useEffect(() => {
    if (!token) return;
    const controller = new AbortController();
    const requestKey = `${offset}:${refresh}`;
    void operatorApi.listPending(token, PAGE_SIZE, offset, controller.signal)
      .then((result) => {
        if (controller.signal.aborted) return;
        setPage(result);
        setLoadedKey(requestKey);
      })
      .catch((caught: unknown) => {
        if (controller.signal.aborted) return;
        const failure = caught instanceof Error ? caught : new Error("Approval data is unavailable.");
        setErrorState({ key: requestKey, error: failure });
        if (failure instanceof OperatorApiError && failure.status === 401) unauthorized();
      });
    return () => controller.abort();
  }, [token, offset, refresh, unauthorized]);

  const requestKey = `${offset}:${refresh}`;
  const loaded = loadedKey === requestKey;
  const error = errorState?.key === requestKey ? errorState.error : null;
  const loading = !loaded && !error;

  if (!token) {
    return <EmptyState title="Unlock to inspect approvals">Enter the locally provisioned operator credential. Loopback access by itself does not authorize a decision.</EmptyState>;
  }
  if (loading && !loaded) return <LoadingState title="Loading approval requests">Reading the coordinator’s persisted pending queue.</LoadingState>;
  if (error && !loaded) {
    return (
      <ErrorState title={errorTitle(error)} onRetry={() => setRefresh((value) => value + 1)}>
        {errorCopy(error)}
      </ErrorState>
    );
  }

  return (
    <section className="approval-queue" aria-labelledby="approval-queue-title">
      <div className="section-heading">
        <div>
          <p className="page-eyebrow">Persisted queue</p>
          <h2 id="approval-queue-title">Pending requests</h2>
        </div>
        <button className="button button--quiet" onClick={() => setRefresh((value) => value + 1)} type="button">
          Refresh persisted state
        </button>
      </div>
      <p className="approval-lock-copy"><Link to="/approvals/history">Inspect all approval requests and decisions →</Link></p>
      {error ? <p className="approval-lock-error" role="alert">{errorCopy(error)}</p> : null}
      {loading ? <p className="approval-lock-copy" role="status">Refreshing from the coordinator…</p> : null}
      {page.items.length === 0 ? (
        <EmptyState title={offset === 0 ? "No pending approval requests" : "No requests on this page"}>
          Approval state comes from PostgreSQL. Reconnecting or refreshing reads the persisted queue; the browser does not create approvals locally.
        </EmptyState>
      ) : (
        <div className="approval-table-wrap">
          <table className="approval-table">
            <thead>
              <tr><th scope="col">Operation</th><th scope="col">Workflow / step</th><th scope="col">Policy</th><th scope="col">Requested</th><th scope="col">Expires</th><th scope="col">Status</th></tr>
            </thead>
            <tbody>
              {page.items.map((approval) => (
                <tr key={approval.id}>
                  <td className="approval-identity">
                    <Link to={`/approvals/${encodeURIComponent(approval.id)}`}>{approval.step_name}</Link>
                    <code>{approval.handler_id ?? "No handler identity"}</code>
                  </td>
                  <td className="approval-identity">
                    <span>{approval.workflow_name}</span>
                    <code>{approval.workflow_run_id}</code>
                  </td>
                  <td>{approval.policy_id} · v{approval.policy_version}</td>
                  <td>{formatTimestamp(approval.created_at)}</td>
                  <td>{formatTimestamp(approval.expires_at)}</td>
                  <td><StatusLabel status={approval.status} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <nav className="approval-pagination" aria-label="Approval request pages">
        <span>Page {Math.floor(offset / PAGE_SIZE) + 1} · {page.items.length} requests</span>
        <div>
          <button className="button button--quiet" disabled={offset === 0 || loading} onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))} type="button">Previous</button>
          <button className="button button--quiet" disabled={page.items.length < PAGE_SIZE || loading} onClick={() => setOffset(offset + PAGE_SIZE)} type="button">Next</button>
        </div>
      </nav>
    </section>
  );
}

export function ApprovalHistoryPage() {
  const { token, unauthorized } = useApprovalContext();
  const [page, setPage] = useState({ items: [] as ApprovalRecord[], limit: PAGE_SIZE, offset: 0 });
  const [loadedKey, setLoadedKey] = useState<string | null>(null);
  const [errorState, setErrorState] = useState<{ key: string; error: Error } | null>(null);
  const [status, setStatus] = useState<(typeof HISTORY_FILTERS)[number]>("ALL");
  const [offset, setOffset] = useState(0);
  const [refresh, setRefresh] = useState(0);

  useEffect(() => {
    if (!token) return;
    const controller = new AbortController();
    const requestKey = `${status}:${offset}:${refresh}`;
    void operatorApi.listApprovals(token, status, PAGE_SIZE, offset, controller.signal)
      .then((result) => {
        if (controller.signal.aborted) return;
        setPage(result);
        setLoadedKey(requestKey);
      })
      .catch((caught: unknown) => {
        if (controller.signal.aborted) return;
        const failure = caught instanceof Error ? caught : new Error("Approval history is unavailable.");
        setErrorState({ key: requestKey, error: failure });
        if (failure instanceof OperatorApiError && failure.status === 401) unauthorized();
      });
    return () => controller.abort();
  }, [token, status, offset, refresh, unauthorized]);

  const requestKey = `${status}:${offset}:${refresh}`;
  const loaded = loadedKey === requestKey;
  const error = errorState?.key === requestKey ? errorState.error : null;
  const loading = !loaded && !error;

  if (!token) {
    return <EmptyState title="Unlock to inspect approval history">Decision history is available only to the authenticated local operator.</EmptyState>;
  }
  if (loading && !loaded) return <LoadingState title="Loading approval history">Reading persisted requests and decisions from PostgreSQL.</LoadingState>;
  if (error && !loaded) {
    return <ErrorState title={errorTitle(error)} onRetry={() => setRefresh((value) => value + 1)}>{errorCopy(error)}</ErrorState>;
  }

  return (
    <section className="approval-queue" aria-labelledby="approval-history-page-title">
      <p className="approval-backlink"><Link to="/approvals">← Pending approvals</Link></p>
      <div className="section-heading">
        <div><p className="page-eyebrow">Persisted audit</p><h2 id="approval-history-page-title">Approval history</h2></div>
        <div className="approval-history-filters">
          <label htmlFor="approval-history-status">Status</label>
          <select
            id="approval-history-status"
            onChange={(event) => {
              setStatus(event.target.value as (typeof HISTORY_FILTERS)[number]);
              setOffset(0);
            }}
            value={status}
          >
            {HISTORY_FILTERS.map((filter) => <option key={filter} value={filter}>{filter.replaceAll("_", " ")}</option>)}
          </select>
          <button className="button button--quiet" disabled={loading} onClick={() => setRefresh((value) => value + 1)} type="button">Refresh persisted state</button>
        </div>
      </div>
      {error ? <p className="approval-lock-error" role="alert">{errorCopy(error)}</p> : null}
      {loading ? <p className="approval-lock-copy" role="status">Refreshing decision history…</p> : null}
      {page.items.length === 0 ? (
        <EmptyState title="No approval records">No persisted requests match this status filter.</EmptyState>
      ) : (
        <div className="approval-table-wrap">
          <table className="approval-table">
            <thead>
              <tr><th scope="col">Operation</th><th scope="col">Workflow / step</th><th scope="col">Policy</th><th scope="col">Decision</th><th scope="col">Updated</th><th scope="col">Status</th></tr>
            </thead>
            <tbody>
              {page.items.map((approval) => (
                <tr key={approval.id}>
                  <td className="approval-identity">
                    <Link to={`/approvals/${encodeURIComponent(approval.id)}`}>{approval.step_name}</Link>
                    <code>{approval.handler_id ?? "No handler identity"}</code>
                  </td>
                  <td className="approval-identity">
                    <span>{approval.workflow_name}</span>
                    <code>{approval.workflow_run_id}</code>
                  </td>
                  <td>{approval.policy_id} · v{approval.policy_version}</td>
                  <td>{approval.decision_action ?? "No decision"}{approval.actor_credential_id ? <small className="approval-history-actor">by {approval.actor_credential_id}</small> : null}</td>
                  <td>{formatTimestamp(approval.updated_at)}</td>
                  <td><StatusLabel status={approval.status} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <nav className="approval-pagination" aria-label="Approval history pages">
        <span>Page {Math.floor(offset / PAGE_SIZE) + 1} · {page.items.length} records</span>
        <div>
          <button className="button button--quiet" disabled={offset === 0 || loading} onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))} type="button">Previous</button>
          <button className="button button--quiet" disabled={page.items.length < PAGE_SIZE || loading} onClick={() => setOffset(offset + PAGE_SIZE)} type="button">Next</button>
        </div>
      </nav>
    </section>
  );
}

export function ApprovalDetailPage() {
  const { approvalId = "" } = useParams();
  const navigate = useNavigate();
  const { token, unauthorized } = useApprovalContext();
  const [detail, setDetail] = useState<ApprovalDetail | null>(null);
  const [history, setHistory] = useState<ApprovalEvent[]>([]);
  const [loadedKey, setLoadedKey] = useState<string | null>(null);
  const [errorState, setErrorState] = useState<{ key: string; error: Error } | null>(null);
  const [message, setMessage] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const [now, setNow] = useState<number | null>(null);

  useEffect(() => {
    const initialClock = window.setTimeout(() => setNow(Date.now()), 0);
    const clockInterval = window.setInterval(() => setNow(Date.now()), 1_000);
    return () => {
      window.clearTimeout(initialClock);
      window.clearInterval(clockInterval);
    };
  }, []);

  useEffect(() => {
    if (!token || !approvalId) return;
    const controller = new AbortController();
    const requestKey = `${approvalId}:${refresh}`;
    void Promise.all([
      operatorApi.getApproval(token, approvalId, controller.signal),
      operatorApi.listHistory(token, approvalId, PAGE_SIZE, 0, controller.signal),
    ])
      .then(([approval, events]) => {
        if (controller.signal.aborted) return;
        setDetail(approval);
        setHistory(events.items);
        setLoadedKey(requestKey);
      })
      .catch((caught: unknown) => {
        if (controller.signal.aborted) return;
        const failure = caught instanceof Error ? caught : new Error("Approval detail is unavailable.");
        setErrorState({ key: requestKey, error: failure });
        if (failure instanceof OperatorApiError && failure.status === 401) unauthorized();
      });
    return () => controller.abort();
  }, [token, approvalId, refresh, unauthorized]);

  const requestKey = `${approvalId}:${refresh}`;
  const loaded = loadedKey === requestKey;
  const error = errorState?.key === requestKey ? errorState.error : null;
  const loading = !loaded && !error;

  async function decide(action: "approve" | "reject") {
    if (!token || !detail || submitting || !canDecide(detail.approval)) return;
    if (typeof crypto.randomUUID !== "function") {
      setMessage("This browser cannot create a secure decision identifier. Update the browser before submitting a decision.");
      return;
    }
    setSubmitting(true);
    setMessage("");
    setErrorState(null);
    try {
      await operatorApi[action](token, approvalId, {
        decision_id: crypto.randomUUID(),
        expected_version: detail.approval.version,
      });
      setMessage(`The ${action === "approve" ? "approval" : "rejection"} was recorded. This decision authorizes no more than an attempt; execution and effect evidence are separate.`);
      setRefresh((value) => value + 1);
    } catch (caught) {
      const failure = caught instanceof Error ? caught : new Error("The decision could not be confirmed.");
      if (failure instanceof OperatorApiError && failure.status === 401) {
        unauthorized();
      } else if (failure instanceof OperatorApiError && failure.status === 0) {
        setMessage("The connection was lost after submission. The decision may have been committed; no POST was retried. Refresh persisted state before taking another action.");
        setRefresh((value) => value + 1);
      } else {
        setMessage(errorCopy(failure));
        setRefresh((value) => value + 1);
      }
    } finally {
      setSubmitting(false);
    }
  }

  if (!token) {
    return <EmptyState title="Unlock to inspect this request">The detail view only reads persisted approval state after operator authentication.</EmptyState>;
  }
  if (loading && !loaded) return <LoadingState title="Loading approval details">Reading the persisted policy binding, decision state, and audit history.</LoadingState>;
  if (error && !loaded) {
    return (
      <ErrorState title={errorTitle(error)} onRetry={() => setRefresh((value) => value + 1)}>
        {errorCopy(error)}
      </ErrorState>
    );
  }
  if (!detail) return <EmptyState title="Approval request not found">The coordinator did not return a persisted request for this identifier.</EmptyState>;

  const approval = detail.approval;
  const expiredByClock = approval.status === "PENDING" &&
    (now === null || Date.parse(approval.expires_at) <= now);
  const canSubmitDecision = canDecide(approval) && !expiredByClock && !submitting;
  const matchedRule = detail.policy.rules.find((rule) => rule.handler_id === approval.handler_id);

  return (
    <section className="approval-detail" aria-labelledby="approval-detail-title">
      <p className="approval-backlink"><Link to="/approvals">← Pending approvals</Link></p>
      <PageHeader
        eyebrow="Durable approval request"
        title={approval.step_name}
        description={`${approval.workflow_name} · request ${approval.id}`}
        actions={<StatusLabel status={approval.status} />}
      />
      {message ? <p className="approval-stage-note" role="status">{message}</p> : null}
      {error && loaded ? <p className="approval-lock-error" role="alert">{errorCopy(error)}</p> : null}
      {expiredByClock ? (
        <p className="approval-stage-note" role="status">The expiry time has passed. The persisted status may be stale; refresh to read the coordinator’s authoritative expiry transition. Decisions are disabled.</p>
      ) : null}

      <section className="approval-detail-grid" aria-label="Approval and policy evidence">
        <article className="panel approval-fact">
          <h2>Operation identity</h2>
          <dl>
            <div><dt>Handler</dt><dd><code>{approval.handler_id ?? "No handler identity"}</code></dd></div>
            <div><dt>Workflow</dt><dd><Link to={`/workflows/${encodeURIComponent(approval.workflow_run_id)}`}>{approval.workflow_name}</Link></dd></div>
            <div><dt>Workflow ID</dt><dd><code>{approval.workflow_run_id}</code></dd></div>
            <div><dt>Step ID</dt><dd><code>{approval.step_id}</code></dd></div>
            <div><dt>Policy</dt><dd>{approval.policy_id} · version {approval.policy_version}</dd></div>
            <div><dt>Request</dt><dd>{formatTimestamp(approval.created_at)}</dd></div>
            <div><dt>Expires</dt><dd>{formatTimestamp(approval.expires_at)}</dd></div>
            <div><dt>Persisted approval status</dt><dd><StatusLabel status={approval.status} /></dd></div>
            {approval.actor_credential_id ? <div><dt>Decision credential</dt><dd><code>{approval.actor_credential_id}</code></dd></div> : null}
          </dl>
        </article>
        <article className="panel approval-fact">
          <h2>Policy evidence</h2>
          <dl>
            <div><dt>Policy identity</dt><dd>{detail.policy.policy_id} · v{detail.policy.version}</dd></div>
            <div><dt>Decision basis</dt><dd>{matchedRule ? `Exact rule for ${matchedRule.handler_id}` : "Explicit policy default"}</dd></div>
            <div><dt>Policy decision</dt><dd>{matchedRule?.decision ?? detail.policy.default_decision}</dd></div>
          </dl>
          <div className="approval-policy-note" role="note">
            <p>{detail.decision_reason}</p>
            <p>Input values and authorization fingerprints are intentionally not shown in the console.</p>
          </div>
        </article>
      </section>

      <section aria-labelledby="approval-progress-title">
        <div className="section-heading">
          <div><p className="page-eyebrow">Execution evidence</p><h2 id="approval-progress-title">Decision and operation stages</h2></div>
          <button className="button button--quiet" disabled={loading} onClick={() => setRefresh((value) => value + 1)} type="button">Refresh persisted state</button>
        </div>
        <div className="approval-stage-grid">
          <Stage title="Approval requested" value="Persisted request exists" confirmed />
          <Stage
            title="Approval granted"
            value={approval.status === "APPROVED" ? `Recorded ${formatTimestamp(approval.decided_at)}` : approval.status === "REJECTED" ? "Rejected" : approval.status === "EXPIRED" ? "Expired" : approval.status === "SUPERSEDED" ? "Invalidated or superseded" : "Not granted"}
            confirmed={approval.status === "APPROVED"}
            warning={approval.status === "EXPIRED" || approval.status === "REJECTED" || approval.status === "SUPERSEDED"}
          />
          <Stage
            title="Work dispatched"
            value={detail.handler_dispatched
              ? "Handler start is persisted"
              : detail.handler_ever_dispatched
                ? "An earlier attempt started"
                : "No handler start is recorded"}
            confirmed={detail.handler_ever_dispatched}
          />
          <Stage
            title="Work completed"
            value={detail.step_status === "COMPLETED" ? "Step completed" : `Step status: ${detail.step_status.replaceAll("_", " ")}`}
            confirmed={detail.step_status === "COMPLETED"}
          />
          <EffectStage status={detail.external_operation_status} />
        </div>
      </section>

      <section className="approval-actions" aria-label="Approval decision controls">
        <button className="button button--primary" disabled={!canSubmitDecision} onClick={() => void decide("approve")} type="button">
          {submitting ? "Submitting…" : "Approve this operation"}
        </button>
        <button className="button" disabled={!canSubmitDecision} onClick={() => void decide("reject")} type="button">
          {submitting ? "Submitting…" : "Reject this operation"}
        </button>
        {!canDecide(approval) ? <span className="approval-lock-copy">This request is no longer pending and cannot be changed.</span> : null}
      </section>

      <section className="panel approval-history" aria-labelledby="approval-history-title">
        <div className="section-heading">
          <div><p className="page-eyebrow">Append-only audit</p><h2 id="approval-history-title">Approval history</h2></div>
          <button className="button button--quiet" disabled={loading} onClick={() => setRefresh((value) => value + 1)} type="button">Refresh history</button>
        </div>
        {history.length === 0 ? (
          <p className="approval-lock-copy">No transitions were returned for this request.</p>
        ) : (
          <ol className="approval-history-list">
            {history.map((event) => <HistoryRow event={event} key={event.id} />)}
          </ol>
        )}
      </section>
      <button className="button button--quiet" onClick={() => navigate("/approvals")} type="button">Return to pending queue</button>
    </section>
  );
}

function Stage({ title, value, confirmed = false, warning = false }: { title: string; value: string; confirmed?: boolean; warning?: boolean }) {
  const className = confirmed ? "approval-stage approval-stage--confirmed" : warning ? "approval-stage approval-stage--warning" : "approval-stage";
  return <article className={className}><strong>{title}</strong><span>{value}</span></article>;
}

function EffectStage({ status }: { status: string | null }) {
  if (status === "CONFIRMED_APPLIED") {
    return <Stage title="Effect committed" value="Provider reconciliation confirms application" confirmed />;
  }
  if (status === "UNKNOWN") {
    return <Stage title="Effect ambiguous" value="The external outcome is unresolved" warning />;
  }
  if (status === "CONFIRMED_NOT_APPLIED") {
    return <Stage title="Effect outcome" value="Reconciliation confirms no effect was applied" />;
  }
  if (status === "DECLARED") {
    return <Stage title="Effect outcome" value="Declared; no commit confirmation is recorded" warning />;
  }
  return <Stage title="Effect outcome" value="No external-effect record is available" />;
}

function HistoryRow({ event }: { event: ApprovalEvent }) {
  return (
    <li>
      <time dateTime={event.occurred_at}>{formatTimestamp(event.occurred_at)}</time>
      <strong>{event.event_type.replaceAll("_", " ")}</strong>
      <span>
        {event.from_status ? `${event.from_status} → ` : ""}{event.to_status}
        {event.actor_credential_id ? ` · local operator ${event.actor_credential_id}` : " · coordinator"}
      </span>
    </li>
  );
}

function useApprovalContext(): ApprovalContext {
  return useOutletContext<ApprovalContext>();
}

function canDecide(approval: ApprovalRecord): boolean {
  return approval.status === "PENDING";
}

function errorTitle(error: Error): string {
  if (error instanceof OperatorApiError && error.status === 409) return "Approval request changed";
  if (error instanceof OperatorApiError && error.status === 404) return "Approval request not found";
  if (error instanceof OperatorApiError && error.status === 0) return "Coordinator connection unavailable";
  return "Approval data is unavailable";
}

function errorCopy(error: Error): string {
  if (error instanceof OperatorApiError && error.status === 409) return "Another decision, expiry, cancellation, or invalidation changed the persisted request. Refresh before acting.";
  if (error instanceof OperatorApiError && error.status === 404) return "This request may have been removed from the pending view or its identifier is unknown.";
  if (error instanceof OperatorApiError && error.status === 0) return "Reconnect to the coordinator, then refresh the authoritative PostgreSQL state.";
  if (error instanceof OperatorApiError && error.status >= 500) return "The coordinator could not complete this request. The browser did not expose server details or retry a decision.";
  return "Check the coordinator connection and refresh the persisted approval state.";
}
