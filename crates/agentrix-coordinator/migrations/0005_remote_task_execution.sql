ALTER TABLE workflow_runs
    ADD COLUMN execution_mode TEXT NOT NULL DEFAULT 'LOCAL'
        CHECK (execution_mode IN ('LOCAL', 'REMOTE'));

CREATE INDEX workflow_runs_execution_mode_status_idx
    ON workflow_runs (execution_mode, status, created_at, id);

ALTER TABLE workflow_step_attempts
    ADD COLUMN worker_registration_generation BIGINT CHECK (
        worker_registration_generation IS NULL OR worker_registration_generation > 0
    ),
    ADD CONSTRAINT workflow_step_attempts_remote_identity_unique
        UNIQUE (id, worker_id, fencing_token, worker_registration_generation);

CREATE TABLE worker_task_result_receipts (
    attempt_id UUID PRIMARY KEY,
    worker_id UUID NOT NULL REFERENCES worker_registrations(worker_id) ON DELETE RESTRICT,
    registration_generation BIGINT NOT NULL CHECK (registration_generation > 0),
    fencing_token BIGINT NOT NULL CHECK (fencing_token > 0),
    outcome_fingerprint BYTEA NOT NULL CHECK (octet_length(outcome_fingerprint) = 32),
    acknowledgement JSONB NOT NULL CHECK (
        jsonb_typeof(acknowledgement) = 'object' AND pg_column_size(acknowledgement) <= 4096
    ),
    accepted_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT worker_task_result_attempt_identity_fk
        FOREIGN KEY (attempt_id, worker_id, fencing_token, registration_generation)
        REFERENCES workflow_step_attempts (id, worker_id, fencing_token, worker_registration_generation)
        ON DELETE RESTRICT
);

CREATE INDEX worker_task_result_receipts_worker_idx
    ON worker_task_result_receipts (worker_id, accepted_at DESC);
