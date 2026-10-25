import { useMemo, useState, type ReactNode } from "react";
import { formatDuration, formatTimestamp } from "@/lib/format";
import {
  buildTraceForest,
  flattenTrace,
  type TraceEvidence,
  type TraceNode,
} from "./trace-model";
import "./trace-viewer.css";

export type TracePageEvidence = {
  workflow_id: string;
  trace_id: string;
  spans: TraceEvidence[];
  limit: number;
  offset: number;
  status: string;
  reason_codes: string[];
  known_limitations: string[];
};

type TraceViewerProps = {
  page?: TracePageEvidence;
  loading?: boolean;
  error?: boolean;
  hasMore?: boolean;
  loadingMore?: boolean;
  onRetry?: () => void;
  onLoadMore?: () => void;
  onSelectAttempt?: (attemptId: string, stepId: string) => void;
};

function stateClass(status: string): string {
  return `trace-state trace-state--${status.toLowerCase()}`;
}

function searchText(span: TraceEvidence): string {
  return [
    span.operation,
    span.target ?? "",
    span.status,
    span.error_category ?? "",
    span.worker_id,
    span.attempt_id,
    span.span_id,
    span.parent_span_id ?? "",
  ]
    .join(" ")
    .toLocaleLowerCase();
}

function filterNodes<T extends TraceEvidence>(
  nodes: readonly TraceNode<T>[],
  query: string,
): TraceNode<T>[] {
  if (!query) return [...nodes];
  const needle = query.toLocaleLowerCase();
  const result: TraceNode<T>[] = [];
  for (const node of nodes) {
    const children = filterNodes(node.children, query);
    if (searchText(node.span).includes(needle) || children.length > 0) {
      result.push({ ...node, children });
    }
  }
  return result;
}

function TraceTree({
  nodes,
  depth,
  expanded,
  selectedId,
  onToggle,
  onSelect,
}: {
  nodes: readonly TraceNode[];
  depth: number;
  expanded: ReadonlySet<string>;
  selectedId: string | null;
  onToggle: (key: string) => void;
  onSelect: (span: TraceEvidence) => void;
}) {
  return (
    <ul className="trace-tree__list">
      {nodes.map((node) => {
        const hasChildren = node.children.length > 0;
        const open = expanded.has(node.key);
        const selected = selectedId === node.span.event_id;
        return (
          <li className="trace-tree__node" key={node.key}>
            <div
              className={`trace-tree__row${selected ? " is-selected" : ""}${node.span.status === "error" ? " is-error" : ""}`}
              style={{ paddingInlineStart: `calc(0.5rem + ${depth * 1.05}rem)` }}
            >
              {hasChildren ? (
                <button
                  className="trace-tree__toggle"
                  type="button"
                  aria-label={`${open ? "Collapse" : "Expand"} ${node.span.operation} span`}
                  aria-expanded={open}
                  onClick={() => onToggle(node.key)}
                >
                  <span aria-hidden="true">{open ? "−" : "+"}</span>
                </button>
              ) : (
                <span className="trace-tree__toggle trace-tree__toggle--empty" aria-hidden="true" />
              )}
              <button
                className="trace-tree__select"
                type="button"
                aria-current={selected ? "true" : undefined}
                onClick={() => onSelect(node.span)}
              >
                <span className="trace-tree__operation">{node.span.operation}</span>
                <span className="trace-tree__target">{node.span.target ?? "Unnamed operation"}</span>
                <span className={stateClass(node.span.status)}>{node.span.status}</span>
                <span className="trace-tree__duration">
                  {node.span.duration_ms === null
                    ? "Duration unavailable"
                    : formatDuration(node.span.duration_ms)}
                </span>
              </button>
            </div>
            {node.parentMissing && (
              <p className="trace-tree__note" style={{ paddingInlineStart: `calc(2rem + ${depth * 1.05}rem)` }}>
                Parent span is not present in this fetched page.
              </p>
            )}
            {node.cycleBroken && (
              <p className="trace-tree__note" style={{ paddingInlineStart: `calc(2rem + ${depth * 1.05}rem)` }}>
                A malformed parent cycle was cut; span evidence is retained.
              </p>
            )}
            {hasChildren && open && (
              <TraceTree
                nodes={node.children}
                depth={depth + 1}
                expanded={expanded}
                selectedId={selectedId}
                onToggle={onToggle}
                onSelect={onSelect}
              />
            )}
          </li>
        );
      })}
    </ul>
  );
}

function DetailField({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="trace-detail__field">
      <dt>{label}</dt>
      <dd>{children}</dd>
    </div>
  );
}

