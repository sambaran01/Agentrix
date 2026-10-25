import { useMemo, useState } from "react";
import { formatDuration, formatTimestamp } from "@/lib/format";
import type { TimelinePage, WorkflowTimelineEntry } from "@/lib/types";
import {
  attemptIntervals,
  preserveTimelineOrder,
  timelinePosition,
  timestampEvidence,
} from "./timeline-model";
import "./workflows.css";

type ExecutionTimelineProps = {
  page?: TimelinePage;
  loading?: boolean;
  error?: boolean;
  loadingMore?: boolean;
  hasMore?: boolean;
  selectedEventId?: string | null;
  onSelect?: (entry: WorkflowTimelineEntry) => void;
  onRetry?: () => void;
  onLoadMore?: () => void;
};

type SourceFilter = "all" | "workflow_event" | "attempt_record" | "diagnostic_span";

function eventKey(entry: WorkflowTimelineEntry): string {
  return `${entry.source}:${entry.event_id ?? entry.sort_id}:${entry.event_type}:${entry.attempt_id ?? ""}`;
}

function eventStatusClass(status: string | null): string {
  if (status === "FAILED" || status === "error" || status === "TIMED_OUT") return "is-error";
  if (status === "COMPLETED" || status === "SUCCEEDED" || status === "ok") return "is-success";
  if (status === "NEEDS_ATTENTION" || status === "AMBIGUOUS") return "is-warning";
  return "";
}

function tickLabel(value: number): string {
  return new Intl.DateTimeFormat(undefined, {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    timeZone: "UTC",
  }).format(value);
}

