import type { ReactNode } from "react";

interface StateProps {
  title?: string;
  children?: ReactNode;
  className?: string;
}

export function LoadingState({ title = "Loading", children, className = "" }: StateProps) {
  return (
    <div className={`state-panel ${className}`.trim()} role="status" aria-live="polite">
      <span className="state-indicator state-indicator--loading" aria-hidden="true" />
      <div>
        <h2 className="state-title">{title}</h2>
        {children ? <p className="state-copy">{children}</p> : null}
      </div>
    </div>
  );
}

interface ErrorStateProps extends StateProps {
  onRetry?: () => void;
  retryLabel?: string;
}

export function ErrorState({
  title = "Could not load this data",
  children = "Check the coordinator connection and try again.",
  className = "",
  onRetry,
  retryLabel = "Retry",
}: ErrorStateProps) {
  return (
    <div className={`state-panel state-panel--error ${className}`.trim()} role="alert">
      <span className="state-indicator state-indicator--error" aria-hidden="true">
        !
      </span>
      <div className="state-content">
        <h2 className="state-title">{title}</h2>
        {children ? <p className="state-copy">{children}</p> : null}
        {onRetry ? (
          <button className="button button--quiet" onClick={onRetry} type="button">
            {retryLabel}
          </button>
        ) : null}
      </div>
    </div>
  );
}

export function EmptyState({
  title = "No records",
  children = "There is no persisted data for this view yet.",
  className = "",
}: StateProps) {
  return (
    <div className={`state-panel state-panel--empty ${className}`.trim()}>
      <span className="state-indicator state-indicator--empty" aria-hidden="true" />
      <div>
        <h2 className="state-title">{title}</h2>
        {children ? <p className="state-copy">{children}</p> : null}
      </div>
    </div>
  );
}

interface UnavailableStateProps extends StateProps {
  reason?: string;
}

export function UnavailableState({
  title = "Evidence unavailable",
  children,
  reason,
  className = "",
}: UnavailableStateProps) {
  return (
    <div className={`state-panel state-panel--unavailable ${className}`.trim()}>
      <span className="state-indicator state-indicator--unavailable" aria-hidden="true">
        —
      </span>
      <div>
        <h2 className="state-title">{title}</h2>
        {children ? <p className="state-copy">{children}</p> : null}
        {reason ? <p className="state-reason">{reason}</p> : null}
      </div>
    </div>
  );
}
