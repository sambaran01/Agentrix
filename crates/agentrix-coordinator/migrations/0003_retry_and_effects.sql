ALTER TABLE workflow_runs
    DROP CONSTRAINT workflow_runs_status_check,
    ADD CONSTRAINT workflow_runs_status_check
        CHECK (status IN ('PENDING', 'RUNNING', 'NEEDS_ATTENTION', 'COMPLETED', 'FAILED', 'CANCELLED'));

ALTER TABLE workflow_steps
    DROP CONSTRAINT workflow_steps_status_check,
    ADD CONSTRAINT workflow_steps_status_check
        CHECK (status IN ('PENDING', 'RUNNING', 'RETRY_WAIT', 'NEEDS_ATTENTION', 'COMPLETED', 'FAILED', 'CANCELLED')),
    ADD COLUMN retry_policy JSONB NOT NULL DEFAULT '{"max_attempts":3,"initial_delay_ms":1000,"max_delay_ms":60000,"backoff_multiplier_milli":2000,"jitter_percent":0,"retryable_error_categories":[],"handler_safety":"NON_REPEATABLE"}'::jsonb,
    ADD COLUMN next_eligible_at TIMESTAMPTZ,
    ADD COLUMN operation_key UUID NOT NULL DEFAULT gen_random_uuid(),
    ADD CONSTRAINT workflow_steps_retry_policy_object CHECK (jsonb_typeof(retry_policy) = 'object'),
    ADD CONSTRAINT workflow_steps_retry_wait_consistent CHECK (
        (status = 'RETRY_WAIT' AND next_eligible_at IS NOT NULL)
        OR (status <> 'RETRY_WAIT' AND next_eligible_at IS NULL)
    ),
    ADD CONSTRAINT workflow_steps_operation_key_unique UNIQUE (operation_key);

CREATE INDEX workflow_steps_retry_eligible_idx
    ON workflow_steps (next_eligible_at, workflow_run_id, ordinal)
    WHERE status = 'RETRY_WAIT';

ALTER TABLE workflow_step_attempts
    DROP CONSTRAINT workflow_step_attempts_status_check,
    ADD CONSTRAINT workflow_step_attempts_status_check
        CHECK (status IN ('RUNNING', 'SUCCEEDED', 'FAILED', 'ABANDONED', 'CANCELLED', 'TIMED_OUT', 'AMBIGUOUS')),
    ADD COLUMN outcome_category TEXT,
    ADD COLUMN retry_decision TEXT,
    ADD COLUMN next_eligible_at TIMESTAMPTZ,
    ADD COLUMN lease_lost_at TIMESTAMPTZ,
    ADD COLUMN handler_started_at TIMESTAMPTZ,
    ADD CONSTRAINT workflow_step_attempts_outcome_category_valid CHECK (
        outcome_category IS NULL OR outcome_category IN (
            'NOT_INVOKED', 'KNOWN_NO_EFFECT', 'AMBIGUOUS', 'CONFIRMED_APPLIED',
            'CONFIRMED_NOT_APPLIED', 'LEASE_EXPIRED', 'DATABASE_UNAVAILABLE', 'CANCELLED'
        )
    ),
    ADD CONSTRAINT workflow_step_attempts_retry_decision_valid CHECK (
        retry_decision IS NULL OR retry_decision IN (
            'NOT_RETRYABLE', 'SCHEDULED', 'EXHAUSTED', 'BLOCKED_AMBIGUOUS', 'COMPLETED_FROM_EVIDENCE'
        )
    );

ALTER TABLE workflow_events
    DROP CONSTRAINT workflow_events_previous_status_check,
    ADD CONSTRAINT workflow_events_previous_status_check CHECK (
        previous_status IS NULL OR previous_status IN (
            'PENDING', 'RUNNING', 'RETRY_WAIT', 'NEEDS_ATTENTION', 'COMPLETED',
            'FAILED', 'CANCELLED', 'DECLARED', 'CONFIRMED_APPLIED',
            'CONFIRMED_NOT_APPLIED', 'UNKNOWN'
        )
    ),
    DROP CONSTRAINT workflow_events_new_status_check,
    ADD CONSTRAINT workflow_events_new_status_check CHECK (
        new_status IS NULL OR new_status IN (
            'PENDING', 'RUNNING', 'RETRY_WAIT', 'NEEDS_ATTENTION', 'COMPLETED',
            'FAILED', 'CANCELLED', 'DECLARED', 'CONFIRMED_APPLIED',
            'CONFIRMED_NOT_APPLIED', 'UNKNOWN'
        )
    );

CREATE TABLE workflow_external_operations (
    workflow_run_id UUID NOT NULL,
    step_id UUID NOT NULL,
    operation_key UUID NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('DECLARED', 'CONFIRMED_APPLIED', 'CONFIRMED_NOT_APPLIED', 'UNKNOWN')),
    declared_attempt_id UUID NOT NULL REFERENCES workflow_step_attempts(id) ON DELETE RESTRICT,
    last_attempt_id UUID NOT NULL REFERENCES workflow_step_attempts(id) ON DELETE RESTRICT,
    result JSONB,
    evidence JSONB NOT NULL DEFAULT '{}'::jsonb,
    version BIGINT NOT NULL DEFAULT 1 CHECK (version > 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    resolved_at TIMESTAMPTZ,
    PRIMARY KEY (step_id),
    CONSTRAINT workflow_external_operations_step_run_fk
        FOREIGN KEY (step_id, workflow_run_id)
        REFERENCES workflow_steps (id, workflow_run_id) ON DELETE RESTRICT,
    CONSTRAINT workflow_external_operations_key_unique UNIQUE (operation_key),
    CONSTRAINT workflow_external_operations_evidence_object
        CHECK (jsonb_typeof(evidence) = 'object' AND pg_column_size(evidence) <= 1048576),
    CONSTRAINT workflow_external_operations_result_size
        CHECK (result IS NULL OR pg_column_size(result) <= 1048576),
    CONSTRAINT workflow_external_operations_result_consistent CHECK (
        (status = 'CONFIRMED_APPLIED' AND result IS NOT NULL AND resolved_at IS NOT NULL)
        OR (status <> 'CONFIRMED_APPLIED' AND result IS NULL)
    )
);

CREATE INDEX workflow_external_operations_status_idx
    ON workflow_external_operations (status, updated_at);