export function ExecutionTimeline({
  page,
  loading = false,
  error = false,
  loadingMore = false,
  hasMore = false,
  selectedEventId = null,
  onSelect,
  onRetry,
  onLoadMore,
}: ExecutionTimelineProps) {
  const [source, setSource] = useState<SourceFilter>("all");
  const [zoom, setZoom] = useState(1);
  const entries = useMemo(() => {
    const ordered = preserveTimelineOrder(page?.entries ?? []);
    return source === "all" ? ordered : ordered.filter((entry) => entry.source === source);
  }, [page?.entries, source]);

  const evidencePoints = entries
    .map((entry) => timestampEvidence(entry))
    .filter((item): item is NonNullable<typeof item> => item !== null);
  const range = evidencePoints.length
    ? {
        start: Math.min(...evidencePoints.map((item) => item.value)),
        end: Math.max(...evidencePoints.map((item) => item.value)),
      }
    : null;
  const intervals = useMemo(
    () => attemptIntervals(entries),
    [entries],
  );
  const intervalsByAttempt = new Map(intervals.map((interval) => [interval.attemptId, interval]));

  if (loading) {
    return <div className="wf-inline-state" role="status">Loading persisted timeline…</div>;
  }
  if (error) {
    return (
      <div className="wf-inline-state wf-inline-state--error" role="alert">
        <span>Timeline data could not be loaded.</span>
        {onRetry && <button className="wf-button wf-button--quiet" type="button" onClick={onRetry}>Retry</button>}
      </div>
    );
  }
  if (!page) {
    return <div className="wf-inline-state">Timeline evidence has not been loaded.</div>;
  }

  return (
    <section className="wf-timeline" aria-label="Persisted execution timeline">
      <header className="wf-timeline__toolbar">
        <div className="wf-timeline__meta">
          <span className={`wf-completeness wf-completeness--${page.diagnostic_status.toLowerCase()}`}>
            Diagnostic capture: {page.diagnostic_status}
          </span>
          <span>Page offset {page.offset} · {page.entries.length} entries</span>
        </div>
        <div className="wf-timeline__controls">
          <label>
            <span>Event type</span>
            <select value={source} onChange={(event) => setSource(event.target.value as SourceFilter)}>
              <option value="all">All evidence</option>
              <option value="workflow_event">Workflow events</option>
              <option value="attempt_record">Attempts</option>
              <option value="diagnostic_span">Diagnostic spans</option>
            </select>
          </label>
          <label className="wf-zoom">
            <span>Zoom {zoom}×</span>
            <input
              type="range"
              min="1"
              max="4"
              step="1"
              value={zoom}
              onChange={(event) => setZoom(Number(event.target.value))}
              aria-label="Timeline zoom"
            />
          </label>
        </div>
      </header>

      {page.diagnostic_reason_codes.length > 0 && (
        <p className="wf-timeline__notice">
          Diagnostics are {page.diagnostic_status.toLowerCase()}; {page.diagnostic_reason_codes.join(", ")}.
        </p>
      )}
      {page.diagnostic_known_limitations.length > 0 && (
        <details className="wf-timeline__limits">
          <summary>Known telemetry limitations</summary>
          <ul>
            {page.diagnostic_known_limitations.map((reason) => (
              <li key={reason}>{reason.replaceAll("_", " ")}</li>
            ))}
          </ul>
        </details>
      )}

      {entries.length === 0 ? (
        <div className="wf-inline-state" role="status">
          {page.entries.length === 0
            ? "No timeline evidence is persisted for this workflow."
            : "No entries match the selected event type."}
        </div>
      ) : (
        <div className="wf-timeline__scroll" tabIndex={0} aria-label="Timeline canvas; horizontally scrollable">
          <div className="wf-timeline__canvas" style={{ width: `${Math.max(100, zoom * 100)}%` }}>
            {range && (
              <div className="wf-timeline__axis" aria-hidden="true">
                <span>{tickLabel(range.start)} UTC</span>
                <span>{tickLabel(range.start + (range.end - range.start) / 2)} UTC</span>
                <span>{tickLabel(range.end)} UTC</span>
              </div>
            )}
            <ol className="wf-timeline__rows">
              {entries.map((entry) => {
                const point = timestampEvidence(entry);
                const position = point && range
                  ? timelinePosition(point.value, range)
                  : null;
                const interval = entry.attempt_id
                  ? intervalsByAttempt.get(entry.attempt_id)
                  : undefined;
                const start = interval && range
                  ? timelinePosition(interval.startedAt, range)
                  : null;
                const end = interval?.endedAt !== null && interval?.endedAt !== undefined && range
                  ? timelinePosition(interval.endedAt, range)
                  : null;
                const key = eventKey(entry);
                const selected = selectedEventId === (entry.event_id ?? entry.attempt_id);
                const isDiagnostic = entry.source === "diagnostic_span";
                const timestamp = isDiagnostic ? entry.recorded_at : entry.occurred_at ?? entry.recorded_at;
                const timeLabel = isDiagnostic || entry.occurred_at === null
                  ? "recorded"
                  : "occurred";
                return (
                  <li key={key}>
                    <button
                      className={`wf-timeline__row ${selected ? "is-selected" : ""}`}
                      type="button"
                      onClick={() => onSelect?.(entry)}
                      aria-pressed={selected}
                    >
                      <span className="wf-timeline__row-copy">
                        <span className="wf-timeline__event-name">{entry.event_type.replaceAll(".", " · ")}</span>
                        <span className="wf-timeline__row-meta">
                          <span>{entry.source.replaceAll("_", " ")}</span>
                          {entry.status && <span className={`wf-event-status ${eventStatusClass(entry.status)}`}>{entry.status}</span>}
                          {entry.worker_id && <code>worker {entry.worker_id}</code>}
                          {entry.attempt_id && <code>attempt {entry.attempt_id}</code>}
                        </span>
                      </span>
                      <span className="wf-timeline__track" aria-hidden="true">
                        {start !== null && end !== null && end >= start && (
                          <span
                            className="wf-timeline__attempt-bar"
                            style={{ left: `${start}%`, width: `${Math.max(0.4, end - start)}%` }}
                          />
                        )}
                        {start !== null && interval?.endedAt === null && (
                          <span className="wf-timeline__open-attempt" style={{ left: `${start}%` }} />
                        )}
                        {position !== null ? (
                          <span
                            className={`wf-timeline__marker wf-timeline__marker--${entry.source}${entry.status === "error" || entry.status === "FAILED" ? " is-error" : ""}`}
                            style={{ left: `${position}%` }}
                          />
                        ) : (
                          <span className="wf-timeline__marker-unpositioned">Time not recorded</span>
                        )}
                      </span>
                      <span className="wf-timeline__timestamp">
                        <small>{timeLabel}</small>
                        {formatTimestamp(timestamp)}
                        {entry.duration_ms !== null && (
                          <small>{formatDuration(entry.duration_ms)} observed duration</small>
                        )}
                      </span>
                    </button>
                  </li>
                );
              })}
            </ol>
          </div>
        </div>
      )}

      <footer className="wf-timeline__footer">
        <span>
          Workflow and attempt rows use persisted occurrence times. Diagnostic markers use database receipt times; their execution start is not inferred.
        </span>
        {hasMore && onLoadMore && (
          <button
            className="wf-button wf-button--quiet"
            type="button"
            onClick={onLoadMore}
            disabled={loadingMore}
          >
            {loadingMore ? "Loading…" : "Load next timeline page"}
          </button>
        )}
      </footer>
    </section>
  );
}
