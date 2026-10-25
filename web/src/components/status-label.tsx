const statusClasses: Record<string, string> = {
  COMPLETED: "status-label--success",
  ACTIVE: "status-label--success",
  READY: "status-label--success",
  RUNNING: "status-label--active",
  PENDING: "status-label--muted",
  REGISTERED: "status-label--muted",
  DRAINING: "status-label--warning",
  NEEDS_ATTENTION: "status-label--warning",
  EXPIRED: "status-label--warning",
  FAILED: "status-label--danger",
  STOPPED: "status-label--muted",
  CANCELLED: "status-label--muted",
  UNAVAILABLE: "status-label--warning",
};

interface StatusLabelProps {
  status: string;
}

export function StatusLabel({ status }: StatusLabelProps) {
  const normalized = status.toUpperCase();
  const className = statusClasses[normalized] ?? "status-label--muted";

  return <span className={`status-label ${className}`}>{normalized.replaceAll("_", " ")}</span>;
}