export function TraceViewer({
  page,
  loading = false,
  error = false,
  hasMore = false,
  loadingMore = false,
  onRetry,
  onLoadMore,
  onSelectAttempt,
}: TraceViewerProps) {
  const [query, setQuery] = useState("");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [expansionOverride, setExpansionOverride] = useState<{
    pageKey: string;
    expanded: Set<string>;
  } | null>(null);
  const roots = useMemo(() => buildTraceForest(page?.spans ?? []), [page?.spans]);
  const visibleRoots = useMemo(() => filterNodes(roots, query.trim()), [roots, query]);
  const visibleNodes = useMemo(() => flattenTrace(visibleRoots), [visibleRoots]);
  const selectedNode =
    visibleNodes.find((node) => node.span.event_id === selectedId) ?? visibleNodes[0];
  const pageKey = page?.spans.map((span) => span.event_id).join("|") ?? "empty";
  const defaultExpanded = new Set(
    flattenTrace(roots).filter((node) => node.children.length > 0).map((node) => node.key),
  );
  const expanded = expansionOverride?.pageKey === pageKey
    ? expansionOverride.expanded
    : defaultExpanded;

  if (loading) {
    return <div className="trace-state-block" role="status">Loading persisted spans…</div>;
  }
  if (error) {
    return (
      <div className="trace-state-block trace-state-block--error" role="alert">
        <span>Trace data could not be loaded.</span>
        {onRetry && <button type="button" onClick={onRetry}>Retry</button>}
      </div>
    );
  }
  if (!page) {
    return <div className="trace-state-block">Trace evidence has not been loaded.</div>;
  }

  return (
    <section className="trace-viewer" aria-label="Distributed trace">
      <header className="trace-viewer__header">
        <div>
          <p className="trace-viewer__eyebrow">Trace {page.trace_id}</p>
          <div className="trace-viewer__completeness">
            <span className={stateClass(page.status)}>{page.status}</span>
            {page.spans.length} persisted span{page.spans.length === 1 ? "" : "s"}
            {page.offset > 0 && <span> · page offset {page.offset}</span>}
          </div>
        </div>
        <label className="trace-viewer__search">
          <span>Find span</span>
          <input
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Operation, worker, attempt…"
          />
        </label>
      </header>

      {(page.reason_codes.length > 0 || page.known_limitations.length > 0) && (
        <details className="trace-completeness">
          <summary>Completeness and known limits</summary>
          {page.reason_codes.length > 0 && (
            <p><strong>Evidence:</strong> {page.reason_codes.join(", ")}</p>
          )}
          {page.known_limitations.length > 0 && (
            <ul>
              {page.known_limitations.map((limitation) => (
                <li key={limitation}>{limitation.replaceAll("_", " ")}</li>
              ))}
            </ul>
          )}
        </details>
      )}

      {page.spans.length === 0 ? (
        <div className="trace-state-block" role="status">
          No diagnostic spans are persisted for this workflow. Workflow events and
          attempt history remain authoritative and are shown separately.
        </div>
      ) : (
        <div className="trace-viewer__body">
          <div className="trace-tree-panel">
            <div className="trace-tree-panel__heading">
              <h3>Span hierarchy</h3>
              <span>{visibleNodes.length} shown</span>
            </div>
            {visibleRoots.length === 0 ? (
              <p className="trace-state-block">No spans match this filter.</p>
            ) : (
              <TraceTree
                nodes={visibleRoots}
                depth={0}
                expanded={expanded}
                selectedId={selectedNode?.span.event_id ?? null}
                onToggle={(key) => {
                  const next = new Set(expanded);
                  if (next.has(key)) next.delete(key);
                  else next.add(key);
                  setExpansionOverride({ pageKey, expanded: next });
                }}
                onSelect={(span) => {
                  setSelectedId(span.event_id);
                  onSelectAttempt?.(span.attempt_id, span.step_id);
                }}
              />
            )}
            {hasMore && onLoadMore && (
              <button
                className="trace-load-more"
                type="button"
                onClick={onLoadMore}
                disabled={loadingMore}
              >
                {loadingMore ? "Loading spans…" : "Load next span page"}
              </button>
            )}
          </div>

          <aside className="trace-detail" aria-label="Selected span details">
            {selectedNode ? (
              <>
                <div className="trace-detail__heading">
                  <p>Selected span</p>
                  <h3>{selectedNode.span.operation}</h3>
                  <code>{selectedNode.span.span_id}</code>
                </div>
                <dl>
                  <DetailField label="Target">{selectedNode.span.target ?? "Not recorded"}</DetailField>
                  <DetailField label="Status">{selectedNode.span.status}</DetailField>
                  <DetailField label="Recorded at">{formatTimestamp(selectedNode.span.recorded_at)}</DetailField>
                  <DetailField label="Duration">
                    {selectedNode.span.duration_ms === null
                      ? "Not recorded"
                      : formatDuration(selectedNode.span.duration_ms)}
                  </DetailField>
                  <DetailField label="Trace ID"><code>{selectedNode.span.trace_id}</code></DetailField>
                  <DetailField label="Parent span">
                    {selectedNode.span.parent_span_id ?? "Root span"}
                  </DetailField>
                  <DetailField label="Worker">
                    <code>{selectedNode.span.worker_id}</code>
                  </DetailField>
                  <DetailField label="Attempt">
                    <button
                      className="trace-detail__link"
                      type="button"
                      onClick={() =>
                        onSelectAttempt?.(
                          selectedNode.span.attempt_id,
                          selectedNode.span.step_id,
                        )
                      }
                    >
                      {selectedNode.span.attempt_id}
                    </button>
                  </DetailField>
                  <DetailField label="Worker generation">
                    {selectedNode.span.registration_generation}
                  </DetailField>
                  <DetailField label="Fencing token">{selectedNode.span.fencing_token}</DetailField>
                  <DetailField label="Error category">
                    {selectedNode.span.error_category ?? "None recorded"}
                  </DetailField>
                  <DetailField label="Fault injected">
                    {selectedNode.span.fault_injected ? "Yes" : "No"}
                  </DetailField>
                  <DetailField label="Result count / top-k">
                    {selectedNode.span.result_count === null ? "Not recorded" : selectedNode.span.result_count}
                    {selectedNode.span.top_k === null ? " / Not recorded" : ` / ${selectedNode.span.top_k}`}
                  </DetailField>
                  <DetailField label="Capture">
                    {selectedNode.span.capture_complete ? "Complete for this span" : "Incomplete"}
                    {selectedNode.span.dropped_count > 0 && ` · ${selectedNode.span.dropped_count} dropped`}
                  </DetailField>
                </dl>
              </>
            ) : (
              <div className="trace-state-block">Select a span to inspect persisted attributes.</div>
            )}
          </aside>
        </div>
      )}
    </section>
  );
}
