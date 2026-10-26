-- Bounded access paths for terminal-window aggregates, retry rates, and queue gauges.
CREATE INDEX workflow_runs_console_terminal_idx
    ON workflow_runs (completed_at DESC, id DESC)
    WHERE status IN ('COMPLETED', 'FAILED', 'CANCELLED');

CREATE INDEX workflow_events_started_at_idx
    ON workflow_events (workflow_run_id, occurred_at)
    WHERE event_type = 'workflow.started';

CREATE INDEX workflow_step_attempts_started_at_idx
    ON workflow_step_attempts (started_at DESC, workflow_run_id, attempt_number);

CREATE INDEX workflow_steps_console_pending_idx
    ON workflow_steps (workflow_run_id, ordinal)
    WHERE status = 'PENDING';

CREATE INDEX workflow_steps_console_reclaim_idx
    ON workflow_steps (lease_expires_at, workflow_run_id, ordinal)
    WHERE status = 'RUNNING';

CREATE INDEX workflow_steps_console_active_worker_idx
    ON workflow_steps (lease_owner, lease_expires_at)
    WHERE status = 'RUNNING';

CREATE INDEX workflow_step_attempts_run_latest_idx
    ON workflow_step_attempts (workflow_run_id, started_at DESC, id DESC);

CREATE INDEX workflow_step_attempts_console_exhausted_idx
    ON workflow_step_attempts (completed_at DESC, workflow_run_id, step_id)
    WHERE retry_decision = 'EXHAUSTED';

CREATE INDEX workflow_step_attempts_console_recovery_idx
    ON workflow_step_attempts (lease_lost_at DESC, id)
    WHERE lease_lost_at IS NOT NULL;

CREATE INDEX workflow_approvals_console_history_idx
    ON workflow_approvals (created_at, expires_at, id);

CREATE INDEX workflow_events_console_recovery_idx
    ON workflow_events (occurred_at DESC, id)
    WHERE event_type = 'step.attempt_abandoned';
