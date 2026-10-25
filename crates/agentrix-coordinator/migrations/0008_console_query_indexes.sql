CREATE INDEX workflow_runs_console_created_idx
    ON workflow_runs (created_at DESC, id DESC);

CREATE INDEX workflow_runs_console_recent_failures_idx
    ON workflow_runs (updated_at DESC, id DESC)
    WHERE status IN ('FAILED', 'NEEDS_ATTENTION');

CREATE INDEX workflow_diagnostic_spans_console_activity_idx
    ON workflow_diagnostic_spans (recorded_at DESC, event_id DESC)
    WHERE operation IN ('retrieval', 'evaluation');
