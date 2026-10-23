ALTER TABLE workflow_steps
    ADD COLUMN ordinal INTEGER,
    ADD COLUMN handler_id TEXT,
    ADD COLUMN lease_owner UUID,
    ADD COLUMN lease_expires_at TIMESTAMPTZ,
    ADD COLUMN fencing_token BIGINT NOT NULL DEFAULT 0,
    ADD COLUMN current_attempt_id UUID,
    ADD COLUMN heartbeat_at TIMESTAMPTZ;

WITH ordered_steps AS (
    SELECT id,
           row_number() OVER (PARTITION BY workflow_run_id ORDER BY created_at, id) - 1 AS ordinal
    FROM workflow_steps
)
UPDATE workflow_steps AS steps
SET ordinal = ordered_steps.ordinal
FROM ordered_steps
WHERE steps.id = ordered_steps.id;

ALTER TABLE workflow_steps
    ALTER COLUMN ordinal SET NOT NULL,
    ADD CONSTRAINT workflow_steps_ordinal_nonnegative CHECK (ordinal >= 0),
    ADD CONSTRAINT workflow_steps_unique_ordinal UNIQUE (workflow_run_id, ordinal),
    ADD CONSTRAINT workflow_steps_handler_id_valid
        CHECK (handler_id IS NULL OR handler_id ~ '^[a-z0-9][a-z0-9._-]{0,63}$'),
    ADD CONSTRAINT workflow_steps_fencing_token_nonnegative CHECK (fencing_token >= 0),
    ADD CONSTRAINT workflow_steps_lease_consistent CHECK (
        (lease_owner IS NULL AND lease_expires_at IS NULL AND current_attempt_id IS NULL AND heartbeat_at IS NULL)
        OR
        (status = 'RUNNING' AND lease_owner IS NOT NULL AND lease_expires_at IS NOT NULL
         AND current_attempt_id IS NOT NULL AND heartbeat_at IS NOT NULL)
    );

CREATE TABLE workflow_step_attempts (
    id UUID PRIMARY KEY,
    workflow_run_id UUID NOT NULL,
    step_id UUID NOT NULL,
    attempt_number BIGINT NOT NULL CHECK (attempt_number > 0),
    worker_id UUID NOT NULL,
    fencing_token BIGINT NOT NULL CHECK (fencing_token > 0),
    status TEXT NOT NULL CHECK (status IN ('RUNNING', 'SUCCEEDED', 'FAILED', 'ABANDONED', 'CANCELLED', 'TIMED_OUT')),
    started_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    heartbeat_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    lease_expires_at TIMESTAMPTZ NOT NULL,
    completed_at TIMESTAMPTZ,
    error_code TEXT CHECK (error_code IS NULL OR error_code ~ '^[a-z0-9_]{1,64}$'),
    CONSTRAINT workflow_step_attempts_unique_number UNIQUE (step_id, attempt_number),
    CONSTRAINT workflow_step_attempts_unique_fence UNIQUE (step_id, fencing_token),
    CONSTRAINT workflow_step_attempts_step_run_fk
        FOREIGN KEY (step_id, workflow_run_id)
        REFERENCES workflow_steps (id, workflow_run_id) ON DELETE RESTRICT,
    CONSTRAINT workflow_step_attempts_completion_consistent CHECK (
        (status = 'RUNNING' AND completed_at IS NULL AND error_code IS NULL)
        OR
        (status <> 'RUNNING' AND completed_at IS NOT NULL)
    )
);

CREATE INDEX workflow_step_attempts_run_step_idx
    ON workflow_step_attempts (workflow_run_id, step_id, attempt_number);
CREATE INDEX workflow_step_attempts_running_lease_idx
    ON workflow_step_attempts (lease_expires_at, workflow_run_id)
    WHERE status = 'RUNNING';
